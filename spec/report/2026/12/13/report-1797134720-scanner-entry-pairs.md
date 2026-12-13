## Report on task: Scanner lexicon entries must be tuples; re unpacks any pair (issue 53)

### Done

- `Scanner::new` (`src/regex.rs`) no longer extracts each entry as a
  Rust tuple: it iterates the entry and takes its two items, as `re`
  does with `phrase, action = item`. A list pair, a 2-item generator or
  any other pair works.
- The entry is read lazily, at most three items, exactly like CPython's
  unpack: an unbounded iterator raises `too many values` instead of
  hanging, and an exception raised by the entry's iterator propagates
  unchanged (it is not turned into the generic TypeError).
- A wrong-length entry raises CPython's unpack errors
  (`ValueError: not enough values to unpack (expected 2, got N)` /
  `too many values to unpack (expected 2)`).
- New tests in `tests/test_zero_width.py`:
  `test_scanner_lexicon_entries_unpack_like_re` compares list-pair
  lexicons with `re` and checks the `ValueError` for one- and
  three-item entries; `test_scanner_entry_errors_are_not_masked` checks
  the unbounded iterator and a raising iterator against `re`.

### Docs checked

- `spec/docs/api.md:188` ("`lexicon` is a sequence of `(pattern,
  action)` pairs") — still accurate; a pair now means anything
  unpackable, as in `re`. Searched with `rg -n "lexicon" spec/docs/api.md`:
  no document says "tuple".
- `make docs-check` passes.

### Future-task notes

- Deliberate superset: rurex materializes an entry, so a 2-item
  generator or a 2-key dict is accepted; `re` keeps the lexicon object
  and fails at scan time (`'generator' object is not subscriptable`,
  `KeyError: 1`). The same superset is recorded in
  `report-1797134152-scanner-lexicon-sequence.md`.
- A non-`str` phrase is rejected with rurex's TypeError; `re` builds the
  compound pattern with `"(%s)" % phrase`, which accepts a bytes phrase
  (as the text `b'a'`) and raises for an int.
