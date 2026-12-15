## Report on task: Unknown escapes report 'unrecognized escape sequence' instead of re's 'bad escape \X' (issue 87)

### Done

- `error::cppythonize_ast` (`src/error.rs`) maps the engine's
  `EscapeUnrecognized` to CPython's `bad escape \X`, quoting the escape
  as written at the backslash's offset: `\q`, `a\q`, `[\q]`, `\e`, `\E`
  and the rest of the issue's list, for `str` and `bytes` patterns.
- New test `test_unknown_escapes_report_bad_escape_like_re` in
  `tests/test_error_parity.py` compares message, `pos` and `pattern`
  with `re` for sixteen patterns.

### Docs checked

- `spec/docs/api.md` "Template errors" and "Semantic differences from
  `re`" — searched with `rg -n "bad escape|escape sequence" spec/docs`:
  no document stated the old wording, so nothing was stale.
- `make docs-check` passes.

### Future-task notes

- `[open]` `\é` (a backslash before a non-ASCII character) is a literal
  in `re` and is rejected here as `bad escape \é`; the engine treats
  every unknown escape as an error. Not part of this issue's list.
- `[open]` With a leading inline flag the position is in the adjusted
  text (`(?i)\q` reports 0, `re` 4), the known shift defect recorded in
  `spec/docs/architecture.md` (issue 58's class).
- `\p` and other end-of-pattern escapes are issue 85.
