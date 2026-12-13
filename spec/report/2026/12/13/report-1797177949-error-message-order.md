## Report on task: Multi-line error messages put (line, column) before the position (issue 51)

### Done

- `error::make_error` (`src/error.rs`) now appends the suffix after the
  position, `"{msg} at position {pos} (line L, column C)"`, as CPython
  does, instead of inserting it before `at position`. This covers both
  `rurex.error` from compilation and from template parsing.
- New test `test_multiline_error_puts_line_column_after_the_position` in
  `tests/test_error_parity.py` compares the full message and the
  `lineno`/`colno` attributes with `re` for three pattern errors and one
  template error.

### Docs checked

- `spec/docs/api.md` "Errors" section (the attributes `msg`, `pattern`,
  `pos`, `lineno`, `colno`) — searched with `rg -n "line .*column|lineno"
  spec/docs`: the document describes the attributes, not the message
  order, so nothing was stale.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
