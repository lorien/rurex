## Report on task: Match.start/end/span accept a group= keyword that re rejects (issue 81)

### Done

- `Match.start`, `end` and `span` (`src/match_.rs`) are now
  positional-only: `#[pyo3(signature = (group = GroupArg::Omitted, /),
  text_signature = "(group=0, /)")]`. `m.start(group=1)` raises
  `TypeError`, as `re` does, while `m.start(1)` still works and
  `inspect.signature` renders `(group=0, /)`.
- The test from #45 that asserted the keyword form now asserts the
  `TypeError` for all three methods.

### Docs checked

- `spec/docs/api.md:298` ("`start(group=0)`, `end(group=0)`,
  `span(group=0)`") — describes the argument, not a keyword; no claim
  about keyword acceptance exists, so it stays. Searched with
  `rg -n "group=" spec/docs README.md`: no hit.
- `make docs-check` passes.

### Future-task notes

- The raised message is PyO3's ("got some positional-only arguments
  passed as keyword arguments: 'group'"), not `re`'s ("takes no keyword
  arguments"). Same exception type; matching the wording would need
  manual argument parsing.
- `Match.group` (already `*args`) still words its rejection as
  `Match.group() got an unexpected keyword argument 'group'` where `re`
  says `group() takes no keyword arguments`; same type, different text.
