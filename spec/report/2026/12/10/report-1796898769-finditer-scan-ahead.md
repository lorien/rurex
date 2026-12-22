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
  that and the later searches are probed one by one. (The far-end probe of
  2026-12-20, below, replaced the halving; the description above is what
  shipped in f3fc8c4.)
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
- Far-end probe (2026-12-20), the shipped design. Halving (f3fc8c4) still
  cost `finditer-markers` +1.7% wall against 9470b0e: a refill over a
  sparse 64 KiB window made about log2(matches per window) probes, and a
  half that held no match left every later search in the tail probed one by
  one, each rescanning its gap. `scan_ahead` now probes `[limit - T,
  limit)` for T = 4 KiB, then 8, 16 and 32 KiB after a miss (spans that
  overlap, so a miss means no match in the whole of `[limit - T, limit)`),
  once, at the first search after the first match. A hit at `x = limit - T`
  covers every search that starts at or before `x`, for the same reason as
  before: a match found inside `[x, limit)` starts at or after `x`, so the
  unbounded search from `at <= x` finds a match starting no later. The batch
  then ends once the scan has progressed past `x`, so no search starts in the
  uncovered tail and none is probed: up to four probes a refill. A refill
  that stops there covered at least 32 KiB (the gate stays open for the next
  pull); a search carried past `x` by an empty match or a multi-byte step
  returns `x`, which is at least 32 KiB past the first match, for the same
  reason. If all four spans miss, each search is probed from where it
  starts, as before, except one that starts at or after the start of a span
  that missed: its span lies inside that span, so it must miss, and the
  batch ends without the probe. The halving fallback the plan kept is gone,
  not kept: after overlapping far spans miss, every halving probe
  `[half, limit)` has `half >= limit - 32 KiB` and would miss too. Soundness
  as for halving: only the yes or no is used; a probe start inside a
  character is safe, because the text engine reports no match that starts
  inside one, so a false yes cannot come from it. Results are unchanged
  (`re` parity tests). Tests: the mark test now also puts its tokens 4,096,
  8,192, 10,000, 16,384, 30,000, 32,768 and 40,000 bytes before the mark;
  a throwaway counter showed every variant reaching a far hit at 4, 8, 16
  and 32 KiB, the all-miss fallback, per-search hits and stops, and the
  past-cover return (not in the `str` non-ASCII variant). Rust unit tests of
  `scan_ahead` with fake `probe` and `search` closures cover the far hit,
  the doubling, the all-miss fallback with a per-search miss reporting the
  mark, a window that ends before the mark (no probe), a search that starts
  past the far range (no far probe, a probe from `at`), the past-cover
  return (reports `x`, not the end of the last match), and a search inside
  a span that missed (no probe). Each failed with its branch broken (the
  `x` return changed to `progress`; the `at <= limit - far` guard removed;
  the missed-span arm removed; the cap ignoring `covered_to`; linear in
  place of doubling spans).
- Early-stop gap isolated (2026-12-22), `#[inline(always)]` on
  `ScanCursor::step_one` and `take`. The early-stop forms were +14.7% to
  +27% wall against main (8b5c28b) and +9% of instructions in the harness.
  Isolated with throwaway builds of 1b9aac4 in a plain pull loop (the
  Evidence section has the tables): the gap is not the refill. At 2,100
  pulls on the repro, finditer is +21 us (+10.8%) against main; the 2,049
  pulls that hold the GIL are about 18 us of it (+9 ns, +100 instructions a
  pull, 5-9% of a pull), and the one refill pull is +3.4 us (the far probes
  1.9 us, about 0.45 instructions per byte of the 60 KiB they scan; the
  `buf.reserve` and the detach cost nothing measurable; the refill's other
  50 searches are work main does at pull time). The held pull's extra
  instructions split as: the `covered`/`fetched` accounting about 14, the
  prelude in `ScanCursor::search` (`refilling`, `pop` of an empty buffer,
  `exhausted`, `looks_ahead`) about 20, the outlined `step_one` and `take`
  about 26 (finditer) to 47 (scanner), and about 40 left that is within the
  noise of one build against another. The accounting and the prelude each
  cost 0 ns of wall time when removed; only inlining on top of that removal
  (-4 ns) and the plain borrow (-2 ns) moved it. The change:
  `#[inline(always)]` on `step_one` and `take`, with a comment on each.
  Result (Evidence, 2026-12-22): a pull that holds the GIL does not change
  (99.8 -> 99.7 ns finditer, 103.3 -> 103.0 ns scanner) and its
  instructions rise (1,992 -> 2,046 finditer, 2,026 -> 2,051 scanner); a
  scanner pull served from the buffer gets 17 ns faster (126.7 -> 110.2 ns,
  dense haystack), a finditer one 2.7 ns. The early-stop forms do not move
  (+0.1% to +0.4% finditer; scanner +1.3% at 1 and 4 threads and +2.3% at 8,
  against a floor of -0.1% to +0.8%), so the change does not close the gap;
  `finditer-words` gets 1.1-1.8% faster at 1, 4 and 8 threads and the
  other full loops are inside the floor. The earlier removal of the
  prelude, accounting and call out of line together (throwaway builds
  v1-v3, finditer 99.4 -> 96.7 ns) did not carry over to the real code: the
  inlining only helps when the rest of `search` is absent. The `.so` grows
  by 16 bytes (2,081,632 -> 2,081,648).
- Inlining of the pull that holds the GIL no longer left to the compiler
  (2026-12-22, on e00af75). `step_one`'s closures went out of line with a
  second call site of `step_one::<false>` or a bigger `search` (+2.5 ns
  finditer, +0.9 ns scanner per held pull against the same build with the
  attributes; Evidence below). Now `ScanCursor::search` only recognizes the
  pull (`looks_ahead`, also what `search_buffered` asks, so the two cannot
  disagree) and calls `search_held`, the only instance of
  `step_one::<false>`, which is `#[inline(never)]`, as is `search_buffered`;
  `per_step`, `cpython_step`, `anchored_step`, `step_source`,
  `next_boundary` and the closures `step_one` passes them are
  `#[inline(always)]`; `captures_spans_*` and `anchored_spans` are
  `#[inline(never)]`, so the engine call is one fixed call. Each arm of
  `step_one` returns its `Match` directly and `take` takes the end and the
  spans as two arguments, so the `Match` is not moved through a tail the
  arms share (no measurement of that choice alone). `borrow_scan` is the
  uncontended `try_borrow_mut` inline and the wait loop is a cold function.
  What is shown: none of the step symbols is outlined in the builds tried
  (the paragraph "Inlining made deterministic" below). A spread of up to
  2.8 ns and 39 instructions between those builds remains, and its cause
  is not isolated. `split`, `sub` and `findall` share `cpython_step` and
  `step_source`; their instructions are within +0.2% of e00af75. The
  `.so` is 2,081,632 bytes, 16 smaller than e00af75's (2,081,648).
- `tests/test_scan_ahead.py` (686 tests): `finditer` and the scanner equal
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

Wall time, 2026-12-20 (same host, builds and method as above: `touch
src/*.rs` before each tree, `.so` md5 values different, `ab.py --bench
synthetic`, medians of the paired ratio, 8 samples, 16 for
`finditer-markers` and `finditer-first`). The floor is an A/A of f3fc8c4
against itself rebuilt with `-C llvm-args=-align-all-functions=5`, so it
holds sampling noise and a layout move; it is the largest of the A/A ratio
and its interval edges. "Beyond" means the interval excludes 0 and the
ratio is above the floor. Times are per call at that thread count.

| form | thr | A/A floor |
|---|---:|---:|
| early-stop-finditer | 1 / 4 / 8 | 1.9% / 1.9% / 1.7% |
| early-stop-scanner | 1 / 4 / 8 | 2.6% / 2.0% / 3.2% |
| finditer-words | 1 / 4 / 8 | 1.6% / 1.1% / 1.2% |
| finditer-markers | 1 / 4 / 8 | 0.3% / 0.9% / 3.0% |
| finditer-first | 1 / 4 / 8 | 0.6% / 5.4% / 6.0% |
| scanner-words | 1 / 4 / 8 | 1.7% / 1.4% / 1.2% |

f3fc8c4 (halving) against 9470b0e (negative = faster):

| form | thr | 9470b0e | f3fc8c4 | ratio | CI95 | beyond |
|---|---:|---:|---:|---:|---|---|
| early-stop-finditer | 1 | 274.8us | 175.6us | -36.0% | [-36.3, -35.8] | yes |
| early-stop-finditer | 4 | 741.5us | 725.2us | -2.4% | [-3.7, -2.0] | yes |
| early-stop-finditer | 8 | 1.493ms | 1.449ms | -3.3% | [-4.0, -1.3] | yes |
| early-stop-scanner | 1 | 282.1us | 182.9us | -34.8% | [-35.9, -34.5] | yes |
| early-stop-scanner | 4 | 778.2us | 761.9us | -1.9% | [-3.2, -1.7] | no |
| early-stop-scanner | 8 | 1.552ms | 1.536ms | -0.8% | [-1.9, +0.2] | no |
| finditer-words | 1 | 6.736ms | 6.688ms | -0.7% | [-2.7, +0.6] | no |
| finditer-words | 4 | 14.543ms | 14.473ms | -0.7% | [-1.2, +0.1] | no |
| finditer-words | 8 | 29.449ms | 29.051ms | -1.3% | [-2.3, -0.8] | yes |
| finditer-markers | 1 | 811.2us | 825.0us | +1.7% | [+1.6, +1.8] | yes |
| finditer-markers | 4 | 952.4us | 967.0us | +1.6% | [+1.5, +2.1] | yes |
| finditer-markers | 8 | 1.453ms | 1.467ms | +1.7% | [-1.1, +3.9] | no |
| finditer-first | 1 / 4 / 8 | 0.3 / 0.9 / 1.8us | 0.3 / 0.9 / 1.8us | +0.3% / -1.7% / +1.4% | inside the floor | no |
| scanner-words | 1 / 4 / 8 | 7.205 / 16.840 / 33.666ms | 7.201 / 16.678 / 33.445ms | -0.1% / -1.1% / -0.8% | inside the floor | no |

Far-end probe against f3fc8c4 (halving):

| form | thr | f3fc8c4 | far-end | ratio | CI95 | beyond |
|---|---:|---:|---:|---:|---|---|
| early-stop-finditer | 1 | 176.2us | 177.2us | +1.0% | [-0.8, +1.7] | no |
| early-stop-finditer | 4 | 720.8us | 724.9us | +0.7% | [+0.2, +1.2] | no |
| early-stop-finditer | 8 | 1.454ms | 1.467ms | +0.6% | [+0.1, +1.7] | no |
| early-stop-scanner | 1 | 181.5us | 181.1us | +0.1% | [-1.8, +1.2] | no |
| early-stop-scanner | 4 | 752.8us | 757.4us | +0.0% | [-0.6, +0.9] | no |
| early-stop-scanner | 8 | 1.524ms | 1.529ms | +0.2% | [-0.7, +0.6] | no |
| finditer-words | 1 | 6.690ms | 6.707ms | +0.2% | [-0.2, +0.6] | no |
| finditer-words | 4 | 14.451ms | 14.444ms | -0.1% | [-0.5, +0.4] | no |
| finditer-words | 8 | 29.135ms | 29.067ms | -0.1% | [-0.4, +0.2] | no |
| finditer-markers | 1 | 824.6us | 815.3us | -1.1% | [-1.3, -1.1] | yes (faster) |
| finditer-markers | 4 | 967.5us | 955.7us | -1.2% | [-1.7, -0.7] | yes (faster) |
| finditer-markers | 8 | 1.457ms | 1.490ms | +2.7% | [+1.4, +3.8] | no |

Far-end probe against 8b5c28b (main):

| form | thr | main | far-end | ratio | CI95 | beyond |
|---|---:|---:|---:|---:|---|---|
| early-stop-finditer | 1 | 151.3us | 173.8us | +14.7% | [+14.1, +15.8] | yes |
| early-stop-finditer | 4 | 600.7us | 727.0us | +20.9% | [+18.8, +22.1] | yes |
| early-stop-finditer | 8 | 1.217ms | 1.468ms | +20.9% | [+19.5, +21.5] | yes |
| early-stop-scanner | 1 | 148.6us | 179.6us | +20.5% | [+19.3, +21.4] | yes |
| early-stop-scanner | 4 | 598.0us | 757.8us | +26.8% | [+25.9, +27.2] | yes |
| early-stop-scanner | 8 | 1.204ms | 1.529ms | +27.0% | [+26.1, +27.9] | yes |
| finditer-words | 1 | 6.466ms | 6.722ms | +4.3% | [+3.5, +5.1] | yes |
| finditer-words | 4 | 25.532ms | 14.448ms | -43.4% | [-43.7, -42.6] | yes |
| finditer-words | 8 | 51.777ms | 29.132ms | -43.7% | [-44.1, -43.4] | yes |
| finditer-markers | 1 | 795.5us | 814.9us | +2.5% | [+2.3, +2.5] | yes |
| finditer-markers | 4 | 3.177ms | 954.8us | -69.9% | [-70.1, -69.8] | yes |
| finditer-markers | 8 | 6.345ms | 1.476ms | -76.7% | [-76.9, -76.5] | yes |

The multi-thread gains hold: `finditer-words` and `scanner-words` are 38-44%
faster than main at 4 and 8 threads and `finditer-markers` 70-77%, and the
far-end probe is inside the floor against f3fc8c4 on every full loop except
`finditer-markers`, which it makes 1.1-1.2% faster at 1 and 4 threads. The
`finditer-markers` delta against 9470b0e is therefore about +0.6% at 1 thread
and +0.4% at 4 (the sum of two measured ratios, not a direct run), above
the 0.3% and 0.9% floors only at 1 thread. Against main it is +2.5% at 1
thread.

Instructions per call at 1 thread (M; `/usr/bin/time -l`, 20 and 100
iterations), main 8b5c28b / f3fc8c4 / far-end: `early-stop-finditer` 14.73 /
16.21 / 16.32, `early-stop-scanner` 14.68 / 16.16 / 16.23, `finditer-words`
599.49 / 626.48 / 628.83, `finditer-markers` 32.61 / 33.63 / 33.61,
`finditer-first` 0.011 / 0.022 / 0.028, `scanner-words` 627.44 / 659.59 /
661.54. The probes were never the main instruction cost. Throwaway builds
of `finditer-markers` (9470b0e = 33.05-33.08M): probes always answering yes
33.39-33.44M (+1%); probes always yes and no cap shrink 33.31M (+0.7%); far-end
probe 33.53-33.57M (+1.4%). So +0.7% of instructions is the loop
restructuring and the earlier cap and is there with every probe off; the
probes are about 0.4% (0.6% under halving) and the cap shrink about 0.2%. It
is the only form that shows it because its time is the engine's, and 370 B
gaps make every refill's probe a visible share; the dense forms are paced by
`Match` construction and the early-stop forms run no loop to speak of.

Early-stop gap isolated, 2026-12-22 (macOS, Python 3.15, release builds;
instructions retired with `/usr/bin/time -l` at 100 and 2,100 iterations of
a loop of pulls, the minimum of 5-7 processes, because one process differs
from the next by about 5% and two builds by up to 3% from code layout; wall
in a plain loop, the minimum of 5-7 processes alternating the builds).
Pattern `a`, `bytes`; pulls per iteration in the first column.

| Case | main | 1b9aac4 | delta |
|---|---|---|---|
| finditer, held, 1,000 pulls of `b"a " * 1000`: instructions per pull | 1,889-1,895 | 1,992-1,997 | +100 |
| scanner, held: instructions per pull | 1,902-1,935 | 2,026-2,054 | +110 to +150 (layout noise 30) |
| finditer, held: wall per pull | 90.6-92.5 ns | 98.0-99.8 ns | +8 to +9 ns |
| scanner, held: wall per pull | 91.4-91.8 ns | 102.6-106.3 ns | +11 to +15 ns |
| repro, 2,049 pulls (finditer): instructions | 3.99-4.04M | 4.19-4.25M | +211k (+105 a pull) |
| repro, 2,049 pulls (scanner): instructions | 4.03M | 4.33M | +297k |
| repro, 2,049 pulls (finditer): wall | 192.0 us | 209.9 us | +9.3% |
| repro, 2,100 pulls (finditer): wall | 197.8 us | 219.1 us | +10.8% |
| refill pull alone (the 2,050th), wall | 0.1 us | 3.3-3.4 us | +3.3 us |
| dense `b"a " * 200000`, 100,000 pulls, finditer: instructions per pull | 1,986-1,998 | 2,096-2,117 | +111 to +119 |
| same, scanner | 1,998-2,024 | 2,136-2,138 | +111 to +140 |
| same, finditer: wall per pull | 97.5 ns | 108.2-109.7 ns | +11 to +12 ns |
| same, scanner: wall per pull | 97.3-97.5 ns | 126.7-129.1 ns | +29 to +32 ns |

The refill pull alone (finditer, 4,000 repetitions): 3.4 us on 1b9aac4, 1.5
us with the probes replaced by a closure that scans nothing, 1.8 us with the
probes and `reserve(batch - 1)` both removed (so the `reserve` is within
0.3 us of nothing). Window sizes 4, 8, 16 and 64 KiB: the difference between
2,100 and 2,049 pulls is 130k, 135k, 135k and 157k instructions (main
104k), the 27k between 4 and 64 KiB being the probes. Cumulative throwaway
builds of 1b9aac4 on the held loop (finditer / scanner instructions per
pull; finditer / scanner wall per pull), each removing one piece:

| Build | instructions | wall ns |
|---|---|---|
| main | 1,891 / 1,935 | 90.6 / 91.5 |
| 1b9aac4 | 1,995 / 2,028 | 99.4 / 106.3 |
| no `covered`/`fetched` accounting | 1,981 / 2,045 | 100.1 / 104.9 |
| and no `refilling`/`pop`/`exhausted`/`looks_ahead` prelude | 1,961 / 2,045 | 100.9 / 104.5 |
| and `#[inline(always)]` on `step_one`, `take` | 1,935 / 1,998 | 96.7 / 99.1 |
| and a plain `try_borrow_mut` for `borrow_scan` | 1,935 / 1,931 | 94.9 / 98.0 |
| and no `to_py_units` call on the `bytes` path | 1,934 / 1,934 | 93.3 / 98.0 |

`#[inline(always)]` on `step_one` and `take` alone (the change made), 1,000
held pulls and the dense loop, the minimum of 6-7 processes:

| | 1b9aac4 | inlined | main |
|---|---|---|---|
| finditer held, instructions per pull | 1,992 | 2,046 | 1,889 |
| scanner held, instructions per pull | 2,026 | 2,051 | 1,904 |
| finditer held, wall per pull | 99.8 ns | 99.7 ns | 90.6 ns |
| scanner held, wall per pull | 103.3 ns | 103.0 ns | 91.4 ns |
| finditer dense, instructions per pull | 2,096 | 2,102 | 1,986 |
| scanner dense, instructions per pull | 2,138 | 2,169 | 1,998 |
| finditer dense, wall per pull | 108.2 ns | 105.5 ns | 97.5 ns |
| scanner dense, wall per pull | 126.7 ns | 110.2 ns | 97.5 ns |

Inlining only `take` or only `step_one` was no better (scanner held 128.2 ns
with only `take` inlined, one process set; the pair is the measured form),
and `#[inline(never)]` on `refill` and `fill` on top of the pair gave no
change (scanner held 103.1 ns, finditer 100.1 ns).

`ab.py` wall, the six forms, 8 samples (16 for `finditer-markers`), ratio of
the inlined build to the baseline named, 95% interval in brackets. "Floor"
is 1b9aac4 against an identical-source rebuild (the same tree with symbols
kept), run the same way. `early-stop-scanner` is 1-2% above its floor at 4
and 8 threads; no other form is above its floor by more than its interval.

| Form | threads | vs 1b9aac4 | floor | vs main |
|---|---|---|---|---|
| early-stop-finditer | 1 | +0.4% [-0.6, +3.9] | +0.4% | +14.6% [+13.0, +18.3] |
| early-stop-finditer | 4 | +0.4% [-0.5, +2.1] | +1.3% | +20.2% [+19.3, +21.7] |
| early-stop-finditer | 8 | +0.1% [-0.6, +1.1] | +1.1% | +17.4% [+13.9, +20.9] |
| early-stop-scanner | 1 | +1.3% [-0.1, +1.6] | -0.1% | +22.7% [+21.5, +23.7] |
| early-stop-scanner | 4 | +1.3% [+0.2, +2.0] | +0.8% | +26.4% [+25.1, +28.4] |
| early-stop-scanner | 8 | +2.3% [+1.5, +2.5] | +0.4% | +26.5% [+23.3, +28.9] |
| finditer-words | 1 | -1.1% [-2.1, -0.5] | +0.6% | +3.8% [+3.2, +4.0] |
| finditer-words | 4 | -1.5% [-3.0, -1.3] | +1.8% | -45.6% [-46.3, -45.2] |
| finditer-words | 8 | -1.8% [-3.4, -1.4] | +1.9% | -46.3% [-47.1, -45.6] |
| scanner-words | 1 | -0.4% [-1.3, +1.9] | +0.7% | +7.4% [+4.0, +8.8] |
| scanner-words | 4 | -0.8% [-2.3, +0.9] | +0.1% | -41.4% [-42.0, -40.4] |
| scanner-words | 8 | -1.1% [-1.8, -0.2] | +0.5% | -40.2% [-41.1, -39.9] |
| finditer-markers | 1 | -0.2% [-0.3, -0.0] | +0.1% | +2.1% [+1.8, +2.4] |
| finditer-markers | 4 | -0.3% [-1.1, +0.1] | +0.2% | -70.2% [-70.3, -70.1] |
| finditer-markers | 8 | -0.5% [-1.2, +1.8] | +1.6% | -76.8% [-77.0, -76.0] |
| finditer-first | 1 | +0.8% [-0.5, +1.6] | -0.2% | +5.3% [+3.9, +7.5] |
| finditer-first | 4 | +1.8% [-8.6, +12.7] | +6.2% | -2.0% [-19.0, +12.7] |
| finditer-first | 8 | +2.0% [-5.9, +11.9] | -6.5% | +3.5% [+0.7, +11.5] |

`finditer-first` at 4 and 8 threads is a call of about 1 us, and its
interval and floor are wider than any ratio on the row.

Inlining made deterministic, 2026-12-22 (macOS, Python 3.15, release builds
from a tree with `touch src/*.rs` before each build, `.so` md5 values
compared; wall per pull is the minimum of 9 alternating processes,
instructions the minimum of 5). "e00af75" is the tree the change starts
from, "eF3" the same structure with the helpers left to the inliner. Pattern
`a`, `bytes`; 1,000 held pulls, or the dense `b"a " * 200000` loop, or the
1,023 pulls after a refill; the pull served from the buffer is a pop, main
searches there.

| | main | e00af75 | eF3 | change |
|---|---|---|---|---|
| finditer held, wall per pull | 90.5 ns | 99.7 ns | 95.8 ns | 95.0 ns |
| scanner held, wall per pull | 91.4 ns | 106.8 ns | 96.5 ns | 94.9 ns |
| finditer held, instructions per pull | 1,887 | 2,020 | 1,946 | 1,949 |
| scanner held, instructions per pull | 1,908 | 2,051 | 1,945 | 1,973 |
| finditer dense, wall per pull | 99.8 ns | 111.3 ns | 105.9 ns | 104.5 ns |
| scanner dense, wall per pull | 100.7 ns | 116.0 ns | 106.8 ns | 106.9 ns |
| finditer, pull from the buffer | 90.5 ns | 76.7 ns | 75.6 ns | 74.9 ns |
| scanner, pull from the buffer | 91.0 ns | 81.2 ns | 77.6 ns | 76.9 ns |
| refill pull (1,023 matches) | 0.08 us | 22.9 us | 22.8 us | 22.9 us |
| `split`, 100 KB, per call | 941 us | 956 us | 939 us | 945 us |
| `sub`, 100 KB | 261 us | 260 us | 256 us | 255 us |
| `sub` with a callable | 3,158 us | 3,148 us | 3,113 us | 3,134 us |
| `findall` | 984 us | 980 us | 978 us | 1,003 us |
| `next(finditer)`, `scanner.match()` | 0.22, 0.20 us | 0.22, 0.22 us | 0.22, 0.21 us | 0.22, 0.21 us |

`findall` is +2.6% over eF3 in this run and +1.5% in a second one (989
against 974 us) while its instructions are equal (14,981M against 14,966M for
eF3 and 14,981M for main, over 700 calls of each; `split` 14,646M, 14,628M,
14,632M; `sub` 3,618M for the change, 3,612M for eF3, 3,612M for main and
3,612M for e00af75, `sub` with a callable 42,876M, 42,925M, 42,922M,
42,872M; minimum of 5 processes, `/usr/bin/time -l`). That is consistent
with code layout, not shown to be. A held pull is still +4.5 ns (finditer)
and +3.5 ns (scanner) and +62 to +65 instructions above main in the table
above, and a pull from the buffer is about 15 ns faster than main's search;
the change does not close the held gap.

Determinism, on builds with symbols (`strip = false`): `nm -n` lists no
`step_one`, `cpython_step`, `anchored_step`, `step_source`, `per_step` or
`next_boundary` symbol in the tree itself, and in builds with one more call
site of `step_one::<false>` (in `search_buffered`), with a bigger `search`
(the buffer's pop inline), and with both. eF3 with one more call site and
none of the attributes has two `step_one` closure symbols (`E0`, `Es_0`).
Against the build with one more call site and the attributes it is +2.5 ns
(finditer) and +0.9 ns (scanner) per held pull and +31 / +9 instructions.

| Build | finditer / scanner wall per held pull | instructions |
|---|---|---|
| tree | 92.5 / 94.2 ns | 1,946 / 1,952 |
| one more call site | 94.0 / 96.1 ns | 1,945 / 1,968 |
| bigger `search` | 94.8 / 96.1 ns | 1,956 / 1,956 |
| both | 95.3 / 95.5 ns | 1,985 / 1,959 |
| eF3 plus one more call site (closures out of line) | 96.5 / 97.0 ns | 1,976 / 1,977 |
| main | 91.0 / 92.4 ns | 1,887 / 1,908 |

The perturbed builds with the attributes stay within 2.8 ns of the tree
(the "tree" row is the build with symbols, a separate run from the table
above) and their pulls from the buffer within 2.3 ns (74.9 to 77.2 ns
finditer, 77.2 to 78.7 ns scanner, three of the builds); they execute up to
39 instructions more (2%) and take up to 2.8 ns longer (3%). Across this
change's builds a held pull is +1.5 to +4.6 ns above the main measured
nearby (finditer / scanner: the tree +1.5 / +1.8 and +2.0 / +4.6 with symbols
in two runs, +4.5 / +3.5 stripped; the perturbed builds +3.0 to +4.3 / +3.1 to
+3.7). The cause of that spread is not
isolated. Two builds of the same code that differ only in the line numbers
in panic messages (comments changed) measured 1,969 and 1,942 instructions
per finditer held pull (1,976 and 1,948 scanner), so a spread of that size
exists between builds with no change to the code. Forcing the chain through
`Engine::with` inline (an `#[inline(always)]` on `with`, `drive` and the
closures of `captures_spans_*`) was 3 to 5 ns slower than leaving the
engine call a call, and is not in the change.

Early-stop wall time of the committed change (d52d98b) against main
(8b5c28b), 2026-12-22. The driver is the `ab.py` of branch `bench/fast-ab`
(f01a3cb), with this branch's forms merged into its `synthetic.py`:
`ab.py --bench synthetic --forms early-stop-finditer,early-stop-scanner
--threads 1,4,8`. It takes 8 to 30 pairs a row and stops when the half-width
of the interval is 0.5% or less; the 4-thread rows and `early-stop-scanner`
at 8 threads reached 30 pairs first. The floor is the change against a
second build of it with 300 comment lines added (`.so` md5 values
different). macOS, not pinned. The other forms were not re-run on this
commit.

| Form | Threads | main | change | ratio | 95% interval | floor | pairs |
|---|---|---|---|---|---|---|---|
| early-stop-finditer | 1 | 153.0 us | 162.2 us | +6.0% | [+5.4, +6.3] | +0.3% [-0.1, +0.8] | 24 |
| early-stop-finditer | 4 | 609.1 us | 677.6 us | +11.3% | [+10.7, +12.3] | +0.0% [-0.7, +1.0] | 30 |
| early-stop-finditer | 8 | 1240.2 us | 1374.7 us | +10.6% | [+10.0, +10.9] | -1.2% [-3.0, +1.1] | 29 |
| early-stop-scanner | 1 | 151.3 us | 162.4 us | +7.2% | [+6.8, +7.8] | +0.4% [-0.2, +0.6] | 12 |
| early-stop-scanner | 4 | 606.4 us | 680.2 us | +12.2% | [+11.1, +13.0] | -0.1% [-0.9, +0.7] | 30 |
| early-stop-scanner | 8 | 1221.4 us | 1375.9 us | +12.2% | [+11.5, +13.3] | -0.1% [-3.4, +2.0] | 30 |

Short calls, since `captures_spans_*` and `anchored_spans` are now
`#[inline(never)]` for `search`, `match`, `prefixmatch` and `fullmatch`
too. Pattern `a(b)` (`a(b)c` for `fullmatch`) on 4-6 byte haystacks, text
and `bytes`, hit and miss; e00af75 against the change (stripped builds), and
the e00af75 binary against itself ("A/A"). Wall: the minimum of 7 processes
of the best of 7 runs of 100,000 calls, alternating the builds. Instructions:
the minimum of 5 processes, per call from runs of 200,000 and 20,000
calls. Command: `shortm.py SIDES ROUNDS wall|instr` (throwaway script).

| Call | wall e00af75 / change / A/A (ns) | instructions e00af75 / change |
|---|---|---|
| `search` str hit | 155.5 / 154.5 / 156.1 | 3,028 / 3,015 |
| `search` str miss | 61.5 / 61.2 / 61.6 | 1,412 / 1,421 |
| `search` bytes hit | 142.2 / 143.2 / 141.8 | 2,796 / 2,798 |
| `search` bytes miss | 55.3 / 55.3 / 55.4 | 1,283 / 1,279 |
| `match` str hit | 133.0 / 133.6 / 132.9 | 2,462 / 2,458 |
| `match` str miss | 64.1 / 65.4 / 64.4 | 1,470 / 1,473 |
| `match` bytes hit | 117.9 / 117.6 / 118.3 | 2,261 / 2,250 |
| `match` bytes miss | 58.2 / 58.0 / 58.6 | 1,338 / 1,324 |
| `prefixmatch` str hit | 132.9 / 133.8 / 133.6 | 2,457 / 2,453 |
| `prefixmatch` str miss | 64.7 / 65.2 / 65.1 | 1,474 / 1,474 |
| `prefixmatch` bytes hit | 119.5 / 118.0 / 118.5 | 2,265 / 2,266 |
| `prefixmatch` bytes miss | 58.3 / 58.1 / 58.6 | 1,337 / 1,341 |
| `fullmatch` str hit | 133.0 / 132.0 / 132.4 | 2,488 / 2,512 |
| `fullmatch` str miss | 70.6 / 69.9 / 70.3 | 1,553 / 1,549 |
| `fullmatch` bytes hit | 122.4 / 121.9 / 122.9 | 2,325 / 2,314 |
| `fullmatch` bytes miss | 63.5 / 63.2 / 63.8 | 1,414 / 1,413 |

Instructions differ by -1.1% to +1.0% (the A/A spread is up to 14, on
`fullmatch` str hit). Wall differs by -1.5 to +1.3 ns, and the A/A spread is
up to 1.0 ns. The calls that are slower are `search` bytes hit (+1.0 ns,
+0.7%), `prefixmatch` str hit (+0.9 ns) and `match` str (+0.6 ns on a hit
and +1.3 ns on a miss here). In 15 further rounds `match` str is +1.3 ns
(+1.0%) on a hit and +0.8 ns (+1.2%) on a miss (131.8 against 133.1, 64.5
against 65.3) with an A/A spread of 0.1 ns, so it is the one case beyond the
spread. `prefixmatch` runs the same function (`match_from`) and shows +0.2 ns
on a hit and on a miss in those rounds. Against the e00af75 symbol build (11
rounds) the tree is +2.0 ns on a `match` str hit and +0.9 on a miss; without
the `#[inline(never)]` of `anchored_spans` and `captures_spans_*` it is +3.8
and +1.2; in another run without `#[inline(always)]` on `per_step` it is +1.6
and 0.0 where the tree was +1.5 and +0.7. Neither attribute is the cause;
the cause is not isolated and no code was changed for it.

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
- `spec/docs/architecture.md:140-160` — the probe paragraph now describes
  the far-end probe (up to four far probes a refill, the batch ending past
  the covered span, the past-cover return reporting `x`, a search inside a
  missed span ending the batch unprobed, the unchanged miss reporting the
  mark): read `scan_ahead` and `AHEAD_FAR_BYTES` in `src/regex.rs`; the
  seven Rust unit tests in `regex::tests` check each statement against the
  code (each fails with its branch broken), and the mark test reaches the
  paths. Searched `rg -n "halv|half" src/regex.rs spec/docs
  tests/test_scan_ahead.py`: no hit left about the probe.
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
- [open] The early-stop forms are 6-12% slower than main (8b5c28b) in wall
  time at 1, 4 and 8 threads (Evidence, d52d98b: `early-stop-finditer`
  +6.0% / +11.3% / +10.6%, `early-stop-scanner` +7.2% / +12.2% / +12.2%).
  Before the split of `search` they were 14-27% slower (+14.6% / +20.2% /
  +17.4% and +22.7% / +26.4% / +26.5%). Isolated on that earlier build,
  2026-12-22: about 85% of it was the pulls that hold the
  GIL before the gate opens (+9 ns for finditer, +11 to +15 ns for the
  scanner, 2,049 times; +100 instructions a pull: about 14 the
  accounting, 20 the prelude in `ScanCursor::search`, 26-47 the outlined
  `step_one`/`take`, and about 40 unexplained, within build-to-build
  noise), and about 15% is the refill pull (+3.3 us, of which the far
  probes are 1.9 us and the rest the refill's other searches, which main
  does later). The probes are the price of the byte bound (about 0.45
  instructions a byte over 60 KiB) and stay. The inlining that was tried
  does not move these forms; the accounting and prelude cost no wall time
  when removed. The inlining is no longer left to the compiler (Done,
  2026-12-22: a held pull is +1.5 to +4.6 ns above main across the builds
  measured); what is left is a few ns a pull that no one
  piece explains; the next step would be restructuring so that the `Match` is
  built where the span is found (the `Taken` tuple and the `Spans`
  copies), which would need a measured saving before it is worth the
  change.
- [open] `finditer-markers` still costs +0.6% at 1 thread against 9470b0e
  and +2.5% against main; +0.7% of instructions is there with every probe
  off (the restructured `scan_ahead` loop and the earlier cap). A profile of
  the loop would show where.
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
