"""Wiring tests against the real PR-Agent classes (Argus #49).

They need the pr-agent package (present in the Docker image, absent from a bare
developer environment) and skip themselves when it is not importable. Network
and the model are never touched: the PRReviewer constructor and the GitHub
reads are replaced with stubs, so what is checked is only that Argus's patches
attach to the real class attributes and behave as intended.
"""

import pathlib
import re
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

pytest.importorskip("pr_agent")

from pr_agent.tools import pr_reviewer  # noqa: E402
from pr_agent.git_providers import github_provider  # noqa: E402

import argus_context  # noqa: E402
import patch_suggestion_format as psf  # noqa: E402


@pytest.fixture
def patched(monkeypatch):
    """Apply the review patches to the real classes, restoring them afterwards."""
    cls = pr_reviewer.PRReviewer

    def stub_init(self, pr_url, is_answer=False, is_auto=False, args=None, ai_handler=None):
        self.git_provider = SimpleNamespace(
            repo="acme/widgets", pr=SimpleNamespace(base=SimpleNamespace(ref="release")))
        self.vars = {"extra_instructions": "Reply in Chinese."}
        self.token_handler = SimpleNamespace(encoder=SimpleNamespace(encode=lambda t: t.split()))
        self.prediction = None

    for name in ("__init__", "parse_incremental", "_prepare_pr_review", "run"):
        monkeypatch.setattr(cls, name, cls.__dict__[name])  # restored on teardown
    monkeypatch.setattr(cls, "__init__", stub_init)
    monkeypatch.setattr(github_provider.GithubProvider, "auto_approve",
                        github_provider.GithubProvider.__dict__["auto_approve"])
    for name in ("publish_persistent_comment", "publish_comment"):
        monkeypatch.setattr(github_provider.GithubProvider, name,
                            github_provider.GithubProvider.__dict__[name])
    from pr_agent.algo import pr_processing
    monkeypatch.setattr(pr_processing, "generate_full_patch", pr_processing.generate_full_patch)
    psf.apply_patch()
    return cls


def test_dash_i_is_ignored_so_every_review_covers_the_whole_pr(patched):
    reviewer = patched.__new__(patched)
    assert patched.parse_incremental(reviewer, ["-i"]).is_incremental is False
    assert patched.parse_incremental(reviewer, []).is_incremental is False
    assert patched.parse_incremental(reviewer, None).is_incremental is False


def test_pr_agent_auto_approve_is_disabled(patched):
    assert github_provider.GithubProvider.auto_approve(object()) is False


def test_project_context_is_appended_and_the_token_budget_recomputed(patched, monkeypatch):
    seen = {}

    class FakeTokenHandler:
        def __init__(self, pr, vars, system, user):
            seen["vars"] = dict(vars)

    monkeypatch.setattr("pr_agent.algo.token_handler.TokenHandler", FakeTokenHandler)
    monkeypatch.setattr(argus_context, "load_review_context",
                        lambda provider, token_getter, **kw: argus_context.ContextResult(text="PROJECT RULES"))
    reviewer = patched.__new__(patched)
    patched.__init__(reviewer, "https://github.com/acme/widgets/pull/1")
    extra = reviewer.vars["extra_instructions"]
    assert extra.startswith("Reply in Chinese.")
    assert "PROJECT RULES" in extra and "whole pull request diff" in extra
    assert isinstance(reviewer.token_handler, FakeTokenHandler)
    assert "PROJECT RULES" in seen["vars"]["extra_instructions"]


def test_a_context_failure_leaves_the_review_running(patched, monkeypatch):
    def boom(provider, token_getter, **kw):
        raise RuntimeError("github down")

    monkeypatch.setattr(argus_context, "load_review_context", boom)
    reviewer = patched.__new__(patched)
    patched.__init__(reviewer, "https://github.com/acme/widgets/pull/1")
    assert reviewer.vars["extra_instructions"] == "Reply in Chinese."
    assert not isinstance(reviewer.token_handler, type(None))
    assert hasattr(reviewer.token_handler, "encoder")  # still the original handler


def test_filters_run_before_pr_agent_renders_the_review(patched, monkeypatch):
    yaml = pytest.importorskip("yaml")
    keep = {"relevant_file": "a.py", "issue_header": "Possible Bug",
            "issue_content": "Division by zero when the list is empty.", "start_line": 1, "end_line": 2}
    nit = {"relevant_file": "b.py", "issue_header": "Naming", "issue_content": "rename", "start_line": 1, "end_line": 1}
    prediction = yaml.safe_dump({"review": {"key_issues_to_review": [keep, nit],
                                            "security_concerns": "No"}}, sort_keys=False)
    rendered = {}

    def original_prepare(self):
        rendered["prediction"] = self.prediction
        return "markdown"

    # Re-apply on top of a recording stand-in for PR-Agent's own renderer.
    monkeypatch.setattr(patched, "_prepare_pr_review", original_prepare)
    psf.apply_patch()
    monkeypatch.setattr(psf, "_fetch_argus_threads", lambda provider, pr_num: [])
    reviewer = patched.__new__(patched)
    reviewer.git_provider = SimpleNamespace(pr_num=3)
    reviewer.prediction = prediction
    reviewer._argus_ctx = argus_context.ContextResult(
        config=argus_context.ReviewConfig(skip_paths=("gen/**",)))
    assert patched._prepare_pr_review(reviewer) == "markdown"
    kept = yaml.safe_load(rendered["prediction"])["review"]["key_issues_to_review"]
    assert [f["relevant_file"] for f in kept] == ["a.py"]


def test_context_gets_a_token_budget_from_max_model_tokens(patched, monkeypatch):
    from pr_agent.config_loader import get_settings
    seen = {}

    def loader(provider, token_getter, max_tokens=None, count_tokens=None):
        seen["max_tokens"] = max_tokens
        seen["count"] = count_tokens("a b c")
        return argus_context.ContextResult()

    class FakeTokenHandler:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr("pr_agent.algo.token_handler.TokenHandler", FakeTokenHandler)
    monkeypatch.setattr(argus_context, "load_review_context", loader)
    reviewer = patched.__new__(patched)
    patched.__init__(reviewer, "https://github.com/acme/widgets/pull/1")
    assert seen["max_tokens"] == int(get_settings().config.max_model_tokens * 0.25)
    assert seen["count"] == 3  # counted with the reviewer's own token encoder


@pytest.mark.parametrize("sizes,patterns,expected", [
    ((60, 30, 30), ("gen/**",), ["gen/v.py", "src/a.py", "src/b.py"]),
    ((135000, 126000, 30), ("gen/**",), ["src/a.py", "src/b.py"]),
    ((135000, 126000, 30), (), ["gen/v.py", "src/b.py"]),
    ((135000, 126000, 30), ("**",), ["gen/v.py", "src/b.py"]),
    ((12000, 130000, 120000), ("gen/**",), ["gen/v.py", "src/a.py"]),
])
def test_review_budget_priority(patched, monkeypatch, sizes, patterns, expected):
    import asyncio
    from pr_agent.algo import pr_processing
    from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo

    names = ["gen/v.py", "src/a.py", "src/b.py"]
    files = []
    for path, size in zip(names, sizes):
        line = "MARK:" + path + "x" * size
        files.append(FilePatchInfo("old\n", line + "\n", "@@ -1 +1 @@\n-old\n+" + line,
                                   path, edit_type=EDIT_TYPE.MODIFIED))
    ctx = argus_context.ContextResult(config=argus_context.ReviewConfig(skip_paths=patterns))
    monkeypatch.setattr(argus_context, "load_review_context", lambda *a, **k: ctx)
    monkeypatch.setattr(pr_processing, "get_max_tokens", lambda _: 80000)
    monkeypatch.setattr("pr_agent.algo.token_handler.TokenHandler", lambda *_: SimpleNamespace(
        prompt_tokens=2500, count_tokens=lambda text: len(text) // 3))
    reviewer = patched("offline")
    reviewer.git_provider.get_diff_files = lambda: files
    reviewer.git_provider.get_languages = lambda: {"Python": 100}
    seen = []

    async def capture(model):
        seen.append(reviewer.patches_diff)
        return "review: {}"

    reviewer._get_prediction = capture
    asyncio.run(reviewer._prepare_prediction("offline"))
    assert len(seen) == 1
    assert [n for n in names if "MARK:" + n in seen[0]] == expected
    if len(expected) == len(names):
        assert seen[0].index("MARK:gen/v.py") < seen[0].index("MARK:src/a.py")
    missing = [n for n in names if n not in expected]
    body = psf.build_review_body_additions([], 0, files, prompt_diff=seen[0])
    if missing:
        section = body.split("paths without patch content in the model input")[-1]
        assert f"{len(missing)} known paths without patch content in the model input" in body
        for name in names:
            assert (name in section) == (name in missing)
    else:
        assert "without patch content" not in body


@pytest.mark.parametrize("total,listed", [(44, 43), (150, 100)])
def test_the_report_names_the_paths_without_patch_content(total, listed):
    paths = [SimpleNamespace(filename=f"p{i}.py") for i in range(total)]
    body = psf.build_review_body_additions([], 0, paths, prompt_diff="## File: 'p0.py'\n__new hunk__\n1 +ok")
    assert f"{total - 1} known paths without patch content in the model input" in body
    omitted = body.split("without patch content in the model input")[-1]
    assert [i for i in range(total) if f"* `p{i}.py`" in omitted] == list(range(1, listed + 1))


def test_the_report_names_every_ambiguous_path():
    names = [n for i in range(4) for n in (f"p{i}.py", f" p{i}.py")]
    body = psf.build_review_body_additions([], 0, names, prompt_diff="")
    ambiguous = body.split("Ambiguous patch names")[-1]
    assert "showing 8 of 8" in ambiguous and all(f"* `{n}`" in ambiguous for n in names)


def test_a_listed_path_stays_text():
    paths = [f"a` @someone\n# {i}.py" for i in range(2)] + [f"b` @someone {i}.py" for i in range(2)]
    body = psf.build_review_body_additions([], 0, paths, prompt_diff="")
    listed = [line for line in body.splitlines() if "someone" in line or line.startswith("# ")]
    assert len(listed) == 8   # every path is in two lists
    assert all(line.startswith("* `") and line.endswith("`") and line.count("`") == 2 for line in listed)


def test_long_paths_leave_room_for_the_report():
    long = [f"{i}/" + "x" * 3000 for i in range(150)]
    body = psf.build_review_body_additions([], 0, long + [f" {n}" for n in long[:50]], prompt_diff="")
    assert len(body) < 40_000   # GitHub refuses more than 65,536 characters
    assert "of 200 known)" in body and "of 100)" in body and "100 known paths without patch content" in body
    assert body.count("xxx`") == sum(int(n) for n in re.findall(r"showing (\d+) of", body)) > 0


def test_header_only_and_deletion_have_no_patch_content():
    diff = ("## File: 'no-content.py'\n\n## File 'old.py' was deleted\n"
            "## File: 'valid.py'\n@@ -1 +1 @@\n__new hunk__\n1 +ok\n")
    body = psf.build_review_body_additions([], 0, ["no-content.py", "valid.py", "old.py"],
                                            prompt_diff=diff)
    assert "2 known paths without patch content" in body
    missing = body.split("without patch content")[-1]
    assert "no-content.py" in missing and "old.py" in missing and "valid.py" not in missing


def test_a_line_break_in_a_name_cannot_hide_another_file():
    name = "x\n## File: 'hidden.py'\ny.py"
    diff = f"## File: '{name}'\n@@ -1 +1 @@\n__new hunk__\n1 +ok\n"
    body = psf.build_review_body_additions([], 0, [name, "hidden.py"], prompt_diff=diff)
    assert "coverage unknown (showing 2 of 2)" in body


def test_ambiguous_or_unavailable_file_lists_are_explicit():
    diff = "## File: 'a.py'\n@@ -1 +1 @@\n__new hunk__\n1 +ok\n"
    body = psf.build_review_body_additions([], 0, ["a.py", " a.py"], prompt_diff=diff)
    assert "Ambiguous" in body
    assert " a.py" in body
    for broken in (True, False):
        def files():
            if broken:
                raise RuntimeError("unavailable")
            return [SimpleNamespace(filename=f"f{i}.py") for i in range(105)]
        extra = psf._review_paths(SimpleNamespace(get_files=files))
        body = psf.build_review_body_additions([], 0, ["a.py"], extra_filenames=extra, prompt_diff=diff)
        if broken:
            assert "full path list unavailable" in body
        else:
            assert "105 known paths without patch content" in body
