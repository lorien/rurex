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
  has progressed 64 KiB past the first, and probing before each later
  search so that none runs past that mark; see the 2026-12-19 review), and
  the GIL is released only once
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
  `test_sparse_zero_width_matches_release_the_gil_and_stop_at_the_probe`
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
  leftmost-first results at its limit. A caller that stops early could
  still waste one search, and only after a refill that released the GIL;
  the 2026-12-19 review replaced that search with the probe below.
  `test_two_pulls_over_sparse_text_run_two_searches_and_no_release`
  (`finditer` and scanner) failed on 1906284 with `assert 3 == 2` (`searched`)
  and passes, and `test_pulls_hold_the_gil_and_search_once_until_the_gate_opens`
  failed there with `assert (2, 0) == (1, 0)`. The old comment that a
  caller stopping early had paid at most twice what it took counted
  matches, not work.
- Review of PR #123 (2026-12-19), one blocker: the last search of a refill
  that released the GIL could still run to the end of the window. The 64 KiB
  cap was read before each search, so `rx = rurex.compile(rb"a")`, `it =
  rx.finditer(b"a " * 2100 + b"x" * (8 * 1024 * 1024))` and 2,100 pulls made
  the refill after the gate take the last 52 matches and then scan the 8 MiB
  suffix for a 2,101st that the caller never asked for (the reviewer
  measured +126% wall for `finditer` and +156% for the scanner against the
  base, about +11% instructions). `scan_ahead` now checks every search
  after the refill's first with `probe(at, limit)`
  (`Search::is_match_within`, an `Input::earliest(true)` half search of
  `[at, limit)` over the whole haystack), with `limit` the first match's end
  plus 64 KiB; a window that ends before it needs no probe. Only the yes or
  no is used: a search cut at `limit` returns other matches than the
  unbounded one (`abc|a`, `a.*b`, `$`), so a match from the cut span is
  never taken. A "no" ends the batch without marking the scan exhausted, so
  the next pull searches from the cursor; a "yes" means the unbounded search
  finds a match starting before `limit`. The pending retry runs first (`step_source`, as in
  `cpython_step`) and the probe starts at the position the unanchored search
  would, because a probe from the retry position always hits the empty match
  that armed it. A probe per search was measured first and was too
  expensive: it scans every gap twice (see Evidence). A match inside `[x,
  limit)` serves every search that starts at or before `x`, so the probe
  covers the later half of the span from where a search starts to the mark
  and the next uncovered search probes the later half of what is left, one
  probe per halving instead of one per match; a half with no match ends
  that and the later searches are probed one by one.
  Review of the probe, fixed the same day: (1) a probe miss returned the end
  of the last match as progress, so the refill recorded `covered` = 102 for
  the repro and the 2,101st pull ran `step_one` over the 8 MiB suffix with
  the GIL held (before the probe a capped refill always covered 64 KiB or
  more). A miss now returns `limit`: it proves the next search reads at
  least that far, so the next pull refills detached with its first search
  unbounded. `test_a_stop_before_the_last_match_does_not_search_the_suffix`
  asserts `detached == 1` for that pull; it failed with `assert 0 == 1` on
  the tree with the probe and passes. (2) The mark tests were two bytes
  off: a held pull adds its match's end minus where it began, so `"a " * n`
  opens the gate after 2,049 pulls and the refill's first match is the
  2,050th, ending at 4,099 (`HEAD` and `MARK` fixed; the repro's refill
  takes the last 51 matches, not 52). With the old constants only the `é`
  variant reached the half-miss, per-search and miss paths, and the
  window test's `limit` was past `endpos` for every delta, so it never
  probed. A throwaway counter on the built extension now shows every
  variant reaching the half hit, half miss, per-search hit and stop paths
  (ascii 434/88/376/118, bytes the same, wide 322/124/496/126), and the
  window test probing for `endpos` above the mark (56/12/4/16). (3) The
  comment in the sparse test said the capped refill held the first plus
  nine matches; the matches are 8,112 bytes apart, so it holds the first
  plus eight. (4) The byte bound is qualified in the code, `api.md` and
  `architecture.md`: it holds for a pattern that needs no look-ahead past a
  match's end. After a probe hit a leftmost-first search reads until its
  automaton dies (`a.*z|a` over `"a " * N + "x" * 8 MiB` reads to the end on
  every search), and the retry that runs before the probe is unbounded too
  (`|[^z]*z` with no `z`); there the bound is per match, at most twice the
  matches the caller takes.
  `test_a_stop_before_the_last_match_does_not_search_the_suffix`
  (`finditer` and scanner) failed on 9470b0e with `assert 2101 == 2100`
  (`searched`) and passes. `test_matches_around_the_lookahead_mark_equal_re`
  (11 patterns, `str` ASCII, `str` with non-ASCII text and `bytes`, tokens
  placed across the mark and 10,000 and 30,000 bytes before it, `finditer`
  and scanner) and `test_a_window_ending_near_the_lookahead_mark_equals_re`
  (`endpos` within 2 bytes of the mark) equal `re`; they pass on 9470b0e
  too, since the probe must not change results. A throwaway counter on the
  built extension showed the tests reach the half probe (729 hits, 139
  misses) and the stop (160). The zero-width sparse test now expects 39
  refills for `(?m)^` and `(?m)$` (it expected 20): the matches are 100 KB
  apart, so the probe after a refill's first match finds none within 64 KiB
  and no refill buffers a second.
- `tests/test_scan_ahead.py` (521 tests): `finditer` and the scanner equal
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

Review of 2026-12-19 (macOS M-series, Python 3.15, release builds from a
shared `CARGO_TARGET_DIR` with `touch src/*.rs` before each tree and the
`.so` md5 values compared). `base` is 9470b0e, `per search` is the first
version of the probe (one per search), `final` is the halving probe. Wall
rows are `ab.py --bench synthetic --samples 4` medians of the paired ratio
(negative = faster than base); the new forms are `early-stop-finditer` and
`early-stop-scanner` (pattern `a`, `b"a " * 2100 + b"x" * 8 MiB`, 2,100
pulls, checksum of the last match). Instruction rows are retired
instructions per call, 1 thread, from `/usr/bin/time -l` at 20 and 100
iterations with the difference divided by 80 (`ab.py --instructions` needs
`perf`):

| form | instr base | per search | final | wall 1t per search / final | 4t | 8t |
|---|---:|---:|---:|---:|---:|---:|
| `early-stop-finditer` | 28.14M | 16.06M | 16.26M | -36.4% / -36.0% | -2.1% / -2.1% | -0.6% / -2.5% |
| `early-stop-scanner` | 28.41M | 16.14M | 16.15M | -34.0% / -34.3% | -2.1% / -2.9% | -2.1% / -3.2% |
| `finditer-words` | 618.96M | 672.75M | 625.52M | +5.7% / -0.4% | +0.0% / -0.6% | -0.4% / -0.8% |
| `finditer-markers` | 33.30M | 50.33M | 33.78M | +75.1% / +1.7% | +64.7% / +1.3% | +26.1% / +4.4% |
| `finditer-first` | ~0 | ~0 | ~0 | -2.1% / +0.2% | +7.4% / -1.6% | +13.5% / +3.9% |
| `scanner-words` | 653.67M | 705.85M | 657.61M | +6.0% / -0.4% | -0.6% / -1.0% | +1.3% / -0.9% |

The `per search` column is why the halving exists: a probe before every
search scans each gap twice, so a loop whose time is the engine's
(`finditer-markers`, a match every 370 B) paid +51% instructions and +65-75%
wall at 1 and 4 threads, and a dense loop paid +8% instructions. The final
probe costs +0.6% to +1.4% instructions on the three full loops, wall within
the run's noise at 1, 4 and 8 threads (the 8-thread `finditer-markers` and
`finditer-first` intervals include 0; no layout floor was measured, so a
delta of a few percent is not a result), and the multi-thread gain over the
tree before scan-ahead is kept (same wall as 9470b0e at 4 and 8 threads on
the full loops). The early-stop forms fall 35% in wall at 1 thread; at 4 and
8 threads the call is dominated by pulling 2,100 `Match` objects under the
GIL, so the suffix scan is hidden (-2% to -3%). Against the base before
scan-ahead (8b5c28b), a 2,100-pull loop on this document takes 245-249 us,
9470b0e 360 us and the final tree 264 us (+7%: by construction the probes
read up to about 96 KiB with the GIL released, and the refill detaches
once; the two were not separated); retired
instructions on a plain loop script are equal to 8b5c28b's within 2%.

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
- `spec/docs/architecture.md:153` and `spec/docs/api.md:140` — "a caller
  that stops early wastes at most 64 KiB of search past the first match,
  the probes over it and the last match's length, and never the suffix":
  `scan_ahead`, `Search::is_match_within` and `AHEAD_MAX_BYTES` in
  `src/regex.rs` and `src/engine_cache.rs`;
  `test_a_stop_before_the_last_match_does_not_search_the_suffix` counts
  `searched == 2100` after the reviewer's repro (2101 on 9470b0e); the
  qualification that `a.*z|a` is not bounded by bytes: `finditer` over
  `b"a " * 3000 + b"x" * 8 MiB` takes 528 ms for 3,000 matches against 0.5
  ms for `a`, so every search reads the suffix; the
  claim that a cut search changes results (`abc|a`, `a.*b`) is the one
  already checked below. The sentence "the search for the extra ones can
  run to the end of the text" in `api.md` is gone: searched `rg -n "end of
  the (text|window)" spec/docs`, which leaves only the held-GIL pull
  (`architecture.md:122`, true: that pull searches for one match).
- `spec/docs/testing.md:34` — the cost-guard list now names a stop before
  the last match that does not search the suffix: the test
  `test_a_stop_before_the_last_match_does_not_search_the_suffix`.
- `spec/docs/architecture.md:116` — the scan-ahead rules (a pull that
  holds the GIL searches for one match; one that releases it takes as many
  matches as were found so far, up to 1024; 64 KiB cap on progress, zero-width
  matches included; gate summed over the pulls that held the GIL; buffer
  dropped by `match`; immutability) — `AHEAD_MAX_MATCHES`, `AHEAD_MAX_BYTES`,
  `Ahead::fetched` and `Ahead::covered`, `ScanCursor::step_one`,
  `ScanCursor::fill` and `scan_ahead` in `src/regex.rs`;
  `test_pulls_hold_the_gil_and_search_once_until_the_gate_opens`,
  `test_two_pulls_over_sparse_text_run_two_searches_and_no_release`,
  `test_sparse_zero_width_matches_release_the_gil_and_stop_at_the_probe`. A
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
- `spec/docs/dev.md:260` — the two early-stop forms: read
  `benchmarks/synthetic.py:FORMS` and `build` (checksum `match` at
  `(4198, 4199)`); `tests/test_bench_harness.py` pins the registry, the
  document and the checksum.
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

Re-measured after the review fixes (final tree, same builds and method as
above; item 1 changes only what follows a probe miss). Instructions per call
at 1 thread, base / final: `early-stop-finditer` 28.34M / 16.17M,
`early-stop-scanner` 28.36M / 16.22M, `finditer-words` 618.82M / 626.31M
(+1.2%), `finditer-markers` 33.28M / 33.82M (+1.6%), `scanner-words`
653.68M / 658.32M (+0.7%); the numbers before the fix were within 0.5% of
these. Wall against 9470b0e, 4 / 8 threads: `early-stop-finditer` -2.1% /
-2.7%, `early-stop-scanner` -2.5% / -3.0%, `finditer-words` -0.7% / -0.2%,
`finditer-markers` +1.5% / +3.0% (intervals [-0.4, +2.1] and [+1.5, +8.7]);
the markers delta is a few percent and no layout floor was measured.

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
- [open] `ab.py --instructions` needs `perf` (Linux), so the 2026-12-19
  instruction columns came from `/usr/bin/time -l` by hand at two iteration
  counts. A macOS path in the driver would make the claim reproducible.
- [open] A caller that stops early still pays up to about 96 KiB of probe
  reading and one GIL detach after the gate opens (+7% on the early-stop
  loop against 8b5c28b). A smaller mark would cut it and keep fewer matches
  per batch; not measured.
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
