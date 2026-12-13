## Report on task: FindIter::step doc comment claims a per-step GIL release (issue 69)

### Done

- Corrected the `FindIter::step` doc comment (`src/regex.rs`): a step
  scans with the GIL held, because `per_step` runs the closure directly
  on every build and a step normally ends just past the previous match,
  so the handoff could not be paid back. Whole-window scans (`search`,
  `fullmatch`, `findall`) still release it through `maybe_detach`.
- The claim was the last place stating the per-step release;
  `spec/docs/api.md:136` was already corrected by #67 and now agrees
  with the code, so no document changed.
- Marked the matching `[open]` item in
  `spec/report/2026/12/11/report-1796951003-pr9-followups.md` as
  `[acted]`, with a one-line note naming the resolution.

### Docs checked

- `spec/docs/api.md:136` — "each step scans with the GIL held
  (`per_step` ...)" — read against `per_step` (`src/regex.rs:382`) and
  `FindIter::step`; still true, no edit.
- `src/regex.rs:3188` (the comment itself) — searched with
  `rg -n "releasing the GIL" src spec/docs`: the remaining hits are
  `src/regex.rs:351` (`maybe_detach`'s doc), `src/utf8.rs:1253`,
  `spec/docs/index.md:141` and
  `spec/docs/adr/0032-str-subclass-same-path.md:151` (transcoding and
  whole-window scans), all correct.

### Future-task notes

- No open item remains for this issue.
