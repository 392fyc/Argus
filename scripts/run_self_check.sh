#!/usr/bin/env bash
# Argus self-check runner — Plan B: NAS cron via Codex CLI Docker container
#
# Runs the self-check agent using Codex CLI in an isolated Docker container.
# No LiteLLM or Claude Code required; Codex uses OPENAI_API_KEY directly.
#
# Usage (NAS cron, daily check with adaptive interval gate):
#   17 2 * * *  /path/to/argus/scripts/run_self_check.sh >> /var/log/argus/self-check.log 2>&1
#
# Prerequisites (build once on NAS):
#   docker build -f scripts/Dockerfile.codex -t argus-selfcheck .
#
# Required env (set in NAS shell profile or cron env):
#   OPENAI_API_KEY    — OpenAI API key (Codex CLI uses this directly)
#   GH_TOKEN          — GitHub token with issues:write scope
#   ARGUS_REPO_DIR    — absolute path to Argus repo on NAS (default: directory of this script's parent)
#
# Optional:
#   SELF_CHECK_DAYS         — shortest analysis window in days (default: 3); a run
#                             always reaches back to the last successful one
#   SELF_CHECK_MAX_ISSUES   — cap on Issues per run (default: 5)
#   SELF_CHECK_DRY_RUN      — set to 1 to preview without filing
#   USE_DIRECT_PYTHON       — set to 1 to skip Codex and run python3 directly in the container
#                             (workaround for Codex CLI WebSocket/auth issues; openai/codex#13103)
#   ARGUS_EVENTS_PATH       — path to events.jsonl inside container (default: /var/log/argus/events.jsonl)
#   EVENTS_HOST_PATH        — host path to events.jsonl (default: /var/log/argus/events.jsonl)
#   CODEX_IMAGE             — Docker image name (default: argus-selfcheck)
#   ARGUS_STATE_FILE        — path to adaptive scheduling state JSON
#                             (default: /var/log/argus/self-check-state.json)
#
# Adaptive scheduling:
#   On a quiet run (exit 0, no issues filed): interval += 1 day, max 7 days.
#   On a finding run (exit 2, issues filed):  interval resets to 3 days.
#   On error (any other exit code):           interval unchanged.
#   Set NAS cron to run daily; the interval gate inside this script handles pacing.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${ARGUS_REPO_DIR:-$(dirname "$SCRIPT_DIR")}"
PAUSE_FLAG="/var/log/argus/.self-check-disabled"

DAYS="${SELF_CHECK_DAYS:-3}"
MAX_ISSUES="${SELF_CHECK_MAX_ISSUES:-5}"
DRY_RUN="${SELF_CHECK_DRY_RUN:-0}"
DIRECT_PYTHON="${USE_DIRECT_PYTHON:-0}"
# Default so the bare "$SKIP_DOCKER_WRAPPER" test below is safe under `set -u`.
# The compose scheduler sets SKIP_DOCKER_WRAPPER=1, but a host-cron invocation
# that does not export it would otherwise abort with "unbound variable" (#476).
SKIP_DOCKER_WRAPPER="${SKIP_DOCKER_WRAPPER:-0}"
EVENTS_HOST="${EVENTS_HOST_PATH:-/var/log/argus/events.jsonl}"
EVENTS_CONTAINER="${ARGUS_EVENTS_PATH:-/var/log/argus/events.jsonl}"
IMAGE="${CODEX_IMAGE:-argus-selfcheck}"
STATE_FILE="${ARGUS_STATE_FILE:-/var/log/argus/self-check-state.json}"

# ── Docker environment (QNAP Container Station) ───────────────────────────────
# QNAP does not expose Docker on the standard /var/run/docker.sock.
# Container Station's daemon socket is used instead.
# Override DOCKER_CMD to use a different docker binary or connection settings.
_QNAP_DOCKER=/share/CACHEDEV1_DATA/.qpkg/container-station/bin/docker
_QNAP_SOCK=unix:///var/run/system-docker.sock
_DOCKER_CFG=/tmp/docker-selfcheck-$$

if [ -z "${DOCKER_CMD:-}" ]; then
  if [ -x "$_QNAP_DOCKER" ]; then
    mkdir -p "$_DOCKER_CFG"
    export DOCKER_CONFIG="$_DOCKER_CFG"
    export DOCKER_HOST="${DOCKER_HOST:-$_QNAP_SOCK}"
    DOCKER_CMD="$_QNAP_DOCKER"
  else
    DOCKER_CMD="docker"  # fallback: docker in PATH (non-QNAP environments)
  fi
fi

MIN_INTERVAL=3
MAX_INTERVAL=7

# ── Read credentials from .secrets.toml if not already in env ────────────────
# Set ARGUS_SECRETS_FILE to reuse the existing Argus secrets (no new credentials).
# Defaults to <repo-dir>/.secrets.toml so on-NAS runs work without extra config.
_SECRETS="${ARGUS_SECRETS_FILE:-${REPO_DIR}/.secrets.toml}"
# A key that is not in the file stays empty. Running Python directly needs no OpenAI key.
if [ -f "$_SECRETS" ]; then
  if [ -z "${OPENAI_API_KEY:-}" ]; then
    OPENAI_API_KEY=$(grep -A5 '^\[openai\]' "$_SECRETS" | grep '^key' | sed 's/.*=[[:space:]]*"\(.*\)".*/\1/' || true)
  fi
  if [ -z "${GH_TOKEN:-}" ]; then
    GH_TOKEN=$(grep '^user_token' "$_SECRETS" | sed 's/.*=[[:space:]]*"\(.*\)".*/\1/' || true)
  fi
fi

# ── Pause check ───────────────────────────────────────────────────────────────
if [ -f "$PAUSE_FLAG" ]; then
  echo "[self-check] Paused ($PAUSE_FLAG exists). Remove to re-enable."
  exit 0
fi

# ── Verify events file ────────────────────────────────────────────────────────
if [ ! -f "$EVENTS_HOST" ]; then
  _events_dir="$(dirname "$EVENTS_HOST")"
  if [ ! -d "$_events_dir" ]; then
    echo "[self-check] WARNING: events directory not found at $_events_dir — path may be misconfigured."
    echo "[self-check] Set EVENTS_HOST_PATH to the correct path and retry."
  else
    echo "[self-check] INFO: no events file yet at $EVENTS_HOST — nothing to analyze, skipping."
  fi
  exit 0
fi

# ── Read adaptive scheduling state ───────────────────────────────────────────
# Pure-shell JSON parsing (no python3 required on NAS host). A missing field keeps the default.
CURRENT_INTERVAL=$MIN_INTERVAL
LAST_RUN=""
if [ -f "$STATE_FILE" ]; then
  _iv=$(grep -o '"interval_days"[[:space:]]*:[[:space:]]*[0-9]*' "$STATE_FILE" 2>/dev/null | grep -o '[0-9]*$' || true)
  [ -n "$_iv" ] && CURRENT_INTERVAL="$_iv"
  LAST_RUN=$(grep -o '"last_run"[[:space:]]*:[[:space:]]*"[^"]*"' "$STATE_FILE" 2>/dev/null \
             | sed 's/.*"\([0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]\)".*/\1/' || true)
fi

# ── Interval gate ─────────────────────────────────────────────────────────────
if [ -n "$LAST_RUN" ]; then
  _now=$(date +%s)
  _last=$(date -d "$LAST_RUN" +%s 2>/dev/null || echo 0)
  DAYS_SINCE=$(( (_now - _last) / 86400 ))
  if [ "$DAYS_SINCE" -lt "$CURRENT_INTERVAL" ]; then
    echo "[self-check] Skipping: ${DAYS_SINCE} day(s) since last run; interval is ${CURRENT_INTERVAL} days."
    exit 0
  fi
  # last_run is a date, so include its partial day as well as any delayed days.
  if [ "$_last" -gt 0 ] && [ "$DAYS" -le "$DAYS_SINCE" ]; then
    DAYS=$((DAYS_SINCE + 1))
  fi
fi

TODAY=$(date +%Y-%m-%d)
echo "[self-check] Starting at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
echo "[self-check] Window: ${DAYS} days | max-issues: ${MAX_ISSUES} | dry-run: ${DRY_RUN} | interval: ${CURRENT_INTERVAL} days"

# ── Build run args ────────────────────────────────────────────────────────────
EXTRA_ARGS=""
[ "$DRY_RUN" = "1" ] && EXTRA_ARGS="--dry-run"

# ── Run self-check ────────────────────────────────────────────────────────────
DOCKER_EXIT=0
if [ "$SKIP_DOCKER_WRAPPER" = "1" ] && [ "$DIRECT_PYTHON" = "1" ]; then
  # In-container direct invocation (used by argus-selfcheck-scheduler):
  # the script already runs inside the argus-selfcheck image, so python3 +
  # argus_self_check.py are on disk at /workspace. No sibling docker needed.
  # Fixes issue #22 — scheduler container had no docker binary/socket and
  # failed exit 127 daily.
  # shellcheck disable=SC2086
  GH_TOKEN="${GH_TOKEN:-}" ARGUS_EVENTS_PATH="${EVENTS_CONTAINER}" \
    python3 argus_self_check.py --days "${DAYS}" --max-issues "${MAX_ISSUES}" ${EXTRA_ARGS} || DOCKER_EXIT=$?
elif [ "$DIRECT_PYTHON" = "1" ]; then
  # Direct Python mode on NAS host: bypass Codex (workaround for openai/codex#13103 WebSocket auth bug)
  # shellcheck disable=SC2086
  $DOCKER_CMD run --rm \
    --name "argus-self-check-$$" \
    -e "GH_TOKEN=${GH_TOKEN:-}" \
    -e "ARGUS_EVENTS_PATH=${EVENTS_CONTAINER}" \
    -v "${REPO_DIR}:/workspace:ro" \
    -v "${EVENTS_HOST}:${EVENTS_CONTAINER}:ro" \
    -w /workspace \
    "${IMAGE}" \
    python3 argus_self_check.py --days "${DAYS}" --max-issues "${MAX_ISSUES}" ${EXTRA_ARGS} || DOCKER_EXIT=$?
else
  # Codex mode (default): LLM-orchestrated run via Codex CLI
  PROMPT="Run the Argus self-check: execute 'python argus_self_check.py --days ${DAYS} --max-issues ${MAX_ISSUES} ${EXTRA_ARGS}' and report results. Do NOT modify any source files, configs, or deploy files."
  $DOCKER_CMD run --rm \
    --name "argus-self-check-$$" \
    -e "OPENAI_API_KEY=${OPENAI_API_KEY}" \
    -e "GH_TOKEN=${GH_TOKEN:-}" \
    -e "ARGUS_EVENTS_PATH=${EVENTS_CONTAINER}" \
    -v "${REPO_DIR}:/workspace:ro" \
    -v "${EVENTS_HOST}:${EVENTS_CONTAINER}:ro" \
    -w /workspace \
    "${IMAGE}" \
    codex exec --full-auto --skip-git-repo-check -m "${CODEX_MODEL:-gpt-4o}" "${PROMPT}" || DOCKER_EXIT=$?
fi

# ── Update adaptive schedule state ───────────────────────────────────────────
if [ "$DRY_RUN" = "1" ]; then
  echo "[self-check] Dry run: nothing filed, schedule unchanged."
  exit $DOCKER_EXIT
fi
if [ $DOCKER_EXIT -eq 0 ]; then
  # Quiet run: no issues filed — gradually widen interval
  NEW_INTERVAL=$(( CURRENT_INTERVAL + 1 ))
  [ "$NEW_INTERVAL" -gt "$MAX_INTERVAL" ] && NEW_INTERVAL=$MAX_INTERVAL
  echo "[self-check] Quiet run. Interval: ${CURRENT_INTERVAL} → ${NEW_INTERVAL} days."
elif [ $DOCKER_EXIT -eq 2 ]; then
  # Findings detected: reset to minimum interval
  NEW_INTERVAL=$MIN_INTERVAL
  echo "[self-check] Findings detected (exit 2). Interval reset to ${MIN_INTERVAL} days."
else
  # Error: keep current interval, do not advance last_run date
  echo "[self-check] Run error (exit ${DOCKER_EXIT}). Interval unchanged (${CURRENT_INTERVAL} days)."
  echo "[self-check] Completed at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  exit $DOCKER_EXIT
fi

# Ensure state directory exists
mkdir -p "$(dirname "$STATE_FILE")" 2>/dev/null || true

# Replace the file in one step, so an interrupted write cannot leave half a state.
# Each run has its own temporary file: a scheduled and a manual run may overlap.
state_tmp=$(mktemp "$STATE_FILE.tmp.XXXXXX")
trap 'rm -f -- "$state_tmp"' EXIT
chmod 644 "$state_tmp"  # mktemp lets only the owner read it
printf '{"interval_days": %d, "last_run": "%s"}\n' "$NEW_INTERVAL" "$TODAY" > "$state_tmp"
mv -f "$state_tmp" "$STATE_FILE"
echo "[self-check] State saved: interval=${NEW_INTERVAL} days, last_run=${TODAY}"

echo "[self-check] Completed at $(date -u +%Y-%m-%dT%H:%M:%SZ)"
exit $DOCKER_EXIT
