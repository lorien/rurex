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
  remaining limit: the engine's capture-name characters are narrower
  than `str.isidentifier()`, so a name with a combining mark, ZWNJ or
  ZWJ is still rejected.

### Docs checked

- `spec/docs/api.md:364-367` (new bullet) and
  `spec/docs/architecture.md:35` ("group names are checked against
  `re`'s rules") — the latter is true for what the engine can express;
  the new bullet states the narrower engine character set. Searched with
  `rg -n "group name" spec/docs`.
- `make docs-check` passes.

### Future-task notes

- `[open]` Names holding XID_Continue characters that Rust does not call
  alphanumeric (combining marks, ZWNJ/ZWJ, U+00B7) are rejected by the
  engine; accepting them would need the engine's capture names rewritten
  and mapped back (the `names` table, `groupindex`, `Match.group(name)`
  and template `\g<name>` all read it). A compile-path design change.
- `[open]` `src/error.rs`'s own `is_identifier` (for `(?P=name)`
  references) still uses the old `is_alphabetic` approximation;
  `(?P=a²)` says `unknown group name` where `re` says `bad character in
  group name`.
- `[open]` `conditional_check`'s `is_python_identifier` has the same
  approximation for `(?(name)...)`.
