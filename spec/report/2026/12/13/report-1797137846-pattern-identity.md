## Report on task: Pattern.pattern returns a fresh plain str/bytes instead of the object passed in (issue 54)

### Done

- `Regex` (`src/regex.rs`) keeps the object passed to `compile` (a new
  `pattern_obj: Py<PyAny>` field, set in `build_unwarned`), and the
  `.pattern` getter returns it instead of building a new `str`/`bytes`
  from the stored text. `p.pattern is p.pattern` is now true, and
  `rurex.compile(Sub("a")).pattern is s` holds, as in `re`.
- The module cache key (`src/lib.rs`) now carries the pattern kind
  (exact `str`, `str` subclass, exact `bytes`, `bytes` subclass) instead
  of only str-vs-bytes, matching ADR-0006's "(pattern type, pattern
  text, flags)". A `str` subclass therefore never receives the entry
  compiled from an exact `str`, so `.pattern` stays the object passed
  in through the module functions too, as in `re`. `CacheKey` is
  `(u8, Vec<u8>, u32)` and `LastHit::stage` takes the kind.
- New test `test_pattern_attribute_keeps_the_object_and_cache_keys_on_type`
  in `tests/test_modulefuncs.py` compares all of this with `re`.

### Docs checked

- `spec/docs/api.md:80` ("`Pattern.pattern`
  still returns the text you passed") and the cache paragraph
  ("keyed by pattern type, text, and flags") — both are now literally
  true; searched with `rg -n "pattern type|text you passed" spec/docs`.
- `spec/docs/adr/0006-module-functions-and-cache.md` describes the same
  key; it is an accepted record and the implementation now matches it,
  so no edit.
- `make docs-check` passes.

### Future-task notes

- Two equal subclass instances of the same type still share one cache
  entry, so the second gets the first's object back; `re` behaves the
  same way (its key is the type, not the identity).
