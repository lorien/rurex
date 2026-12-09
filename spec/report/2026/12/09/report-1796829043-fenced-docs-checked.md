## Report on task: Strip tilde fenced code in the Docs checked gate

### Done

- Replaced the backtick-only `FENCED_CODE` regex in `tools/check_docs.py`
  with `without_fenced_code`, which reuses `fence_opener` and
  `fence_closes`. The gate and the ADR annotation check now strip both
  backtick and tilde fences, including longer fences and info strings,
  with the same rules the wrap check uses.
- Parametrized `test_report_findings_ignores_a_heading_inside_a_fence`
  over ``` and ~~~, so a `Docs checked` heading inside either kind of
  fence stays an example rather than satisfying the section check.
- Targeted `tests/test_check_docs.py`: 40 passed. Full final checks passed
  (Rust unit tests 77, Python suite 8835 passed with counters and 8706 on
  the plain release build, conformance suites, and both docs targets).

### Docs checked

- `tools/check_docs.py:142` — a fenced heading is an example, not the
  `Docs checked` section — re-read against `FENCE`, `fence_opener` and
  `fence_closes`; verified by the parametrized test and by calling
  `without_fenced_code` on a tilde-fenced heading.
- `tests/test_check_docs.py:301` — tilde fences are ignored by the gate —
  run with `pytest tests/test_check_docs.py -q` (40 passed).
- `tools/check_docs.py` module docstring — "Fences follow CommonMark" —
  unchanged; the helper now uses the same fence rules for this check too.
  Verified by reading the helper and the two call sites.

### Spec/ADR amendments

- No new ADR: this fixes a parser edge in an existing check, not a design
  decision. No topical document changed; the rule that a fenced heading
  is not the section is already stated in `report_tracking.md` and
  `doc_sync.md`.

### Future-task notes

- The open items in `report-1796825873-doc-sync-checks.md` remain: claim
  rules are not mechanized, the report gate only fires on a pull request,
  and reports keep their 48 long archived lines. None is resolved by this
  fix.

### Tooling/process

- Reusing the checker's existing fence parser avoids a second place where
  fence rules can drift. A regex-only fix for ~~~ would have left longer
  fences and info strings as the next edge case.
