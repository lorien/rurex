## Report on task: Make session reports immutable snapshots

### Done

- Rewrote `spec/skills/report_tracking.md` (now headed "Session Reports")
  to state that a committed report records the work as it stood at that
  commit and must never be edited afterwards. Later fixes, status changes,
  and follow-up work belong in new reports or GitHub issues.
- Removed the marker-reconciliation mandate, the `rg` open-item check, the
  roll-up rule, and the `git blame`/pickaxe traceability instructions from
  `report_tracking.md`. Item markers remain historical notation only.
- Updated `spec/skills/work.md` so the completion sequence creates a new
  report without editing any existing report and no longer reconciles old
  markers.
- Updated `spec/skills/doc_sync.md` to describe `spec/report/` as immutable
  snapshots and to require `Docs checked` evidence in the new report.
- Added the immutable-report rule to `spec/docs/conventions.md`, reworded
  the report wrap exemption as historical task text, and labelled the
  report directory "immutable session reports" in `spec/docs/overview.md`.
- No existing `spec/report/` file was modified. This is the new report for
  this task.
- Final checks passed: `make check`, `make docs-check`,
  `make docs-report BASE=origin/main`, and `git diff --cached --check`.

### Docs checked

- `spec/skills/report_tracking.md` — immutable report policy, historical
  markers, and no reconciliation — read the rewritten file and searched
  the workflow files for remaining reconciliation instructions.
- `spec/skills/work.md` — completion adds a new report and never edits an
  existing one — read the edited completion sequence and confirmed no
  marker-reconciliation step remains.
- `spec/skills/doc_sync.md` — reports are immutable snapshots and evidence
  belongs in the new report — read all edited sections.
- `spec/docs/conventions.md` — immutable-report convention and historical
  wording — read the edited bullets; `make docs-check` passed.
- `spec/docs/overview.md` — repository layout labels the report directory
  as immutable session reports — read the layout; `make docs-check` passed.

### Spec amendments

- Added the immutable-report rule to `spec/docs/conventions.md` and aligned
  `spec/skills/report_tracking.md`, `spec/skills/work.md`, and
  `spec/skills/doc_sync.md` with it.

### Future-task notes

- Existing reports keep their historical markers; no reconciliation pass is
  performed on them.

### Tooling/process

- No code or tooling was changed. `tools/check_docs.py` already requires a
  newly added report for a `spec/docs/` change rather than an edited old
  report.
