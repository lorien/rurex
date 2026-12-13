## Report on task: The report-marker reconciliation grep matches nothing under GNU grep (issue 74)

### Done

- Replaced the prescribed reconciliation command in
  `spec/skills/report_tracking.md` (two places) and
  `spec/skills/work.md`:
  `grep -rn "\[open\]|\[needs-decision\]" spec/report/` becomes
  `rg -n '\[open\]|\[needs-decision\]' spec/report/`.
- `report_tracking.md` now also says the output is non-empty while any
  item is open, and why: plain `grep` reads `|` as a literal in a basic
  regex, so the old command silently searched for the single string
  `[open]|[needs-decision]` and exited 1.
- Verified: `rg -n '\[open\]|\[needs-decision\]' spec/report/ | wc -l`
  prints 256 on `main` and 257 on this branch (the extra hit is this
  report quoting the command), while the old command matches nothing.
- Marked the matching `[open]` item in
  `spec/report/2026/12/11/report-1796984902-empty-lexicon-scanner.md`
  as `[acted]`, with a one-line note naming the resolution.

### Docs checked

- `spec/skills/report_tracking.md:43,48` and `spec/skills/work.md:21` —
  the reconciliation command — searched with
  `rg -n -F 'grep -rn "\[open\]' spec/skills spec/docs`, no occurrence of
  the old command left.
- `make docs-check` passes (wrap at 80, links, ADR index, counts).

### Future-task notes

- No open item remains for this issue.
