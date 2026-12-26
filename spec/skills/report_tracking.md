# Session Reports

Based on result of a working session, compile a list of suggestions about
how to change project environment, spec, tools, etc to help you build
things more effectively. Save this suggestions into new file in
`spec/report/<year>/<month>/<day>/` directory.

A report is written when a task's work is complete and ready to commit.
It documents the work and the suggestions directly. Blocked or unfinished
work does not produce a report.

Each PR or task adds one new report. While the PR is open, that report may
be revised with the PR so its final version describes the whole result of
the PR. Once the PR is merged (or the task is committed to `main`), the
report is an immutable historical snapshot: later PRs and tasks must not
edit it, including its markers. Later fixes, status changes, and
follow-up work belong in new reports or GitHub issues, not in a merged
report.

Filename: `report-<epoch>-<slug>.md`, where `<slug>` is a short
hyphenated identifier of the task.

First line of report must be `## Report on task: <title>`.

## Structure

The report opens with what was done, then the suggestions:

- `### Done` — a brief list of things done during the work on the task.
- `### Docs checked` — one line per document the change touched, in the
  form `path:line — claim — how verified` (the search, the code read, the
  command, the test). Required when the change touches `spec/docs/`:
  `make docs-report` fails a change that edits `spec/docs/` without a new
  report carrying this section. See `doc_sync.md`.
- `### Spec amendments` — spec/doc changes suggested.
- `### Future-task notes` — reminders for work that later tasks must do.
- `### Tooling/process` — environment, toolchain, or workflow learnings.

Item markers describe the work in the final report before merge: `[open]`
not yet addressed, `[acted]` already handled in the PR (with a one-line
note in the report), and `[needs-decision]` requires an owner decision.
They are historical labels and are never changed after the report is
merged.
