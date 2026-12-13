## Report on task: An empty RegexSet raises UnicodeEncodeError on a stand-in-collision haystack (issue 90)

### Done

- `RegexSet.is_match` and `RegexSet.matches` (`src/regexset.rs`) return
  `False` / `[]` before reading the haystack when the set holds no
  pattern (a new private `RegexSet::is_empty` checks the inner set's
  length). A surrogate-plus-stand-in haystack, which cannot be
  transcoded, is no longer touched by a set that has nothing to match.
- New test `test_empty_set_matches_nothing_on_a_stand_in_collision_haystack`
  in `tests/test_regexset.py`.

### Docs checked

- `spec/docs/api.md:271` ("An empty pattern list is allowed and never
  matches") and `:277` ("Text arguments follow the same mode-mismatch
  `TypeError`s as `Pattern`") — both hold: the empty set answers before
  the haystack is read, but after `extract_hay` validates it. Searched
  with `rg -n "empty" spec/docs/api.md`; no claim needed an edit.
- `make docs-check` passes.

### Future-task notes

- The related note in the issue stays as is: `compile_set(["zzz"]).is_match(h)`
  still raises on this haystack because the set path has no first-byte
  prefilter short-circuit (the single-pattern path returns `None`), which
  the issue calls arguably by design.
