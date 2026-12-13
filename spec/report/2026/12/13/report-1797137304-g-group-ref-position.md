## Report on task: invalid group reference for \g<N> reports position 1 instead of re's 3 (issue 49)

### Done

- The `group` closure in the template parser (`src/template.rs`) now
  takes the position to report instead of adding one itself. A
  `\g<N>` reference passes the first character inside `<` (`i + 3`),
  matching CPython; a plain `\N` reference passes the digit
  (`escape_pos + 1`), which was already right. `\g<9>` reports position
  3, `x\g<9>` position 4, and `\2` position 1.
- The Rust unit test `invalid_references` asserts the positions, and
  `test_sub_template_errors_match_re` (`tests/test_match.py`) covers
  `\g<9>` and `x\g<9>`.

### Docs checked

- `spec/docs/api.md:310` ("Template errors": messages mirror `re`,
  with `invalid group reference 1 at position 1` as an example) — the
  example is a plain `\1` reference, whose position did not change;
  searched with `rg -n "invalid group reference" spec/docs`: one hit,
  still accurate.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
