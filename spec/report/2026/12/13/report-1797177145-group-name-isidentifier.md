## Report on task: Group-name validation disagrees with str.isidentifier() and re (issue 65)

### Done

- `flags::group_name_check` (`src/flags.rs`) now takes `Python` and
  decides a str pattern's name with exactly `str.isidentifier()` from
  the running interpreter (a new `is_identifier` helper) instead of
  `is_alphabetic`/`is_alphanumeric`. Names `re` rejects are now
  rejected: `a²`, `a½`, `ͅa`, and the message for a str pattern is
  CPython's `repr` of the name, so control characters are escaped
  (`'a\tb'`) as `re` shows them.
- The bytes rule from issue 64 is unchanged.
- New test `test_group_names_follow_isidentifier_like_re` in
  `tests/test_error_parity.py` compares the reject cases with `re`.
- `spec/docs/api.md` "Semantic differences from `re`" now records the
  remaining limit: the engine's capture names are ASCII, so a non-ASCII
  identifier name that `re` accepts (`(?P<á>a)`) is still rejected.

### Docs checked

- `spec/docs/api.md:362-366` (new bullet) and
  `spec/docs/architecture.md:35` ("group names are checked against
  `re`'s rules") — the latter is true for what the engine can express;
  the new bullet states the ASCII limit. Searched with
  `rg -n "group name" spec/docs`.
- `make docs-check` passes.

### Future-task notes

- `[open]` Accepting non-ASCII group names that `re` accepts needs the
  engine's capture names to be rewritten to ASCII placeholders of the
  same byte length and mapped back (the `names` table, `groupindex`,
  `Match.group(name)` and template `\g<name>` all read it). That is a
  compile-path design change, tracked in a new issue.
- `conditional_check`'s `is_python_identifier` still uses the old
  `is_alphabetic` approximation for `(?(name)...)`.
