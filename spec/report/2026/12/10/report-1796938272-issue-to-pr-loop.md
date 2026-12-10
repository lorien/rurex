## Report on task: Add the issue-to-pr agent loop

### Done

- Added `.pi/skills/issue-to-pr/SKILL.md`: the protocol for driving a
  GitHub issue to a reviewed pull request with an author subagent (resumed
  each round) and a fresh reviewer subagent. Covers the `ALREADY DONE`
  pre-check, the round-0 plan and the plan-reviewer gate that replaces the
  owner's approval, the branch/PR step, follow-up rounds, the reviewer's
  premise check and scope split, and the stop states (`READY`,
  `ALREADY DONE`, `BLOCKED`, five review rounds). The skill sets
  `disable-model-invocation`, so wording never starts it; `/issue-to-pr` is
  the only entry point. No step merges.
- Added `.pi/prompts/issue-to-pr.md`: `/issue-to-pr <issue-number>`, the
  entry point that supplies the issue as input.
- Documented both in `spec/docs/dev.md` under "Agent loop: issue to PR".
- Recorded the staging rule the first CI run taught: `check_docs.py` reads
  `git ls-files`, so the two new files passed locally while untracked and
  failed the docs job once committed (`1064c31`, `591f47e`; fixed by
  wrapping in `d176c58`). The skill now says to stage before checking and
  to read `gh pr checks` after a push.
- Reviewed the design with the plan-reviewer subagent in two rounds. Round
  1 returned a malformed verdict and was repaired; round 2 answered
  `NO BLOCKERS` with all four items resolved. Its two substantive findings
  shaped the protocol: `.pi/` resources load only after project trust, and
  the pre-check must run on a clean tree at `origin/main`, not in a
  feature worktree.

### Docs checked

- `spec/docs/dev.md:50` — "Stage the files first (`git add`)" — verified
  against `tools/check_docs.py:79-91`, which lists `git ls-files '*.md'`.
- `spec/docs/dev.md:69` — the "Agent loop: issue to PR" section names the
  skill, the command, the plan-reviewer gate, `disable-model-invocation`,
  the `ALREADY DONE` behaviour and the no-merge rule — verified against
  `.pi/skills/issue-to-pr/SKILL.md` and `.pi/prompts/issue-to-pr.md` as
  written.

### Tooling/process

- The loop's two subagents use different models on purpose: a fast author
  for repo mechanics, a strong reviewer for parity claims. Resuming the
  author keeps the memory of its own work; a fresh reviewer avoids
  anchoring on its previous verdict and reads the earlier reviews from the
  PR instead.
- The plan-reviewer's first answer used a verdict vocabulary of its own
  (`VERDICT: ACCEPTED`), which the repair round fixed by quoting the
  required format back. Worth expecting again.

### Future-task notes

- First run of the loop is issue #57 (a later `multiple repeat` reported
  where `re` reports the pattern's first error). Its repro on
  `origin/main` (9b94d5f): `?[a]{2,3}{2}` gives `multiple repeat` at 9 in
  rurex and `nothing to repeat` at 0 in `re`.
