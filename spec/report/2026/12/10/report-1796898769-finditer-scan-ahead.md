## Report on task: `finditer` GIL statement and scan-ahead

### Task (archived from .scratch/issues/19-finditer-gil-release.md)

**What to build:** `spec/docs/api.md:119` says that `finditer` releases the GIL around each scan step. This is not true. `per_step` in `src/regex.rs` holds the GIL for each step, as `architecture.md:80` says. Only the single-window scans (`search`, `count` and the others) detach. Correct `api.md`. Then decide whether `finditer` must release the GIL while it scans, and how often.

**Evidence:** with the `counters` build, `finditer` over a 400 KB `bytes` haystack gave `detached == 0` across 200,000 matches. `count` over the same data gave `detached == 1`.

**Prior art to read first:** in ahocorasick-rs, we implemented an `iter` and did not release the GIL on every match, because the release cost too much per match. We used a scan-ahead buffer of about 4 KiB (examine the exact size and mechanism there) so that the iterator released the GIL only once for each buffer. Examine that implementation and its measurements before you design a change here.

**Context:**
- ADR-0014 found that a GIL release costs too much on short inputs, and set a size threshold for one-shot calls.
- ADR-0019 and ADR-0029 cover per-thread and per-pattern engine caches. A scan-ahead buffer must work with the cache handoff in ADR-0029.
- The `detached` counter (ADR-0028) counts the scans that ran with the GIL released. Use it in the tests, not wall-clock time.
- `finditer` takes one snapshot of a bytes-like haystack when you create it (ADR-0030), so a scan ahead of the caller does not see later writes.

**Blocked by:** None for the doc correction. The design part needs the stack PR with ADR-0029 and ADR-0030 merged.

**Status:** done

- [x] AC1: `api.md` describes the current `finditer` GIL behavior correctly.
- [x] AC2: A short note records how ahocorasick-rs batches the GIL release in its `iter`, with its buffer size and the reason.
- [x] AC3: The decision (keep the GIL for each step, or scan ahead in batches with the GIL released) is recorded in an ADR, with measurements for one thread and for several threads, on GIL and free-threaded builds.
- [x] AC4: If a scan-ahead change lands, the results of `finditer` and `scanner` stay identical to `re` (lazy semantics, `pos`/`endpos`, mutation of the snapshot), and the `detached` counter shows one release for each batch, not for each match.

Resolution: AC1 and AC2 as written. AC3: the decision is recorded in `spec/docs/architecture.md` and `spec/docs/api.md`, with the measurements for 1, 4 and 8 threads on GIL and free-threaded builds in this report. AC4: the owner extended the scope to the scanner's `search`; `match` drops the buffer.

### Done

- `api.md` said `finditer` released the GIL around each step. It never
  did (`per_step`). Upstream #67 corrected `api.md` and the 2026-10-16
  report's item on it while this change was in review; this change
  replaces `FindIter::step` and its wrong comment, adds the batching to
  that report item, and rewrites the `per_step` and `spans_at_text` doc
  comments for the batching below.
- Owner decision after measuring: land scan-ahead for `finditer` and the
  scanner's `search`. `FindIter` and `SreScanner` share one `ScanCursor`;
  a refill (`ScanCursor::refill`) holds one engine bundle and keeps its
  matches in a buffer (`Ahead`). A pull that holds the GIL searches for the
  one match asked for (`ScanCursor::step_one`, shared with the scanner's
  `match`; after an empty match the retry for a non-empty one runs first)
  and builds the `Match` from it, with no buffer. A refill that releases the
  GIL takes as many matches as were found so far, up to 1024 (asking for no more once its scan
  has progressed 64 KiB past the first; the search under way still runs to
  its match or the end of the window), and the GIL is released only once
  the scan has covered the 4 KB gate. The scanner's `match` drops the
  buffer and runs from the cursor, which moves only when a match is taken.
  `re.Scanner.scan` uses the same cursor.
- Review fix, then redone (2026-12-15): two threads sharing one iterator
  got `RuntimeError: Already borrowed` once a refill released the GIL
  (`&mut self` methods). The first fix put the cursor behind a `Mutex`
  (frozen pyclasses) so the threads took turns on every build; it cost
  about 107 instructions a pull on macOS and let a program that `re` rejects
  on a free-threaded build run. Now `FindIter` and `SreScanner` borrow
  themselves mutably per pull (`borrow_scan`): with a GIL a second caller
  waits (detached, yielding), and without one it raises `re`'s
  `ValueError: regular expression scanner already executing`, the rule read
  in CPython's `Modules/_sre/sre.c` (3.13.5, 3.14.2) and checked on 3.14.7
  and 3.14.2t. `test_threads_sharing_one_iterator_get_each_match_once` (four
  threads, `finditer` and scanner, `str` and `bytes`) checks the exactly-once
  delivery on both builds and, without a GIL, that the error is raised;
  that last assertion fails on 785ca1f (3.14.2t), where the mutex never
  raised. `test_a_free_threaded_build_with_the_gil_enabled_serializes` runs
  it with `PYTHON_GIL=1`, where nothing may raise. On a GIL build, with the
  `counters` feature, the same test asserts the `waited` counter is above
  zero, so a waiting pull is shown rather than assumed.
  `test_reading_pattern_never_makes_a_scan_raise` (a thread reads
  `sc.pattern` while another scans) failed on 3.14.2t with `already
  executing` before `borrow_scan` waited for a reader; it passes now.
- Review of PR #123 (2026-12-17), two findings, both redone in
  `ScanCursor::fill` and `scan_ahead`. (1) Zero-width matches bypassed the
  64 KiB cap and the GIL gate: `advance_after` leaves `scan` where it was
  after an empty match, and `scan_ahead` read `scan` for the cap and
  `fill` for the gate, so `\b`, `x*` or `(?m)^` matches 100 KB apart were
  never capped and never released the GIL (a 1024-match refill could scan
  tens of MB with it held). `scan_ahead` now tracks `progress`, the end of
  the last match, starting from the retry position when one is pending, and
  uses it for the cap and for the bytes the refill covered.
  `test_sparse_zero_width_matches_release_the_gil_and_stop_at_the_cap`
  (`(?m)^` and `(?m)$`, 40 lines of 100,000 bytes, finditer and scanner)
  failed on 1906284 with `assert 0 == 20` (`detached`; no refill ever
  released the GIL) and passes. (2) A refill that held the GIL still
  looked ahead: for `finditer(b"aa" + b"x" * 8_000_000)` the second pull
  searched the 8 MB for a third match, with the GIL held. A pull
  now looks ahead only when it releases the GIL; otherwise it is one search
  with the GIL held, like the per-step path before the change.
  `step_one` is the code the scanner's `match` already ran, with the engine
  call chosen by a const generic; going through the refill for a single
  match (closure, buffer and `Taken` moves) had cost about 130 instructions
  a pull, and the dedicated path recovers all but 20. To keep the multi-thread gain
  the gate sums the bytes covered by the refills that held the GIL (it was
  the previous refill's bytes) and the look-ahead batch is the number of
  matches found so far instead of a ramp that doubled on every refill (so
  the first refill that releases the GIL, after 513 pulls on the dense
  workload, takes 513 matches, not 1). Unchanged: the 4 KB threshold, the
  1024 and 64 KiB caps, and no bounded-span search, which would change
  leftmost-first results at its limit. A caller that stops early can still
  waste at most one search, and only after a refill that released the GIL.
  `test_two_pulls_over_sparse_text_run_two_searches_and_no_release`
  (`finditer` and scanner) failed on 1906284 with `assert 3 == 2` (`searched`)
  and passes, and `test_pulls_hold_the_gil_and_search_once_until_the_gate_opens`
  failed there with `assert (2, 0) == (1, 0)`. The old comment that a
  caller stopping early had paid at most twice what it took counted
  matches, not work.
- `tests/test_scan_ahead.py` (202 tests): `finditer` and the scanner equal
  `re` on 12 patterns (zero-width included) in `str` and `bytes`, on
  windows, on `bytes`/`bytearray`/`memoryview`, on partly drained
  iterators, on random interleaved `search`/`match` runs and on a snapshot
  overwritten after the scan ran ahead; the counter tests check `detached`
  (exactly 20 for 20,000 dense matches, as the 4 KB gate and the look-ahead
  give it, none under the gate, 9 for the 60 sparse matches), one search
  and no release for each of the first 513 dense pulls and then 513 searches
  and one release, and that `match` discards the matches buffered after the
  gate opened (1,100 pulls first, then `anchored == 1` and `searched == 1`
  for `match` and the `search` after it, and the pulls that follow equal
  `re`'s; the tests that used 14-byte haystacks never opened the gate under
  option A, so the snapshot, `match` and `search` tests now pull 600 or
  1,100 matches first). Written first: the counter tests failed on the old
  code, the differential tests passed on both.
- The decision and its rules are recorded in `spec/docs/architecture.md`
  and `spec/docs/api.md`; this report records the ahocorasick-rs note,
  the alternatives and the measurements.

### Evidence

ahocorasick-rs (checked 2026-12-10): `main` has no iterator; the batching
is the open PR 186 (`ITER_BATCH_SIZE = 128`, `LOOKAHEAD_BYTES = 4 KiB`,
one `py.detach` per refill, mutable buffers searched per match with the
GIL held); issue 163 asks for an iterator. Details:
<https://github.com/G-Research/ahocorasick_rs/issues/163> and
<https://github.com/G-Research/ahocorasick_rs/pull/186> (head
`d4dcb089`).

Measured on an M2 Pro with release builds, Python 3.14.7 (GIL), minimum of
10 interleaved rounds of 7 runs, base commit 18d374d -> this change (the
table comes from a local script, and `benchmarks/synthetic.py` carries the
same loops as the forms `finditer-words`, `finditer-markers`,
`finditer-first` and `scanner-words`, on its own documents):

| workload (GIL 3.14.7) | 1 thread, ms | 4 threads, ms | 4-thread speedup |
|---|---:|---:|---:|
| dense `bytes` (70K matches) | 7.6 -> 8.2 | 30.5 -> 20.2 | 1.0x -> 1.6x |
| match per 200 B, 8 MB | 15.0 -> 15.4 | 60.3 -> 17.2 | 1.0x -> 3.5x |
| match per 8 KB, 16 MB | 23.4 -> 23.4 | 93.9 -> 25.0 | 1.0x -> 3.7x |
| short, 2 KB `bytes` (200 loops) | 7.7 -> 8.5 | 30.7 -> 34.1 | 1.0x -> 0.9x |
| `next(finditer)` x 2000 | 0.40 -> 0.43 | 1.66 -> 1.77 | 1.0x -> 1.0x |

Against the tree before the review of PR #123 (1906284), the multi-thread
gain is unchanged within noise (dense `bytes` at 4 threads 20.3 -> 20.2 ms,
scanner dense 23.5 -> 23.1, medium 17.1 -> 17.2, sparse 24.9 -> 25.0), the
short rows are at the same level (`bytes` 8.6 -> 8.5 ms, `str` 8.4 -> 8.7 at
1 thread; 34.6 -> 34.1 and 33.5 -> 34.8 at 4), and dense 1-thread is 8.2
both. Before the one-pull path (each pull through the refill) the short rows
were 9.3 and 9.5 ms at 1 thread, and 37.4 and 38.1 at 4. Instructions
retired for the same runs (billions, base / 1906284 / each pull through the
refill / this change): dense `bytes` 22.03 / 22.93 / 22.90 / 22.87, dense
`str` 23.56 / 22.63 / 22.61 / 22.54, medium 3.37 / 3.43 / 3.43 / 3.43,
sparse 1.96 / 1.96 / 1.96 / 1.97, `next(finditer)` 2.84 / 3.01 / 3.01 /
2.92, short 2 KB `bytes` 15.09 / 15.95 / 16.89 / 15.78, short 2 KB `str`
16.12 / 15.78 / 17.46 / 16.32. On the free-threaded 3.14.2 build (4 rounds,
final tree) the 4-thread columns move with the noise of the run (dense
`bytes` 30.9 / 30.2 / 30.2 / 30.4 ms over 8 rounds for base / 1906284 /
each pull through the refill / this change, medium 19.2 -> 21.7, sparse
25.2 -> 25.0); the build does not scale dense loops either way.

Earlier measurements of this change, for the record. The first version
raised dense `bytes` at 1 thread by up to 12% (dense `str` 7.8 -> 8.7 ms),
about 75 ns more per `next(finditer)`, with the same cost on the
free-threaded build. A follow-up (2026-12-15, "Amendment: the cost of a
pull") moved the offset conversion into the refill and replaced the
`VecDeque` and `first` slot with a `Vec` read by index, then dropped the
per-pull `Mutex` (about 107 instructions a pull on macOS, where
`std::sync::Mutex` is a `pthread_mutex_t`): dense `bytes` +4.1% over the
base, dense `str` -3.6%, `next(finditer)` +5.6% (+12% wall, 210 -> 235 ns a
call; 280 ns with the mutex). The first prototype used ahocorasick-rs's 128
matches / 4 KiB with no ramp: `next(finditer)` x 2000 took 15.5 ms instead of
0.5 ms, and the first-refill detach made it 13.6 ms instead of 2.0 ms at 4
threads, which is why the one-match refill and the coverage gate exist.

`detached` over a 400 KB `bytes` haystack with 69,583 matches: 0 -> 66.
`count`: 1, unchanged. `next(finditer)`: 0, `searched` 1.

Smoke run on both builds, 8 threads each running differential `finditer`
and random `search`/`match` scanner runs against `re` over 5 patterns: no
mismatch on 3.14.7 and on 3.14.2t.

### Docs checked

- `spec/docs/api.md:135` — `finditer` finds one match a pull with the GIL
  held until the scan has covered 4 KB, then scans ahead and releases the
  GIL once per batch; #67 had it hold the GIL for each step — read
  `per_step`, `ScanCursor::step_one`, `ScanCursor::refill` and
  `maybe_detach` in `src/regex.rs`; `test_a_long_loop_releases_the_gil_once_per_batch`
  counts it.
- `spec/docs/api.md:161` — the scanner's `search` scans ahead and `match`
  drops the buffer — `ScanCursor::match_here` calls `Ahead::discard`;
  `test_interleaved_scanner_search_and_match_equal_re` compares 72 runs
  with `re`.
- `spec/docs/api.md:248` and `:253` — "only `bytes` data lets other threads
  run during a long scan" was true of one-shot calls only; `finditer` and
  the scanner scan a snapshot and can release the GIL over any bytes-like
  input. Narrowed to one-shot scans; checked against `extract_snapshot_hay`
  use in `finditer_from` and
  `test_a_long_loop_releases_the_gil_once_per_batch`. The same document
  (`api.md:268`) now says threads may share one iterator, that the calls run
  one at a time with a GIL and that a second caller raises `re`'s
  `ValueError` without one: `borrow_scan`, `gil_enabled`;
  `test_threads_sharing_one_iterator_get_each_match_once`; the `re` side
  from `scanner_begin` in `Modules/_sre/sre.c` (3.13.5 plain flag, 3.14.2
  atomic exchange under `Py_GIL_DISABLED`; neither releases the GIL inside
  the search) and a 4-thread run of `re` on 3.14.7 (waits) and 3.14.2t
  (`ValueError`).
- `spec/docs/architecture.md:102` — which loops hold the GIL per step —
  enumerated `per_step` call sites: `split_from`, the general `substitute`
  path, `match_from` and `ScanCursor::match_here`; `finditer` and
  `search` go through `step_one` (the pulls that hold the GIL, which
  `match_here` also runs) and `refill`.
- `spec/docs/architecture.md:116` — the scan-ahead rules (a pull that
  holds the GIL searches for one match; one that releases it takes as many
  matches as were found so far, up to 1024; 64 KiB cap on progress, zero-width
  matches included; gate summed over the pulls that held the GIL; buffer
  dropped by `match`; immutability) — `AHEAD_MAX_MATCHES`, `AHEAD_MAX_BYTES`,
  `Ahead::fetched` and `Ahead::covered`, `ScanCursor::step_one`,
  `ScanCursor::fill` and `scan_ahead` in `src/regex.rs`;
  `test_pulls_hold_the_gil_and_search_once_until_the_gate_opens`,
  `test_two_pulls_over_sparse_text_run_two_searches_and_no_release`,
  `test_sparse_zero_width_matches_release_the_gil_and_stop_at_the_cap`. A
  bounded search changes leftmost-first results (checked on the built
  extension: `ab|a` on `ab` is `(0, 2)` and `(0, 1)` with `endpos=1`; `a.*b`
  on `axxb` is `(0, 4)` and no match with `endpos=3`).
- `spec/docs/architecture.md:195` and `:333` — the capture scratch is
  taken per refill and per pull that holds the GIL; the buffered matches are
  already in Python offsets; the `extract::<&str>` fetch runs per refill,
  per pull that holds the GIL and per scanner `match`, and not for a pull
  from the buffer — `ScanCursor::refill`, `ScanCursor::step_one` and
  `ScanCursor::take` (which fetches nothing). Searched `rg -n
  "extract::<&str>|yield_match|per match" spec/docs/architecture.md`.
- `spec/docs/testing.md:34` — cost guards list — read
  `tests/test_scan_ahead.py`.
- `spec/docs/index.md` — no ADR entry remains after `main`'s ADR removal;
  `make docs-check` passes.
- `spec/docs/architecture.md:116` and `spec/docs/api.md:135` — the
  scan-ahead rules, ramp, 64 KiB cap, 4 KiB gate and wait-or-raise rule: 1,
  `ScanCursor` and `Ahead` shared by `FindIter` and `SreScanner`
  (`test_finditer_equals_re`, `test_scanner_search_equals_re`); 2,
  `AHEAD_MAX_MATCHES` in `ScanCursor::fill` and `AHEAD_MAX_BYTES` in
  `scan_ahead` (`test_pulls_hold_the_gil_and_search_once_until_the_gate_opens`,
  `test_the_first_match_costs_one_search_and_no_release`); 3, the gate in
  `detaches` and `maybe_detach` (`test_short_haystacks_never_release_the_gil`,
  `test_a_long_loop_releases_the_gil_once_per_batch`); 4,
  `ScanCursor::match_here` and `Ahead::discard`
  (`test_a_match_call_discards_what_was_scanned_ahead`, which opens the gate
  first and fails when `match_here` stops discarding: checked with that
  mutation on the counters build, 4 tests fail); 5, the snapshot
  (`test_snapshot_is_not_disturbed_by_a_scan_that_ran_ahead`); 6,
  `borrow_scan`, `gil_enabled`, `Ahead::refilling`
  (`test_threads_sharing_one_iterator_get_each_match_once`,
  `test_a_free_threaded_build_with_the_gil_enabled_serializes`); 7, the
  `per_step` call sites listed above. The measurement paragraph names the
  forms `finditer-words`, `finditer-markers`, `finditer-first` and
  `scanner-words`: checked against `benchmarks/synthetic.py:FORMS` (the four
  names, ops `finditer`, `first` and `scanner`). The tables come from a
  local script on other documents, so no command here reproduces them.
- `spec/docs/dev.md:256` — the four new `synthetic.py` forms — read
  `benchmarks/synthetic.py:FORMS` and ran `synthetic.build` on each
  (checksums `count` 50,656 / 1,267, `match`); `pytest
  tests/test_bench_harness.py` (89 passed) pins the registry and the
  driver defaults.
- `src/regex.rs` `per_step` and `spans_at_text` doc comments — said
  "`FindIter` ... one bundle per step" and "once per call"; rewritten
  against the new `refill`.
- Search for the stale claim: `rg -n "per step|per-step|each scan step"
  spec/docs README.md` leaves `architecture.md:111`, the
  `split`/`sub`/`match` statement, and `architecture.md:320`, the
  `extract::<&str>` fetch, which runs per refill, per pull that holds the
  GIL and per match.

### Spec amendments

- [acted] `architecture.md` and `api.md` carry the scan-ahead policy in
  place of the old per-step policy for `finditer` and the scanner's
  `search`; the ADR framework was removed on `main`.
- [open] The scan-ahead change leaves `split`, the general `sub` path and
  the anchored `match` on one engine call per match with the GIL held.
  `split` and the literal-free `sub` could scan ahead the same way; no
  measurement yet.

### Future-task notes

- [acted] Single-thread `finditer` costs up to 12% more on dense and short
  loops. Done 2026-12-15: conversion in the refill and a `Vec` buffer
  recovered all of it on `str` and left `bytes` at +8.2% instructions
  (from +8.5%). A flat buffer of offsets was tried and was worse.
- [acted] What was left on `bytes` after the first trim was mostly the
  per-pull `Mutex` (about 107 instructions a pull and 50 ns a
  `next(finditer(...))` call on macOS). Done 2026-12-15: the mutex is gone;
  `FindIter` and `SreScanner` borrow themselves per pull and behave as `re`
  does on each build (the wait-or-raise rule in `architecture.md`). The
  cost of the borrow on Linux was not measured.
- [acted] A pull that held the GIL went through the refill and cost about
  130 instructions more than a batched pull and 260 more than the base's
  per-step path (short 2 KB `bytes`: 15.09 base, 15.95 batched, 16.89
  through the refill). A sampling profile (`sample`, debug symbols) put the
  time in the refill closure, in `ScanCursor::search` (the moves of
  `PyResult<Option<Taken>>`, 120 bytes) and in `take`; `#[inline(always)]`
  on `refill` and `take` gained 0.9%. Done 2026-12-17: `ScanCursor::step_one`,
  one search and no buffer (15.78, wall back at the batched level; a
  runtime flag instead of the const generic gave 16.3). Within noise of the
  batched path on every row.
- [open] Free-threaded builds do not scale dense `finditer` loops (0.6x at
  4 threads with or without the change): the cost is per-`Match`
  allocation, not the scan. Belongs to ticket 18.

### Tooling/process

- [acted] The ticket text named an old ADR number for the engine cache
  handoff; `main` removed ADR tracking on 2026-12-17, so the number no
  longer applies. The tickets directory `.scratch/issues/` is not tracked.
- The four `finditer`/scanner forms in `benchmarks/synthetic.py` are new
  (op `finditer`, `first`, `scanner`; the `count` check kind). The harness
  refuses a counters build. It was not used for the measurement tables,
  which come from a local script of the same loops on other documents; one point of
  the plain release build ran end to end (`synthetic.py --point rurex 4
  finditer-markers`: 970 us/call, efficiency 3.72 of 4). An A/B run of the
  forms on the benchmark host would measure the same loops on the synthetic
  documents.
- [acted] An A/B tree built from `git archive` after another tree in the
  same `CARGO_TARGET_DIR` reused the first tree's artifact, because its
  mtimes were older than that build's output; the two `.so` files had the
  same md5. `AGENTS.md`, "Measuring single-thread cost", now says to touch
  before each tree's build and to compare the md5 values before measuring.
- zsh does not word-split `set -- $cfg`; the first counter run used the
  default knobs for every configuration because of it. Shell loops that
  split a string run under `sh`.
