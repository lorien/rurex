## Report on task: Bytes patterns accept non-ASCII group names that re rejects (issue 64)

### Done

- `flags::group_name_check` (`src/flags.rs`) now takes the pattern mode:
  for a bytes pattern a group name must be a bytes identifier, which is
  ASCII-only (first byte an ASCII letter or `_`, the rest ASCII
  alphanumerics or `_`), so `(?P<é>a)` is rejected as `re` rejects it.
  A str pattern keeps the Unicode rule it had (issue 65 changes it).
- The error text now shows the name CPython shows: a bytes name is
  rendered as its bytes (`'\xc3\xa9'`) and the quote is chosen like
  Python's `repr` (`"a'"` for a name holding a single quote), for bytes
  and str patterns alike.
- `Regex::build_unwarned` passes `bytes_mode` to the check.
- New test `test_bytes_group_names_are_ascii_identifiers_like_re` in
  `tests/test_error_parity.py` compares the exact messages with `re`
  for five bytes patterns and keeps the str non-ASCII case working.

### Docs checked

- `spec/docs/api.md` group-name paragraphs and
  `spec/docs/architecture.md:35` ("group names are checked against
  `re`'s rules") — searched with
  `rg -n "group name|groupindex" spec/docs`: api.md does not state the
  identifier rule; architecture.md's claim stays true (now for bytes too),
  so neither needed an edit.
- `make docs-check` passes.

### Future-task notes

- `[open]` `compile_set` skips `group_name_check`, so names the engine
  accepts but `re` rejects still compile there
  (`rurex.compile_set([b"(?P<\xc3\xa9>a)"])`, `'(?P<a.>a)'`); a
  name the engine itself rejects (`(?P<1a>a)`) already fails. This is a
  pre-existing gap wider than issue 64, not covered by its fix.
