---
name: dual-verify
description: |
  Run parallel Claude Code deep-review and Codex code-audit, then consolidate findings before a commit. Use instead of /code-review for the pre-commit review. Trigger on: "dual verify", "dual-verify", "parallel review", "run dual verify", "双路验证", "双向验证", "并行review", "双路review".
user-invocable: true
allowed-tools: Bash, Read, Grep, Glob, Agent
---

# Dual-Verify

Run Claude Code deep review and Codex code audit in parallel, then consolidate findings and mark review complete.

## When

- Before committing: stage the change first. Both reviewers read the same staged snapshot.
- As a replacement for single-agent /code-review.
- Whenever CLAUDE.md requires code review before commit.

## Division of responsibility

| Responsibility | Owner |
|----------------|-------|
| TypeScript `tsc --noEmit` | Claude Code |
| Architecture / logic / integration correctness | Claude Code |
| Code style / edge cases / error handling | Codex rescue subagent |
| Metrics completeness (all 4 paths wired) | Codex rescue subagent |
| Memory leak (Map cleanup on all terminal paths) | Codex rescue subagent |
| Windows/PowerShell compat | Codex rescue subagent |

Codex is invoked via the `Agent` tool (rescue subagent). A read-only review by an independent Codex session counts as the Codex side when it reads the same staged snapshot and returns a verdict in the format of Step 2.

## Step 1 — Launch parallel reviewers

**Claude Code deep review** (this session):

```bash
# Give both reviewers this HEAD and index tree. A changed tree needs a new review.
git rev-parse HEAD
git write-tree
git diff --cached --stat
git diff --cached
```

Check: language-appropriate correctness gates (e.g. `tsc --noEmit` for TypeScript, `pnpm lint`, `pytest --collect-only` for Python), logic correctness, integration points, schema compliance, missing branches in switch/if chains, resource leaks.

**Codex audit** (rescue subagent — launch via Agent tool with `subagent_type: codex:codex-rescue`):

## Step 2 — Collect results

Each reviewer produces:

```text
## <Reviewer> Review Results
Critical: N  High: N  Medium: N  Low: N
- <finding>
Overall: PASS | FAIL | NEEDS-CHANGES
```

## Step 3 — Cross-reference

Produce a consolidated report:

```text
## Dual-Verify Consolidated Report
Branch: <branch>
Claude: PASS | NEEDS-CHANGES
Codex:  PASS | NEEDS-CHANGES

Agreed Issues: <list or none>
Claude-only: <list or none>
Codex-only: <list or none>

Final Verdict: PASS | NEEDS-CHANGES
```

## Step 4 — Fix, verify, mark complete

1. Fix all Critical + High issues, and run the tests related to the change until they pass.
2. Stage every fix, new files included. If the staged tree changed, have the new snapshot reviewed again.
3. Record the reviewed snapshot for the commit guard. Do this when `git status --short` lists no unstaged change or untracked file that belongs to this work, and `git write-tree` prints the tree that passed the review. Run it from the root of the task worktree:

```bash
powershell -ExecutionPolicy Bypass -File .mercury/packs/git-safe/scripts/guard.ps1 mark-review
```

The record covers exactly what is staged. If the staged content changes later, review it again and run the command again.

4. Report the verdict. The PR integrator commits through git-safe. Before push, an independent review must cover the full `base..head`. This check does not replace it.

## Evidence

```text
dual-verify: PASS (Claude: PASS, Codex: PASS, N issues fixed)
```

## Rules

- Both reviewers must return PASS before the commit.
- Fix before the commit — do not proceed on a split verdict.
- Codex surfaces Windows-specific and platform concerns that may not be visible in Claude's review.

## Fallback

If Codex is unavailable or the session cannot be started:
- Use `/code-review` (Claude Code built-in) as the sole reviewer.
- Document in the PR description that dual-verify was attempted but Codex was unavailable.
- This fallback is acceptable for low-risk changes; high-risk PRs (orchestrator core, auth, schema changes) should wait for Codex availability.
