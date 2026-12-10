---
description: Drive a GitHub issue through author and reviewer subagents to a mergeable PR
argument-hint: "<issue-number>"
---
Run the issue-to-pr loop for issue $1 in lorien/rurex.

1. Read `.pi/skills/issue-to-pr/SKILL.md` and follow it exactly.
2. Start the round log at `var/issue-to-pr-$1.md` with the issue title, its URL and the `origin/main` SHA.
3. Round 0: spawn the author (foreground, `run_in_background: false`) with model `opencode-go/deepseek-v4.1-flash`. The prompt tells it to read the skill, `gh issue view $1`, the repo docs, to run the issue's examples against `origin/main`, and to return `ALREADY DONE:` or `PLAN:` and nothing else. Show me the plan; do not resume it until I approve. On `ALREADY DONE`, verify the repros yourself, report that no PR is needed, and stop.
4. Review rounds: spawn a fresh reviewer with model `subq/subq-savant-latest`, read-only, which posts with `gh pr review --comment` and returns `VERDICT: READY|CHANGES` plus the findings.
5. On `CHANGES`: resume the author by its agent id with the review text, so it fixes the in-scope findings, refutes with evidence, files issues for the out-of-scope ones, pushes and posts one summary comment.
6. Stop on `READY`, `BLOCKED`, or after five review rounds. Never merge. Verify the final head SHA, CI and mergeable state yourself, append the outcome to the log, and report that the PR is ready to merge.
