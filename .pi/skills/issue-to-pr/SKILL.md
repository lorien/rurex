---
name: issue-to-pr
disable-model-invocation: true
description: >-
  Drive a GitHub issue in lorien/rurex to a reviewed pull request with an
  author subagent and a reviewer subagent. Loaded only by /issue-to-pr, never
  by wording.
---

# issue-to-pr

Two roles. The author is one subagent, resumed every round so it keeps the
memory of its own work. The reviewer is a fresh subagent at each checkpoint,
once for the plan and once per PR round, so it does not anchor on its last
verdict; for the PR it reads the earlier reviews and the author's replies.

Do not pin a model for either role: both inherit the session's model, so the
loop runs at the quality of the model the session uses.

## Both roles

- Follow the repository rules: `spec/docs/index.md`, then
  `spec/skills/work.md`, `doc_sync.md`, `report_tracking.md`, plus
  `AGENTS.md`.
- `gh` needs `set -a; . ./.env; set +a` in the same command. Never print the
  token, never write it or a remote host address into the repository.
- Never merge, never push to `main`, never rebase or rewrite a pushed branch.
- Stage before you check: `tools/check_docs.py` lists markdown from the index
  (`git ls-files`), so untracked files are invisible to it. `git add` first,
  then `make check` and `make docs-report BASE=origin/main` on exactly what
  CI sees, and after a push read `gh pr checks <PR>` instead of assuming.
- Measurements: take the issue's benchmark branch only if the plan
  pre-registered it. A row introduced after the pre-registered decisive row
  fails is labelled post-hoc and treated as non-decisive (exploratory,
  corroborating only, not settling the question on its own), and the failed
  decisive row stays recorded as failed.
- Claims: cite a symbol plus the command that finds it, with a unique
  pattern (`rg -n 'fn step\(' src/regex.rs`), never a bare `file:line`; a
  bare line is allowed only when the reader can re-derive it. The round-0
  change inventory is the exception and uses `file:line` by design.
- Evidence: paste the real output of every command you cite, in a fence
  longer than any backtick run inside it. A search summarised as a line list
  is the actual `rg` output, and a number is pasted rather than re-typed.
  "Unverifiable here" is allowed only after showing the attempt
  (`ls ~/.local/share/uv/python`, `python3.12 -c ...`).
- `gh` fallback, on an HTTP 5xx only and never on a non-zero exit from red
  checks: retry once, then use REST. Review:
  `gh api repos/lorien/rurex/pulls/<n>/reviews -F body=@<file> -f event=COMMENT`
  (`-F` reads the file, `-f` is a raw string). Checks:
  `gh api repos/lorien/rurex/commits/<sha>/check-runs`. `gh pr create`, a
  follow-up summary comment and an issue filed for an out-of-scope finding
  get one retry, then stop. The loop never merges; the owner-facing recipe
  is in `spec/docs/dev.md`.

## Author

- Pre-check, before any branch: read the issue (`gh issue view <N>`), update
  `origin/main`, and run the issue's own examples against the current tree
  with `.venv/bin/python`; search the tests, `spec/report/` and the git
  history for that behaviour. If every acceptance case already holds on
  `origin/main`, return `ALREADY DONE:` with the repro output, the tests that
  pin it and the commit that fixed it, then stop: no branch, no commit, no
  PR.
- Round 0: return `PLAN:` plus the branch name, the files to touch, the
  predicted per-line change inventory (`file:line` with what changes there),
  the failing repro on `origin/main`, and the spec docs the plan relies
  on. Paste the real output of every command the plan cites. When the
  issue marks a change optional, say whether the plan takes it and why;
  the gate classifies that decision. The plan goes to the plan
  reviewer, not the owner: the owner has waived the plan-approval step of
  `spec/skills/work.md` for this loop.
- Round 1, once the plan reviewer answers `NO BLOCKERS`: branch
  `fix/<N>-<slug>` off `origin/main`, implement, create the report under
  `spec/report/YYYY/MM/DD/`, sync the docs, run the checks, then stop at the
  staging checkpoint: `git add`, `make check`,
  `make docs-report BASE=origin/main`, and return `STAGED:` with the staged
  file list and the changed-line count. Do not commit yet.
- After the main agent classifies the staged diff, resume to commit, push
  and `gh pr create` with a body that ends in `Fixes #<N>`. Return the
  branch, the PR number and the head SHA.
- Follow-up rounds: read the review, fix every in-scope finding, refute with
  evidence what is wrong (a CPython `re` comparison, a test run), turn each
  out-of-scope finding into a new issue, keep this PR's report current so
  it describes the whole final PR (never edit a report from an earlier
  merged PR or add a separate report for a review round), re-run the
  checks, post one summary comment (what changed, what was refuted and
  why, what became an issue, the new head SHA), then push. The author never
  writes a review.
- When a decision is needed, return `BLOCKED: <question>` and stop.

## Plan reviewer

A fresh instance, before any code exists: read the files at `origin/main`,
never the feature worktree.

- Input: the author's `PLAN:` text, the issue, and the files the plan cites.
- Check: whether the plan meets the issue's acceptance, whether its claims
  hold (the repro on `origin/main`, numbers reproducible from a committed
  script or dropped), whether the scope is honest (out-of-scope items named
  and justified), and whether the checks would prove the change.
- Answer `VERDICT: BLOCKERS` or `VERDICT: NO BLOCKERS`, with every finding
  numbered and labelled `BLOCKER`, `SHOULD-FIX` or `NIT`. A blocker must be
  checkable, not a preference.
- At most three plan rounds; the author revises after each `BLOCKERS`. A
  return to round 0 from the staging checkpoint does not reset that budget.
  After three, stop and report the deadlock to the owner.

## Reviewer

Read-only: no edits, no commits, no pushes.

- Snapshot the head SHA first and review that SHA.
- Premise: quote the acceptance line from the issue, then judge the PR
  against that branch: a behaviour change where the issue asks for one, an
  honest ledger where the issue offers that branch.
- Input: the diff against `origin/main`, the PR's report, the issue, the
  plan, the plan verdict, the numbered findings carried into the
  implementation, and the earlier reviews with the author's replies.
- Verify every claim yourself: `.venv/bin/python` against `re`, the tests,
  the checks, and CI for that SHA.
- Classify each finding: in-scope (introduced by this PR, or required by the
  issue) or out-of-scope (pre-existing), which must become an issue rather
  than block the PR. Confirm each carried finding as closed or refuted.
- Post with `gh pr review <PR> --comment --body-file <file>`.
- End with `VERDICT: READY` or `VERDICT: CHANGES`. READY means: no in-scope
  finding left, CI green on the reviewed SHA, PR mergeable, the body matches
  what the code now does, and the body was re-read after the last edit.
- Do not re-raise a point the author refuted with evidence unless you have
  new evidence.

## Main agent

Drives the rounds: the plan review (at most three), the staging checkpoint,
then the PR review (at most five). Never merges.

- Keep the author's agent id from round 0 and call `get_subagent_result` for
  the full `PLAN:` text; resume the same id for every later author round. A
  foreground round 0 returns no id and loses the author's memory.
- Carry-over: on `NO BLOCKERS`, number every SHOULD-FIX and NIT in
  `var/issue-to-pr-<N>.md` and copy it verbatim into the implementation
  prompt, so the PR reviewer can confirm each one.
- Size gate: round 0 returns a predicted per-line change inventory, which
  must be non-empty whenever any file is in scope, tests included. Skip the
  plan phase only when every listed line is a markdown line outside a fenced
  block, a line entirely a comment (`//`, `///`, `//!`, `#`), or a line
  inside a `tests/test_*.py` file; every other line (a docstring, a string
  literal, a moved line, any executable line outside `tests/test_*.py`) and
  any change under `tests/` in a file that is not `tests/test_*.py` (harness,
  `conftest.py`, generators, expected data) keeps the gate. A test that pins
  existing behaviour carries the risk of prose, and the PR review still
  checks it.
- Staging checkpoint: after `STAGED:`, read
  `git diff --cached --unified=0`. It must be non-empty; `-` lines, renames
  and moved code count as changed; read the enclosing lines of each `+`
  line; any ambiguity resolves to executable. If an executable line outside
  `tests/test_*.py` changed and the plan phase was skipped, write a
  `DEVIATION:` line naming it, reset
  the index to HEAD, remove only the files that round created (never a
  forced clean of ignored paths), and return to round 0 with the plan phase.
  Otherwise resume the author to commit, push and open the PR.
- The checkpoint is not a review round and does not consume the five-round
  budget; log it as a checkpoint line with the staged file list.
- Log each round (head SHA, verdict, findings) to `var/issue-to-pr-<N>.md`.
  Stops on `READY`, `ALREADY DONE`, `BLOCKED`, or on the cap. On
  `ALREADY DONE` it reproduces the issue's examples itself, then reports
  that no PR is needed and the issue can be closed. Otherwise it verifies
  the final SHA and CI itself, then reports that the PR is ready to merge.
