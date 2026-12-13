## Report on task: Match.start/end/span(None) return group 0 instead of raising IndexError (issue 45)

### Done

- `Match.start`, `end` and `span` (`src/match_.rs`) now tell an omitted
  argument from an explicit `None`: the parameter is a new `GroupArg`
  (`Omitted` or `Given(object)`), whose `#[pyo3(signature)]` default is
  `Omitted`. Omitted still means group 0; `None` goes through
  `Match::resolve`, which raises `IndexError: no such group` as `re`
  does. The keyword form (`start(group=None)`) behaves the same until
  #81 makes it positional-only.
- New test
  `test_start_end_span_omitted_is_group_0_but_none_is_index_error` in
  `tests/test_match.py` compares the omitted form with `re`, asserts the
  `IndexError` for `None`, and keeps `start(1)`/`span(1)` working.

### Docs checked

- `spec/docs/api.md:298` ("`start(group=0)`, `end(group=0)`,
  `span(group=0)`") — still accurate: an omitted argument is group 0.
  Searched with `rg -n "start\(group|end\(group|span\(group" spec/docs
  README.md`: one hit, unchanged.
- No document claims `None` is accepted.

### Future-task notes

- [open] The issue's related note stays open: `Pattern.search(s, 0,
  endpos=None)` is accepted by rurex while `re` raises `TypeError`.
  Fixing it needs the same omitted-vs-`None` distinction on every
  `endpos` parameter (a sentinel type), which is wider than this issue.
  api.md documents `endpos=None` as the default, but not this
  divergence from `re`.
