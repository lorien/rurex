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
memory of its own work. The reviewer is a fresh subagent each round, so it
does not anchor on its previous review; it reads the earlier reviews and the
author's replies from the PR.

## Both roles

- Follow the repository rules: read `spec/docs/index.md`, then
  `spec/skills/work.md`, `doc_sync.md`, `report_tracking.md` and
  `adr_tracking.md`, plus `AGENTS.md`.
- `gh` needs `set -a; . ./.env; set +a` in the same command. Never print the
  token, never write it or a remote host address into the repository.
- Never merge, never push to `main`, never rebase or rewrite a pushed branch.
- Stage before you check: `tools/check_docs.py` reads `git ls-files`, so
  untracked markdown is invisible to it. `git add` first, then `make check`
  and `make docs-report BASE=origin/main` on exactly what CI will see, and
  after pushing confirm `gh pr checks <PR>` rather than assuming.

## Author

- Pre-check, before any branch: read the issue (`gh issue view <N>`),
  update `origin/main`, and run the issue's own examples against the current
  tree with `.venv/bin/python`; search the tests, `spec/report/` and the git
  history for that behaviour. If every acceptance case in the issue already
  holds on `origin/main`, return `ALREADY DONE:` with the repro output, the
  tests that pin it and the commit that fixed it, then stop: no branch, no
  commit, no PR. Only an issue whose scope is still open becomes a PR.
- Round 0: write the implementation plan and return it to the plan
  reviewer. Do not wait for the owner: the owner has waived the plan-approval
  step of `spec/skills/work.md` for this loop, and the plan reviewer decides
  instead. Return `PLAN:` plus the branch name, the files to touch, the
  failing repro on `origin/main`, and the ADR numbers to take from
  `spec/docs/index.md`.
- Round 1, once the plan reviewer answers `NO BLOCKERS`: branch
  `fix/<N>-<slug>` off `origin/main`, implement, create the report under
  `spec/report/YYYY/MM/DD/`, sync the docs, run `make check` and
  `make docs-report BASE=origin/main`, commit with a message that describes
  the change, push, `gh pr create` with a body that
  ends in `Fixes #<N>`. Return the branch, the PR number and the head SHA.
- Follow-up rounds: read the review. Fix every in-scope finding. Refute with
  evidence (a CPython `re` comparison, a test run) anything the review got
  wrong. Turn each out-of-scope finding into a new issue, one per divergence,
  and reference them in the reply. Re-run the checks, push, and post one
  summary comment: what changed, what was refuted and why, what became an
  issue, the new head SHA. The author never writes a review.
- When a decision is needed, return `BLOCKED: <question>` and stop.

## Plan reviewer

A fresh instance of the reviewer model, before any code exists.

- Input: the author's `PLAN:` text, the issue, and the files the plan cites.
- Check: whether the plan meets the issue's acceptance, whether its claims
  hold (file:line, the repro on `origin/main`, numbers reproducible from a
  committed script or dropped), whether the scope is honest (out-of-scope
  items named and justified), and whether the checks would prove the change.
- Answer `VERDICT: BLOCKERS` with numbered findings, or `VERDICT: NO
  BLOCKERS`. A blocker must be checkable, not a preference.
- At most three plan rounds; the author revises after each `BLOCKERS`. After
  three, stop and report the deadlock to the owner.

## Reviewer

Read-only: no edits, no commits, no pushes.

- Snapshot the head SHA first and review that SHA. Confirm the PR's
  premise: the issue's examples must fail on `origin/main` and pass on the
  head. A PR that fixes what `main` already does, or that only adds tests
  for existing behaviour, is an in-scope finding.
- Read the diff against `origin/main`, the ADRs, the report, the issue, and
  the earlier reviews with the author's replies.
- Verify every claim against CPython `re` with `.venv/bin/python`, run the
  tests and checks yourself, and look at CI for that SHA.
- Classify each finding: in-scope (introduced by this PR, or required by the
  issue) or out-of-scope (pre-existing divergence), which must become an
  issue rather than block the PR.
- Post with `gh pr review <PR> --comment --body-file <file>`.
- End with `VERDICT: READY` or `VERDICT: CHANGES`. READY means: no in-scope
  finding left, CI green on the reviewed SHA, PR mergeable, and the body
  matches what the code now does.
- Do not re-raise a point the author refuted with evidence unless you have
  new evidence.

## Main agent

Drives the rounds: the plan review (at most three rounds), then the PR
review (at most five). Logs each round (head SHA,
verdict, findings) to `var/issue-to-pr-<N>.md`. Stops on `READY`, on
`ALREADY DONE`, on `BLOCKED`, or on the cap. On `ALREADY DONE` it
reproduces the issue's examples against `origin/main` itself, then reports
that no PR is needed and the issue can be closed. Otherwise it verifies the
final SHA and CI itself, then reports that the PR is ready to merge. Never
merges.
