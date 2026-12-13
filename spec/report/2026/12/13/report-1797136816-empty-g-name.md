## Report on task: empty \g< name reports 'missing >, unterminated name' instead of 'missing group name' (issue 59)

### Done

- The template parser (`src/template.rs`) now reports `missing group
  name` at position 3 when `\g<` has no name: either nothing after the
  `<` or an immediate `>` (`\g<>`). `\g<a` still reports
  `missing >, unterminated name`, and `\g` still reports `missing <`.
  This matches CPython, which checks the name before looking for `>`.
- The Rust unit test `unterminated_name` and
  `test_sub_template_errors_match_re` (`tests/test_match.py`) cover both
  forms against `re`.

### Docs checked

- `spec/docs/api.md` "Template errors" and the `expand`/`sub` template
  entries — searched with `rg -n "missing group name|unterminated name"
  spec/docs/api.md`: no document enumerates these messages, so nothing
  was stale.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue. (#37 covers malformed names that
  currently raise `IndexError`.)
