## Report on task: compile says a str pattern is not str when it contains a lone surrogate (issue 55)

### Done

- `Regex::build_unwarned` (`src/regex.rs`) now recognizes a `str` pattern
  first and reports `invalid str pattern` when it is not valid UTF-8 (a
  lone surrogate), instead of falling through to
  `pattern must be str or bytes, not <class 'str'>`. This is the message
  the module-level path (`rurex.search`) already gave, so `compile`,
  `Pattern(...)` and the module functions now agree.
- The bytes branch is unchanged (`extract::<&[u8]>`), and a non-str,
  non-bytes pattern keeps the type message.
- New test `test_surrogate_pattern_reports_invalid_str_pattern` in
  `tests/test_compile.py`.

### Docs checked

- `spec/docs/api.md` (the paragraph saying a pattern containing a
  surrogate is rejected at compile time) — searched with
  `rg -n "surrogate" spec/docs/api.md`: the rejection is documented, the
  message is not, so nothing was stale.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
