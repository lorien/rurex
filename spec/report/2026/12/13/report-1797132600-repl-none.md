## Report on task: A callable repl returning None raises TypeError instead of an empty replacement (issue 48)

### Done

- A callable `repl` that returns `None` now contributes nothing, as in
  `re` (whose pieces are joined): both callable paths of `substitute`
  (`src/regex.rs`, text and bytes) skip the piece when the result is
  `None`, instead of raising `TypeError: expected str/bytes instance,
  NoneType found`.
- New test `test_sub_callable_returning_none_drops_the_piece_like_re` in
  `tests/test_match.py` compares `sub` and `subn` with `re` for `str`
  and `bytes`, including a repl that returns `None` only for some
  matches.

### Docs checked

- `spec/docs/api.md` "Template errors" and the `sub`/`subn` description
  — searched with `rg -n "callable|repl" spec/docs/api.md`: nothing
  claims a `None` return is rejected, so no document was stale.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
