"""Unit tests for mention_rewrite.py — the @argus-review → slash-command
intent classifier (Argus #23).

The bug these guard: a re-review trigger written as a fix-summary body followed
by a trailing ``@argus-review review`` line was misclassified as a question and
routed to ``/ask`` (because the OLD classifier looked at the first word of the
whole stripped body), so the intended incremental ``/review`` never fired and
the PR stalled in a nit-loop (Mercury PR #253). The classifier now keys off the
verb that FOLLOWS a mention, with the LAST explicit-command mention winning.

Pure functions — no pr_agent / network, so no stubbing needed.
"""

import sys
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402

from mention_rewrite import only_command, should_rewrite_mention, rewrite_mention  # noqa: E402


# ── should_rewrite_mention ────────────────────────────────────────

def test_should_rewrite_direct_mention():
    assert should_rewrite_mention("@argus-review review") is True


def test_should_rewrite_bot_suffix():
    assert should_rewrite_mention("@argus-review[bot] review") is True


def test_should_not_rewrite_no_mention():
    assert should_rewrite_mention("just a normal comment") is False


def test_should_not_rewrite_empty():
    assert should_rewrite_mention("") is False
    assert should_rewrite_mention(None) is False


def test_should_not_rewrite_quote_only():
    body = "> @argus-review review\n\nI disagree with this finding."
    assert should_rewrite_mention(body) is False


def test_should_rewrite_mixed_quote_and_direct():
    body = "> @argus-review said earlier\n\n@argus-review review"
    assert should_rewrite_mention(body) is True


# ── rewrite_mention: existing conventions still hold ──────────────

def test_explicit_review():
    assert rewrite_mention("@argus-review review") == ("/review", "explicit-trailing-verb")


def test_explicit_review_incremental_flag():
    assert rewrite_mention("@argus-review review -i") == ("/review -i", "explicit-trailing-verb")


def test_explicit_slash_form():
    assert rewrite_mention("@argus-review /review") == ("/review", "explicit-trailing-verb")


def test_explicit_ask_verb():
    cmd, method = rewrite_mention("@argus-review ask why is the cache stale?")
    assert cmd == "/ask why is the cache stale?"
    assert method == "explicit-trailing-verb"


def test_freeform_question_falls_back_to_ask():
    assert rewrite_mention("@argus-review why is X bad?") == (
        "/ask why is X bad?", "freeform-ask-fallback")


# ── rewrite_mention: the #23 regression cases ─────────────────────

def test_trailing_review_after_fix_summary():
    """A fix summary as context + a trailing review trigger must route to /review,
    not /ask. This is the exact failure mode from Mercury PR #253."""
    body = (
        "iter-4 3 findings 处理 (commit 0677596):\n\n"
        "1. **🔵 语义冲突** — fixed by renaming the var\n"
        "2. **🟡 perf** — added a guard\n\n"
        "@argus-review review"
    )
    assert rewrite_mention(body) == ("/review", "explicit-trailing-verb")


def test_leading_and_trailing_mentions_last_wins():
    """Two mentions: a leading context mention (non-command verb) and a trailing
    explicit review trigger. The trailing explicit command wins."""
    body = (
        "@argus-review iter-4 3 findings 处理 (commit 0677596):\n\n"
        "1. **🔵 语义冲突** — resolved\n\n"
        "@argus-review review"
    )
    assert rewrite_mention(body) == ("/review", "explicit-trailing-verb")


def test_trailing_review_incremental_after_body():
    body = "Fixed all the nits.\n\n@argus-review review -i"
    assert rewrite_mention(body) == ("/review -i", "explicit-trailing-verb")


def test_quoted_trailing_trigger_is_ignored():
    """A review verb inside a quote is not a real trigger; the genuine freeform
    mention drives the result."""
    body = "@argus-review what changed?\n\n> @argus-review review"
    cmd, method = rewrite_mention(body)
    assert cmd.startswith("/ask")
    assert method == "freeform-ask-fallback"


def test_last_explicit_command_wins_over_earlier():
    body = "@argus-review describe\n\n@argus-review review"
    assert rewrite_mention(body) == ("/review", "explicit-trailing-verb")


# ── rewrite_mention: edge cases ───────────────────────────────────

def test_empty_after_strip():
    assert rewrite_mention("@argus-review") == ("", "empty")


def test_none_and_empty_body_safe():
    # rewrite_mention is independently safe even though the call site gates on
    # should_rewrite_mention (which already rejects None/empty).
    assert rewrite_mention(None) == ("", "empty")
    assert rewrite_mention("") == ("", "empty")


def test_non_string_body_safe():
    # A malformed webhook where comment.body is not a string must degrade to a
    # no-op rather than raising TypeError out of the handler (Argus #37 review).
    for bad in ({"x": 1}, ["review"], 42, 3.14):
        assert should_rewrite_mention(bad) is False
        assert rewrite_mention(bad) == ("", "empty")


def test_verb_on_next_line_kept_as_review():
    # The mention regex's trailing whitespace spans the newline, so a verb on the
    # line directly below the mention is still recognized — preserving the prior
    # behavior (the old classifier also routed this to /review). Locked in so a
    # future regex tightening is a conscious decision, not an accident.
    assert rewrite_mention("@argus-review\nreview") == ("/review", "explicit-trailing-verb")


def test_quoted_verb_on_next_line_is_not_a_trigger():
    # Conversely, a quoted verb on the next line must NOT be promoted to /review.
    # This is the harmless case behind the Minor "line-divergence" review note:
    # the captured token is the quote marker, which is not a known command.
    cmd, method = rewrite_mention("@argus-review\n> review")
    assert method == "freeform-ask-fallback"
    assert not cmd.startswith("/review")


def test_unknown_slash_passthrough():
    cmd, method = rewrite_mention("@argus-review /custom_thing foo")
    assert cmd == "/custom_thing foo"
    assert method == "slash-passthrough"


def test_case_insensitive_mention():
    assert rewrite_mention("@Argus-Review review") == ("/review", "explicit-trailing-verb")


def test_freeform_multiword_question_preserved():
    cmd, method = rewrite_mention("@argus-review is this thread safe under concurrency?")
    assert cmd == "/ask is this thread safe under concurrency?"
    assert method == "freeform-ask-fallback"


def test_other_handles_and_email_addresses_are_not_triggers():
    for text in ("@argus-reviewer review", "@argus-review-team hello", "name@argus-review.example",
                 "ops!@argus-review.example"):
        assert not should_rewrite_mention(text)
    for text in ("Thanks, @Argus-Review[bot] review", "One more look please, @argus-review."):
        assert should_rewrite_mention(text)


@pytest.mark.parametrize("body,expected", [
    ("/review", True),
    ("/ask why is this unsafe?", True),
    ("@argus-review review -i", True),
    ("@argus-review\nreview", True),
    ("@argus-review /config", True),
    ("> the finding, quoted\n\n@argus-review review", True),
    ("> ![image](https://example.com/a.png)\n/ask what does this show?", True),
    ("/api/v1/github_webhooks is protected by the guard.", False),
    ("@argus-review /api/v1/github_webhooks is protected by the guard.", False),
    ("@argus-review the caller checks this.", False),
    ("@argus-review test coverage for this came with abc1234.", False),
    ("Fixed in abc1234.\n@argus-review review", False),
    ("/review\r\n\r\nFixed in abc1234.", False),
    ("@argus-review /config\nFixed in abc1234.", False),
    ("/review -i\n> the finding, quoted\n\n\"--config.ai_timeout=600\"", True),
    ("/review\n- Fixed in abc1234.", False),   # a list item is no option
    ("/review\n# Fixed", False),               # nor is a heading, which PR-Agent skips
    ("/review\nThe 5\" case is checked.", False),
    ("/review\n-已修复，见abc1234", False),    # a list item without spaces
    ("/review\n\u3000--config.ai_timeout=600\n\u3000\n\u00a0-i", True),   # PR-Agent strips each option
    ("/review\n\" --config.ai_timeout=600\"", True),
    ("/review\n-i \\\r\n--config.ai_timeout=600 \\\n--config.reasoning_effort=low", True),   # a backslash takes in the next line
    ("/review --config.model=\"a\nb\"\n-i", True),    # and so does an open quote
    ("/review\n--config.model=\"a\nb\"\nFixed in abc1234.", False),
    ("/review\n> says \"the caller\nIt says \"the guard\" now.", False),   # but not one in a quoted line
    ("/review\n# The 5\" case\n--config.reasoning_effort=\"low\"", False),   # or in a heading
    ("/review\n--config.model=\"a\n> b\"", True),   # a ">" inside a value is no quoted line
    ("/review\n-i \\\n", True),
    ("/review\n\u3000\u3000#90 is fixed.", False),
    ("/ask why is this unsafe?\nThe caller checks it.", True),   # all of it is the question
    ("@argus-review review\nFixed in abc1234.", False),
    ("This case is handled in the caller.", False),
    (None, False),
])
def test_only_command_leaves_every_answer_in_words(body, expected):
    assert only_command(body) is expected
