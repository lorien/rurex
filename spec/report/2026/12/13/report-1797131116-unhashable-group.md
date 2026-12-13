## Report on task: Unhashable group argument raises IndexError instead of re's TypeError (issue 80)

### Done

- `Match::resolve` (`src/match_.rs`) now performs an empty-dict lookup on
  a group argument that is neither an int nor a `str` before reporting
  `IndexError: no such group` — but only when the pattern has named
  groups, because `re` resolves such an argument in `groupindex`, a
  dict, only then. An unhashable one (`{}`, `[]`, `bytearray`) leaks
  CPython's own `TypeError` from that lookup, worded by the running
  interpreter exactly as `re`'s is (3.14 prefixes it with
  "cannot use ... as a dict key"). A hashable unknown one (`b"w"`,
  `1.5`, `(1,)`) still gives `IndexError`, and without named groups the
  argument is never hashed.
- New test `test_unhashable_group_argument_raises_type_error_like_re` in
  `tests/test_match.py` covers `group`, `start`, `end`, `span` and
  `m[...]` for three unhashable values, compares the exact message with
  `re` for each accessor, pins the hashable-unknown case as
  `IndexError`, and checks an unnamed pattern stays `IndexError`.

### Docs checked

- `spec/docs/api.md` "Match objects" (`group(*groups)`,
  `__getitem__(n)`, `start/end/span(group=0)`) — it describes accepted
  arguments and does not claim a hashable requirement; the change only
  aligns the error type with `re`. Searched with
  `rg -n "unhashable|no such group" spec/docs README.md`: no claim to
  update.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
