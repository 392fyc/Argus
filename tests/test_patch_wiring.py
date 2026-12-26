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
    for name in ("generate_full_patch", "pr_generate_extended_diff"):
        monkeypatch.setattr(pr_processing, name, getattr(pr_processing, name))
    psf.apply_patch()
    return cls


@pytest.mark.parametrize("extended_diff", [True, False])
def test_file_tracking_failure_preserves_the_generated_diff(monkeypatch, extended_diff):
    from pr_agent.algo import pr_processing

    # Opaque metadata must not discard a usable diff or leave a stale file list.
    full = ("usable diff", [None], [], ["a.py"])
    extended = (["usable patch"], 1, {})
    monkeypatch.setattr(pr_processing, "generate_full_patch", lambda *args: full)
    monkeypatch.setattr(pr_processing, "pr_generate_extended_diff", lambda *args: extended)
    psf._install_diff_priority()
    handler = SimpleNamespace(_argus_sent={"stale"})
    if extended_diff:
        assert pr_processing.pr_generate_extended_diff([{}], handler) is extended
    else:
        assert pr_processing.generate_full_patch(True, {}, 100, [], handler) is full
    assert handler._argus_sent is None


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


@pytest.fixture
def read_diff(patched, monkeypatch):
    """Let PR-Agent choose the patches of a review; returns the diff text and the names of the files in it."""
    import asyncio
    from pr_agent.algo import pr_processing
    from pr_agent.algo.types import EDIT_TYPE, FilePatchInfo

    def run(sizes, patterns=(), edit_type=EDIT_TYPE.MODIFIED, patch="@@ -1 +1 @@\n-old\n+"):
        files = []
        for path, size in sizes.items():
            line = "MARK:" + path.split("\n")[0] + "x" * size
            files.append(FilePatchInfo("old\n", line + "\n", patch + line, path, edit_type=edit_type))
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
        return seen[0], reviewer.token_handler._argus_sent

    return run


@pytest.mark.parametrize("sizes,patterns,expected", [
    ((60, 30, 30), ("gen/**",), ["gen/v.py", "src/a.py", "src/b.py"]),
    ((135000, 126000, 30), ("gen/**",), ["src/a.py", "src/b.py"]),
    ((135000, 126000, 30), (), ["gen/v.py", "src/b.py"]),
    ((135000, 126000, 30), ("**",), ["gen/v.py", "src/b.py"]),
    ((12000, 130000, 120000), ("gen/**",), ["gen/v.py", "src/a.py"]),
])
def test_review_budget_priority(read_diff, sizes, patterns, expected):
    names = ["gen/v.py", "src/a.py", "src/b.py"]
    diff, sent = read_diff(dict(zip(names, sizes)), patterns)
    assert [n for n in names if "MARK:" + n in diff] == expected
    if len(expected) == len(names):
        assert diff.index("MARK:gen/v.py") < diff.index("MARK:src/a.py")
    missing = [n for n in names if n not in expected]
    body = psf.build_review_body_additions([], 0, names, sent=sent)
    if missing:
        section = body.split("paths without patch content in the model input")[-1]
        assert f"{len(missing)} known paths without patch content in the model input" in body
        for name in names:
            assert (name in section) == (name in missing)
    else:
        assert "without patch content" not in body


def test_no_name_or_code_can_hide_a_file_the_model_did_not_get(read_diff):
    # PR-Agent prints these names on lines of their own, so they look like the patch of hidden.py.
    left_out = ["hidden.py", "## File: 'hidden.py'", "__new hunk__", "x\n## File: 'hidden.py'\n__new hunk__\n"]
    diff, sent = read_diff({"a.py": 30, **dict.fromkeys(left_out, 300_000)})
    assert "\n## File: 'hidden.py'\n__new hunk__" in diff and "MARK:hidden.py" not in diff
    assert sent == {"a.py"}


def test_header_only_and_deletion_have_no_patch_content(read_diff):
    from pr_agent.algo.types import EDIT_TYPE
    name = "a.py\n__new hunk__\nb.py"
    diff, sent = read_diff({name: 30}, edit_type=EDIT_TYPE.DELETED)
    assert "was deleted" in diff and sent == set()
    diff, sent = read_diff({name: 30}, patch="Binary file ")
    assert "## File: 'a.py" in diff and "MARK" not in diff and sent == set()


@pytest.mark.parametrize("total,listed", [(44, 43), (150, 100)])
def test_the_report_names_the_paths_without_patch_content(total, listed):
    paths = [SimpleNamespace(filename=f"p{i}.py") for i in range(total)]
    body = psf.build_review_body_additions([], 0, paths, sent={"p0.py"})
    assert f"{total - 1} known paths without patch content in the model input" in body
    omitted = body.split("without patch content in the model input")[-1]
    assert [i for i in range(total) if f"* `p{i}.py`" in omitted] == list(range(1, listed + 1))


def test_names_that_differ_in_spaces_are_different_files():
    body = psf.build_review_body_additions([], 0, ["a.py", " a.py"], sent={"a.py"})
    missing = body.split("1 known paths without patch content")[-1]
    assert "* ` a.py`" in missing and "* `a.py`" not in missing


def test_a_listed_path_stays_text():
    paths = [f"a` @someone\n# {i}.py" for i in range(2)] + [f"b` @someone {i}.py" for i in range(2)]
    body = psf.build_review_body_additions([], 0, paths, sent=set())
    listed = [line for line in body.splitlines() if "someone" in line or line.startswith("# ")]
    assert len(listed) == 8   # every path is in two lists
    assert all(line.startswith("* `") and line.endswith("`") and line.count("`") == 2 for line in listed)


def test_long_paths_leave_room_for_the_report():
    long = [f"{i}/" + "x" * 3000 for i in range(200)]
    body = psf.build_review_body_additions([], 0, long, sent=set(long[:50]))
    assert len(body) < 40_000   # GitHub refuses more than 65,536 characters
    assert "of 200 known)" in body and "150 known paths without patch content" in body and "of 150)" in body
    assert body.count("xxx`") == sum(int(n) for n in re.findall(r"showing (\d+) of", body)) > 0


def test_an_unavailable_file_list_is_explicit():
    for broken in (True, False):
        def files():
            if broken:
                raise RuntimeError("unavailable")
            return [SimpleNamespace(filename=f"f{i}.py") for i in range(105)]
        extra = psf._review_paths(SimpleNamespace(get_files=files))
        body = psf.build_review_body_additions([], 0, ["a.py"], extra_filenames=extra, sent={"a.py"})
        if broken:
            assert "full path list unavailable" in body
        else:
            assert "105 known paths without patch content" in body
