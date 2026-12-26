# Session Reports

Based on result of a working session, compile a list of suggestions about
how to change project environment, spec, tools, etc to help you build
things more effectively. Save this suggestions into new file in
`spec/report/<year>/<month>/<day>/` directory.

A report is written only when a task's work is complete and committed. It
documents the work and the suggestions directly. Blocked or unfinished
work does not produce a report.

Reports are immutable snapshots: once committed, a report records the work
as it stood at that commit and must not be edited afterwards. Later fixes,
status changes, and follow-up work belong in new reports or GitHub issues,
not in an old report. Do not update old report files or their markers.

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

Item markers: `[open]` not yet addressed, `[acted]` already handled
(append a one-line note), `[needs-decision]` requires an owner decision.
In a report they record only the state at the time the report is written;
they are historical notes and are never changed by later work.
