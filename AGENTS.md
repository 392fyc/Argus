<!-- MERCURY:BEGIN managed by tools/mercury.py from the packs in .mercury/config.json; edits here stop the installer, change the pack and run apply -->
## Mercury-managed section

Mercury generates this block from required packs and those in `.mercury/config.json`. Edit the pack sources and run
`python tools/mercury.py apply`. Do not edit installed files or this block by hand. The project owns the text outside
the markers. See `.mercury/packs/core/docs/mercury-harness-ownership.md` for ownership and the 24,000-byte
`AGENTS.md` authoring rule.

## Explanation and reasoning

All agents explain their work for a reader outside the task. Use plain words, define unfamiliar terms, and give
concrete evidence. When an explanation has a gap, check the source or mark it unresolved.
In research, design, and investigation, start from the goal, hard constraints, and verified facts. Check assumptions
against primary sources or direct observation and mark uncertainty. User decisions and authorization are
constraints. Restate both rules when delegating to an agent that does not load them.

When investigating unexpected behavior in a third-party tool, check the maintainer's issue tracker or discussions
alongside its documentation. Cite a matching report and compare its conditions with the observation, or give the
search terms and tracker if nothing relevant turns up. Use public symptoms and versions in public queries and
cite public sources by default. Before sharing a restricted report or its link, verify that the intended audience
is authorized to receive it.

## Scope, verification, and completion

Use `.mercury/packs/core/docs/mercury-task-contract.md` for scope, evidence, review, and completion.
Use the project's required reading and checks. Set a deadline before every wait, including delegated waits. End on
exit, failure, or the deadline, report the last state on timeout, and stop expired or unneeded background work before
reporting completion. Restart a wait only for a stated reason.

## Mercury roles and Git safety rules

`mercury-reviewer`, `mercury-acceptance`, `mercury-design`, and `mercury-research` are read-only. Codex subagents
inherit the parent sandbox and approval settings. Claude Code's role guards check shell commands and do not provide
OS isolation.
Change role and skill sources, not generated entries. The ownership guide covers local roles and guard configuration.
Use the project's controlled Git entry point. Do not run raw `git push`, switch directly to `develop`, `main`, or
`master` in Codex, or bypass a denial through another shell.

## Reporting a harness problem to Mercury

Follow the ownership guide's reporting steps. Search the source repository named in `.mercury/lock.json` first and
report a problem with an installed component in a matching Issue or a new `[downstream-feedback]` Issue. Report
it yourself and give the user the link. Do not work around the rule. That feedback Issue or comment is authorized.
Other repository writes need their own authorization. Keep credentials, machine paths, and private project content
out of public reports.

## Controlled Git entry

- Perform Git writes in this project through `powershell -ExecutionPolicy Bypass -File .mercury/packs/git-safe/scripts/git-safe.ps1 <action>`: `add <files>` (explicit files only), `commit -Message "<message>"` or, for a multi-line message, `commit -MessageFile <file>`, `push <args>` (the first push names the remote and branch: `push -u origin <branch>`), `sync` (merge `origin/<integration branch>` into the task branch without committing; resolve, stage with `add`, review, conclude with `commit`), `pull` (bring the task branch up to `origin/<the same branch>` when commits reached the remote branch without passing through this worktree: a fast-forward, or, when both sides have commits, a merge concluded like `sync`), `merge <branch>` or `merge origin/<branch>` (merge another task branch, for example a helper branch, into the task branch without committing; concluded like `sync`; it also takes `origin/<default branch>` when that is not the integration branch) and `abort-sync` (abandon a merge that `sync`, `pull` or `merge` left). `fast-forward` brings the main checkout, where agents make no task changes, up to `origin/<integration branch>`: only on that branch, only a fast-forward, never overwriting local changes. Raw `git push`, `git merge` and similar writes are not the project's route even where a host would allow them.
- Before `commit`, stage the intended files, inspect the staged diff and run the required checks, then run `guard.ps1 mark-review` from the same directory. Changed staged content needs a fresh mark; the mark is a snapshot, not review evidence. Local commits may precede the independent review, but before `push` that review must cover the complete `base..head` being pushed.
- Use `retire-worktree` from the main checkout for exact released worktrees or branches whose PR is merged. Follow `.mercury/packs/git-safe/docs/worktree-audit.md` for the action's arguments, recording the owner of a new `.tmp/<task>/`, and auditing leftovers at closeout and handoff or session start.
- The scripts act on the Git work tree that holds them, never on the caller's current directory: call the copy inside the task worktree you are working in, and give `add` paths relative to that work tree's root. Task branches are named `<type>/<purpose>[-<team>][-<agent>]` (for example `feature/TASK-7`; the team and agent suffixes are optional); `develop`, `main`, `master`, the integration branch and the remote's default branch (when the clone records `origin/HEAD`) are protected. The integration branch for `sync` and `guard.ps1 pre-merge` is `params.integration_branch` in `.mercury/config.json`; `pre-merge` also accepts a pull request into the repository's default branch.
- For authorized Git writes in another repository, start a session in its task worktree (for example with Paseo) and use its controlled Git entry. Codex retains startup restrictions when changing directories. User and administrator rules also apply in the target session. Use the project-specific entry named by the authorized `linked_repos` Rules where applicable. Any entry and its workflow must protect branches, stage explicit files only, and require independent review before push. If no usable entry meets these checks, preserve the staged changes and report the blocker. The target can install the `git-safe` pack with authorization.
- Pull requests follow `.mercury/packs/git-safe/docs/pr-procedure.md` (Mercury #773). Integration is per pull request: an agent assigned integration in its starting prompt carries the pull requests it opened or was explicitly handed by the user; any other pull request is carried by the user-facing session that owns it. Either one takes the pull request through independent review, CI, one Argus review of the final head, and merge once every gate holds. Subagents never merge. The current Mercury Argus deployment is documented as on-request (`@argus-review review`) with no PR/push trigger by default; verify the actual deployment and repository settings before relying on that elsewhere. Never resolve review threads yourself, never use `--admin` or auto-merge, and stop to ask the user in the cases that document lists.

## Native Superpowers

Before starting a task, check the Superpowers skills. Load each one that applies and follow it before acting. Subagents
do the same for their own task. Follow `.mercury/packs/superpowers/docs/workflow.md` for team work and Git limits.
If your session has no Superpowers skills, follow “If the skills are missing” in that workflow. Never skip them silently.
When a team spec is needed, get it reviewed and approved before planning. Only the PR integrator writes Git.
Never use a helper script to run a forbidden command.
<!-- MERCURY:END -->

# Argus — Codex Agent Instructions

The sections below govern Codex self-check runs only (the Identity, MUST and DO NOT rules included). Claude Code sessions follow CLAUDE.md; the Mercury-managed section above applies to both.

## Identity

Agent: Codex CLI
Repo: 392fyc/Argus
Purpose: Self-hosted PR review bot running on QNAP NAS via Docker.
Stack: Python 3 · PR-Agent 0.38 · GitHub App webhook · ASGI (gunicorn)

## Navigation

| Topic | Path |
|-------|------|
| Structured event schema | `argus_events.py` |
| Event extractor | `argus_extractor.py` |
| Self-check analyzer | `argus_log_analyzer.py` |
| Self-check formatter | `argus_issue_formatter.py` |
| Self-check orchestrator | `argus_self_check.py` |
| Self-check setup docs | `docs/self-check-setup.md` |
| Webhook guard + @mention patch | `entrypoint-guard.py` |
| CodeRabbit-style suggestion format | `patch_suggestion_format.py` |
| ADR: code-reading capability | `docs/adr/0001-code-reading-capability.md` |

## Self-check task (M3)

When asked to "run the Argus self-check" or "analyze recent logs":

1. Run `python argus_self_check.py --days 3` in the working directory
2. Print all output verbatim
3. Report the number of Issues filed and their URLs
4. Do NOT modify any source files, configuration files, or deploy files
5. Do NOT file Issues to any repo other than `392fyc/Argus`
6. Do NOT exceed 5 Issues per run

For preview without filing: `python argus_self_check.py --days 3 --dry-run`

## MUST

- Never modify `entrypoint-guard.py`, `patch_suggestion_format.py`, or any gunicorn/Docker config
- Never push code or create PRs — analysis and issue filing only
- Always print full `argus_self_check.py` output before summarizing
- If `ARGUS_EVENTS_PATH` is not set and `/var/log/argus/events.jsonl` does not exist, report the missing path and stop

## DO NOT

- Do not modify Argus source code in self-check runs
- Do not create or delete files outside the analysis pipeline
- Do not access external URLs other than GitHub API (via `gh` CLI)
