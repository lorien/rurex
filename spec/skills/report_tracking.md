# Report Tracking

Based on result of a working session, compile a list of suggestions about
how to change project environment, spec, tools, etc to help you build
things more effectively. Save this suggestions into new file in
`spec/report/<year>/<month>/<day>/` directory.

A report is written only when a task's work is complete and committed. It
documents the work and the suggestions directly. Blocked or unfinished
work does not produce a report.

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
- `### Spec/ADR amendments` — spec/doc/ADR changes suggested.
- `### Future-task notes` — reminders for work that later tasks must do.
- `### Tooling/process` — environment, toolchain, or workflow learnings.

Item markers: `[open]` not yet addressed, `[acted]` already handled
(append a one-line note), `[needs-decision]` requires an owner decision.

Resolving an item is part of the resolving task, not a follow-up: when
work addresses an `[open]` item or an owner decision settles a
`[needs-decision]` item, update the source report's marker to `[acted]`
(append a one-line note naming the resolution) in the **same commit**
as the resolving work. Reports and GitHub issues are both trackers: a
marker is one place a status lives and an issue is another, so the grep
below covers the report side only. Resolving a task's own report is not
enough — the originating report must be marked too. This is mandatory and
is verified before the final commit (see `work.md`): the set reported by
`rg -n '\[open\]|\[needs-decision\]' spec/report/` must contain only
items that are genuinely still open or undecided, and is non-empty while
any item is (plain `grep` reads `|` as a literal, so it matches nothing).

There is no roll-up file: the set of still-open items is derived from the
reports themselves, e.g.
`rg -n '\[open\]|\[needs-decision\]' spec/report/`.

Traceability: markers carry no commit hashes. The resolution commit of an
item is found via `git blame` on the marker line, or `git log -S
"<marker phrase>" -- <report>` (pickaxe) for the commit that changed an
item's text.