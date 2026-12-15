## Report on task: Incomplete class escapes report 'incomplete escape \x' regardless of the escape (issue 89)

### Done

- `error::cppythonize_ast` (`src/error.rs`) now quotes the escape as
  written: `[\x1]` is `incomplete escape \x1`, `[\u12]` is
  `incomplete escape \u12`, `[\U1234567]` is `incomplete escape
  \U1234567`, and `[\xzz]` stays `\x` (CPython stops at the first
  non-hex character). A complete but invalid code point is `bad escape`
  instead: `\U00110000` and `[\UaBaBaBaB]` match `re`. The `escape_written`
  helper builds the text and `escape_start` finds the backslash.
- Bytes patterns differ, as in `re`: only `\x` is a hex escape there, so
  `b"[\u12]"` reports `bad escape \u` at the backslash. The mapping now
  takes the mode (`cppythonize_ast` gained a `bytes_mode` argument from
  `validate_pattern`, `src/regex.rs`).
- New test `test_incomplete_hex_escape_quotes_the_escape_written` in
  `tests/test_error_parity.py` compares message, `msg`, `pos` and
  `pattern` with `re` for fifteen patterns (nested class included), pins
  the invalid-code-point and mixed-case messages against the 3.13
  wording (before 3.13 the stdlib leaks an `OverflowError` there, so the
  live comparison is gated), and pins the surrogate message rurex gives
  for a pattern `re` accepts.

### Docs checked

- `spec/docs/api.md:309` (a "Template errors" example, `bad escape
  \q`) and `spec/docs/adr/0040-stacked-quantifier-scan.md:114,171`
  (a still-correct `\x[a]**` example) — the only hits of
  `rg -n "incomplete escape|bad escape" spec/docs`; both remain true,
  so no edit.
- `make docs-check` passes.

### Future-task notes

- `[open]` Incomplete escapes at the *end* of a pattern (`\x1`, `\u12`,
  `\p`) still report `bad escape (end of pattern)` at the end offset;
  that is issue 85.
- `[open]` A surrogate escape (`\uD800`) compiles in `re` and is
  rejected here as `bad escape \uD800`: the documented pattern-side
  divergence (api.md), now with a truthful message.
