## Report on task: min repeat greater than max repeat reports the engine's message and position (issue 84)

### Done

- `error::cppythonize_ast` (`src/error.rs`) now maps the engine's
  `RepetitionCountInvalid` to CPython's `min repeat greater than max
  repeat` at the offset just past the `{` (the engine's span starts at
  the brace), and a `{m,n}` with `m > n` that starts a pattern (no
  operand, `RepetitionMissing`) reports the range error first, as
  CPython does, through a small `invalid_counted_repeat` helper.
- New test `test_min_repeat_greater_than_max_repeat_matches_re` in
  `tests/test_error_parity.py` compares message, `pos`, `lineno` and
  `colno` with `re` for ten patterns (`str` and `bytes`).

### Docs checked

- `spec/docs/api.md` "Errors" and the repeat notes in
  "Semantic differences from `re`" — searched with
  `rg -n "min repeat|multiple repeat" spec/docs`: ADR-0040's stacking
  note is about a different ordering and stays true; no document stated
  the old wording.
- `make docs-check` passes.

### Future-task notes

- `[open]` `a{2, 1}` (and `a{2 ,1}`, `a{ 2,1}`): `re` treats a spaced
  brace as literal text and compiles, while the engine reads a counted
  repeat and rejects it. Same class as issue 39 (a stray `{` re treats
  as a literal).
- `[open]` `a{2,1}{3}`: `re` reports min/max first, rurex `multiple
  repeat`, because the stacked-quantifier scan runs before the engine
  (documented in ADR-0040).
