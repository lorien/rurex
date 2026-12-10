## Report on task: bytes subclasses are read through their buffer (issue 13)

### Done

- `src/regex.rs:1010` (`extract_hay_impl`): the zero-copy fast path takes
  `cast_exact::<PyBytes>()`, so only an exact `bytes` is borrowed in
  place. A `bytes` subclass instance falls through to the export (a
  one-shot method) or to the copy (an iterator), where `__buffer__` is
  consulted.
- `src/regex.rs:659` (`bytes_like`): the copy goes through
  `memoryview(obj).tobytes()` instead of `builtins.bytes(obj)`. The
  latter returns a `bytes` subclass instance's internal storage and
  ignores an overridden `__buffer__`, which is the one input where the
  storage and the export differ. This is the path `finditer` (snapshot)
  and the abi3 build take.
- `src/match_.rs:220` (`group_value`): exact `bytes` only; a subclass
  takes `bytes_like_slice`, which re-exports per read and clamps to the
  current length, as `re` does.
- `src/regex.rs:2671` (`repl` template) and `src/regex.rs:2883` (a
  callable `repl` return): exact `bytes` only, so a subclass replacement
  is copied through its export.
- `tests/test_buffers.py`: six tests with a `bytes` subclass whose
  `__buffer__` returns other bytes (skipped before 3.12, PEP 688): the
  one-shot surfaces, `finditer`'s snapshot, group reads (values,
  `groupdict`, `m[...]`, re-export per read, clamping), `repl` template
  and callable return, the `BufferError` from resizing during the call,
  and a plain subclass with no override.
- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md` decisions 1, 3, 4
  and 5: exact `bytes` skips the export, a subclass does not; the
  iterator snapshot and the abi3 copy are taken from the export; a
  subclass instance therefore does not release the GIL.
- `spec/docs/api.md:211`: the bytes paragraph states the same rule.
- Review follow-up: the ADR-0031 `Status:` paragraph now records the
  revision date and issue, as `adr_tracking.md` asks for a revised
  record. `api.md` scopes the buffer rule to `Match` reads of the
  haystack and states that a bytes-subclass template passed to `expand`
  still uses internal storage, as `re` does.

### Evidence

Before the change, on `main` (`d28c95e`, Python 3.13.5):

```
re.search(rb"xyz", B(b"abc"))   -> match   rurex -> None
re.search(rb"abc", B(b"abc"))   -> None    rurex -> match
```

with `__buffer__` returning `b"xyz"`. After it, the full matrix matches
`re`: `search`, `match`, `fullmatch`, `findall`, `finditer`, `split`,
`sub`, `Pattern.count`/`split`, `RegexSet.is_match`/`matches`, group
reads, a `repl` template that is a subclass, a callable `repl` returning
one, and `BufferError` when a callable `repl` resizes the exporter's
bytearray. `group()` re-exports per read and clamps to the current length
(`b"Q"` after the export shrinks, `b"xyz"` after it grows), which is what
`re` does.

The abi3 copy path was checked locally: `maturin build --release
--features abi3` installed into a throwaway venv (`var/venv-abi3`) with
`tests/test_buffers.py` gives 31 passed, 1 skipped (the export-held test,
marked `needs_borrow`). The subclass tests pass there, so `memoryview
(obj).tobytes()` reads the export under the stable ABI too.

Suites: `tests/test_buffers.py`, `tests/test_match_bytes_like.py`,
`tests/test_one_shot_bytes_like.py`, `tests/test_match_endpos.py`,
`tests/test_prefilter.py`, `tests/test_str_subclass.py`,
`tests/test_sub_surrogates.py`: 3432 passed, 124 skipped. Plain `bytes`
keeps the zero-copy path; no counter or timing test changed.

### Docs checked

- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md:33` — "An exact
  `bytes` skips the export and is borrowed in place … An instance of a
  `bytes` subclass does not … so it is exported like any other bytes-like
  object" — read against `src/regex.rs:1010` and
  `tests/test_buffers.py:137`.
- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md:52` — the iterator
  snapshot "comes from the export (`memoryview(obj).tobytes()`), not from
  `builtins.bytes`" — read against `src/regex.rs:659` and
  `test_bytes_subclass_finditer_snapshots_its_buffer`.
- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md` decisions 4 and 5 —
  the abi3 copy and the GIL rule — re-read after the subclass case was
  added; the abi3 venv run above covers the first, and no test asserts a
  detached scan for a subclass haystack.
- `spec/docs/api.md:211` — "An exact `bytes` is read in place; an
  instance of a `bytes` subclass is read through its buffer … for the
  haystack, for `repl` and for `Match` reads alike" — read against the
  five call sites and the tests.
- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md:4` — the Status
  annotation — re-read against `spec/skills/adr_tracking.md`; the ADR
  annotation check still reports no findings.
- `spec/docs/api.md:211` — the bytes paragraph — re-read against
  `src/match_.rs:group_value`, `substitute`, and the `re` behavior for a
  bytes-subclass `expand` template; the text now separates haystack
  reads from template reads.
- `spec/docs/conventions.md:11` — wrap at 80; `make docs-check` passes.

### Future-task notes

- [open] A `bytes` subclass instance now takes the buffer path, so a long
  scan over one no longer releases the GIL (ADR-0031 decision 5). If that
  matters, the fast path could test whether the type overrides
  `__buffer__` instead of using `cast_exact`; today a subclass instance is
  the uncommon input and correctness wins.
- [open] A `bytes` subclass whose `__buffer__` raises: a one-shot method
  propagates the exception (ADR-0031 decision 2), while the copy path
  maps it to `TypeError` like `re`. That asymmetry predates this change,
  but a subclass haystack now reaches both paths.
- [open] The abi3 job installs the wheel on 3.10, where PEP 688 does not
  exist, so abi3 plus an overridden `__buffer__` is not in CI; the local
  check above covers 3.13 only.
- [open] `Match.expand` with a subclass template, `escape` and a pattern
  that is a subclass keep reading internal storage, because `re` does
  (verified); they must not be "fixed" to match the haystack rule.

### Tooling/process

- `builtins.bytes(obj)` is not a buffer-protocol conversion for a `bytes`
  subclass: it returns the internal storage. `memoryview(obj).tobytes()`
  is the portable copy that honors `__buffer__`, and it works under the
  abi3 feature where `PyBuffer` is unavailable.
- `tests/support.py:borrows_bytes_like()` distinguishes the two builds;
  the export-held test is `needs_borrow`, like the existing PEP 688 tests
  in `tests/test_one_shot_bytes_like.py`.
