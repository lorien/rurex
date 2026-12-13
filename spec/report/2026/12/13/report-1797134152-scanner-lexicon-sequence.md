## Report on task: Scanner requires a list lexicon instead of any sequence (issue 52)

### Done

- `Scanner::new` (`src/regex.rs`) takes `&Bound<PyAny>` instead of
  `&Bound<PyList>` and iterates it (`try_iter`), so a tuple, a list
  subclass or any other iterable is accepted, as `re.Scanner` accepts
  any sequence (it only indexes the stored object). Entries are
  collected once, then processed as before.
- New test `test_scanner_lexicon_is_any_sequence` in
  `tests/test_zero_width.py` compares a tuple and a list subclass with
  `re.Scanner`.

### Docs checked

- `spec/docs/api.md:186` ("`lexicon` is a sequence of `(pattern,
  action)` pairs") — still accurate, and now true for a non-list
  sequence; searched with `rg -n "lexicon" spec/docs/api.md`, no claim
  names `list`.
- `make docs-check` passes.

### Future-task notes

- Entry shape (#53: any 2-item pair, not only a tuple) is a separate
  issue; a list pair is still rejected.
- The generator case: `re.Scanner` accepts a generator at construction
  but fails later when it indexes it; rurex now materializes it and
  works. A superset, not tested against `re`.
