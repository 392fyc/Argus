"""
Tests for M3 self-check: analyzer, formatter, orchestrator.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

import pytest

from argus_events import EventType, ArgusEvent
from argus_log_analyzer import (
    analyze,
    ProblemCluster,
    TYPE_ERROR_SPIKE,
    TYPE_ESCALATE_OVERRATE,
    TYPE_RESOLUTION_GAP,
    TYPE_ACCESS_PATTERN,
    TYPE_DATA_GAP,
    SEVERITY_HIGH,
    SEVERITY_MEDIUM,
    SEVERITY_LOW,
)
from argus_issue_formatter import format_issue
from argus_self_check import run


# ── Helpers ───────────────────────────────────────────────────────────────────

def _write_events(path: str, events: list[ArgusEvent]) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e.to_dict()) + "\n")


def _make_event(event_type: EventType, **payload) -> ArgusEvent:
    return ArgusEvent(
        event_type=event_type,
        timestamp=datetime.now(timezone.utc).isoformat(),
        payload=payload,
    )


# ── TestAnalyzer ──────────────────────────────────────────────────────────────

class TestAnalyzer:
    def test_empty_sink_returns_data_gap(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        _write_events(sink, [])
        clusters = analyze(sink_path=sink)
        assert len(clusters) == 1
        assert clusters[0].type == TYPE_DATA_GAP

    def test_no_sink_file_returns_empty(self, tmp_path):
        """Missing sink = infrastructure/config issue; no cluster filed."""
        sink = str(tmp_path / "nonexistent.jsonl")
        clusters = analyze(sink_path=sink)
        assert clusters == []

    def test_error_spike_threshold(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [
            _make_event(EventType.ERROR, message=f"err {i}") for i in range(4)
        ]
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_ERROR_SPIKE in types

    def test_below_error_threshold_no_spike(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [
            _make_event(EventType.ERROR, message="err") for _ in range(2)
        ]
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_ERROR_SPIKE not in types

    def test_escalate_overrate(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = (
            [_make_event(EventType.REPLY_CLASSIFIED, verdict="ESCALATE", reason="genuine", thread_path=f"f{i}") for i in range(4)]
            + [_make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT", thread_path="fA")]
        )
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_ESCALATE_OVERRATE in types

    def test_escalate_lm_error_excluded(self, tmp_path):
        """LLM errors must not count toward escalate rate."""
        sink = str(tmp_path / "events.jsonl")
        events = [
            _make_event(EventType.REPLY_CLASSIFIED, verdict="ESCALATE", reason="LLM error: timeout", thread_path="f1"),
            _make_event(EventType.REPLY_CLASSIFIED, verdict="ESCALATE", reason="LLM error: timeout", thread_path="f2"),
            _make_event(EventType.REPLY_CLASSIFIED, verdict="ESCALATE", reason="LLM error: timeout", thread_path="f3"),
            _make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT", thread_path="fA"),
        ]
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_ESCALATE_OVERRATE not in types

    def test_resolution_gap(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [
            _make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT", thread_path=f"file{i}:10")
            for i in range(4)
        ]
        # No THREAD_RESOLVED events
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_RESOLUTION_GAP in types

    def test_resolution_gap_cleared_by_resolved(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        paths = [f"file{i}:10" for i in range(4)]
        events = (
            [_make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT", thread_path=p) for p in paths]
            + [_make_event(EventType.THREAD_RESOLVED, thread_path=p) for p in paths]
        )
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_RESOLUTION_GAP not in types

    def test_access_pattern(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [
            _make_event(EventType.REQUEST_BLOCKED, actor=f"user{i}") for i in range(6)
        ]
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        types = [c.type for c in clusters]
        assert TYPE_ACCESS_PATTERN in types

    def test_signature_is_stable(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [_make_event(EventType.ERROR, message="err") for _ in range(4)]
        _write_events(sink, events)
        c1 = analyze(sink_path=sink)
        c2 = analyze(sink_path=sink)
        assert c1[0].signature == c2[0].signature

    def test_clusters_sorted_by_severity(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        # 5 errors → SEVERITY_HIGH (threshold), 6 blocked → SEVERITY_LOW
        events = (
            [_make_event(EventType.ERROR, message="err") for _ in range(5)]
            + [_make_event(EventType.REQUEST_BLOCKED, actor=f"u{i}") for i in range(6)]
        )
        _write_events(sink, events)
        clusters = analyze(sink_path=sink)
        severities = [c.severity for c in clusters]
        # High (error_spike) must come before Low (access_pattern)
        assert severities.index(SEVERITY_HIGH) < severities.index(SEVERITY_LOW)


# ── TestFormatter ─────────────────────────────────────────────────────────────

class TestFormatter:
    def _make_cluster(self, cluster_type=TYPE_ERROR_SPIKE, severity=SEVERITY_HIGH):
        return ProblemCluster(
            type=cluster_type,
            severity=severity,
            title="Test cluster",
            evidence=["3 errors observed"],
            hypothesis="UNVERIFIED: something broke",
        )

    def test_title_contains_signature(self):
        cluster = self._make_cluster()
        title, _, _ = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert cluster.signature in title

    def test_body_contains_unverified(self):
        cluster = self._make_cluster()
        _, body, _ = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert "UNVERIFIED" in body

    def test_body_contains_evidence(self):
        cluster = self._make_cluster()
        _, body, _ = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert "3 errors observed" in body

    def test_labels_contain_source_self_check(self):
        cluster = self._make_cluster()
        _, _, labels = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert "source:self-check" in labels

    def test_labels_contain_type(self):
        cluster = self._make_cluster(cluster_type=TYPE_ERROR_SPIKE)
        _, _, labels = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert "type:bug" in labels

    def test_labels_contain_priority(self):
        cluster = self._make_cluster(severity=SEVERITY_HIGH)
        _, _, labels = format_issue(cluster, "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")
        assert any(l.startswith("priority:") for l in labels)


# ── TestSelfCheck orchestrator ────────────────────────────────────────────────

class TestSelfCheck:
    def test_dry_run_files_nothing(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [_make_event(EventType.ERROR, message="e") for _ in range(4)]
        _write_events(sink, events)
        filed = run(days=3, dry_run=True, sink_path=sink)
        assert filed == 0

    def test_no_problems_no_issues(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        _write_events(sink, [])
        # Empty sink creates a data_gap cluster; mock dedup as True so it's skipped
        with patch("argus_self_check._is_duplicate", return_value=True), \
             patch("argus_self_check._file_issue") as mock_file:
            filed = run(days=3, dry_run=False, sink_path=sink)
        mock_file.assert_not_called()
        assert filed == 0

    def test_max_issues_cap(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        # Generate enough events for multiple clusters
        events = (
            [_make_event(EventType.ERROR, message=f"err {i}") for i in range(4)]
            + [_make_event(EventType.REQUEST_BLOCKED, actor=f"u{i}") for i in range(6)]
        )
        _write_events(sink, events)
        with patch("argus_self_check._is_duplicate", return_value=False), \
             patch("argus_self_check._file_issue", return_value=42):
            filed = run(days=3, max_issues=1, dry_run=False, sink_path=sink)
        assert filed == 1

    def test_dedup_skips_existing(self, tmp_path):
        sink = str(tmp_path / "events.jsonl")
        events = [_make_event(EventType.ERROR, message="err") for _ in range(4)]
        _write_events(sink, events)
        with patch("argus_self_check._is_duplicate", return_value=True), \
             patch("argus_self_check._file_issue") as mock_file:
            filed = run(days=3, dry_run=False, sink_path=sink)
        mock_file.assert_not_called()
        assert filed == 0


# ── Stable signatures and expected actors (Argus #72) ─────────────────────────

class TestStableSignatures:
    def _blocked(self, sink, actors):
        _write_events(sink, [_make_event(EventType.REQUEST_BLOCKED, actor=a) for a in actors])
        return [c for c in analyze(sink_path=sink) if c.type == TYPE_ACCESS_PATTERN]

    def test_same_actors_different_counts_same_signature(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", raising=False)
        a = self._blocked(str(tmp_path / "a.jsonl"), ["bot-x"] * 5)
        b = self._blocked(str(tmp_path / "b.jsonl"), ["bot-x"] * 28)
        assert a and b and a[0].signature == b[0].signature
        assert a[0].title != b[0].title  # the title still reports the count

    def test_new_actor_set_gets_a_new_signature(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", raising=False)
        a = self._blocked(str(tmp_path / "a.jsonl"), ["bot-x"] * 6)
        b = self._blocked(str(tmp_path / "b.jsonl"), ["bot-x"] * 3 + ["stranger"] * 3)
        assert a[0].signature != b[0].signature

    def test_actor_case_does_not_change_signature(self, tmp_path, monkeypatch):
        monkeypatch.delenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", raising=False)
        a = self._blocked(str(tmp_path / "a.jsonl"), ["Copilot"] * 6)
        b = self._blocked(str(tmp_path / "b.jsonl"), ["copilot"] * 6)
        assert a[0].signature == b[0].signature

    def test_mixed_case_actor_sets_share_a_signature(self, tmp_path, monkeypatch):
        # Lower-case before sorting: "Bot-x" sorts before "alice", "bot-x" after it.
        monkeypatch.delenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", raising=False)
        a = self._blocked(str(tmp_path / "a.jsonl"), ["Bot-x"] * 3 + ["alice"] * 3)
        b = self._blocked(str(tmp_path / "b.jsonl"), ["bot-x"] * 3 + ["alice"] * 3)
        c = self._blocked(str(tmp_path / "c.jsonl"), ["Bot-x"] * 3 + ["bot-x"] * 3)
        d = self._blocked(str(tmp_path / "d.jsonl"), ["bot-x"] * 6)
        assert a[0].signature == b[0].signature
        assert c[0].signature == d[0].signature

    def test_expected_actors_file_nothing(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", "mercury-deploy[bot], Copilot")
        found = self._blocked(str(tmp_path / "a.jsonl"), ["mercury-deploy[bot]"] * 20 + ["copilot"] * 10)
        assert found == []

    def test_expected_actors_do_not_count_toward_threshold(self, tmp_path, monkeypatch):
        monkeypatch.setenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", "mercury-deploy[bot]")
        found = self._blocked(str(tmp_path / "a.jsonl"), ["mercury-deploy[bot]"] * 20 + ["stranger"] * 4)
        assert found == []
        found = self._blocked(str(tmp_path / "b.jsonl"), ["mercury-deploy[bot]"] * 20 + ["stranger"] * 5)
        assert len(found) == 1 and "stranger" in found[0].local_samples[0]
        assert "mercury-deploy" not in found[0].local_samples[0]

    def test_error_spike_signature_ignores_count(self, tmp_path):
        s1, s2 = str(tmp_path / "a.jsonl"), str(tmp_path / "b.jsonl")
        _write_events(s1, [_make_event(EventType.ERROR, message="err") for _ in range(4)])
        _write_events(s2, [_make_event(EventType.ERROR, message="err") for _ in range(9)])
        c1 = [c for c in analyze(sink_path=s1) if c.type == TYPE_ERROR_SPIKE]
        c2 = [c for c in analyze(sink_path=s2) if c.type == TYPE_ERROR_SPIKE]
        assert c1 and c2 and c1[0].signature == c2[0].signature


def test_event_samples_go_to_the_log_and_not_to_the_public_report(tmp_path, monkeypatch, capsys):
    import argus_self_check as sc
    monkeypatch.delenv("ARGUS_SELF_CHECK_EXPECTED_ACTORS", raising=False)
    sink = str(tmp_path / "events.jsonl")
    events = [_make_event(EventType.ERROR, message="LOCAL_ONLY_SAMPLE") for _ in range(3)]
    events += [_make_event(EventType.REQUEST_BLOCKED, actor="LOCAL_ONLY_SAMPLE") for _ in range(5)]
    events += [_make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT",
                           thread_path=f"LOCAL_ONLY_SAMPLE/{i}") for i in range(3)]
    _write_events(sink, events)
    clusters = analyze(sink_path=sink)
    assert len(clusters) == 3
    for cluster in clusters:
        title, body, _ = format_issue(cluster, "start", "end")
        assert "LOCAL_ONLY_SAMPLE" not in title + body
        assert cluster.evidence[0] in body
        monkeypatch.setattr(sc, "analyze", lambda **_: [cluster])
        monkeypatch.setattr("sys.argv", ["self-check", "--dry-run"])
        with pytest.raises(SystemExit):
            sc.main()
        assert "LOCAL_ONLY_SAMPLE" in capsys.readouterr().out


def test_the_log_keeps_the_thread_ids_and_one_line_per_problem(tmp_path, monkeypatch, capsys):
    import argus_self_check as sc
    sink = str(tmp_path / "events.jsonl")
    _write_events(sink, [_make_event(EventType.REPLY_CLASSIFIED, verdict="ACCEPT", thread_id=f"PRRT_{i}",
                                     thread_path="a\nb" + "x" * 3000) for i in range(3)])
    clusters = analyze(sink_path=sink)
    monkeypatch.setattr(sc, "analyze", lambda **_: clusters)
    monkeypatch.setattr("sys.argv", ["self-check", "--dry-run"])
    with pytest.raises(SystemExit):
        sc.main()
    out = capsys.readouterr().out
    assert all(f"PRRT_{i}" in out for i in range(3)) and "a\nb" not in out


def test_public_data_gap_omits_the_event_path(tmp_path):
    sink = tmp_path / "LOCAL_ONLY_SAMPLE"
    sink.touch()
    cluster, = analyze(sink_path=str(sink))
    _, body, _ = format_issue(cluster, "start", "end")
    assert "zero events" in body and "LOCAL_ONLY_SAMPLE" not in body


@pytest.mark.parametrize("outcomes", [[-1], [42, -1]])
def test_failed_filing_never_reports_success(monkeypatch, outcomes):
    import argus_self_check as sc
    clusters = [ProblemCluster(TYPE_ERROR_SPIKE, SEVERITY_HIGH, "test") for _ in outcomes]
    monkeypatch.setattr(sc, "analyze", lambda **kwargs: clusters)
    monkeypatch.setattr(sc, "_is_duplicate", lambda *_: False)
    results = iter(outcomes)
    monkeypatch.setattr(sc, "_file_issue", lambda *_: next(results))
    monkeypatch.setattr("sys.argv", ["self-check"])
    with pytest.raises(SystemExit) as exited:
        sc.main()
    assert exited.value.code == 1


def run_scheduler(tmp_path, state, elapsed=4, before="", **extra):
    """Run the real script ``elapsed`` days after 2026-01-01, with a stand-in for the analysis."""
    import os
    import shutil
    import subprocess
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    script = root / "scripts/run_self_check.sh"
    (tmp_path / "events").write_text("{}", encoding="utf8")
    (tmp_path / "state").write_text(state)
    command = before + """
    date() {
      case "$1" in
        +%s) echo "$NOW" ;;
        -d) echo 100000 ;;
        *) command date "$@" ;;
      esac
    }
    python3() { echo "probe $*"; }
    source "$1"
    """
    env = dict(os.environ, NOW=str(100000 + elapsed * 86400 + 90),
               ARGUS_REPO_DIR=".", ARGUS_STATE_FILE="state", EVENTS_HOST_PATH="events",
               ARGUS_SECRETS_FILE="secrets", DOCKER_CMD="false",
               SKIP_DOCKER_WRAPPER="1", USE_DIRECT_PYTHON="1", SELF_CHECK_DAYS="3", **extra)
    bash = shutil.which("bash")
    if not bash or (os.name == "nt" and "system32" in bash.lower()):
        pytest.skip("requires Bash on PATH (Git Bash on Windows)")
    result = subprocess.run([bash, "-c", command, "test", script.as_posix()],
                            cwd=tmp_path, capture_output=True, encoding="utf-8", env=env, timeout=15)
    assert result.returncode == 0, (result.stderr, result.stdout)
    return result.stdout


STATE = '{"interval_days": 4, "last_run": "2026-01-01"}'


def test_overlapping_checks_can_both_publish_their_state(tmp_path):
    # Finish the second invocation between the first one's write and rename.
    overlap = """
    script=$1
    mv() {
      ( unset -f mv; source "$script" ) || return 1
      command mv "$@"
    }
    """
    out = run_scheduler(tmp_path, STATE, before=overlap)
    assert out.count("State saved:") == 2
    assert json.loads((tmp_path / "state").read_text())["interval_days"] == 5
    assert not list(tmp_path.glob("state.*"))
    if os.name == "posix":
        assert (tmp_path / "state").stat().st_mode & 0o777 == 0o644  # readable on the host


@pytest.mark.parametrize("elapsed", [4, 7, 11])
def test_scheduler_covers_time_since_last_run(tmp_path, elapsed):
    out = run_scheduler(tmp_path, STATE, elapsed)
    assert f"probe argus_self_check.py --days {elapsed + 1} " in out


@pytest.mark.parametrize("state", ["", '{"interval_days": 4,'])
def test_a_damaged_schedule_state_does_not_stop_the_check(tmp_path, state):
    assert "probe argus_self_check.py --days 3 " in run_scheduler(tmp_path, state)
    assert json.loads((tmp_path / "state").read_text())["last_run"]


def test_direct_mode_runs_without_an_openai_key(tmp_path, monkeypatch):
    for key in ("OPENAI_API_KEY", "GH_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "secrets").write_text("[github]\napp_id = 1\n")
    assert "probe argus_self_check.py" in run_scheduler(tmp_path, STATE)


def test_a_dry_run_leaves_the_schedule_alone(tmp_path):
    out = run_scheduler(tmp_path, STATE, SELF_CHECK_DRY_RUN="1")
    assert "--dry-run" in out
    assert (tmp_path / "state").read_text() == STATE


@pytest.mark.parametrize("distinct_pr", [True, False])
def test_same_path_does_not_collapse_separate_threads(tmp_path, distinct_pr):
    sink = str(tmp_path / "events.jsonl")
    def event(i, kind):
        e = _make_event(kind, verdict="ACCEPT", thread_path="src/app.py")
        e.repo, e.pr_number = "org/repo", i if distinct_pr else 1
        if not distinct_pr:
            e.payload["thread_id"] = f"thread-{i}"
        return e
    events = [event(i, EventType.REPLY_CLASSIFIED) for i in range(4)]
    _write_events(sink, events + [event(0, EventType.THREAD_RESOLVED)])
    assert TYPE_RESOLUTION_GAP in [c.type for c in analyze(sink_path=sink)]
    _write_events(sink, events + [event(i, EventType.THREAD_RESOLVED) for i in range(4)])
    assert TYPE_RESOLUTION_GAP not in [c.type for c in analyze(sink_path=sink)]
