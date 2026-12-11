## Report on task: Harden the issue-to-pr skill after two runs

### Done

- `.pi/skills/issue-to-pr/SKILL.md`: the author's agent id is captured at
  round 0 (background spawn plus `get_subagent_result`) and resumed; claims
  cite a symbol with the `rg` command that finds it instead of a bare line;
  the post-hoc measurement rule sits in "Both roles" and requires
  non-decisive treatment; the plan reviewer emits numbered
  `BLOCKER`/`SHOULD-FIX`/`NIT` findings; the PR reviewer receives the plan,
  the verdict and the carried findings and quotes the acceptance line it
  judges against; the premise bullet was rewritten for ledger PRs; malformed
  verdicts get one repair round; the size gate is line-level, with a
  predicted inventory at round 0 and a staged-diff check before the commit;
  the PR body is re-read after the last edit. Models are not pinned: both
  roles inherit the session model.
- `.pi/prompts/issue-to-pr.md`: the same flow, no `model` arguments, the
  round-0 inventory, the `STAGED:` checkpoint and the deviation path.
- `spec/docs/dev.md`: the agent-loop section gains the size gate, the
  text-only exception and the model-inheritance rule.

### Docs checked

- `spec/docs/dev.md:76` — the agent-loop section names the plan reviewer,
  the size gate, the text-only rule and model inheritance — verified against
  `.pi/skills/issue-to-pr/SKILL.md` and `.pi/prompts/issue-to-pr.md` as
  written.
- `.pi/skills/issue-to-pr/SKILL.md:25` — "stage before you check" — verified
  against `tools/check_docs.py:79-91`, which lists markdown from
  `git ls-files`.

### Spec/ADR amendments

- None. The change is operational tooling for the repository, the same class
  as the loop itself, which PR #62 added without an ADR.

### Future-task notes

- The staging checkpoint costs one extra turn per run, including runs that
  keep the plan phase. Skipping it for a plan-reviewed implementation is a
  later optimisation, deliberately not taken here: a uniform checkpoint is
  cheaper to verify than a conditional one.

### Tooling/process

- No report marker applied: no `[open]` or `[needs-decision]` item in
  `spec/report/` concerns the loop protocol, so the marker set is unchanged
  by this work.
- Two runs shaped the rules: #57 lost its author's memory to a foreground
  round 0 and had a plan blocked by numbers from a `/tmp` script; #15 spent
  a third of the run on a benchmark whose decisive row failed, and its
  report cited a line that had already moved. The rules above are the
  cheapest fixes for exactly those failures, not a general redesign.
