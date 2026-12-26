"""
Argus — @mention → PR-Agent slash-command rewriting (pure, unit-testable).

Extracted from entrypoint-guard.py so the intent-classification logic can be
unit-tested without importing pr_agent (Argus #23).

Intent is detected from the verb that FOLLOWS an @argus-review mention, and the
LAST explicit-command mention wins — the trailing-trigger convention: users
write a fix summary as context, then "@argus-review review" on the final line
to re-trigger an incremental review. Body text preceding the trailing trigger
is context, NOT a question. This fixes the bug where a findings-list body was
misclassified as a question and routed to /ask, so the intended /review never
fired and the PR stalled in a nit-loop (Argus #23 / Mercury PR #253).
"""

import re
from itertools import takewhile

from argus_runtime import request_args

# Matches @argus-review or @argus-review[bot], plus any trailing whitespace.
BOT_MENTION_RE = re.compile(
    r'(?<![A-Za-z0-9_.+-])@argus-review(?![A-Za-z0-9_-]|\.[A-Za-z0-9])(?:\[bot\])?\s*', re.IGNORECASE)

# A line beginning with '>' is a Markdown quote — a mention there is not a trigger.
QUOTE_PREFIX_RE = re.compile(r'^\s*>')

PR_AGENT_COMMANDS = {
    "review", "describe", "improve", "ask", "help",
    "update_changelog", "similar_issue", "add_docs",
}

# A mention followed by one of these verbs, up to the end of its line.
_COMMAND_MENTION_RE = re.compile(
    BOT_MENTION_RE.pattern + r"/*(?:" + "|".join(sorted(PR_AGENT_COMMANDS)) + r")(?!\S)[^\n]*", re.IGNORECASE)

# Every command PR-Agent 0.38.0 runs from a comment (command2class in pr_agent/agent/pr_agent.py).
_SLASH_COMMANDS = {
    "add_docs", "answer", "ask", "ask_line", "ask_question", "auto_review", "config", "describe",
    "describe_pr", "generate_labels", "help", "improve", "improve_code", "review", "review_pr",
    "settings", "similar_issue", "update_changelog",
}

# Those that take free text: all text after them belongs to the command.
_TEXT_COMMANDS = {"answer", "ask", "ask_line", "ask_question", "help"}

# A quoted Markdown line, or a line as PR-Agent splits a request: an open double quote or a backslash
# takes in the next one, and nothing counts after a "#".
_LINE_RE = re.compile(
    r'[^\S\n]*>[^\n]*|(?:#[^\n]*|[^"\\\n]|\\.|"(?:[^"\\]|\\.)*"|["\\])+', re.DOTALL)


def should_rewrite_mention(body: str) -> bool:
    """True if body contains a direct (non-quoted) @argus-review mention.

    Non-string input (a malformed webhook payload where ``comment.body`` is not
    a string) is treated as "no mention" rather than raised, so a single bad
    comment cannot break the whole webhook handler.
    """
    if not isinstance(body, str) or not BOT_MENTION_RE.search(body):
        return False
    # Don't rewrite if the mention appears only inside quoted lines.
    for line in body.split('\n'):
        if BOT_MENTION_RE.search(line) and not QUOTE_PREFIX_RE.match(line):
            return True
    return False


def slash_command(body) -> str:
    """The PR-Agent command a text starts with, or "" when it starts with anything else, such as a path."""
    first = body.split(maxsplit=1)[0] if isinstance(body, str) and body.strip() else ""
    name = first.lstrip("/").lower()
    return name if first.startswith("/") and name in _SLASH_COMMANDS else ""


def _only_options(line: str) -> bool:
    """True for a blank line and one that holds only options such as --config.ai_timeout=600."""
    args = [arg for arg in map(str.strip, request_args("/ " + line)) if arg]
    # No arguments, but some text: a heading, or a text PR-Agent cannot split.
    return all(re.match(r"--?[A-Za-z]", arg) for arg in args) if args else not line.strip()


def split_answer(text: str):
    """(the command a text starts with, whether the answer to a finding follows it).

    Lines of options below the command belong to it. Quotes are no answer.
    """
    name = slash_command(text)
    if not name or name in _TEXT_COMMANDS:
        return text, False
    first, *below = [line for line in _LINE_RE.findall(text.lstrip()) if not QUOTE_PREFIX_RE.match(line)]
    options = list(takewhile(_only_options, below))
    return "\n".join([first, *options]), len(options) < len(below)


def _only_quotes(text: str) -> bool:
    return all(not line.strip() or QUOTE_PREFIX_RE.match(line) for line in text.split("\n"))


def only_command(body) -> bool:
    """True if a comment gives a command and says nothing else, so it answers no finding.

    A question without a verb ("@argus-review the caller checks this") and a fix
    summary before "@argus-review review" or below "/review" also carry an answer: False.
    """
    if not isinstance(body, str):
        return False
    text = body.lstrip()
    if should_rewrite_mention(body):
        if rewrite_mention(body)[1] == "explicit-trailing-verb":
            return _only_quotes(_COMMAND_MENTION_RE.sub("", body))
        text = BOT_MENTION_RE.sub("", body).lstrip()
    if text.startswith("> ![image]") and "/ask" in text:
        return True  # PR-Agent's form for a question about an image
    return slash_command(text) != "" and not split_answer(text)[1]


def _line_containing(body: str, pos: int) -> str:
    """Return the full text of the line that contains character index `pos`."""
    start = body.rfind('\n', 0, pos) + 1
    end = body.find('\n', pos)
    if end == -1:
        end = len(body)
    return body[start:end]


def rewrite_mention(body: str):
    """Rewrite @argus-review mentions to a PR-Agent slash command.

    Returns ``(command, method)`` where ``method`` records the decision so the
    rewrite is debuggable from events.jsonl (Argus #23 item 3):

      - ``explicit-trailing-verb``: a known command verb (review/ask/...) directly
        followed a non-quoted mention; the LAST such mention wins (trailing
        trigger). Preceding body is treated as context, not a question.
      - ``slash-passthrough``: the body (minus mentions) already starts with a
        slash command.
      - ``freeform-ask-fallback``: no explicit command verb → treat the whole
        body as a question for /ask.
      - ``empty``: nothing remained after stripping mentions.

    Examples::

        "@argus-review review"                 -> ("/review", explicit-trailing-verb)
        "@argus-review review -i"              -> ("/review -i", explicit-trailing-verb)
        "<fix summary>\\n@argus-review review"  -> ("/review", explicit-trailing-verb)
        "@argus-review why is X bad?"          -> ("/ask why is X bad?", freeform-ask-fallback)
    """
    if not isinstance(body, str) or not body:
        return ("", "empty")
    explicit = None  # (verb, args) from the LAST non-quoted command mention
    for m in BOT_MENTION_RE.finditer(body):
        if QUOTE_PREFIX_RE.match(_line_containing(body, m.start())):
            continue  # mention inside a quote is context, not a trigger
        rest_of_line = body[m.end():].split('\n', 1)[0].strip()
        if not rest_of_line:
            continue
        first = rest_of_line.split()[0]
        verb = first.lstrip('/').lower()
        if verb in PR_AGENT_COMMANDS:
            args = rest_of_line[len(first):].strip()
            explicit = (verb, args)

    if explicit:
        verb, args = explicit
        return (f"/{verb} {args}".rstrip(), "explicit-trailing-verb")

    cleaned = BOT_MENTION_RE.sub("", body).strip()
    if not cleaned:
        return ("", "empty")
    if cleaned.startswith("/"):
        return (cleaned, "slash-passthrough")
    return (f"/ask {cleaned}", "freeform-ask-fallback")
