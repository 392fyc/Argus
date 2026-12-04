<!-- MERCURY:BEGIN managed by tools/mercury.py from the packs in .mercury/config.json; edits here stop the installer, change the pack and run apply -->
@AGENTS.md

## Claude Code with Mercury

The AGENTS.md above holds the shared project rules, including the Mercury-managed section. Its assignments of the Codex host, Codex tools and Codex models apply to Codex only; do not infer Claude Code tool, permission or model capabilities from them.

- Mercury installs the roles `mercury-dev` and `mercury-research` on Sonnet (alias `sonnet`), and `mercury-reviewer`, `mercury-acceptance` and `mercury-design` on Opus (alias `opus`), in `.claude/agents/`. They set no `effort`; the default applies.
- Read-only roles disable Edit, Write and NotebookEdit through the native `disallowedTools` and run the write guard described in AGENTS.md. Neither is operating-system isolation; Bash remains subject to the current host permissions. Role descriptions are behavioral guidance and grant no extra permissions.
- Without workspace trust, project agent frontmatter hooks do not run, so the guard is inactive; sessions started with `-p` are never trusted. Accept the trust dialog for the folder before relying on the guard.
- When the parent session runs in bypassPermissions, acceptEdits or auto mode, a subagent's `permissionMode` is ignored, so `disallowedTools` plus the guard are what enforce read-only. A user-level `PreToolUse` hook that keys on the agent type in the hook payload can back the guard up where project hooks do not run.
<!-- MERCURY:END -->

# Argus — Claude Code

## Identity

Argus is Mercury's self-hosted PR review bot. This CLAUDE.md governs Claude Code sessions operating on **this repo** (the Argus codebase), not Mercury itself.

Agent: Claude Code
Role definitions: `.claude/agents/*.md` — Argus's own `dev` and `acceptance`, plus the `mercury-*` roles Mercury installs (see `.mercury/packs/core/docs/mercury-harness-ownership.md`)

## Role positioning

Argus reviews pull requests for Mercury and other 392fyc repos using PR-Agent (0.38, `pragent/pr-agent` base image) + Argus patches on the model configured in `configuration.toml` (currently `openai/responses/gpt-6.2-sol`, called directly through OpenAI's Responses API), with a second review line on Claude (`[argus_dual_review]`, `claude-opus-5-5` through the Anthropic SDK, `argus_dual.py`) that is available but off (`[argus_dual_review] enabled = false`, Argus #75). Argus is advisory: every review it submits is a `COMMENT`, never `REQUEST_CHANGES` or `APPROVE`, and a spend cap for the current budget period (`argus_budget.py`) stops it when the budget is used up. It runs as a Docker container on a QNAP NAS behind a Cloudflare tunnel (`argus.fyc-space.uk`). The GitHub App is `Argus-review`.

> **Operator-only facts** (not verifiable from this repo alone — sourced from the Mercury operator's notes, subject to operator confirmation before acting):
> - App ID: `3279157`
> - Installation ID: `121494697`
> - Webhook URL: `https://argus.fyc-space.uk/api/v1/github_webhooks`
>
> If you need to act on these values, confirm them against the GitHub App settings page before proceeding — do not trust this file as the source of truth.

**You are working on the review bot itself.** Every change you make here can affect how Argus reviews future Mercury PRs. That makes this one of the highest-leverage repos in the whole stack — and also one of the most dangerous to break.

## Branching

- **`master`** is the trunk and deploy branch. Feature PRs target `master`; merging a PR to `master` (a push) triggers `.github/workflows/deploy.yml`, which SSH-deploys to the NAS via the Cloudflare tunnel.
- **Open a PR for every change** — Argus-review (this same bot) reviews it; the main agent asks it for one review of the final head (`@argus-review review`), handles every finding, and merges to `master` once every gate of the PR procedure holds (`.mercury/packs/git-safe/docs/pr-procedure.md`, Mercury #773). The bot only gives advice: its review is always a COMMENT and never blocks or approves a merge.
- **`develop` is dormant** (currently behind `master`); the historical `develop` → `master` two-branch flow is retired. Revive it only by the user's explicit decision, carried out by the user; agents cannot push to it.
- Feature branches: `<type>/<purpose>[-<lane>]-<agent>`, for example `fix/review-timeout-claude`; the agent and the lane are suffixes, never prefixes. `master`, `main` and `develop` are protected.
- **Git writes go through Mercury's git-safe pack** (Argus #53): `powershell -ExecutionPolicy Bypass -File .mercury/packs/git-safe/scripts/git-safe.ps1 add <files>` (explicit files only), `commit -Message "<message>"` and `push -u origin <branch>`; before `commit`, stage, inspect the staged diff, finish review, then run `.mercury/packs/git-safe/scripts/guard.ps1 mark-review`. Call the copy inside the task worktree you are working in. Raw `git add/commit/push/merge` are not this repository's route.

## MUST

- **Deploy safety**: any change that could affect container behavior (Dockerfile, docker-compose*.yml, entrypoint-guard.py, configuration.toml, .github/workflows/deploy.yml) requires explicit authorization in the TaskBundle's `allowedWriteScope`.
- **PR to master**: every change merges via PR; direct push to `master` (bypassing PR) is forbidden.
- **dual-verify before commit**: every milestone must pass `/dual-verify` before committing.
- **Web search before SDK/API code**: before referencing any PR-Agent / OpenAI / GitHub API behavior, verify against official docs. PR-Agent's API changes between minor versions — do not trust training data.
- **Self-review awareness**: when this repo opens a PR, Argus-review (this same bot) will review its own code. Be prepared for reply-aware classification of your disagreements — see Mercury PR #186 for a prior example.
- **Chinese for milestones**: milestone completion messages in Chinese.

## DO NOT

- Do not modify secrets, `.pem`, `.env`, or anything with the string `APP_PRIVATE_KEY` / `WEBHOOK_SECRET`.
- Do not modify the GitHub App Installation ID, App ID, or webhook URL (see Operator-only facts above).
- Do not change `argus.fyc-space.uk` routing without user confirmation — that touches Cloudflare tunnel state.
- Do not bypass `/dual-verify` as the pre-commit gate.
- Do not run `sudo DOCKER_HOST=... docker compose ... up` from an agent session — deploy changes go through GitHub Actions, not agent-initiated manual deploys.

## Mercury integration

This repo hosts the **Mercury validation roadmap** (a GitHub Project in this repo) tracking milestones M1/M2/M3 that Mercury uses to validate its Phase 1 dev-pipeline on a real external project. The first PR in this roadmap (`feat/phase0-claude-infra`) bootstraps the `.claude/` directory itself.

When a Mercury-driven session works on an Argus Issue, it uses:
- `/dev-pipeline` — Main → Dev → Acceptance chain (`.claude/skills/dev-pipeline/SKILL.md`)
- `/pr-flow` — PR lifecycle with Argus fix-detection resolve (`.claude/skills/pr-flow/SKILL.md`)
- `/dual-verify` — pre-commit gate (`.claude/skills/dual-verify/SKILL.md`)

Mercury installs its shared `mercury-*` skills here (`.claude/skills/mercury-*`, `.agents/skills/mercury-*`); Mercury's self-development skills (like `gh-project-flow`) do not live in this repo.
