## Report on task: Match.regs returns a list instead of a tuple (issue 36)

### Done

- `Match.regs` (`src/match_.rs`) now returns a `tuple` of
  `(start, end)` pairs instead of a `list`, as `re.Match.regs` does:
  the getter builds a `PyTuple` (`PyTuple::new`) from the span table
  instead of returning a `Vec`.
- New test `test_regs_is_a_tuple_of_pairs_like_re` in
  `tests/test_match.py`: equality with `re`'s value, the container and
  element types, and hashability.
- `spec/docs/api.md` "Match objects" now says `regs` is a tuple.

### Docs checked

- `spec/docs/api.md:289` — the `regs` description in the Match
  attribute list; it stated the pairs but not the container, now it
  says "a tuple of `(start, end)` per group". Searched with
  `rg -n "regs" spec/docs README.md`: the only other hit is
  `spec/docs/adr/0009-scanner-and-conformance-suite.md:54`, a historical
  record of a parity item, untouched.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
