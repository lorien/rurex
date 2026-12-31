## Report on task: Release Python objects outside rurex locks and borrows

### Done

- Added `tests/test_reentrant_release.py`. Each case runs in its own process
  with a timeout, and checks what the reentrant call in `__del__` answered.
- Before the fix, all seven cases failed on CPython 3.14.2 with the GIL and on
  the free-threaded build:
  - `scanner-match`, `eviction`, `purge` and `replaced-entry` timed out. A
    `faulthandler` dump showed each hung inside `__del__`.
  - `last-hit-after-shared-hit` and `last-hit-after-compile` got
    `PanicException('RefCell already borrowed')`.
  - `replaced-entry-eviction-order` failed: the entry that must leave the
    cache stayed.
- `Scanner.scan`, `cached_compile` and `purge` now move the old value out,
  end the guard, and then drop it.
- A replaced module cache entry is no longer added to the eviction order a
  second time. A warning hook that calls the same pattern during its compile
  reaches this case.
- `make check`, `python -c "import rurex"` and the `tests/` suite on the
  free-threaded release build passed.

### Docs checked

- `spec/docs/architecture.md:432` — the release rule and its three sites —
  read `src/lib.rs:cached_compile`, `src/lib.rs:purge`,
  `src/regex.rs:Scanner::scan` and `src/utf8.rs:remember_another`.
- `spec/docs/api.md:45` — `purge()` invalidates the front cache and keeps its
  handle — read `src/lib.rs:purge`; the `last-hit-*` cases assert that
  `__del__` has not run after `purge()` and runs at the next call.
- `spec/docs/api.md:42` — at most 512 entries with FIFO eviction — read
  `src/lib.rs:cached_compile`; the `eviction` and
  `replaced-entry-eviction-order` cases.
- `spec/docs/api.md:206` — `scanner.match` holds the last callable match —
  read `src/regex.rs:Scanner::scan`; the `scanner-match` case.

- `spec/docs/api.md:47` — a handle kept past `purge()` is queued for release
  when its thread exits — read `register_decref` in PyO3 0.30.1.
- `spec/docs/architecture.md:223` — "No Python code runs under the borrow"
  was false after a refill, and is narrowed — read
  `src/regex.rs:ScanCursor::fill` and `SuspendAttach` in PyO3 0.30.1.

### Future-task notes

- [open] A `finditer` or `scanner` refill releases the GIL while the object is
  mutably borrowed (`src/regex.rs:ScanCursor::fill`). PyO3 runs its deferred
  releases when the thread attaches again. A `__del__` that runs there and
  pulls from the same object finds it borrowed. By reading
  `borrow_scan_wait`, it then waits without end with the GIL, and raises
  `ValueError` without it. This was not reproduced.
