## Report on task: Incomplete class escapes report 'incomplete escape \x' regardless of the escape (issue 89)

### Done

- `error::cppythonize_ast` (`src/error.rs`) now quotes the escape as
  written for an incomplete hex escape: `[\x1]` is `incomplete escape
  \x1`, `[\u12]` is `incomplete escape \u12`, `[\U1234567]` is
  `incomplete escape \U1234567`, and `[\xzz]` stays `\x` (CPython stops
  at the first non-hex character). A new `incomplete_escape` helper
  builds it from the backslash, and `escape_start` finds that backslash.
- Bytes patterns differ, as in `re`: only `\x` is a hex escape there, so
  `b"[\u12]"` reports `bad escape \u` at the backslash. The mapping now
  takes the mode (`cppythonize_ast` gained a `bytes_mode` argument from
  `Regex::build`'s error path).
- New test `test_incomplete_hex_escape_quotes_the_escape_written` in
  `tests/test_error_parity.py` compares with `re` for fourteen patterns.

### Docs checked

- `spec/docs/api.md` "Errors" and "Semantic differences from `re`" —
  searched with `rg -n "incomplete escape|bad escape" spec/docs`: no
  document quotes these messages, so nothing was stale.
- `make docs-check` passes.

### Future-task notes

- `[open]` Incomplete escapes at the *end* of a pattern (`\x1`, `\u12`,
  `\p`) still report `bad escape (end of pattern)` at the end offset;
  that is issue 85, the next item in this batch.
