## Report on task: Make session reports immutable snapshots

### Done

- Rewrote `spec/skills/report_tracking.md` (headed "Session Reports") to
  state that each PR or task adds one new report, that an open PR may
  revise its own report so the final version describes the whole PR, and
  that reports are immutable once merged or committed to `main`.
- Removed marker reconciliation, the `rg` open-item check, the roll-up
  rule, and the `git blame`/pickaxe traceability instructions. Item markers
  now describe the final report before merge and are never changed after
  the report is merged.
- Updated `spec/skills/work.md` and `spec/skills/doc_sync.md` with the
  open-PR exception: one new report per task or PR, editable while the PR
  is open, and never edit reports from already merged tasks.
- Updated `.pi/skills/issue-to-pr/SKILL.md` so follow-up review rounds keep
  the PR's one report current instead of adding a report per round or
  editing reports from earlier merged PRs.
- Added the immutable-after-merge rule to `spec/docs/conventions.md` and
  aligned `spec/docs/testing.md` and `spec/docs/dev.md` wording with the
  new report. Updated the layout label in `spec/docs/overview.md`.
- Added mechanical enforcement in `tools/check_docs.py`: a changed or
  deleted `spec/report/*.md` path not added by the current change is a
  finding, while a PR may revise a report it added itself. Tests in
  `tests/test_check_docs.py` cover rejecting an edited old report, allowing
  revision of the PR's own report, and preserving the existing docs gate.
- No report from an earlier merged PR was modified; this file is the PR's
  new report and has been revised within the PR to describe its final
  result.
- Final checks passed: `make check`, `make docs-check`,
  `make docs-report BASE=origin/main`, and `git diff --cached --check`.

### Docs checked

- `spec/skills/report_tracking.md:12-18,39-43` — one report per PR/task,
  open-PR revision, post-merge immutability, and write-time markers — read
  the full file and searched workflow files for remaining reconciliation
  instructions.
- `spec/skills/work.md:15-20` — create one report for the task/PR, revise
  it while open, never edit merged reports — read the completion sequence.
- `spec/skills/doc_sync.md:3-6,33-36,53-60` — historical snapshots, PR
  report exception, and the base gate rejecting old report edits — read the
  edited sections and ran `make docs-check` and `make docs-report`.
- `spec/docs/conventions.md:13-17` — immutable-after-merge rule and
  open-PR revision — read the edited bullet; `make docs-check` passed.
- `spec/docs/overview.md:62` — layout labels the report directory as
  immutable session reports — read the layout; `make docs-check` passed.
- `.pi/skills/issue-to-pr/SKILL.md:81-88,116` — follow-up rounds keep the
  PR's report current; Reviewer input names the PR's report — read the
  edited sections.
- `spec/docs/testing.md:103-105` and `spec/docs/dev.md:66-68` — report
  gate wording names the new report — read both edited sections;
  `make docs-check` passed.

### Spec amendments

- Added the immutable-after-merge rule to `spec/docs/conventions.md` and
  aligned `spec/skills/report_tracking.md`, `spec/skills/work.md`,
  `spec/skills/doc_sync.md`, and `.pi/skills/issue-to-pr/SKILL.md`.

### Future-task notes

- Existing reports from merged PRs keep their historical markers and are
  never reconciled or edited. New live follow-ups belong in GitHub issues.

### Tooling/process

- `tools/check_docs.py` now rejects changes or deletions of reports present
  at the comparison base while allowing a PR to revise its own newly added
  report.
