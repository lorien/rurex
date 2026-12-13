## Report on task: Scanner lexicon entries must be tuples; re unpacks any pair (issue 53)

### Done

- `Scanner::new` (`src/regex.rs`) no longer extracts each entry as a
  Rust tuple: it iterates the entry and takes its two items, as `re`
  does with `phrase, action = item`. A list pair, a 2-item generator or
  any other pair works.
- A wrong-length entry raises CPython's unpack errors
  (`ValueError: not enough values to unpack (expected 2, got N)` /
  `too many values to unpack (expected 2)`) instead of the generic
  TypeError.
- New test `test_scanner_lexicon_entries_unpack_like_re` in
  `tests/test_zero_width.py` compares list-pair lexicons with `re` and
  checks the `ValueError` for one- and three-item entries.

### Docs checked

- `spec/docs/api.md:188` ("`lexicon` is a sequence of `(pattern,
  action)` pairs") — still accurate; a pair now means anything
  unpackable, as in `re`. Searched with `rg -n "lexicon" spec/docs/api.md`:
  no document says "tuple".
- `make docs-check` passes.

### Future-task notes

- Remaining differences from `re` for malformed entries: a non-iterable
  entry gives rurex's TypeError ("lexicon must be a sequence of
  (pattern, action) pairs") where `re` says "cannot unpack non-iterable
  X object", and a non-`str` phrase is rejected where `re` formats it
  with `%s`. Neither is covered by this issue.
