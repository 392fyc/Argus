"""
Argus — Patches PR-Agent output to CodeRabbit-style structured format.

Review body: summary + aggregated 🤖 Prompt for all comments
Inline threads: severity badge, description, suggestion, committable, agent prompt
Thread auto-resolve: before a review, close outdated threads and judge replies
@mention support: rewrite @argus-review mentions as /ask commands

Reference: CodeRabbit PR review format (2026)
"""

import re
from functools import partial

from argus_context import path_matches_skip
from argus_events import emitter, EventType
from mention_rewrite import only_command

# ── Severity mapping ──────────────────────────────────────────────

SEVERITY_MAP = {
    "critical bug": ("🔴", "Critical"),
    "security": ("🔴", "Critical"),
    "possible bug": ("🟠", "Major"),
    "possible issue": ("🟡", "Medium"),
    "performance": ("🟡", "Medium"),
    "general": ("🟡", "Medium"),
    "enhancement": ("🔵", "Minor"),
    "best practice": ("🔵", "Minor"),
    "maintainability": ("🔵", "Minor"),
    "typo": ("⚪", "Trivial"),
}

REVIEW_SEVERITY_MAP = {
    "bug": ("🔴", "Critical"),
    "critical": ("🔴", "Critical"),
    "security": ("🔴", "Critical"),
    "possible": ("🟠", "Major"),
    "error": ("🟠", "Major"),
    "performance": ("🟡", "Medium"),
    "issue": ("🟡", "Medium"),
}


def _detect_lang(filepath: str) -> str:
    ext_map = {
        ".ts": "typescript", ".tsx": "typescript", ".js": "javascript",
        ".py": "python", ".sh": "bash", ".yaml": "yaml", ".yml": "yaml",
        ".toml": "toml", ".json": "json", ".md": "markdown",
        ".css": "css", ".html": "html", ".rs": "rust", ".go": "go",
    }
    for ext, lang in ext_map.items():
        if filepath.endswith(ext):
            return lang
    return ""


# Headers PR-Agent's model may write in the response language (zh-CN is
# configured, and PR-Agent adds that language instruction to every tool), so the
# map also has Chinese words. Checked in tiers: high first, then known nits, then
# medium. A header that matches nothing is Medium, NOT Minor: an unrecognised
# title must never make a real problem fall below the posting threshold.
_HIGH_KEYWORDS = (
    ("致命", ("🔴", "Critical")), ("严重", ("🔴", "Critical")),
    ("漏洞", ("🔴", "Critical")), ("安全", ("🔴", "Critical")),
    ("崩溃", ("🔴", "Critical")),
    ("重要", ("🟠", "Major")), ("错误", ("🟠", "Major")),
    ("缺陷", ("🟠", "Major")), ("可能的", ("🟠", "Major")),
    ("高风险", ("🟠", "Major")),
)
_MINOR_KEYWORDS = (
    ("拼写", ("⚪", "Trivial")), ("typo", ("⚪", "Trivial")),
    ("次要", ("🔵", "Minor")), ("风格", ("🔵", "Minor")),
    ("细节", ("🔵", "Minor")), ("命名", ("🔵", "Minor")), ("低风险", ("🔵", "Minor")),
    ("style", ("🔵", "Minor")), ("naming", ("🔵", "Minor")),
    ("readability", ("🔵", "Minor")), ("maintainability", ("🔵", "Minor")),
    ("enhancement", ("🔵", "Minor")), ("best practice", ("🔵", "Minor")),
    ("documentation", ("🔵", "Minor")), ("wording", ("🔵", "Minor")),
    ("formatting", ("🔵", "Minor")), ("cosmetic", ("🔵", "Minor")),
)
_MEDIUM_KEYWORDS = (("性能", ("🟡", "Medium")), ("问题", ("🟡", "Medium")),
                    ("隐患", ("🟡", "Medium")))


def _get_review_severity(header: str):
    header_lower = (header or "").lower()
    if re.search(r"(?<![a-z])nits?(?![a-z])", header_lower):
        return ("🔵", "Minor")
    # Words that mark a nit outright win over the high-severity words that may
    # share the title (a "spelling error" is not a Major "error").
    for key, val in _MINOR_KEYWORDS[:3]:
        if key in header_lower:
            return val
    for key, val in REVIEW_SEVERITY_MAP.items():
        if key in header_lower and val[1] in ("Critical", "Major"):
            return val
    for key, val in _HIGH_KEYWORDS:
        if key in header_lower:
            return val
    for key, val in _MINOR_KEYWORDS:
        if key in header_lower:
            return val
    for key, val in REVIEW_SEVERITY_MAP.items():
        if key in header_lower:
            return val
    for key, val in _MEDIUM_KEYWORDS:
        if key in header_lower:
            return val
    return ("🟡", "Medium")


# ── /improve inline thread format ─────────────────────────────────

def format_suggestion_body(d: dict, new_code_snippet: str) -> str:
    """Format a single /improve code suggestion as inline thread."""
    content = d.get("suggestion_content", "").rstrip()
    label = d.get("label", "general").strip().lower()
    score = d.get("score")
    existing_code = d.get("existing_code", "").rstrip()
    relevant_file = d.get("relevant_file", "").strip()
    start_line = d.get("relevant_lines_start", "")
    end_line = d.get("relevant_lines_end", "")

    icon, severity = SEVERITY_MAP.get(label, ("🟡", "Medium"))
    score_text = f" | importance: {score}/10" if score else ""
    lang = _detect_lang(relevant_file)

    parts = []

    # Header
    parts.append(f"_{icon} {severity}_ | _{label}_{score_text}")
    parts.append("")

    # Description
    parts.append(f"**{content}**")
    parts.append("")

    # Suggestion details
    if existing_code:
        parts.append(f"<details><summary>📝 Suggestion</summary>")
        parts.append("")
        parts.append(f"```{lang}")
        parts.append(existing_code)
        parts.append("```")
        parts.append("")
        parts.append("</details>")
        parts.append("")

    # Committable suggestion
    if new_code_snippet:
        parts.append("<details><summary>📝 Committable suggestion</summary>")
        parts.append("")
        parts.append("> Carefully review the code before committing.")
        parts.append("")
        parts.append("```suggestion")
        parts.append(new_code_snippet)
        parts.append("```")
        parts.append("")
        parts.append("</details>")
        parts.append("")

    # Prompt for AI Agents
    agent_prompt = _build_improve_agent_prompt(d, relevant_file, start_line, end_line)
    parts.append("<details><summary>🤖 Prompt for AI Agents</summary>")
    parts.append("")
    parts.append("```text")
    parts.append(agent_prompt)
    parts.append("```")
    parts.append("")
    parts.append("</details>")

    return "\n".join(parts)


def _build_improve_agent_prompt(d, filepath, start, end):
    content = d.get("suggestion_content", "").rstrip()
    label = d.get("label", "").strip()
    improved = d.get("improved_code", "").rstrip()
    existing = d.get("existing_code", "").rstrip()

    lines = [f"In file `{filepath}`"]
    if start and end and str(start) != str(end):
        lines.append(f"around lines {start}-{end}:")
    elif start:
        lines.append(f"around line {start}:")
    lines.append("")
    lines.append(f"[{label}] {content}")
    lines.append("")
    if existing and improved:
        lines.append("Current code:")
        lines.append(f"```")
        lines.append(existing)
        lines.append(f"```")
        lines.append("")
        lines.append("Suggested replacement:")
        lines.append(f"```")
        lines.append(improved)
        lines.append(f"```")
    elif improved:
        lines.append("Suggested fix:")
        lines.append(f"```")
        lines.append(improved)
        lines.append(f"```")
    else:
        lines.append(f"Action required: {content}")
    return "\n".join(lines)


# ── /review inline thread format ──────────────────────────────────

def format_review_finding_body(issue: dict) -> str:
    """Format a /review key_issue as inline thread."""
    header = issue.get("issue_header", "Issue").strip()
    content = issue.get("issue_content", "").strip()
    filepath = issue.get("relevant_file", "").strip()
    start = issue.get("start_line", "")
    end = issue.get("end_line", "")

    icon, severity = _get_review_severity(header)

    parts = []
    parts.append(f"_{icon} {severity}_ | _{header}_")
    parts.append("")
    parts.append(f"**{content}**")
    parts.append("")

    # Agent prompt
    agent_lines = [f"In file `{filepath}`"]
    if start and end and str(start) != str(end):
        agent_lines.append(f"around lines {start}-{end}:")
    elif start:
        agent_lines.append(f"around line {start}:")
    agent_lines.append("")
    agent_lines.append(f"[{header}] {content}")
    agent_lines.append("")
    agent_lines.append(f"Action required: Investigate and fix the issue described above.")

    parts.append("<details><summary>🤖 Prompt for AI Agents</summary>")
    parts.append("")
    parts.append("```text")
    parts.extend(agent_lines)
    parts.append("```")
    parts.append("")
    parts.append("</details>")
    # Dual review (argus_dual.py): which line reported it. Placed after the
    # <details> block so thread matching, which reads only the text before it,
    # is unaffected.
    note = _source_note(issue)
    if note:
        parts.append("")
        parts.append(note)

    return "\n".join(parts)


def _source_note(issue):
    try:
        from argus_dual import source_note
        return source_note(issue)
    except Exception:
        return ""


def build_aggregated_agent_prompt(issues: list) -> str:
    """Build a single aggregated prompt for all review findings (CodeRabbit style)."""
    lines = ["Verify each finding against the current code and only fix it if needed.", ""]
    lines.append("Inline comments:")

    for issue in issues:
        filepath = issue.get("relevant_file", "").strip()
        start = issue.get("start_line", "")
        end = issue.get("end_line", "")
        header = issue.get("issue_header", "").strip()
        content = issue.get("issue_content", "").strip()

        lines.append(f"In @{filepath}:")
        loc = f"lines {start}-{end}" if start and end and str(start) != str(end) else f"line {start}"
        lines.append(f"- Around {loc}: [{header}] {content}")
        lines.append("")

    return "\n".join(lines)


def _review_paths(provider):
    """Use GitHub's paginated list collected before PR-Agent filtered the files."""
    try:
        return [item.filename for item in provider.get_files()]
    except Exception:
        return _PATHS_UNAVAILABLE


_PATHS_UNAVAILABLE = object()


def _install_diff_priority():
    """Change what PR-Agent picks when a diff is too large, and note which files reach the model."""
    from functools import wraps
    from pr_agent.algo import pr_processing
    from argus_context import path_matches_skip

    select, extend = pr_processing.generate_full_patch, pr_processing.pr_generate_extended_diff
    if getattr(select, "_argus_priority", False):
        return

    def note(token_handler, get_parts):
        # Reporting coverage must never discard a diff that PR-Agent already built.
        try:
            token_handler._argus_sent = None
            names, patches = get_parts()
            if len(names) == len(patches):
                token_handler._argus_sent = {
                    name for name, patch in zip(names, patches)
                    if re.search(r"^__(new|old) hunk__$", patch.replace(name.strip(), "", 1), re.M)}
        except Exception as exc:
            print(f"[Argus] Could not record files sent: {type(exc).__name__}")

    @wraps(extend)
    def extended(pr_languages, token_handler, *args, **kwargs):
        result = extend(pr_languages, token_handler, *args, **kwargs)
        note(token_handler, lambda: ([f.filename for lang in pr_languages for f in lang["files"] if f.patch],
                                     result[0]))
        return result

    @wraps(select)
    def prioritized(convert_hunks_to_line_numbers, file_dict, max_tokens_model,
                    remaining_files_list_prev, token_handler):
        def choose(files):
            result = select(convert_hunks_to_line_numbers, files, max_tokens_model,
                            remaining_files_list_prev, token_handler)
            note(token_handler, lambda: (result[3], result[1]))
            return result

        original = choose(file_dict)
        patterns = getattr(token_handler, "_argus_skip_paths", ())
        if not patterns or len(original[3]) == len(file_dict):
            return original
        regular = {name: patch for name, patch in file_dict.items()
                   if not path_matches_skip(name, patterns)}
        if not regular or len(regular) == len(file_dict):
            return original

        # Keep PR-Agent's order inside each group. Low-priority files get what is left.
        return choose({**regular, **file_dict})

    prioritized._argus_priority = True
    pr_processing.generate_full_patch = prioritized
    pr_processing.pr_generate_extended_diff = extended


def _runtime_engine_info():
    """Return (pr-agent version, configured model) for the review banner.

    Read at runtime so the banner cannot drift from the deployed engine and
    configuration.toml; falls back to "unknown" outside the container.
    """
    try:
        from importlib.metadata import version
        engine_version = version("pr-agent")
    except Exception:
        engine_version = "unknown"
    try:
        from pr_agent.config_loader import get_settings
        model_name = str(get_settings().config.model) or "unknown"
    except Exception:
        model_name = "unknown"
    return engine_version, model_name


# GitHub refuses a body of more than 65,536 characters, and PR-Agent cuts a comment at 65,000.
MAX_BODY_CHARS = 64_000
MAX_LISTED_PATHS = 100      # per list
MAX_LISTED_CHARS = 10_000   # per list


def _path_items(paths, limit=MAX_LISTED_PATHS) -> list:
    """The first paths as list items. Their authors choose the names, so each stays inside its code span."""
    items, chars = [], 0
    for path in paths[:limit]:
        items.append("* `" + re.sub(r"[`\x00-\x1f\x7f-\x9f\u2028\u2029]", "?", path) + "`")
        chars += len(items[-1]) + 1
        if chars > MAX_LISTED_CHARS:
            return items[:-1]
    return items


def build_review_body_additions(findings: list, inline_count: int,
                                diff_files=None, extra_filenames=None,
                                dual_section=None, second_model=None, show_models=True,
                                sent=None, list_paths=True) -> str:
    """Build CodeRabbit-style additions to prepend/append to review body.

    Adds: actionable comments count, aggregated AI prompt, review info.

    extra_filenames: provider paths, including files excluded before review.
    sent: names of the files whose patches the model received; None when unknown.
    list_paths: False gives the numbers of paths without their names.

    dual_section / second_model: the dual-review comparison block and the
    Claude model (argus_dual.py); None leaves the body as before.
    """
    parts = []

    # Actionable comments count (CodeRabbit header)
    parts.append(f"**Actionable comments posted: {inline_count}**")
    parts.append("")

    # Aggregated AI prompt for all findings
    if findings:
        prompt = build_aggregated_agent_prompt(findings)
        parts.append("<details>")
        parts.append("<summary>🤖 Prompt for all review comments with AI agents</summary>")
        parts.append("")
        parts.append("```")
        parts.append(prompt)
        parts.append("```")
        parts.append("")
        parts.append("</details>")
        parts.append("")

    # Count all known paths before applying the display limit.
    names = [getattr(item, "filename", item) for item in (diff_files or ())]
    unavailable = extra_filenames is _PATHS_UNAVAILABLE
    if not unavailable:
        names.extend(extra_filenames or ())
    file_list = list(dict.fromkeys(n for n in names if isinstance(n, str) and n))

    if dual_section:
        parts.append(dual_section)
        parts.append("")

    parts.append("---")
    parts.append("")
    parts.append("<details>")
    parts.append("<summary>ℹ️ Review info</summary>")
    parts.append("")
    parts.append("<details>")
    parts.append("<summary>⚙️ Configuration</summary>")
    parts.append("")
    engine_version, model_name = _runtime_engine_info()
    parts.append(f"**Engine**: PR-Agent {engine_version} + Argus patches")
    if show_models:
        parts.append(f"**Model**: {model_name}"
                     + (f" + {second_model}" if second_model else ""))
    parts.append("**Mode**: CodeRabbit-compatible")
    parts.append("")
    parts.append("</details>")
    parts.append("")
    if unavailable:
        parts.append("GitHub full path list unavailable. Only known diff paths are counted.")
        parts.append("")
    if file_list:
        limit = MAX_LISTED_PATHS if list_paths else 0
        items = _path_items(file_list, min(limit, 30))
        parts.append("<details>")
        parts.append(f"<summary>📒 Changed paths (showing {len(items)} of {len(file_list)} known)</summary>")
        parts.append("")
        parts.append("This list does not establish model coverage. Patches may be shortened or omitted.")
        parts.append("")
        parts.extend(items)
        if sent is not None:
            missing = [n for n in file_list if n not in sent]
            if missing:
                parts.append("")
                items = _path_items(missing, limit)
                parts.append(f"{len(missing)} known paths without patch content in the model input "
                             f"(showing {len(items)} of {len(missing)}):")
                parts.append("")
                parts.extend(items)
        parts.append("")
        parts.append("</details>")
        parts.append("")
    parts.append("</details>")

    return "\n".join(parts)


# ── Thread auto-resolve ──────────────────────────────────────────

def _resolve_thread(auth_h, thread_id):
    """Resolve a single review thread via GraphQL mutation."""
    import requests as _req

    mutation = """mutation {
      resolveReviewThread(input: {threadId: "%s"}) {
        thread { isResolved }
      }
    }""" % thread_id
    m = _req.post("https://api.github.com/graphql",
                  json={"query": mutation}, headers=auth_h, timeout=10)
    if m.status_code == 200:
        data = m.json()
        if data.get("data", {}).get("resolveReviewThread", {}).get("thread", {}).get("isResolved"):
            return True
        if data.get("errors"):
            print(f"[Argus] Resolve failed for {thread_id}: {data['errors']}")
    else:
        print(f"[Argus] Resolve request failed: {m.status_code}")
    return False


def _reply_to_thread(auth_h, full_name, pr_number, thread_comment_id, body):
    """Post a reply to a review thread (uses REST pull request comment reply)."""
    import requests as _req

    r = _req.post(
        f"https://api.github.com/repos/{full_name}/pulls/{pr_number}/comments/{thread_comment_id}/replies",
        json={"body": body}, headers=auth_h, timeout=10)
    return r.status_code == 201


def _judge_reply_with_llm(original_finding, reply_body):
    """Use LLM to judge whether a reply justifies resolving a thread.

    Uses PR-Agent's AiHandler which manages model config and API keys.

    Returns: ("ACCEPT", reason) | ("REJECT", follow_up) | ("ESCALATE", reason)
    """
    try:
        from pr_agent.algo.ai_handlers.litellm_ai_handler import LiteLLMAIHandler
        from pr_agent.config_loader import get_settings
        import asyncio

        model = get_settings().get("config.model", "")
        if not model:
            return "ESCALATE", "LLM error: No model configured"

        system_prompt = (
            "You are a code review arbitrator. A reviewer posted a finding on a pull request, "
            "and the PR author replied. Judge the reply.\n\n"
            "Respond with EXACTLY one of these formats:\n"
            "ACCEPT: <one-line reason why the reply is valid>\n"
            "REJECT: <one-line follow-up question or counter-argument>\n"
            "ESCALATE: <one-line reason this needs human review>\n\n"
            "Rules:\n"
            "- ACCEPT if the reply provides a valid justification, demonstrates the finding "
            "is a false positive, explains why the current code is correct, OR resolves a "
            "trade-off with concrete technical reasoning such as cost estimates, scope/lifetime "
            "arguments (e.g. 'runs <N times before deprecation'), mitigation references "
            "(existing guard, fail-fast, alternate code path), or false-positive demonstration. "
            "Almost every engineering decision involves SOME trade-off — the mere presence of a "
            "trade-off is NOT grounds to escalate. If the reply supplies a dominant technical "
            "argument, ACCEPT it.\n"
            "- REJECT if the reply is vague (e.g. bare 'I prefer X' / 'I don't like this' with "
            "no reasoning), doesn't address the finding, or the justification is technically "
            "incorrect.\n"
            "- ESCALATE ONLY in these narrow cases:\n"
            "  (a) The reply surfaces an IRREDUCIBLE value preference that cannot be resolved "
            "from the code in this PR alone (e.g. vendor choice, product-policy decisions, "
            "cross-team ownership questions), where no technical argument in the thread is "
            "dominant; OR\n"
            "  (b) The author EXPLICITLY requests human judgment (phrases like 'needs maintainer "
            "decision', 'flagging for review', 'please have @someone decide', 'escalate this').\n"
            "- Do NOT escalate merely because the discussion mentions architecture, trade-offs, "
            "performance-vs-reliability tensions, or policy — those are normal engineering "
            "content and most are technically resolvable. Escalation is reserved for the two "
            "narrow cases above.\n"
            "- Mitigation-claim handling: the classifier CANNOT verify any claim "
            "against the actual code — it only sees the finding text and the reply "
            "text. So the rule is shape-based, not truth-based. A mitigation reference "
            "counts as SPECIFIC only when the reply contains at least one of: a "
            "backtick-wrapped identifier (e.g. `retry_guard`), a file:line reference "
            "(e.g. `utils/net.py:42`), a commit hash or PR number (e.g. `abc1234`, "
            "`#123`), a fully-qualified function / class name (e.g. `foo.bar.Baz`), "
            "or a named workflow / config key. If the reply contains at least one "
            "such concrete identifier, treat the claim at face value and ACCEPT — do "
            "NOT try to verify the referenced thing exists or does what the author "
            "says. If the reply has NO concrete identifier (e.g. 'we have guards', "
            "'it's already handled', 'the existing code covers this'), treat it as "
            "non-responsive and REJECT with a follow-up asking the author to name "
            "the specific mitigation with a code reference. This closes the "
            "trojan-horse ACCEPT path in the least-subjective way available to a "
            "classifier without code context: the author must at minimum produce "
            "something that looks like a code identifier. Fabricated-but-identifier-"
            "shaped references are out of scope for this classifier — that is what "
            "human review + the actual code author's conscience catch.\n"
            "- When uncertain between ACCEPT and REJECT, prefer REJECT (ask a follow-up). "
            "Do NOT default to ESCALATE when uncertain — escalation requires meeting criterion "
            "(a) or (b) above."
        )
        user_prompt = (
            f"## Original Finding\n{original_finding}\n\n"
            f"## Author Reply\n{reply_body}\n\n"
            f"Your judgment:"
        )

        ai_handler = LiteLLMAIHandler()

        # Get or create event loop for async call
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            # Already in async context — create a task
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor() as pool:
                text, _ = pool.submit(
                    asyncio.run,
                    ai_handler.chat_completion(
                        model=model, system=system_prompt, user=user_prompt)
                ).result(timeout=30)
        else:
            text, _ = asyncio.run(
                ai_handler.chat_completion(
                    model=model, system=system_prompt, user=user_prompt))

        text = text.strip()
        for verdict in ("ACCEPT", "REJECT", "ESCALATE"):
            if text.upper().startswith(verdict):
                reason = text[len(verdict):].lstrip(":").strip()
                return verdict, reason
        return "ESCALATE", f"LLM error: Unparseable response: {text[:100]}"

    except Exception as e:
        stop = _argus_stop(e)
        if stop is not None:
            # Budget used up or the model timed out: name it instead of PR-Agent's
            # wrapping TypeError (Argus #68). The "LLM error" prefix keeps the
            # caller silent on the thread and out of the escalation statistics.
            kind = "budget used up" if type(stop).__name__ == "BudgetExhausted" else "model timed out"
            print(f"[Argus] LLM reply judgment skipped: {kind}: {stop}")
            return "ESCALATE", f"LLM error: {kind}: {stop}"
        print(f"[Argus] LLM reply judgment failed: {e}")
        return "ESCALATE", f"LLM error: {e}"


def _argus_stop(exc):
    """argus_budget.argus_stop, or None when the module is not available."""
    try:
        from argus_budget import argus_stop
    except Exception:
        return None
    return argus_stop(exc)


# Max reply-judgment rounds per thread before forced escalation
MAX_REPLY_ROUNDS = 3


_MATCH_STOPWORDS = frozenset({
    "the", "and", "for", "are", "was", "has", "have", "had", "not", "but",
    "you", "all", "any", "from", "its", "this", "that", "with", "will",
    "can", "may", "should", "would", "could", "use", "via", "per", "out",
    "see", "now", "new", "old", "yet", "off", "let", "get", "than", "then",
    "their", "they", "them", "what", "when", "which", "while", "your", "here",
})


def _tokenize_for_match(text):
    """Lowercase -> distinctive alnum/underscore tokens (>=3 chars, stopwords
    removed) for conservative matching.

    Markdown emphasis underscores (e.g. ``_header_``) are stripped from token
    edges so ``_verify`` / ``writeback_`` normalise to ``verify`` /
    ``writeback`` while internal-underscore identifiers (``verify_cache``) are
    preserved. Common English stopwords are dropped so two findings can't
    cross-match on filler words like "the"/"and" — the dominant false-resolve
    risk when a top-level comment is matched to a thread.

    Pure function (no I/O) so it is unit-testable without network or LLM.
    """
    import re
    if not text:
        return set()
    toks = set()
    for raw in re.findall(r"[a-z0-9_]+", text.lower()):
        t = raw.strip("_")
        if len(t) >= 3 and t not in _MATCH_STOPWORDS:
            toks.add(t)
    return toks


def _extract_thread_match_keys(first_bot_body, thread_path):
    """Extract (header_tokens, path_source) used to match a top-level PR
    comment to THIS thread.

    header_tokens come ONLY from the finding header + content — the
    ``_{icon} {severity}_ | _{header}_`` and ``**{content}**`` lines that
    format_review_finding_body() emits BEFORE the ``<details>`` agent-prompt
    block. We deliberately EXCLUDE that block because it contains the
    ``In file `{path}` `` reference and the constant "Investigate and fix"
    boilerplate, which would otherwise leak the file path into header_tokens
    and collapse the two-signal AND-match into a single (path) signal.

    path_tokens come from the thread's GraphQL ``path`` (authoritative file id),
    falling back to an ``In file `...` `` reference inside the body. We then
    SUBTRACT path_tokens from header_tokens so the path signal and the header
    signal are genuinely INDEPENDENT.
    """
    import re
    # finding signal = everything BEFORE the <details> agent-prompt block
    finding_signal = (first_bot_body or "").split("<details>", 1)[0]

    path_source = thread_path or ""
    if not path_source and first_bot_body:
        m = re.search(r"In file `([^`]+)`", first_bot_body)
        if m:
            path_source = m.group(1)

    # tokenize the path on separators so 'scripts/gh-project-flow.md' ->
    # {scripts, project, flow, ...}; keep the basename whole too.
    path_tokens = _tokenize_for_match(re.sub(r"[/\\.]", " ", path_source))
    basename = path_source.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if basename:
        path_tokens.add(basename.lower())

    # header/content tokens MINUS path tokens -> independent of the path signal
    header_tokens = _tokenize_for_match(finding_signal) - path_tokens
    return header_tokens, path_source


def _filename_mentioned(needle, haystack_lower):
    """True if ``needle`` (a lowercased path or basename) appears in
    ``haystack_lower`` as a BOUNDED filename token — not as the prefix of a
    longer name.

    Guards the path signal of a top-level comment against ``foo.py`` matching ``foo.py.bak``
    or ``myfoo.py``: the chars immediately before/after the match must NOT be
    filename-continuation chars (``[A-Za-z0-9._-]``). A path separator (``/`` or
    ``\\``) is not such a char, so ``dir/foo.py`` still matches the basename
    ``foo.py``. Pure function (no I/O). #476 Line B hardening.
    """
    import re
    if not needle:
        return False
    pat = r"(?<![A-Za-z0-9._-])" + re.escape(needle) + r"(?![A-Za-z0-9._-])"
    return re.search(pat, haystack_lower) is not None


def _match_toplevel_comment_to_thread(comment_body, header_tokens,
                                      path_source, min_header_overlap=2):
    """CONSERVATIVE match: a top-level PR comment matches a thread only when
    BOTH the comment explicitly names the thread's file AND it shares
    >= min_header_overlap distinctive finding-header tokens.

    (1) FILE-PATH signal: the comment must contain the full path OR the file
        basename as a literal substring. Generic path-token overlap (e.g. the
        bare directory word "scripts") is intentionally NOT accepted — it is too
        weak and could bind a same-topic comment to the WRONG file and
        auto-resolve a genuine unaddressed blocker (the dominant risk).
    (2) HEADER signal: >= min_header_overlap shared finding tokens (path tokens
        and stopwords already excluded from header_tokens, so the two signals
        are independent).

    Pure function (no I/O).
    """
    if not comment_body:
        return False
    comment_tokens = _tokenize_for_match(comment_body)
    body_lower = comment_body.lower()

    # (1) file-path signal — explicit full-path OR basename as a BOUNDED filename
    # token (#476 Line B hardening: 'foo.py' must not match 'foo.py.bak' or
    # 'myfoo.py'). Generic path-token overlap (the bare directory word "scripts")
    # is still intentionally NOT accepted — too weak.
    path_hit = False
    if path_source and _filename_mentioned(path_source.lower(), body_lower):
        path_hit = True
    else:
        # (path_source or "") guards the rsplit against a None path_source —
        # the only caller passes "" not None, but keep the helper self-safe.
        basename = (path_source or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
        if _filename_mentioned(basename, body_lower):
            path_hit = True
    if not path_hit:
        return False

    # (2) header / finding-text signal (independent of the path signal)
    return len(header_tokens & comment_tokens) >= min_header_overlap


def _is_bot_author(login, bot_login):
    """Check if a login matches the bot, handling GraphQL vs REST naming.

    REST API returns 'argus-review[bot]', GraphQL returns 'argus-review'.
    """
    if not login or not bot_login:
        return False
    return login == bot_login or login == bot_login.replace("[bot]", "")


DISMISS_MESSAGE = ("Argus now only gives advice and no longer requests changes, "
                   "so this earlier change request no longer applies.")


def _dismiss_stale_change_requests(provider, pr_number, bot_login="argus-review[bot]"):
    """Dismiss CHANGES_REQUESTED reviews that Argus itself left on this PR.

    Earlier versions requested changes, and GitHub keeps such a review blocking
    until it is dismissed or replaced by an approval, which Argus no longer
    gives. Only Argus's own reviews are touched. Returns how many were
    dismissed; every failure is logged and skipped.
    PUT /repos/{o}/{r}/pulls/{n}/reviews/{id}/dismissals
    """
    import requests as _req
    repo = provider.repo
    full_name = repo.full_name if hasattr(repo, "full_name") else str(repo)
    token = _get_github_token(provider)
    if not token:
        return 0
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
    base = f"https://api.github.com/repos/{full_name}/pulls/{pr_number}/reviews"
    dismissed = 0
    for page in range(1, 6):
        r = _req.get(base, headers=headers, params={"per_page": 100, "page": page}, timeout=15)
        if r.status_code != 200:
            print(f"[Argus] Could not list reviews to dismiss old change requests: {r.status_code}")
            break
        reviews = r.json()
        for rv in reviews:
            if rv.get("state") != "CHANGES_REQUESTED":
                continue
            user = rv.get("user") or {}
            # REST reports the App as "<name>[bot]" with type "Bot"; never touch a human's review.
            if user.get("type") != "Bot" or user.get("login", "") != bot_login:
                continue
            try:
                d = _req.put(f"{base}/{rv['id']}/dismissals", headers=headers,
                             json={"message": DISMISS_MESSAGE}, timeout=15)
            except Exception as e:
                print(f"[Argus] Dismissing review {rv.get('id')} failed: {e}")
                continue
            if d.status_code == 200:
                dismissed += 1
            else:
                print(f"[Argus] Dismissing review {rv.get('id')} failed: {d.status_code}")
        if len(reviews) < 100:
            break
    return dismissed


def auto_resolve_outdated_threads(provider, pr_number, bot_login="argus-review[bot]"):
    """Close outdated Argus review threads and have replies in the others judged.

    - GitHub marks the thread as outdated (the code it points at changed) → close it.
      Nothing else counts as a fix: a change next to the line proves nothing.
    - A person replied in the thread → the LLM judges ACCEPT/REJECT/ESCALATE.
    - Nobody replied there, but a top-level comment matches the thread → judge that.

    Threads authored by non-Argus users are never touched.
    Threads with incomplete comment data are skipped for safety.
    A comment that only gives a command, such as "/review", is not a reply.

    Refs:
    - https://docs.github.com/en/graphql/reference/mutations#resolvereviewthread
    """
    import requests as _req

    try:
        repo = provider.repo
        if not repo:
            return 0
        full_name = repo.full_name if hasattr(repo, 'full_name') else str(repo)
        owner, name = full_name.split("/", 1)

        token = _get_github_token(provider)
        if not token:
            print("[Argus] No token — skipping auto-resolve")
            return 0

        auth_h = {"Authorization": f"Bearer {token}",
                  "Accept": "application/vnd.github+json"}

        # Query threads with path, line and comments
        query = """{
          repository(owner: "%s", name: "%s") {
            pullRequest(number: %d) {
              reviewThreads(first: 100) {
                nodes {
                  id
                  isResolved
                  isOutdated
                  path
                  line
                  comments(first: 20) {
                    totalCount
                    nodes {
                      id
                      databaseId
                      author { login }
                      body
                    }
                  }
                }
              }
            }
          }
        }""" % (owner, name, pr_number)

        g = _req.post("https://api.github.com/graphql",
                      json={"query": query}, headers=auth_h, timeout=15)
        if g.status_code != 200 or "data" not in g.json():
            print(f"[Argus] Auto-resolve query failed: {g.status_code}")
            return 0

        threads = g.json()["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
        resolved_count = 0
        reply_judged = 0

        # Top-level PR (issue) comments — lazily fetched once for threads without
        # a reply (author posted a DISAGREE rebuttal as a top-level comment, not
        # as an in-thread reply). REST: GET /repos/{owner}/{repo}/issues/{pr}/comments
        # (docs.github.com/en/rest/issues/comments). Bot-authored comments are
        # filtered out so Argus never matches its own ✅/❓/⚠️ top-level posts.
        _toplevel_comments_cache = {"loaded": False, "items": []}

        def _get_toplevel_comments():
            if _toplevel_comments_cache["loaded"]:
                return _toplevel_comments_cache["items"]
            _toplevel_comments_cache["loaded"] = True
            try:
                rc = _req.get(
                    f"https://api.github.com/repos/{full_name}/issues/{pr_number}/comments?per_page=100",
                    headers=auth_h, timeout=15)
                if rc.status_code == 200:
                    _toplevel_comments_cache["items"] = [
                        c for c in rc.json()
                        if not _is_bot_author(c.get("user", {}).get("login", ""), bot_login)
                        and not only_command(c.get("body"))]
            except Exception as _e:
                print(f"[Argus] Top-level comment fetch failed (non-fatal): {_e}")
            return _toplevel_comments_cache["items"]

        for t in threads:
            if t["isResolved"]:
                continue

            comments = t["comments"]

            # Only touch Argus-authored threads
            first = comments["nodes"][0] if comments["nodes"] else {}
            if not _is_bot_author((first.get("author") or {}).get("login", ""), bot_login):
                continue

            # Skip if we couldn't fetch all comments
            if comments.get("totalCount", 0) > len(comments["nodes"]):
                continue

            thread_id = t["id"]
            thread_path = t.get("path", "")
            thread_line = t.get("line")

            # --- Outdated ---
            # Resolve unconditionally: if GitHub marks the code as changed,
            # the original context is moot (even if a human replied).
            if t.get("isOutdated", False):
                if _resolve_thread(auth_h, thread_id):
                    resolved_count += 1
                    print(f"[Argus] Outdated: {thread_path}:{thread_line} → resolved")
                continue

            # A comment that only gives a command answers nothing.
            nodes = [c for c in comments["nodes"] if c.get("author")
                     and (_is_bot_author(c["author"]["login"], bot_login) or not only_command(c.get("body")))]
            human_authors = [c["author"]["login"] for c in nodes
                             if not _is_bot_author(c["author"]["login"], bot_login)]

            # --- Top-level disagree fallback ------------------------------
            # The author posted a DISAGREE/cite rebuttal as a TOP-LEVEL PR
            # comment (REST issues/{pr}/comments) rather than as an in-thread
            # reply. Such comments never appear in this thread's `comments`, so
            # human_authors stays [] and no reply is judged, leaving the
            # thread permanently unresolved -> it stays open and is listed in the review footer.
            # GitHub semantics: replying in a thread does NOT flip isResolved —
            # only resolveReviewThread does. So we scan top-level comments,
            # CONSERVATIVELY match one to this thread (file-path token AND
            # finding-header token, both required + independent), and judge it
            # like a reply via the unchanged _judge_reply_with_llm gate.
            if not human_authors:
                # first Argus comment body = the finding text (header + content)
                first_bot_body = ""
                first_comment_db_id = None
                for c in nodes:
                    if _is_bot_author(c.get("author", {}).get("login", ""), bot_login):
                        first_bot_body = c.get("body", "")
                        first_comment_db_id = c.get("databaseId")
                        break

                # Respect MAX_REPLY_ROUNDS: count Argus judgment replies already
                # posted in this thread by an earlier round.
                argus_judgment_count = sum(
                    1 for c in nodes
                    if _is_bot_author(c.get("author", {}).get("login", ""), bot_login)
                    and any(tag in c.get("body", "") for tag in ("✅ Acknowledged", "❓ Follow-up", "⚠️ Escalated")))
                if argus_judgment_count >= MAX_REPLY_ROUNDS:
                    continue

                # Skip if a bot judgment is already the LAST comment: top-level
                # comments don't re-trigger like in-thread replies, so the matched
                # comment is unchanged and re-judging would just duplicate the bot
                # reply (REJECT/ESCALATE don't resolve, so human_authors stays []
                # and this block would otherwise re-run + re-post every cycle).
                JUDGMENT_TAGS = ("✅ Acknowledged", "❓ Follow-up", "⚠️ Escalated")
                last_comment = nodes[-1]
                if _is_bot_author(last_comment.get("author", {}).get("login", ""), bot_login) \
                        and any(tag in last_comment.get("body", "") for tag in JUDGMENT_TAGS):
                    continue

                if first_bot_body and first_comment_db_id:
                    header_tokens, path_source = _extract_thread_match_keys(
                        first_bot_body, thread_path)
                    matched_body = None
                    # newest-first: REST issues/comments returns oldest-first, so a
                    # later rebuttal should win over a stale earlier one. list() guards
                    # reversed() against any non-sequence return (#476 Line B).
                    for tc in reversed(list(_get_toplevel_comments())):
                        if _match_toplevel_comment_to_thread(
                                tc.get("body", ""), header_tokens, path_source):
                            matched_body = tc.get("body", "")
                            break
                    if matched_body:
                        verdict, reason = _judge_reply_with_llm(
                            first_bot_body, matched_body)
                        reply_judged += 1
                        if verdict == "ESCALATE" and "LLM error" in reason:
                            print(f"[Argus] Top-level reply judgment LLM failed for {thread_path}: {reason}")
                            continue
                        if verdict == "ACCEPT":
                            _reply_to_thread(auth_h, full_name, pr_number,
                                             first_comment_db_id,
                                             f"✅ Acknowledged — {reason}")
                            if _resolve_thread(auth_h, thread_id):
                                resolved_count += 1
                                print(f"[Argus] Top-level reply accepted: {thread_path} → resolved")
                        elif verdict == "REJECT":
                            _reply_to_thread(auth_h, full_name, pr_number,
                                             first_comment_db_id,
                                             f"❓ Follow-up — {reason}")
                            print(f"[Argus] Top-level reply rejected: {thread_path} → follow-up posted")
                        else:  # ESCALATE (genuine, not LLM error)
                            _reply_to_thread(auth_h, full_name, pr_number,
                                             first_comment_db_id,
                                             f"⚠️ Escalated — {reason}\n\n"
                                             f"*This thread requires human reviewer input.*")
                            print(f"[Argus] Top-level reply escalated: {thread_path}")
                        continue

            # --- Reply-aware judging (thread has human replies) ---
            if human_authors:
                # Extract first bot comment DB ID early (needed for escalation post)
                first_comment_db_id = None
                for c in nodes:
                    if _is_bot_author(c.get("author", {}).get("login", ""), bot_login):
                        first_comment_db_id = c.get("databaseId")
                        break

                # Count how many Argus judgment replies already exist
                argus_judgment_count = sum(
                    1 for c in nodes
                    if _is_bot_author(c.get("author", {}).get("login", ""), bot_login)
                    and any(tag in c.get("body", "") for tag in ("✅ Acknowledged", "❓ Follow-up", "⚠️ Escalated")))

                if argus_judgment_count >= MAX_REPLY_ROUNDS:
                    # Post final ⚠️ Escalated if not already done, then stop judging
                    already_escalated = any(
                        "⚠️ Escalated" in c.get("body", "")
                        for c in nodes
                        if _is_bot_author(c.get("author", {}).get("login", ""), bot_login))
                    if not already_escalated and first_comment_db_id:
                        _reply_to_thread(auth_h, full_name, pr_number, first_comment_db_id,
                                         "⚠️ Escalated — Maximum reply rounds reached. "
                                         "Human reviewer decision required.")
                        print(f"[Argus] Max reply rounds: escalation posted for {thread_path}")
                    continue

                # Skip if the last comment is already a bot judgment — no new
                # human input to judge, re-running would duplicate the reply.
                JUDGMENT_TAGS = ("✅ Acknowledged", "❓ Follow-up", "⚠️ Escalated")
                last_comment = nodes[-1]
                last_is_bot = _is_bot_author(
                    last_comment.get("author", {}).get("login", ""), bot_login)
                if last_is_bot and any(tag in last_comment.get("body", "") for tag in JUDGMENT_TAGS):
                    continue

                # Get original finding (first Argus comment) and latest human reply
                original_finding = ""
                latest_reply = ""
                for c in nodes:
                    if _is_bot_author(c.get("author", {}).get("login", ""), bot_login) and not original_finding:
                        original_finding = c.get("body", "")
                    if c.get("author", {}).get("login") in human_authors:
                        latest_reply = c.get("body", "")

                if not original_finding or not latest_reply or not first_comment_db_id:
                    continue  # first_comment_db_id set at top of human_authors block

                verdict, reason = _judge_reply_with_llm(original_finding, latest_reply)
                reply_judged += 1

                # Never post replies for LLM errors — log only
                if verdict == "ESCALATE" and "LLM error" in reason:
                    print(f"[Argus] Reply judgment LLM failed for {thread_path}: {reason}")
                    continue

                if verdict == "ACCEPT":
                    _reply_to_thread(auth_h, full_name, pr_number,
                                     first_comment_db_id,
                                     f"✅ Acknowledged — {reason}")
                    if _resolve_thread(auth_h, thread_id):
                        resolved_count += 1
                        print(f"[Argus] Reply accepted: {thread_path} → resolved")
                elif verdict == "REJECT":
                    _reply_to_thread(auth_h, full_name, pr_number,
                                     first_comment_db_id,
                                     f"❓ Follow-up — {reason}")
                    print(f"[Argus] Reply rejected: {thread_path} → follow-up posted")
                else:  # ESCALATE (genuine, not LLM error)
                    _reply_to_thread(auth_h, full_name, pr_number,
                                     first_comment_db_id,
                                     f"⚠️ Escalated — {reason}\n\n"
                                     f"*This thread requires human reviewer input.*")
                    print(f"[Argus] Reply escalated: {thread_path}")

        if resolved_count or reply_judged:
            print(f"[Argus] Auto-resolve: {resolved_count} resolved, {reply_judged} replies judged")
        return resolved_count

    except Exception as e:
        print(f"[Argus] Auto-resolve failed: {e}")
        return 0


_app_token_cache = {"token": None, "exp": 0}


def _get_app_installation_token():
    """Generate a GitHub App installation token from app credentials.

    This ensures API calls are made as argus-review[bot] rather than
    a personal user account.  Tokens are cached for up to 1 hour.
    """
    import time

    now = int(time.time())
    if _app_token_cache["token"] and now < _app_token_cache["exp"] - 60:
        return _app_token_cache["token"]

    try:
        import jwt
        import requests as _req
        from pr_agent.config_loader import get_settings

        app_id = get_settings().get("github.app_id", "")
        private_key = get_settings().get("github.private_key", "")
        if not app_id or not private_key:
            return None

        # 1. Create JWT
        payload = {"iat": now - 60, "exp": now + 600, "iss": int(app_id)}
        encoded = jwt.encode(payload, private_key, algorithm="RS256")
        if isinstance(encoded, bytes):
            encoded = encoded.decode("utf-8")

        headers = {"Authorization": f"Bearer {encoded}",
                   "Accept": "application/vnd.github+json"}

        # 2. Find installation ID
        r = _req.get("https://api.github.com/app/installations",
                     headers=headers, timeout=10)
        data = r.json() if r.status_code == 200 else []
        if not data:
            print(f"[Argus] Failed to list installations: {r.status_code}")
            return None
        installation_id = data[0]["id"]

        # 3. Create installation access token
        r = _req.post(
            f"https://api.github.com/app/installations/{installation_id}/access_tokens",
            headers=headers, timeout=10)
        if r.status_code == 201:
            token = r.json()["token"]
            _app_token_cache["token"] = token
            _app_token_cache["exp"] = now + 3600
            return token
        print(f"[Argus] Failed to create installation token: {r.status_code}")
        return None

    except Exception as e:
        print(f"[Argus] App token generation failed: {e}")
        return None


def _get_github_token(provider):
    """Extract GitHub token from PR-Agent provider."""
    token = None
    try:
        token = provider.github_client._Github__requester._Requester__auth.token
    except Exception:
        pass
    if not token:
        try:
            token = provider.github_client._Github__requester.auth.token
        except Exception:
            pass
    if not token:
        try:
            token = _get_app_installation_token()
        except Exception:
            pass
    return token


# ── Walkthrough format ────────────────────────────────────────────

def format_walkthrough_comment(data: dict, diagram: str = "") -> str:
    """Format /describe prediction as CodeRabbit-style walkthrough comment.

    Args:
        data: Parsed prediction dict with keys: description, pr_files, type
        diagram: Optional Mermaid diagram string
    """
    parts = []
    parts.append("<!-- walkthrough_start -->")
    parts.append("<details open>")
    parts.append("<summary>📝 Walkthrough</summary>")
    parts.append("")

    # Summary section
    description = data.get("description", "")
    if description:
        parts.append("## Summary")
        parts.append("")
        # description may be a string with bullet points or a plain string
        if isinstance(description, str):
            for line in description.strip().split("\n"):
                line = line.strip()
                if line and not line.startswith("-"):
                    line = f"- {line}"
                if line:
                    parts.append(line)
        parts.append("")

    # Changes table grouped by semantic label
    pr_files = data.get("pr_files", [])
    if pr_files and isinstance(pr_files, list):
        parts.append("## Changes")
        parts.append("")
        parts.append("| Files | Summary |")
        parts.append("|-------|---------|")

        # Group files by label
        groups = {}
        for f in pr_files:
            if not isinstance(f, dict):
                continue
            label = str(f.get("label", "other") or "other").strip()
            groups.setdefault(label, []).append(f)

        for label, files in groups.items():
            filenames = ", ".join(
                f"`{str(f.get('filename', '?') or '?').strip()}`" for f in files)
            # Combine summaries
            summaries = []
            for f in files:
                title = str(f.get("changes_title", "") or "").strip()
                # Escape pipe characters that break Markdown tables
                title = title.replace("|", "\\|").replace("\n", " ")
                if title:
                    summaries.append(title)
            summary_text = "; ".join(summaries) if summaries else "—"
            parts.append(f"| **{label}** {filenames} | {summary_text} |")

        if not groups:
            # Remove empty table header if no valid files
            parts.pop()  # "|-------|---------|"
            parts.pop()  # "| Files | Summary |"

        parts.append("")

    # Diagram section
    if diagram and isinstance(diagram, str) and diagram.strip():
        parts.append("## Diagram")
        parts.append("")
        # Diagram may already be wrapped in ```mermaid``` or not
        diag = diagram.strip()
        # Sanitize: strip backticks inside node labels — they break Mermaid rendering.
        # Matches `text` within ["..."] or ("...") node labels and removes the backticks.
        import re
        diag = re.sub(r'`([^`\n]+)`', r'\1', diag)
        if not diag.startswith("```"):
            parts.append("```mermaid")
            parts.append(diag)
            parts.append("```")
        else:
            parts.append(diag)
        parts.append("")

    parts.append("</details>")
    parts.append("<!-- walkthrough_end -->")

    return "\n".join(parts)


# ── Finding filters (Argus #49) ───────────────────────────────────
#
# Applied to PR-Agent's key_issues_to_review before the review is rendered, so
# the review body, the inline threads and the footer counts all agree.
#   1. skip_paths from the project's .argus/review.toml
#   2. severity threshold ([argus_review] min_severity, default Medium)
#   3. findings that repeat an existing Argus thread (resolved, answered, or open)

_SEVERITY_RANK = {"Trivial": 0, "Minor": 1, "Medium": 2, "Major": 3, "Critical": 4}
DEFAULT_MIN_SEVERITY = "Medium"
_BOT_LOGIN = "argus-review[bot]"
_JUDGMENT_TAGS = ("✅ Acknowledged", "❓ Follow-up", "⚠️ Escalated")
# Words every finding of a kind shares (the issue_header vocabulary and the
# severity badge); they must not count as evidence that two findings are the same.
_GENERIC_MATCH_WORDS = frozenset({
    "possible", "bug", "issue", "critical", "security", "performance", "error",
    "major", "medium", "minor", "trivial", "problem", "potential",
})
_REVIEW_YAML_FIX_KEYS = ["ticket_compliance_check", "estimated_effort_to_review_[1-5]:",
                         "security_concerns:", "key_issues_to_review:",
                         "relevant_file:", "relevant_line:", "suggestion:"]


def _min_severity_name(value):
    """Canonical severity name for a configured threshold; unknown -> Medium."""
    if isinstance(value, str):
        for name in _SEVERITY_RANK:
            if name.lower() == value.strip().lower():
                return name
    return DEFAULT_MIN_SEVERITY


def _argus_review_setting(name, default):
    """Read one key of the [argus_review] table in configuration.toml."""
    try:
        from pr_agent.config_loader import get_settings
        table = get_settings().get("argus_review")
        if table:
            return {str(k).lower(): v for k, v in dict(table).items()}.get(name, default)
    except Exception:
        pass
    return default


def _finding_severity(issue):
    """Severity label (Trivial..Critical) shown on the finding's badge."""
    return _get_review_severity(str(issue.get("issue_header") or ""))[1]


def _norm_path(path):
    path = str(path or "").strip().strip("`")
    return path[2:] if path.startswith("./") else path


def _finding_tokens(issue):
    path = _norm_path(issue.get("relevant_file"))
    path_tokens = _tokenize_for_match(path.replace("/", " ").replace(".", " "))
    text = f"{issue.get('issue_header', '')} {issue.get('issue_content', '')}"
    return _tokenize_for_match(text) - path_tokens - _GENERIC_MATCH_WORDS


def _thread_tokens(thread):
    header_tokens, _ = _extract_thread_match_keys(
        thread.get("first_bot_body", ""), thread.get("path", ""))
    return header_tokens - _GENERIC_MATCH_WORDS


def _han_pairs(text):
    """Adjacent pairs of Han characters: Chinese has no spaces between its words."""
    return set(re.findall(r"(?=([\u4e00-\u9fff]{2}))", str(text or "")))


def finding_matches_thread(issue, thread, min_overlap=3, min_ratio=0.4, min_han_pairs=12):
    """True when a new finding is the same complaint as an existing Argus thread.

    Conservative on purpose: the finding must be on the thread's file AND share
    at least ``min_overlap`` distinctive words with it, covering at least
    ``min_ratio`` of the shorter text. Two different findings in one file differ
    in their words, so they do not match. Reuses the tokenizer and thread key
    extraction that the top-level-reply matching already relies on.

    That tokenizer drops Chinese characters, so two Chinese texts are compared by
    ``min_han_pairs`` shared pairs of characters instead (Argus #93). Function names
    and the like can still tell them apart: texts that share none do not match.
    """
    path = _norm_path(issue.get("relevant_file"))
    if not path or path != _norm_path(thread.get("path")):
        return False
    a, b = _finding_tokens(issue), _thread_tokens(thread)
    signal = (thread.get("first_bot_body") or "").partition("<details>")[0]
    in_path = _han_pairs(path)
    han = _han_pairs(issue.get("issue_content")) - in_path
    if min(len(han), len(_han_pairs(signal) - in_path)) >= min_han_pairs:
        if a and b and not a & b:
            return False
        a, min_overlap = han, min_han_pairs
        parts = [_han_pairs(part) - in_path for part in _OTHER_LINE_DESCRIPTION.split(signal)]
        b = set().union(*parts)
    else:
        parts = _thread_token_parts(thread)

    def close(b):
        overlap = len(a & b) if a and b else 0
        return overlap >= min_overlap and overlap / min(len(a), len(b)) >= min_ratio

    # An agreed dual-review thread holds two descriptions: one of them must match
    # on its own too. This only ever narrows the rule above, never widens it.
    return close(b) and any(close(part) for part in parts)


# Where an agreed dual-review finding appends the other line's description
# (argus_dual._combine: "\n\nClaude 的描述（header）：..."; the header may itself
# contain full-width brackets, so the bracket part ends at the first "）：").
_OTHER_LINE_DESCRIPTION = re.compile(r"\r?\n\r?\n(?:GPT|Claude) 的描述(?:（[^\n]*?）)?：")


def _thread_token_parts(thread):
    """The thread's word sets, one per description: one for an ordinary finding, two
    for an agreed dual-review finding (finding_matches_thread uses them only to
    narrow the match on the whole thread)."""
    body = thread.get("first_bot_body") or ""
    signal, sep, rest = body.partition("<details>")
    pieces = _OTHER_LINE_DESCRIPTION.split(signal)
    if len(pieces) == 1:
        return [_thread_tokens(thread)]
    return [_thread_tokens(dict(thread, first_bot_body=piece + sep + rest)) for piece in pieces]


def _is_auto_command():
    """True when PR-Agent runs this command on its own (PR opened or pushed),
    False when a person asked for it with a comment."""
    try:
        from pr_agent.config_loader import get_settings
        return bool(get_settings().config.get("is_auto_command", False))
    except Exception:
        return False


def should_drop_for_no_new_code(no_new_code, auto_command):
    """Drop all findings on an unchanged head only for an automatic run."""
    return bool(no_new_code and auto_command)


def filter_findings(findings, min_severity=DEFAULT_MIN_SEVERITY, skip_patterns=(),
                    threads=None, suppress_repeats=True, repeat_judged=frozenset()):
    """Split findings into (kept, dropped) where dropped is [(finding, reason)].

    threads: Argus's own review threads on this PR, as dicts with path,
    first_bot_body, resolved, resolved_by_human, replied (a human answered) and
    judged (Argus posted a verdict reply in it). A finding matching one of them
    is a repeat: a thread a person resolved or answered, or that Argus judged,
    means the author already dealt with it; an open one is already on the PR.
    A thread Argus itself closed (its outdated rule does that
    whenever lines change) says nothing about whether the problem was fixed, so
    it takes no part unless a person replied or Argus judged a reply in it.
    repeat_judged: ids of findings already judged not to repeat (dual review judges
    each version of an agreed finding on its own); the repeat test skips them.
    """
    floor = _SEVERITY_RANK[_min_severity_name(min_severity)]
    threads = _relevant_threads(threads)
    kept, dropped = [], []
    for issue in findings:
        if path_matches_skip(issue.get("relevant_file", ""), skip_patterns):
            dropped.append((issue, "skip_paths"))
            continue
        severity = _finding_severity(issue)
        if _SEVERITY_RANK[severity] < floor:
            dropped.append((issue, f"severity {severity} below {_min_severity_name(min_severity)}"))
            continue
        if suppress_repeats and id(issue) not in repeat_judged:
            reason = repeat_reason(issue, threads)
            if reason:
                dropped.append((issue, reason))
                continue
        kept.append(issue)
    return kept, dropped


def _relevant_threads(threads):
    """The threads a repeat is judged against: open ones, and closed ones a person
    resolved or answered or Argus judged (see filter_findings)."""
    return [t for t in (threads or [])
            if not t.get("resolved") or t.get("resolved_by_human")
            or t.get("replied") or t.get("judged")]


def repeat_reason(issue, threads):
    """The drop reason when ``issue`` repeats one of ``threads`` (already passed
    through _relevant_threads), else None."""
    hit = next((t for t in threads if finding_matches_thread(issue, t)), None)
    if hit is None:
        return None
    closed = hit.get("resolved_by_human") or hit.get("replied") or hit.get("judged")
    return "repeats a closed thread" if closed else "repeats an open thread"


def _fetch_argus_threads(provider, pr_number):
    """Argus-authored review threads of the PR (resolved or not), or None on failure.

    Each item: path, resolved, resolved_by_human, replied, judged, first_bot_body. Only the first
    100 threads are read; a longer PR is filtered against those 100.
    """
    import requests as _req
    try:
        repo = provider.repo
        full_name = repo.full_name if hasattr(repo, "full_name") else str(repo)
        owner, name = full_name.split("/", 1)
        token = _get_github_token(provider)
        if not token:
            return None
        query = ('{repository(owner:"%s",name:"%s"){pullRequest(number:%d){reviewThreads(first:100)'
                 '{nodes{isResolved resolvedBy{login} path comments(first:30){nodes{author{login} body}}}}}}}'
                 % (owner, name, pr_number))
        g = _req.post("https://api.github.com/graphql", json={"query": query},
                      headers={"Authorization": f"Bearer {token}",
                               "Accept": "application/vnd.github+json"}, timeout=15)
        body = g.json() if g.status_code == 200 else {}
        if body.get("errors") or not body.get("data"):
            return None
        nodes = body["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
        threads = []
        for t in nodes:
            comments = t["comments"]["nodes"]
            bot_bodies = [c.get("body", "") for c in comments
                          if c.get("author") and _is_bot_author(c["author"]["login"], _BOT_LOGIN)]
            if not bot_bodies:
                continue
            resolver = (t.get("resolvedBy") or {}).get("login")
            threads.append({
                "path": t.get("path") or "",
                "resolved": bool(t.get("isResolved")),
                # Only a resolver that is known and is not Argus counts as a person.
                "resolved_by_human": bool(t.get("isResolved") and resolver
                                          and not _is_bot_author(resolver, _BOT_LOGIN)),
                "replied": any(c.get("author") and not _is_bot_author(c["author"]["login"], _BOT_LOGIN)
                               and not only_command(c.get("body")) for c in comments),
                "judged": any(tag in b for b in bot_bodies for tag in _JUDGMENT_TAGS),
                "first_bot_body": bot_bodies[0],
            })
        return threads
    except Exception as e:
        print(f"[Argus] Could not read existing threads for de-duplication: {e}")
        return None


def _filter_prediction(prediction, load_yaml, filter_fn, reviewer=None):
    """Apply ``filter_fn`` to the key issues in PR-Agent's YAML prediction.

    Returns (prediction, dropped). The text is returned unchanged (byte for
    byte) unless the list changed (something dropped, or a finding rewritten, as
    dual review does); otherwise it is re-serialised with the kept issues so every
    later reader of self.prediction sees the same list.
    """
    data = load_yaml(prediction.strip(), keys_fix_yaml=_REVIEW_YAML_FIX_KEYS,
                     first_key="review", last_key="security_concerns")
    review = data.get("review") if isinstance(data, dict) else None
    if not isinstance(review, dict):
        return prediction, []
    findings, valid = _normalize_findings(review.get("key_issues_to_review", _MISSING))
    if not isinstance(review.get("key_issues_to_review"), list):
        return prediction, []
    if reviewer is not None:
        reviewer._argus_incomplete = not valid
    kept, dropped = filter_fn(findings) if findings else ([], [])
    if valid and not dropped and kept == findings:
        return prediction, []
    review["key_issues_to_review"] = kept
    import yaml
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=10 ** 6), dropped


# ── Apply patches ─────────────────────────────────────────────────

# Review-decision policy (module level so it can be unit tested).
BLOCKING_SEVERITIES = {"Critical", "Major"}
MAX_ITERATIONS = 10


_MISSING = object()
# Blank strings are excluded: a truncated block scalar parses to "".
_NO_FINDINGS_STRINGS = frozenset({"no", "none", "false", "n/a"})


def _normalize_findings(raw):
    """Return (findings, valid) for PR-Agent's key_issues_to_review value.

    valid is True only for an explicit "no issues" value (empty list, False,
    or a "no"/"none" string) or a list of findings with a file and a text. A missing
    or blank (null) key may come from truncated output and is not valid. A missing
    key or any other shape is treated as unparsed so it can never approve.
    """
    if raw is _MISSING:
        return [], False
    if raw is False:
        # YAML parses an unquoted "No"/"false" as the boolean False. A bare
        # key (None) may be truncated output, so it is not an explicit "no".
        return [], True
    if isinstance(raw, str):
        return [], raw.strip().lower() in _NO_FINDINGS_STRINGS
    if isinstance(raw, list):
        findings = [f for f in raw if isinstance(f, dict) and isinstance(f.get("issue_header", ""), str)
                    and all(isinstance(f.get(key), str) and f[key].strip()
                            for key in ("relevant_file", "issue_content"))]
        return findings, len(findings) == len(raw)
    return [], False


def _has_more_pages(response, page_size=100):
    """True if a GitHub list response may have unread pages."""
    try:
        if 'rel="next"' in (response.headers.get("Link") or ""):
            return True
        return len(response.json()) >= page_size
    except Exception:
        return True


def _security_review_clear(raw):
    """True only if PR-Agent's security_concerns explicitly reports none.

    With require_security_review enabled the model answers "No" when there
    are no concerns; a missing field or any explanatory text is not clear.
    """
    if raw is _MISSING:
        return False
    if raw is False:
        return True
    return isinstance(raw, str) and raw.strip().lower() in _NO_FINDINGS_STRINGS


def _security_review_required():
    """Whether the review prompt asked for security_concerns (default True)."""
    try:
        from pr_agent.config_loader import get_settings
        return bool(get_settings().pr_reviewer.get("require_security_review", True))
    except Exception:
        return True


def _classify_finding_severity(issue_header: str) -> str:
    """Severity label of a finding; same rules as the badge (see _get_review_severity)."""
    h = (issue_header or "").lower()
    if "major" in h:
        return "Major"
    return _get_review_severity(issue_header)[1]


_SECURITY_EXCERPT_CHARS = 300


ADVISORY_EVENT = "COMMENT"


def _advisory_event(event=None):
    """The GitHub review event Argus may submit: always COMMENT.

    Argus gives advice and never blocks or approves a merge (Argus #49), so
    whatever event a code path asks for, the review is submitted as a COMMENT.
    Every call that submits a review goes through this function.
    """
    return ADVISORY_EVENT


_INCOMPLETE = "review output was incomplete or could not be parsed, so findings may be missing."


def _withheld_reason(thread_state_trusted, findings_valid, security_concern):
    """Name the first input that makes this review's result less complete."""
    if security_concern:
        text = " ".join(str(security_concern).split())
        if len(text) > _SECURITY_EXCERPT_CHARS:
            text = text[:_SECURITY_EXCERPT_CHARS].rstrip() + "…"
        return f"security concern reported by the review: {text}"
    if not thread_state_trusted:
        return ("thread state could not be read reliably from GitHub "
                "(failed request, GraphQL errors or unread pages), so earlier "
                "threads may not have been taken into account.")
    if not findings_valid:
        return _INCOMPLETE
    return "no further notes."


def _decide_review_event(findings, unresolved_threads, iteration,
                         inline_count=0,
                         no_new_code=False,
                         escalated_threads=None,
                         thread_state_trusted=False,
                         findings_valid=False,
                         security_concern=None):
    """
    Returns (event, reason). The event is always "COMMENT": Argus only gives
    advice and never requests changes or approves (Argus #49). The reason is the
    text shown in the review footer; it says what Argus suggests and why.

    inline_count: how many inline comments this review will post.
    no_new_code: True if HEAD == last review commit (no new push); new findings
    are then noise and are not described as needing action.
    escalated_threads: threads that hit MAX_REPLY_ROUNDS; already flagged for
    a human, so only mentioned at the iteration cap.
    thread_state_trusted: True only if the thread/iteration read fully
    succeeded. When it is not, the reason says earlier threads may be missing.
    findings_valid: True only if the model output was parsed and its
    key_issues_to_review had a recognized shape. Every reason says when it is
    not: an incomplete answer must not read as "no issues" or as a full list.
    security_concern: the model's security_concerns text when the security
    review is enabled and the model reported a concern; the reason quotes it.
    """
    escalated_threads = escalated_threads or []
    # PR-Agent may emit key_issues_to_review as a "No"/"none" string or null
    # instead of an empty list; only dict entries are real findings.
    if not isinstance(findings, list):
        findings = []
    findings = [f for f in findings if isinstance(f, dict)]
    critical_major = [f for f in findings
                      if _classify_finding_severity(f.get("issue_header", "")) in BLOCKING_SEVERITIES]
    inputs_ok = thread_state_trusted and findings_valid and not security_concern
    note = _withheld_reason(thread_state_trusted, findings_valid, security_concern)
    advice = "This review is advice only (仅供参考) and does not block the merge."
    # No usable line, a line outside the diff, or a small finding on a documentation PR.
    unplaced = 0 if no_new_code else len(findings) - inline_count

    def advise(text):
        if unplaced > 0:
            text += f" Also: {unplaced} finding(s) not posted inline; the prompt for AI agents lists them."
        if not findings_valid and _INCOMPLETE not in text:
            text += f" Also: {_INCOMPLETE}"
        return ADVISORY_EVENT, text

    # Critical/Major findings on new code: suggest fixing them before merging.
    if critical_major and not no_new_code:
        return advise(
                f"🔴 {len(critical_major)} critical/major issue(s) found — worth "
                f"fixing before merging. {advice}")

    # Iteration cap: hand over to the human reviewer.
    if iteration >= MAX_ITERATIONS:
        parts = []
        if unresolved_threads:
            parts.append(f"{len(unresolved_threads)} thread(s) unresolved")
        if escalated_threads:
            parts.append(f"{len(escalated_threads)} escalated to human")
        detail = " (" + ", ".join(parts) + ")" if parts else ""
        return advise(
                f"⚠️ Review iteration {iteration}/{MAX_ITERATIONS} reached{detail}. "
                f"Whether to merge is up to the human reviewer.")

    # Threads from earlier reviews that are still open.
    if unresolved_threads:
        return advise(
                f"💬 {len(unresolved_threads)} thread(s) from a previous review are "
                f"still open — worth a look. {advice}")

    # First review.
    if iteration <= 1:
        if not findings and not inline_count:
            if inputs_ok:
                return advise(
                        f"✅ Initial review — no findings. "
                        f"Iteration {iteration}/{MAX_ITERATIONS}.")
            return advise(f"Initial review — {note}")
        extra = f" Also: {note}" if security_concern else ""
        if not inline_count:
            return advise(f"Initial review — no inline comments.{extra}")
        return advise(
                "Initial review — suggestions posted as inline threads; "
                f"none is a blocker.{extra}")

    # Later review on the same commit with every thread resolved.
    if inputs_ok and no_new_code and not unresolved_threads:
        return advise(
                f"✅ All threads resolved, no new code to review. "
                f"Iteration {iteration}/{MAX_ITERATIONS}.")

    # New inline suggestions in a later review.
    if inline_count:
        return advise(
                f"💬 {inline_count} new suggestion(s) posted. "
                f"Iteration {iteration}/{MAX_ITERATIONS}."
                + (f" Also: {note}" if security_concern else ""))

    if not inputs_ok:
        return advise(f"{note} Iteration {iteration}/{MAX_ITERATIONS}.")
    if findings:
        return advise(f"💬 No new inline comments. Iteration {iteration}/{MAX_ITERATIONS}.")
    return advise(
            f"✅ No issues found, all threads resolved. "
            f"Iteration {iteration}/{MAX_ITERATIONS}.")


def apply_patch():
    """Monkey-patch PR-Agent for CodeRabbit-style output."""

    # ── Patch 1: /improve inline suggestions ──
    try:
        from pr_agent.tools import pr_code_suggestions

        original_push = pr_code_suggestions.PRCodeSuggestions.push_inline_code_suggestions

        # async: upstream push_inline_code_suggestions is `async def` (v0.34+); the
        # caller does `await self.push_inline_code_suggestions(...)`, so the replacement
        # must be awaitable. (The old codiumai:0.34 image shipped 0.32 code where this
        # method was sync — hence the fork was sync and happened to work; the 0.38 rebase
        # requires async. git_provider.publish_code_suggestions stays sync upstream.)
        async def patched_push(self, data):
            code_suggestions = []
            if not data.get("code_suggestions"):
                return await original_push(self, data)

            for d in data["code_suggestions"]:
                try:
                    relevant_file = d["relevant_file"].strip()
                    relevant_lines_start = int(d["relevant_lines_start"])
                    relevant_lines_end = int(d["relevant_lines_end"])
                    new_code_snippet = d.get("improved_code", "").rstrip()
                    if new_code_snippet:
                        new_code_snippet = self.dedent_code(
                            relevant_file, relevant_lines_start, new_code_snippet)
                    body = format_suggestion_body(d, new_code_snippet)
                    code_suggestions.append({
                        "body": body,
                        "relevant_file": relevant_file,
                        "relevant_lines_start": relevant_lines_start,
                        "relevant_lines_end": relevant_lines_end,
                        "original_suggestion": d,
                    })
                except Exception as e:
                    print(f"[Argus] Could not format suggestion: {e}")

            is_successful = self.git_provider.publish_code_suggestions(code_suggestions)
            if not is_successful:
                for cs in code_suggestions:
                    self.git_provider.publish_code_suggestions([cs])
            return True

        pr_code_suggestions.PRCodeSuggestions.push_inline_code_suggestions = patched_push
        print("[Argus] /improve format patched")
    except Exception as e:
        print(f"[Argus] Failed to patch /improve: {e}")

    # ── Patch 1b: never approve (Argus #49) ──
    # PR-Agent's own approval helper would submit an APPROVE review
    # (github_provider.py: auto_approve -> create_review). Its own try block, so
    # this guard is installed even if a later review patch fails to apply.
    try:
        from pr_agent.git_providers import github_provider as _gh_approve

        def patched_auto_approve(self):
            print("[Argus] auto-approve refused: Argus only gives advice")
            return False

        _gh_approve.GithubProvider.auto_approve = patched_auto_approve
        print("[Argus] auto-approve disabled")
    except Exception as e:
        print(f"[Argus] Failed to disable auto-approve: {e}")

    # ── Patch 2+3: /review → single unified GitHub Review (body + inline threads) ──
    #
    # Strategy:
    #   - Patch publish_persistent_comment/publish_comment to CAPTURE review body
    #     instead of posting it immediately (store in _argus_review_body)
    #   - Patch PRReviewer.run to: run original (captures body), then build inline
    #     comments from key_issues, then create ONE review with body + comments
    #   - Delete the placeholder "Preparing review..." comment
    #
    try:
        from pr_agent.tools import pr_reviewer
        from pr_agent.algo.utils import load_yaml
        from pr_agent.git_providers import github_provider as gh_mod
        from pr_agent.algo.utils import find_line_number_of_relevant_line_in_file

        # -- Step A: Intercept publish to capture review body --
        original_publish_persistent = gh_mod.GithubProvider.publish_persistent_comment
        original_publish_comment = gh_mod.GithubProvider.publish_comment

        def _is_review_content(body):
            return isinstance(body, str) and ("PR Reviewer Guide" in body or "Reviewer Guide" in body)

        def patched_publish_persistent(self, pr_comment, initial_header, update_header=True,
                                       name="review", final_update_message=True):
            # v0.36+ added name/final_update_message params (0.34 had neither). Mirror the
            # upstream signature exactly (incl. required initial_header) so positional call
            # sites bind instead of falling into a **kwargs that cannot absorb extra
            # positional args. The known v0.38 caller (PRReviewer.run) passes keywords; this
            # hardens against positional callers and fails fast on a bad one.
            body = pr_comment
            if _is_review_content(body):
                # Capture body, don't publish yet — patched_run will post unified review
                self._argus_review_body = body
                print(f"[Argus] Captured review body ({len(body)} chars), deferring publish")
                return
            return original_publish_persistent(self, pr_comment, initial_header=initial_header,
                                               update_header=update_header, name=name,
                                               final_update_message=final_update_message)

        def patched_publish_comment(self, body, is_temporary=False):
            if not is_temporary and _is_review_content(body):
                self._argus_review_body = body
                print(f"[Argus] Captured review body ({len(body)} chars), deferring publish")
                return
            # Suppress noisy PR-Agent error comments that leak to PR
            if isinstance(body, str) and "Failed to generate" in body:
                print(f"[Argus] Suppressed error comment: {body[:80]}")
                return
            return original_publish_comment(self, body, is_temporary=is_temporary)

        gh_mod.GithubProvider.publish_persistent_comment = patched_publish_persistent
        gh_mod.GithubProvider.publish_comment = patched_publish_comment

        # -- Step B: After original run, combine body + inline → one Review --
        # -- with conditional approval algorithm --
        original_run = pr_reviewer.PRReviewer.run

        # -- Argus #49: whole-PR review, project context, filters, advice only --

        # (1) Always review the whole PR diff. PR-Agent's "/review -i" reviews only
        # commits since the last review (pr_reviewer.py: parse_incremental ->
        # IncrementalPR), which is what produced false positives from partial
        # diffs. A user can still type "/review -i" or "@argus-review review -i",
        # so the flag is ignored here, not only removed from push_commands.
        from pr_agent.git_providers.git_provider import IncrementalPR

        def patched_parse_incremental(self, args):
            if args and args[0] == "-i":
                print("[Argus] '-i' ignored: Argus always reviews the whole PR")
            return IncrementalPR(False)

        pr_reviewer.PRReviewer.parse_incremental = patched_parse_incremental

        # (2) Project context. PRReviewer.__init__ builds self.vars (including
        # "extra_instructions") and then a TokenHandler that counts the prompt's
        # fixed tokens from those vars; the diff is sized to what is left. After
        # appending context the handler is rebuilt so the diff budget accounts for it.
        original_init = pr_reviewer.PRReviewer.__init__

        def patched_init(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            self._argus_ctx = None
            try:
                from argus_context import load_review_context, build_extra_instructions
                from pr_agent.algo.token_handler import TokenHandler
                from pr_agent.config_loader import get_settings
                settings = get_settings()
                encoder = self.token_handler.encoder
                ratio = _argus_review_setting("context_token_ratio", 0.25)
                if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 < ratio <= 0.9:
                    ratio = 0.25
                max_prompt = settings.config.get("max_model_tokens", 0) or 0
                ctx = load_review_context(
                    self.git_provider, _get_github_token,
                    max_tokens=int(max_prompt * ratio) or None,
                    count_tokens=lambda text: len(encoder.encode(text)))
                self._argus_ctx = ctx
                self.vars["extra_instructions"] = build_extra_instructions(
                    self.vars.get("extra_instructions"), ctx)
                self.token_handler = TokenHandler(
                    self.git_provider.pr, self.vars,
                    get_settings().pr_review_prompt.system,
                    get_settings().pr_review_prompt.user)
                self.token_handler._argus_skip_paths = ctx.config.skip_paths
            except Exception as e:
                print(f"[Argus] Project context not applied: {e}")

        pr_reviewer.PRReviewer.__init__ = patched_init
        _install_diff_priority()

        # (3) Filters on the parsed findings, before PR-Agent renders them.
        original_prepare = pr_reviewer.PRReviewer._prepare_pr_review

        def patched_prepare(self):
            try:
                ctx = getattr(self, "_argus_ctx", None)
                skip = ctx.config.skip_paths if ctx else ()
                threads = None
                if _argus_review_setting("suppress_repeated_findings", True):
                    pr_num = getattr(self.git_provider, "pr_num", 0)
                    threads = _fetch_argus_threads(self.git_provider, pr_num) if pr_num else None

                dual = getattr(self, "_argus_dual", None)

                def apply_filters(findings):
                    split, judged = [], ()
                    if dual is None:
                        # Without dual review these fields mean nothing; one a model
                        # wrote itself must not add a source note (argus_dual.py).
                        from argus_dual import strip_internal
                        findings = strip_internal(findings)
                    else:
                        from argus_dual import split_repeated_pairs, strip_versions
                        if threads is not None:
                            # Each version of an agreed finding is judged on its own,
                            # so a wrong pairing cannot hide a new finding (argus_dual.py).
                            relevant = _relevant_threads(threads)
                            findings, split, judged = split_repeated_pairs(
                                findings, lambda f: repeat_reason(f, relevant))
                            dual["split"] = sum(1 for f, _ in split if f.get("argus_source") != "both")
                        findings = strip_versions(findings)
                        judged = frozenset(id(findings[i]) for i in judged)
                    kept, dropped = filter_findings(
                        findings,
                        min_severity=_argus_review_setting("min_severity", DEFAULT_MIN_SEVERITY),
                        skip_patterns=skip, threads=threads,
                        suppress_repeats=threads is not None, repeat_judged=judged or frozenset())
                    if dual is not None:
                        # Two lines can report up to twice as many findings; the
                        # inline count keeps the single-line limit (argus_dual.py).
                        from argus_dual import cap_findings, rank_findings
                        from pr_agent.config_loader import get_settings
                        # Splitting a pair can lower a finding's severity: rank again
                        # before the limit decides which go inline.
                        kept, cut = cap_findings(
                            rank_findings(kept), get_settings().pr_reviewer.get("num_max_findings", 5))
                        dual["cut"] = cut
                        dropped = split + dropped + [(f, "dual review: over the inline limit") for f in cut]
                    return kept, dropped

                self.prediction, dropped = _filter_prediction(
                    self.prediction, load_yaml, apply_filters, reviewer=self)
                if dual is not None and dual.get("cross_state"):
                    from argus_dual import filter_cross_extras
                    dropped = dropped + filter_cross_extras(dual, lambda items: filter_findings(
                        items,
                        min_severity=_argus_review_setting("min_severity", DEFAULT_MIN_SEVERITY),
                        skip_patterns=skip, threads=threads, suppress_repeats=threads is not None))
                for issue, reason in dropped:
                    print(f"[Argus] Dropped finding on {issue.get('relevant_file', '?')} "
                          f"({str(issue.get('issue_header', ''))[:40]}): {reason}")
            except Exception as e:
                print(f"[Argus] Finding filters not applied: {e}")
            return original_prepare(self)

        pr_reviewer.PRReviewer._prepare_pr_review = patched_prepare

        # Approval config
        BOT_LOGIN = "argus-review[bot]"

        # Doc PR config: suppress Minor findings after this many iterations
        _DOC_EXTS = frozenset({'md', 'mdx', 'rst', 'txt', 'adoc'})
        _DOC_NITS_SUPPRESS_AFTER = 3

        def _is_doc_pr(df):
            """True if ≥70% of changed files are documentation files."""
            if not df:
                return False
            total = len(df)
            if not total:
                return False
            doc_count = sum(
                1 for f in df
                if (getattr(f, 'filename', None) or '').rsplit('.', 1)[-1].lower() in _DOC_EXTS
            )
            return doc_count / total >= 0.7

        def _get_thread_state(provider, pr_number):
            """Query unresolved Argus threads + past review count.
            Returns (unresolved, past_review_count, escalated, trusted); trusted
            is True only when every REST and GraphQL query succeeded, so a
            degraded read never looks like a clean first review.
            Uses REST API for reviews (reliable) + GraphQL for thread resolution.
            REST: GET /repos/{owner}/{repo}/pulls/{number}/reviews
            GraphQL: reviewThreads.isResolved (REST doesn't expose this)
            Refs: https://docs.github.com/en/rest/pulls/reviews
            """
            import requests as _req

            try:
                repo = provider.repo
                if not repo:
                    return [], 0, [], False
                full_name = repo.full_name if hasattr(repo, 'full_name') else str(repo)
                owner, name = full_name.split("/", 1)

                token = _get_github_token(provider)
                if not token:
                    print("[Argus] No token — skipping thread check")
                    return [], 0, [], False

                auth_h = {"Authorization": f"Bearer {token}",
                          "Accept": "application/vnd.github+json"}

                # Count past Argus /review iterations.
                # Check both review objects AND issue comments, because earlier
                # reviews may have fallen back to issue comments due to API errors.
                argus_review_count = 0
                trusted = True
                # Source 1: review objects
                r = _req.get(f"https://api.github.com/repos/{full_name}/pulls/{pr_number}/reviews?per_page=100",
                             headers=auth_h, timeout=15)
                if r.status_code != 200 or _has_more_pages(r):
                    trusted = False
                if r.status_code == 200:
                    argus_review_count += sum(
                        1 for rv in r.json()
                        if rv.get("user", {}).get("login") == BOT_LOGIN
                        and "Review Decision" in (rv.get("body") or ""))
                # Source 2: issue comments (fallback path)
                r2 = _req.get(f"https://api.github.com/repos/{full_name}/issues/{pr_number}/comments?per_page=100",
                              headers=auth_h, timeout=15)
                if r2.status_code != 200 or _has_more_pages(r2):
                    trusted = False
                if r2.status_code == 200:
                    argus_review_count += sum(
                        1 for c in r2.json()
                        if _is_bot_author(c.get("user", {}).get("login", ""), BOT_LOGIN)
                        and "Review Decision" in (c.get("body") or ""))

                # GraphQL: thread resolution (exclude /improve suggestion threads)
                # Fetch up to 10 comments to reliably detect judgment round count.
                argus_unresolved = []
                argus_escalated = []
                query = '{repository(owner:"%s",name:"%s"){pullRequest(number:%d){reviewThreads(first:100){pageInfo{hasNextPage} nodes{isResolved isOutdated comments(first:10){nodes{author{login} body}}}}}}}' % (owner, name, pr_number)
                g = _req.post("https://api.github.com/graphql",
                              json={"query": query}, headers=auth_h, timeout=15)
                g_json = g.json() if g.status_code == 200 else {}
                if not ("data" in g_json and g_json.get("data")) or g_json.get("errors"):
                    trusted = False
                else:
                    try:
                        page_info = (g_json["data"]["repository"]["pullRequest"]
                                     ["reviewThreads"]["pageInfo"])
                        if page_info.get("hasNextPage"):
                            trusted = False
                    except (KeyError, TypeError):
                        trusted = False
                if g.status_code == 200 and "data" in g.json():
                    threads = g.json()["data"]["repository"]["pullRequest"]["reviewThreads"]["nodes"]
                    for t in threads:
                        authors = [c["author"]["login"] for c in t["comments"]["nodes"] if c.get("author")]
                        if not any(_is_bot_author(a, BOT_LOGIN) for a in authors) or t["isResolved"]:
                            continue
                        # Skip /improve suggestion threads (optional style suggestions)
                        first_body = t["comments"]["nodes"][0].get("body", "") if t["comments"]["nodes"] else ""
                        if "Committable suggestion" in first_body or "📝 Suggestion" in first_body:
                            continue
                        # Separate escalated threads (⚠️ Escalated posted) from actively blocking ones
                        is_escalated = any(
                            "⚠️ Escalated" in c.get("body", "")
                            for c in t["comments"]["nodes"]
                            if _is_bot_author(c.get("author", {}).get("login", ""), BOT_LOGIN))
                        if is_escalated:
                            argus_escalated.append(t)
                        else:
                            argus_unresolved.append(t)

                print(f"[Argus] Thread state: {len(argus_unresolved)} unresolved, "
                      f"{len(argus_escalated)} escalated, {argus_review_count} past reviews"
                      f"{'' if trusted else ' (degraded read)'}")
                return argus_unresolved, argus_review_count, argus_escalated, trusted
            except Exception as e:
                print(f"[Argus] Thread check failed: {e}")
                return [], 0, [], False

        async def patched_run(self):
            """Run /review with conditional approval + auto-resolve + format enhancements."""
            import asyncio
            self.git_provider._argus_review_body = None

            # Phase 1: Auto-resolve outdated threads before running review
            pr_number = self.git_provider.pr_num if hasattr(self.git_provider, 'pr_num') else 0
            if pr_number:
                # Older Argus versions could request changes; that can no longer be
                # cleared by a later approval, so dismiss it (failure is only logged).
                try:
                    n_dismissed = _dismiss_stale_change_requests(self.git_provider, pr_number)
                    if n_dismissed:
                        print(f"[Argus] Dismissed {n_dismissed} old change request(s)")
                except Exception as e:
                    print(f"[Argus] Could not dismiss old change requests: {e}")
            if pr_number:
                # It can call the model to judge replies, so it runs off the event loop,
                # and those calls do not count as the review having succeeded or failed.
                from argus_budget import outside_command
                resolved = await asyncio.to_thread(
                    outside_command, auto_resolve_outdated_threads, self.git_provider, pr_number, BOT_LOGIN)
                if resolved:
                    print(f"[Argus] Pre-review: auto-resolved {resolved} outdated thread(s)")

            # Phase 2: Run original /review
            result = await original_run(self)
            if getattr(self, "_argus_cross_stale", False) is True:
                from pr_agent.config_loader import get_settings
                if get_settings().config.publish_output:
                    original_publish_comment(self.git_provider, "本次审查的提交已更新或无法核对。请在当前提交重新触发审查。")
                return result

            dual = getattr(self, "_argus_dual", None)
            cross = bool(dual and dual.get("cross_state"))
            review_body = getattr(self.git_provider, '_argus_review_body', None)
            if not review_body:
                if not cross or not (dual["cross_state"] == "partial" or dual["unverified"] or dual["confirmed"]):
                    return result
                from pr_agent.config_loader import get_settings
                if not get_settings().config.publish_output:
                    return result
                review_body = ""

            _repo = getattr(getattr(self.git_provider, 'repo', None), 'full_name', None)
            emitter.emit(EventType.REVIEW_STARTED, pr_number=pr_number, repo=_repo)

            # Parse findings from prediction
            findings = []
            findings_valid = False
            security_concern = None
            inline_comments = []
            diff_files = None
            try:
                if hasattr(self, 'prediction') and self.prediction:
                    data = load_yaml(self.prediction.strip(),
                                     keys_fix_yaml=["ticket_compliance_check",
                                                     "estimated_effort_to_review_[1-5]:",
                                                     "security_concerns:",
                                                     "key_issues_to_review:",
                                                     "relevant_file:", "relevant_line:", "suggestion:"],
                                     first_key="review", last_key="key_issues_to_review")

                    if data and 'review' in data:
                        raw_findings = data['review'].get('key_issues_to_review', _MISSING)
                        findings, findings_valid = _normalize_findings(raw_findings)
                        if getattr(self, "_argus_incomplete", False) or (dual and dual.get("partial_lines")):
                            findings_valid = False
                        # A clean review also needs an explicit "no security
                        # concerns"; otherwise approval stays withheld.
                        if _security_review_required():
                            raw_security = data['review'].get('security_concerns', _MISSING)
                            if not _security_review_clear(raw_security):
                                text = ("" if raw_security is _MISSING or raw_security is None
                                        else str(raw_security).strip())
                                if text:
                                    # The model reported an actual concern.
                                    security_concern = text
                                else:
                                    # A missing or blank field is incomplete
                                    # output, not a reported concern.
                                    findings_valid = False
                        diff_files = self.git_provider.diff_files or self.git_provider.get_diff_files()
                        if cross:
                            from argus_dual import cross_diff_positions
                            positions = cross_diff_positions(diff_files)

                        for issue in findings:
                            try:
                                filepath = issue.get('relevant_file', '').strip().strip('`')
                                end_line = int(issue.get('end_line', 0))
                                if not filepath or not end_line:
                                    continue
                                if cross:
                                    position = positions.get((filepath, end_line), -1)
                                else:
                                    position, _ = find_line_number_of_relevant_line_in_file(
                                        diff_files, filepath, "", end_line)
                                if position == -1:
                                    continue
                                body = format_review_finding_body(issue)
                                inline_comments.append({
                                    'body': body,
                                    'path': filepath,
                                    'position': position,
                                    '_end_line': end_line,
                                })
                            except Exception as e:
                                print(f"[Argus] Could not build inline comment: {e}")
            except Exception as e:
                print(f"[Argus] Failed to parse key_issues: {e}")

            # Get thread state + iteration count (after auto-resolve)
            unresolved_threads, past_reviews, escalated_threads, thread_state_trusted = _get_thread_state(
                self.git_provider, pr_number)
            iteration = past_reviews + 1

            # Detect if there's new code since the last review
            no_new_code = False
            last_review_sha = None
            try:
                import requests as _req_inc
                token_inc = _get_github_token(self.git_provider)
                if token_inc:
                    repo_inc = self.git_provider.repo
                    fn_inc = repo_inc.full_name if hasattr(repo_inc, 'full_name') else str(repo_inc)
                    auth_inc = {"Authorization": f"Bearer {token_inc}",
                                "Accept": "application/vnd.github+json"}
                    r_rv = _req_inc.get(
                        f"https://api.github.com/repos/{fn_inc}/pulls/{pr_number}/reviews",
                        headers=auth_inc, timeout=15)
                    if r_rv.status_code == 200:
                        for rv in reversed(r_rv.json()):
                            if _is_bot_author(rv.get("user", {}).get("login", ""), BOT_LOGIN):
                                last_review_sha = rv.get("commit_id")
                                break
                    current_sha = getattr(self.git_provider, 'last_commit_id', None)
                    if current_sha and last_review_sha:
                        current_str = current_sha.sha if hasattr(current_sha, 'sha') else str(current_sha)
                        if current_str == last_review_sha:
                            no_new_code = True
                            print(f"[Argus] No new code since last review ({last_review_sha[:7]})")
            except Exception as e:
                print(f"[Argus] New-code detection failed (non-fatal): {e}")

            # --- Same commit as the last review: nothing new to say ---
            # (Argus #49: the former "Fix B" incremental filter is gone. It kept
            # only findings on lines changed since the last review, which is a
            # latest-commit-only review again. Repeats are now removed up front by
            # filter_findings, which compares findings with every existing thread.)
            # Only an automatic run is cut short here. A review a person asked for
            # (a comment) reports what it found even on an unchanged head; repeats
            # of existing threads are already gone (Argus #58).
            # The verdict below uses the same rule, so a requested review that posts
            # findings never also says "no new code to review".
            no_new_code = should_drop_for_no_new_code(no_new_code, _is_auto_command())
            if no_new_code and inline_comments:
                print(f"[Argus] No new code: dropping all {len(inline_comments)} findings")
                inline_comments = []
            if no_new_code and cross:
                from argus_dual import filter_cross_extras
                filter_cross_extras(dual, lambda items: ([], [(f, "no new code") for f in items]))
                dual["unverified"] = 0

            # (The former "Fix C" dropped any finding within a few lines of an open
            # thread, whatever it said, which hid a different problem next to an old
            # one. filter_findings already drops a finding that repeats a thread by
            # file and content, so position alone no longer decides (Argus #58).)

            # --- Fix D: Doc PR Minor suppression ---
            # For documentation-only PRs, suppress Minor findings after
            # _DOC_NITS_SUPPRESS_AFTER iterations to break the nit-loop cycle.
            is_doc = _is_doc_pr(diff_files)
            if is_doc and iteration > _DOC_NITS_SUPPRESS_AFTER and cross:
                from argus_dual import filter_cross_extras
                filter_cross_extras(dual, lambda items: (
                    [f for f in items
                     if _classify_finding_severity(f.get('issue_header', '')) in BLOCKING_SEVERITIES],
                    []))
            if is_doc and iteration > _DOC_NITS_SUPPRESS_AFTER and inline_comments:
                sev_map = {}
                for _f in findings:
                    try:
                        _k = (_f.get('relevant_file', '').strip().strip('`'),
                              int(_f.get('end_line') or 0))
                        sev_map[_k] = _classify_finding_severity(_f.get('issue_header', ''))
                    except (ValueError, TypeError):
                        pass  # malformed end_line — skip; inline_comments entry will default to Minor
                before = len(inline_comments)
                inline_comments = [
                    c for c in inline_comments
                    if sev_map.get((c['path'], c['_end_line']), 'Minor') in BLOCKING_SEVERITIES
                ]
                dropped = before - len(inline_comments)
                if dropped:
                    print(f"[Argus] Doc PR: suppressed {dropped} minor finding(s) "
                          f"(iteration {iteration} > {_DOC_NITS_SUPPRESS_AFTER})")

            # Decide the review text; the event is always COMMENT (advice only)
            def decide(inline_count):
                return _decide_review_event(
                    findings, unresolved_threads, iteration,
                    inline_count=inline_count,
                    no_new_code=no_new_code,
                    escalated_threads=escalated_threads,
                    thread_state_trusted=thread_state_trusted,
                    findings_valid=findings_valid,
                    security_concern=security_concern)

            event, reason = decide(len(inline_comments))
            if cross and dual["cross_state"] == "partial":
                reason = "复核不完整，详见本次审查正文。"
            elif cross and dual["unverified"]:
                reason = "有待核实的意见，详见本次审查正文。"
            elif cross and (dual["confirmed_body"] or dual.get("cut")):
                reason = "已核验的问题见审查正文和行内意见。"

            footer_extra = _review_paths(self.git_provider)

            # Build enhanced review body (CodeRabbit-style)
            dual_section = second_model = None
            if dual is not None:
                try:
                    from argus_dual import comparison_section, cross_check_section
                    # An unchanged head drops every inline finding; then listing the
                    # cut ones as "over the limit" would be wrong.
                    cut = () if no_new_code else (dual.get("cut") or ())
                    if cross:
                        dual_section = cross_check_section(dual, cut)
                    else:
                        dual_section = comparison_section(
                            dual, dual.get("gpt_model"), dual.get("claude_model"), cut)
                        if dual.get("claude_status") == "ok":
                            second_model = dual.get("claude_model")
                except Exception as e:
                    print(f"[Argus Dual] comparison section not built: {e}")
            additions = partial(
                build_review_body_additions, findings, len(inline_comments), diff_files,
                extra_filenames=footer_extra,
                dual_section=dual_section, second_model=second_model, show_models=not cross,
                sent=getattr(getattr(self, "token_handler", None), "_argus_sent", None))
            body_additions = additions()

            def fit(body):
                """Leave out the names of the paths when the body is too long."""
                return body if len(body) <= MAX_BODY_CHARS else body.replace(
                    body_additions, additions(list_paths=False), 1)

            # Strip PR Reviewer Guide from repeat reviews (iteration >= 2: Argus has
            # already posted a review on this PR). This is about not repeating the
            # guide text; the review itself still covers the whole PR diff.
            if iteration >= 2 and "PR Reviewer Guide" in review_body:
                import re
                # Remove the guide section (## PR Reviewer Guide ... up to next ## or end)
                review_body = re.sub(
                    r'## PR Reviewer Guide.*?(?=\n## |\n---|\Z)',
                    '', review_body, flags=re.DOTALL).strip()

            if cross:
                review_body = body_additions
            else:
                if not findings_valid and not findings:
                    # PR-Agent writes this for an empty list, which proves nothing here.
                    review_body = review_body.replace("<strong>No major issues detected</strong>",
                                                      f"<strong>{_INCOMPLETE.capitalize()}</strong>")
                review_body = body_additions + "\n\n" + review_body

            # Append decision footer
            review_body += f"\n\n---\n**Review Decision** (仅供参考): {reason}\n"
            review_body += f"*Iteration {iteration}/{MAX_ITERATIONS} | "
            review_body += f"{len(findings)} findings | "
            review_body += f"{len(unresolved_threads)} unresolved"
            if escalated_threads:
                review_body += f" | {len(escalated_threads)} escalated"
            if is_doc:
                review_body += " | doc PR"
            review_body = fit(review_body + "*")

            # Post unified review
            if cross:
                from argus_dual import fresh_cross_head
                if not await asyncio.to_thread(fresh_cross_head, self.git_provider, dual["head_sha"]):
                    original_publish_comment(self.git_provider, "本次审查的提交已更新或无法核对。请在当前提交重新触发审查。")
                    return result
            # Strip internal keys before passing to PyGithub (GitHub API rejects unknown fields)
            api_comments = [{k: v for k, v in c.items() if not k.startswith('_')}
                            for c in inline_comments]
            event = _advisory_event(event)
            try:
                self.git_provider.pr.create_review(
                    commit=self.git_provider.last_commit_id,
                    body=review_body,
                    event=event,
                    comments=api_comments,
                )
                n = len(inline_comments)
                print(f"[Argus] Posted {event} review ({n} inline, iteration {iteration})")
                emitter.emit(EventType.FINDING_POSTED, pr_number=pr_number, repo=_repo,
                             finding_count=n, review_event=event, iteration=iteration)
            except Exception as e:
                if cross:
                    status = getattr(e, "status", None)
                    if isinstance(status, int) and 400 <= status < 500:
                        # GitHub refused the review, so nothing was posted; the body goes out
                        # as one comment with the inline findings listed in it.
                        from argus_dual import fresh_cross_head
                        head = getattr(self.git_provider.last_commit_id, "sha", None)
                        if not await asyncio.to_thread(fresh_cross_head, self.git_provider, head):
                            original_publish_comment(self.git_provider, "本次审查的提交已更新或无法核对。请在当前提交重新触发审查。")
                            return result
                        listed = "\n\n".join(f"**{c['path']}:{c['_end_line']}**\n\n{c['body']}"
                                               for c in inline_comments)
                        note = "（GitHub 拒绝了行内位置，以下意见改列在正文中。）"
                        print(f"[Argus Cross] Review refused ({status}); posting the report as a comment")
                        try:
                            original_publish_comment(
                                self.git_provider,
                                fit(review_body + ("\n\n" + note + "\n\n" + listed if listed else "")))
                        except Exception as fallback_error:
                            print(f"[Argus Cross] Fallback comment failed: {type(fallback_error).__name__}")
                        return result
                    print(f"[Argus Cross] Publication result could not be confirmed: {type(e).__name__}")
                    original_publish_comment(self.git_provider, "无法确认本次审查报告是否已发布。请先检查 PR 审查记录。")
                    return result
                # GitHub refuses the whole review when it does not accept one inline position.
                status = getattr(e, "status", None)
                refused = isinstance(status, int) and 400 <= status < 500
                # The prompt for AI agents in the body lists every finding, posted inline or not.
                without_inline = review_body.replace(
                    f"posted: {len(inline_comments)}**", "posted: 0**", 1).replace(reason, decide(0)[1], 1)
                print(f"[Argus] Unified review failed ({e}), trying once more"
                      + (" without inline comments" if refused else ""))
                try:
                    self.git_provider.pr.create_review(
                        commit=self.git_provider.last_commit_id,
                        body=without_inline if refused else review_body,
                        event="COMMENT",
                        comments=[] if refused else api_comments,
                    )
                except Exception as e2:
                    print(f"[Argus] All posting failed ({e2})")
                    original_publish_comment(self.git_provider, without_inline)

            # Edit placeholder
            try:
                if hasattr(self.git_provider, 'pr') and hasattr(self.git_provider.pr, 'comments_list'):
                    for c in getattr(self.git_provider.pr, 'comments_list', []):
                        if getattr(c, 'is_temporary', False):
                            c.edit("💬 Review complete. See the report on this pull request.")
                            break
            except Exception:
                try:
                    self.git_provider.remove_initial_comment()
                except Exception:
                    pass

            return result

        pr_reviewer.PRReviewer.run = patched_run
        print("[Argus] /review with conditional approval patched")
    except Exception as e:
        print(f"[Argus] Failed to patch /review: {e}")

    # ── Patch 4: /describe → CodeRabbit-style walkthrough comment ──
    #
    # Strategy:
    #   - Patch PRDescription.run to: run original, then build walkthrough
    #     comment from parsed prediction data, post as separate issue comment.
    #   - Original behavior (update PR body) is preserved.
    #   - Walkthrough is posted as a persistent comment with HTML markers
    #     so it can be updated on subsequent /describe runs.
    #
    try:
        from pr_agent.tools import pr_description

        original_describe_run = pr_description.PRDescription.run

        async def patched_describe_run(self):
            """Run /describe and additionally post walkthrough comment."""
            result = await original_describe_run(self)

            # Extract prediction data for walkthrough
            try:
                data = getattr(self, 'data', None)
                if not data or not isinstance(data, dict):
                    return result

                pr_files = data.get("pr_files", [])
                if not pr_files:
                    print("[Argus] /describe: no pr_files in prediction, skipping walkthrough")
                    return result

                # Extract diagram if available
                diagram = data.get("changes_diagram", "")

                # Build walkthrough comment
                walkthrough = format_walkthrough_comment(data, diagram)

                # Post as persistent comment (updates existing walkthrough)
                # Use git_provider.pr directly to avoid review-body interceptor
                pr = self.git_provider.pr
                marker = "<!-- walkthrough_start -->"
                updated = False
                try:
                    for comment in pr.get_issue_comments():
                        if marker in (comment.body or ""):
                            try:
                                comment.edit(walkthrough)
                                updated = True
                            except Exception as edit_err:
                                print(f"[Argus] Walkthrough edit failed: {edit_err}")
                            break
                except Exception:
                    pass  # comment scan failed, will create new
                if not updated:
                    pr.create_issue_comment(walkthrough)
                n_files = len(pr_files) if isinstance(pr_files, list) else 0
                print(f"[Argus] Posted walkthrough comment ({n_files} files)")

            except Exception as e:
                print(f"[Argus] Walkthrough comment failed: {e}")

            return result

        pr_description.PRDescription.run = patched_describe_run
        print("[Argus] /describe walkthrough patched")
    except Exception as e:
        print(f"[Argus] Failed to patch /describe: {e}")
