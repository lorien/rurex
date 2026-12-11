---
description: Drive a GitHub issue through author and reviewer subagents to a
  mergeable PR
argument-hint: "<issue-number>"
---

Run the issue-to-pr loop for issue $1 in lorien/rurex.

1. Read `.pi/skills/issue-to-pr/SKILL.md` and follow it exactly.
2. Start the round log at `var/issue-to-pr-$1.md` with the issue title,
   its URL and the `origin/main` SHA.
3. Round 0: spawn the author in the background, keep its `Agent ID` and
   call `get_subagent_result` for the full text. Do not pass `model`: both
   roles inherit the session model. The prompt tells it to read the skill,
   `gh issue view $1`, the repo docs, to run the issue's examples against
   `origin/main`, and to return `ALREADY DONE:` or `PLAN:` with the
   predicted per-line change inventory, the real output of every command it
   cites, and, for an optional item, whether the plan takes it and why.
4. Spawn a fresh plan reviewer with the plan, the issue and the cited
   files; up to three rounds of `VERDICT: BLOCKERS` and author revision,
   then `NO BLOCKERS`. Number and keep every SHOULD-FIX and NIT. Do not
   ask me to approve the plan. On `ALREADY DONE`, verify the repros
   yourself, report that no PR is needed, and stop.
5. Resume the author (same id) to implement. It returns `STAGED:` with the
   staged file list after `git add`, `make check` and `make docs-report`.
6. Classify `git diff --cached --unified=0` against the size gate: a
   change may skip the plan phase only when every listed line is markdown,
   a standalone comment, or inside `tests/test_*.py`; harness, conftest,
   generator and expected-data changes keep the gate. If an executable line
   outside `tests/test_*.py` changed and the plan phase was skipped, record
   `DEVIATION:`, reset the index, remove only that round's new files, and
   run the plan phase. Otherwise resume the author to commit, push and
   open the PR with `Fixes #$1`.
7. Review rounds: spawn a fresh reviewer with the plan, its verdict, the
   numbered findings and the diff; it posts `gh pr review --comment` and
   returns `VERDICT: READY|CHANGES` plus the findings. On `CHANGES`,
   resume the author to fix, refute with evidence, file issues for the
   out-of-scope findings, push and post one summary comment. On an HTTP
   5xx from `gh` (never on a non-zero exit from red checks), retry once and
   then use REST: `gh api repos/lorien/rurex/pulls/<n>/reviews -F
   body=@<file> -f event=COMMENT` for the review, and
   `gh api repos/lorien/rurex/commits/<sha>/check-runs` for CI. The loop
   never merges.
8. Stop on `READY`, `BLOCKED`, or after five review rounds. Never merge.
   Verify the final head SHA, CI and mergeable state yourself, re-read the
   PR body against the final docs, append the outcome to the log, and
   report that the PR is ready to merge.
