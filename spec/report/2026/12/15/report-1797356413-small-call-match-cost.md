## Report on task: Close the fixed per-`Match` gap to `re` on small calls (ticket 24)

### Done

- Added `benchmarks/small_call.py`: one process times a short ASCII and
  non-ASCII `search`, `is_match`, a 3-character window of a warm
  1M-character string (match and miss) and the `\w+|.` lexer loop (non-ASCII
  and ASCII, 200K new characters) for `re` and rurex side by side. `--row`
  runs one row for `/usr/bin/time -l` instruction counts.
- Profiled a short non-ASCII `search` with macOS `sample` on a symbolized
  build and split it into the six parts of the ticket (table under
  Evidence). The instruments were present (`sample`, `xctrace`), so no install was needed.
- `src/regex.rs`, `src/engine_cache.rs`:
  - a pattern without groups reads its match through `find_at` /
    `Search::find_anchored_at` (`single_span`) in `spans_at_text`,
    `spans_at_bytes` and `anchored_spans`, with no capture-slot fill;
  - `to_py_spans` converts one span with two counts;
  - `search_from` passes the scanned window `eb - pb`, not the text up to
    `eb`, to `maybe_detach` (text and bytes), so a short window of a large
    string no longer releases and re-takes the GIL.
- Tests: `tests/test_per_call_costs.py::test_a_scan_releases_the_gil_for_the_window_it_scans`
  (`search`, `fullmatch`, and `fullmatch` on a VERBOSE pattern ending in a
  comment, which takes the plain-search fallback; `str` and `bytes`; failed
  on the old gate, passes now);
  `tests/test_window_conversion.py` no longer discards the `detached` counter
  in `test_ascii_pos_near_the_end_does_the_work_of_pos_zero`, so it also
  asserts the two windows detach the same.
- Second round (lead decision to close AC3): `utf8::probe` / `StrProbe`
  reads a `str` header once, and `text_view` (`src/regex.rs`) replaces the
  `is_ascii_obj` + `view_window` + `text_endpos` triple in `match`,
  `fullmatch`, `search`, `count`, `findall` and `finditer`. The warm cursor
  (`src/utf8.rs`) is now `CURSOR_AT` (plain data, no destructor check) plus
  `CURSOR_HOLD` (the strong reference, touched only when the cursor moves to
  another string); `Hold::drop` clears `CURSOR_AT` first.
- Review round: (1) both branches of `fullmatch_from`'s plain-search
  fallback passed `eb` to `maybe_detach`, now `eb - pb`; (2) the group-less
  test was `Locs::len() == 1`, which is 0 while the scratch holds no match,
  so a fresh bundle or one after a miss took the captures path; it is now
  `Search::groupless()` (`captures_len() == 1` of the engine); (3)
  `finditer_from` uses `text_endpos`; (4) `architecture.md` wording; (5) a zero-group `Match` test against `re`. Regression tests:
  the fullmatch cases above and `regex::tests::a_pattern_without_groups_never_fills_the_capture_scratch`
  (both failed before the fix for the reported reason), and
  `tests/test_match.py::test_a_match_without_groups_reports_the_whole_match_only`
  (coverage gap; passed before the fix).
- The rules that stay true are in `spec/docs/architecture.md` (the window
  gate of the GIL release, the cursor's two cells and `text_view`, the
  group-less path through `find_at`, the two-count span conversion); this
  report records the profile, the four decisions with their reasons, the
  tried-and-dropped micro-changes and the result (Evidence). The lexer
  acceptance criterion is still not met (1.15-1.17), and the
  non-ASCII `search` criterion is marginal (see AC2).

### Evidence

The profile, the four decisions with their reasons, the measurements and the
alternatives that were tried or rejected. The rules that stay true are in
`spec/docs/architecture.md` (docs checked below).

#### Context

After the window-bounded transcode and the warm `pos` cursor, a short `search` or `match` no longer depends on the length of
the string, but one that returns a `Match` still cost more than `re`'s.
The ticket measured 35-55 ns on Python 3.14.7 with the GIL. The call with no
match and `is_match` were already faster than `re`, so the engine scan was
not the suspect.

The profile below splits one `search(s)` of `\w+` on the 15-character
non-ASCII string `"héllo wörld, 42"`. It comes from macOS `sample` on a
build with symbols (`CARGO_PROFILE_RELEASE_STRIP=false
CARGO_PROFILE_RELEASE_DEBUG=line-tables-only maturin build --release`) over
a `map(search, repeat(s))` loop, on Python 3.15.2 with the GIL, Apple
silicon. Each part is the self time of the frames that belong to it,
scaled to the wall time of the same build; read it to about 5 ns. `re` is
sampled the same way.

| part | rurex before | rurex after | `re` |
|---|---:|---:|---:|
| argument parsing | 11 | 11 | 3 |
| haystack access | 12 | 12 | 16 (`state_init`) |
| engine scan | 45 | 47 | 44 (`sre_search`) |
| span computation | 7 | 2 | in the scan |
| offset conversion | 22 | 7 | none |
| `Match` construction and disposal | 23 | 24 | 14 (`pattern_new_match`) |
| call glue (`search_from`, the pymethod) | 16 | 16 | in the first row |
| mark buffers freed (`state_fini`) | none | none | 36 |
| wall time of the call | 142 | 126 | 114 |

Two findings changed the plan the ticket started from:

- The gap was in the offset conversion, not in building the `Match`. A
  group-less match went through the general conversion (copy the offsets,
  sort, drop duplicates, count between them, binary-search each span), which
  was 16% of the call. That is the 20 ns that a non-ASCII `str` cost more
  than an ASCII one.
- The row the ticket measured at 197 ns against `re`'s 92,
  `search(s, 900_000, 900_003)` on a warm 1M-character string, paid a GIL
  release and re-acquire on every call (17 ns on the no-match row and 38 ns
  on the match row, as the wall time fell once the gate was fixed).
  `search_from` passed the length of the text up to the window end, 1.8 MB,
  to the 4 KB gate instead of the 3 characters it scans.

On this machine `re`'s ASCII call is not 94 ns. It is 114 ns, because
macOS 27's allocator makes the free of `re`'s mark buffers a third of its
call (`state_fini` above). The ASCII gap the ticket saw (35 ns) is 7 ns
here (121 ns against 114 ns), so the bulk of what is left is the non-ASCII part.

#### Decision

1. **A pattern without capture groups reads its match from `find_at`, not
   from the captures path.** `spans_at_text`, `spans_at_bytes` and
   `anchored_spans` (all in `src/regex.rs`) test `Search::groupless()`, the
   pattern's own group count, and build the one span from the `Found`
   (`single_span`), skipping the slot fill and `text_spans_of`. The test is
   not `Locs::len()`, which is 0 while the scratch holds no match (a fresh
   bundle, or one whose last search missed) and would send those calls down
   the captures path. The anchored form is a new `Search::find_anchored_at`
   (`src/engine_cache.rs`), the counterpart of `captures_anchored_at`.
   Every caller of these functions gets it: `search`, `match`, `fullmatch`
   (on the anchored engine), `finditer` and the scanner's `search` (through
   the refill), the scanner's `match`, `sub`, `subn` and `split`.
2. **`to_py_spans` converts one span with two counts.** A pattern without
   groups has one span, already ordered, so the sort, the dedup and the
   binary searches are not needed. The general path stays for two or more
   groups.
3. **`search` and `fullmatch` gate the GIL release on the window they
   scan.** `search_from` and both branches of `fullmatch_from` (the anchored
   engine and the plain-search fallback for a VERBOSE pattern that ends in a comment) pass `eb - pb`, the
   window, to `maybe_detach`, as `count_from` and `findall_from` already
   did. The fallback passed `eb`, the text up to the window end. A
   three-character window of a large string keeps the GIL; a
   whole-document call still releases it.
4. **A `str` header is read once per call, and the warm cursor has no
   destructor on its hot path.** This revises the implementation of
   the cursor's implementation and leaves its behavior alone. `view_window`, `is_ascii_obj`
   and `text_endpos` each read the string's PEP 393 state at a call site
   (`warm_units` read it a third time); `utf8::probe` now reads it once
   into a `StrProbe` (ASCII bit, length in characters, UCS data and kind,
   the UTF-8 cache pointer), and `text_view` in `src/regex.rs` answers all
   three from it: the window, whether offsets coincide, and the `endpos` a
   `Match` reports. `search`, `match`, `fullmatch`, `findall`, `count` and
   `finditer` call it. The cursor is two thread-locals instead of one
   `Cell<Option<Cursor>>`: `CURSOR_AT` is plain data (string address,
   character index, byte offset), read on every call with no destructor
   check, and `CURSOR_HOLD` owns the strong reference and is touched only
   when the cursor moves to another string. `CURSOR_AT` names a string only
   while `CURSOR_HOLD` holds it; the hold's destructor clears `CURSOR_AT`
   first, so a thread that is exiting cannot leave an address that nothing
   keeps alive. The old string is still released after both cells hold the
   new entry.

#### Result

Same machine, best of 15, `.venv/bin/python benchmarks/small_call.py
--repeat 15` (release build, no PGO). "Decisions 1-3" is the build before
decision 4; "final" is the build after decision 4 and the review fixes.
"Before" ratios are per-run ratios, each against `re`'s time in the same
run, so they can differ from the ns columns divided. A "decisions 1-3"
range covers 3 runs (the window rows) or 6 runs (the others); a "final"
range covers 3 runs. Ratios move 0.04 between runs of one build on this
loaded machine.

| call | `re` | before | decisions 1-3 | final |
|---|---:|---:|---:|---:|
| `search`, short ASCII `str` | 114 ns | 121 ns (1.04) | 120 ns (1.04-1.05) | 116 ns (0.97-1.02) |
| `search`, short non-ASCII `str` | 113 ns | 142 ns (1.23) | 125-126 ns (1.08-1.12) | 122 ns (1.01-1.08) |
| `is_match`, non-ASCII | 113 ns | 33 ns | 33 ns | 33 ns |
| `search(s, 900_000, 900_003)`, match | 109 ns | 198 ns (1.80) | 151-153 ns (1.35-1.41) | 142 ns (1.23-1.31) |
| same window, no match | 60 ns | 121 ns (1.97) | 104 ns (1.75) | 77 ns (1.21-1.32) |
| lexer loop `\w+\|.`, 200K new non-ASCII chars | 12.8 ms | 16.6 ms (1.29) | 15.3-15.6 ms (1.18-1.22) | 14.8-14.9 ms (1.15-1.17) |
| same loop on 200K ASCII chars | 13.2 ms | not run | 14.4-14.5 ms (1.06-1.08) | 14.1-14.2 ms (1.07-1.08) |

"Final" is the build after the review fixes (decision 1 tests the pattern's
group count, decision 3 covers `fullmatch`). In one final run `re`'s
ASCII `search` took 120 ns (114 ns in the table), which is where 0.97
comes from.

Instructions retired (`/usr/bin/time -l`; per call, the difference between
runs of 2M and 1M calls; per loop, the difference between runs of 5 and 1)
show the same direction without layout noise:

| | base (`9a68a93`) | decisions 1-3 | final | `re` |
|---|---:|---:|---:|---:|
| non-ASCII `search`, per call | 2786 | 2513 | 2505 | 2272 |
| `search(s, 900_000, 900_003)`, match | 3770 | 2911 | 2856 | 2407 |
| same window, no match | 2324 | 1753 | 1672 | 1435 |
| lexer loop, non-ASCII, M per 200K tokens | 337.5 | 311.8 | 305.2 | 295.9 |
| lexer loop, ASCII, M per 200K tokens | not run | not run | 284.7 | 297.0 |

The ASCII `search` is within 10% of `re`. The non-ASCII `search` is
marginal and not reliably within 10%: nine wall-time runs of the same path
span 1.01-1.13 (six of decision 4 before the review fixes, a build the
table does not show, at 1.07-1.13, and three of the final build at
1.01-1.08), and the instruction count is 2505 against `re`'s 2272 (1.10).
The review fixes did not move the path in steady state (the scratch is
filled after the first hit, so the row took the `find_at` path under the
old group test too), so the spread is run-to-run noise. **The lexer loop on
non-ASCII text is not within 10%** (1.15-1.17 in the final build, 1.29
before the ticket); on ASCII text it is within 10% in every recorded run
(1.06-1.08). Decision 4 took the windowed miss row from 104 to 77 ns and
6.6M instructions off the lexer, but not enough wall time for the loop.

What is left is the non-ASCII path of a `match(s, pos)` call, about 100
instructions per token beyond the ASCII loop (305.2M against 284.7M):
`text_window` and its unit count (5% of the samples of one `match` call),
the cursor writes, the second character count in `to_py_spans` (3%), and a
`Match` construction that costs 7 ns in `create_class_object` plus its
disposal. The ASCII loop executes fewer instructions than `re` (284.7M
against 297.0M) and still runs 7% longer, so part of the remaining gap is
not instruction count.

#### Alternatives rejected

- **Skip the slot machinery inside the engine** (call the hybrid DFA
  directly for a pattern without groups): `search_slots` already takes
  `search` when the caller asks for no explicit slot
  (`regex-automata` 0.4.18, `meta/strategy.rs`, `Core::search_slots`), so
  the saving is the slot fill and the span copy, which decision 1 removes.
- **Smaller changes that measured nothing**, each tried and dropped: an
  exact-`int` shortcut for `pos`/`endpos` in `WindowIdx`, a scalar sum for
  runs below 16 units in `Units::utf8_len`, returning the anchor's byte
  offset when `to == chars` in `WarmText::bytes_before` (tried before and
  after decision 4; the anchor is the last call's `pos` and the next `pos`
  is one token further, so a loop never lands on it), and counting
  characters as non-continuation bytes instead of `str::chars().count()`.
  None changed the wall time beyond the noise of a loaded laptop; the last
  one moved the instruction count of a non-ASCII `search` by 1.4%, and it
  dropped the char-boundary check on the slice.
- **Relaxed atomics in the engine-cache handoff**, as an experiment to size
  it: replacing the `swap` and the release store of `Handoff::take` and
  `Held::drop` with a load, a store and a relaxed store left the lexer at
  14.7 ms, so the engine-cache handoff is not the missing time.
- **Moving the cursor to the end of each match**, so that the next call of
  a loop finds its `pos` at the anchor and counts nothing: the count it
  would save is 5% of a `match` call, and the update is a thread-local
  write on the way out. About 2 ns net, not enough to reach AC3 alone, and
  it widens the cursor from "where the last window started" to
  "where the last match ended". Not done.
- **A smaller `Match`** (two inline spans, or spans as `u32` pairs):
  `Match` keeps four inline slots so that up to three groups allocate
  nothing, and a `u32` pair cannot hold a text over 4G characters.
- **Folding `utf8_of_filtered`'s own `inspect` into the probe**, so that the
  header is read once for the whole call and not twice: the second read is
  a hit on the same cache line, about 30 instructions, and `HayKeep` would
  have to carry the probe through `Hay::Text`, which every text method
  matches on.

### Acceptance criteria

| criterion | procedure | result | met |
|---|---|---|---|
| AC1 profile | `sample` on `CARGO_PROFILE_RELEASE_STRIP=false CARGO_PROFILE_RELEASE_DEBUG=line-tables-only maturin build --release`, loop `map(search, repeat(s))`, `re` sampled the same way | Evidence table | yes |
| AC2 short `search` within 10% | `.venv/bin/python benchmarks/small_call.py --repeat 15`, 3 runs after the review fixes (6 runs before them: ASCII 1.01-1.07, non-ASCII 1.07-1.13) | ASCII 0.97-1.02; non-ASCII 1.01-1.08 in these 3 runs and 1.07-1.13 in the 6 earlier ones, so 9 runs of the same path span 1.01-1.13; instructions retired 2505 against `re`'s 2272 (1.10) (before the ticket: 1.04 and 1.23) | ASCII yes; **non-ASCII marginal, not reliably met**. The review fixes did not move it: in steady state the row took the `find_at` path under the old group test too, so the spread is run-to-run noise |
| AC3 lexer within 10% | same command, `lexer-200k` and `lexer-ascii-200k` | non-ASCII 1.15-1.17 (before 1.29, 1.17-1.19 before the review fixes); ASCII 1.07-1.08 | **no** |
| AC4 `Match` unchanged | `make fmt clippy rust-test test-all` after the review fixes: cargo 104 passed, 16093 (counters build) and 11305 (plain build) pytest passed, CPython `test_re` 77 passed, rustregex and divergences 3484 passed; `same_match` in `tests/test_window_conversion.py` compares span, regs and groups with `re` over every window, including group-less patterns on non-ASCII text | all pass | yes |
| AC5 no regression | instructions retired per call, original base (HEAD `9a68a93`, extension copied before any change) vs the final build, 200 KB doc, ASCII and non-ASCII, `findall`, grouped `findall`, `finditer`, grouped `finditer`, `sub` (literal, group, callable), `is_match`, `split`, scanner, `count` | spot check after the review fixes (findall, finditer, sub, sub-fn, is_match, split, scanner, count; ASCII and non-ASCII): every row -10.8% to +0.1%. Full earlier run: -10.8% to +1.3% except `is_match` non-ASCII, which read +15.6% in one 10-repeat run and 0.496-0.489 vs 0.492-0.487 M instructions in four 100-repeat runs (noise of a cold-transcode row); wall time of `split` 3.5 ms to 2.25 ms | yes |

### Docs checked

- `spec/docs/architecture.md:112` — a one-shot scan releases the GIL by the
  size of the window it scans — read `src/regex.rs:Regex::search_from`
  (`eb - pb`), `fullmatch_from` (anchored branch `hay = &s[pb..eb]`;
  fallback branch `eb - pb`, was `eb`), `findall_from` (`eb - pb`),
  `is_match` (no window, `s.len()`); `rg -n "maybe_detach\(" src/regex.rs`
  lists every site; tested by
  `test_a_scan_releases_the_gil_for_the_window_it_scans`.
- `spec/docs/architecture.md:154` — a warm string's offsets come from
  `text_view`; the cursor is `CURSOR_AT` / `CURSOR_HOLD`; `CURSOR_AT` names
  a string only while `CURSOR_HOLD` holds it; the old string is released
  after both cells hold the new entry; `text_view` reads the header once —
  read `src/regex.rs:text_view`, `src/utf8.rs:probe`, `Hold::drop`,
  `WarmText::remember`; `tests/test_pos_cursor.py` (thread exit, finalizer
  re-entry, eight threads) passes under `make test-all`.
- `spec/docs/architecture.md:252` — a pattern without groups builds its one
  span with `single_span` when `Search::groupless()`, and the callers it
  lists (`search`, `match`, `fullmatch`, `finditer`, scanner `search` and
  `match`, `sub`, `subn`, `split`) — read `src/regex.rs:spans_at_text`,
  `spans_at_bytes`, `anchored_spans` and their call sites
  (`rg -n "spans_at_text\(|spans_at_bytes\(|anchored_spans\(|captures_spans_" src/regex.rs`:
  `match_from`, `fullmatch_from`, `search_from`, `split_from`, `substitute`,
  `ScanCursor::fill`, `match_here`); `Search::groupless` and
  `find_anchored_at` in `src/engine_cache.rs`;
  `regex::tests::a_pattern_without_groups_never_fills_the_capture_scratch`.
- `spec/docs/architecture.md:261` — a match without groups takes two counts
  in `to_py_spans` — read `src/regex.rs:to_py_spans`.
- `spec/docs/architecture.md` (`count`, `findall` use `find_at` for group 0
  only) — searched `rg -n "find_at|captures" spec/docs`: still true, those
  paths were not touched.
- `spec/docs/dev.md:267` — `small_call.py` rows, `--row` and the counters
  refusal — ran it, and `rurex._counters` makes it exit (`hasattr` guard in
  `main`).
- `spec/docs/testing.md:34` — the work-counting list now names the window
  gate — `tests/test_per_call_costs.py` runs under `RUREX_REQUIRE_COUNTERS=1`
  in `make test-all`.
- `spec/docs/api.md:527` — the public contract of the warm cursor (one
  string per thread, kept alive, dropped at the next call) is unchanged by
  the two-cell cursor — read `src/utf8.rs:Hold`; no edit.
- `README.md:119` — the 4 KB GIL-release line is about the benchmark
  documents, not `pos` windows — unchanged.

### Spec amendments

- [acted] The rules of this change are in `spec/docs/architecture.md`.

### Future-task notes

- [acted] The non-ASCII `match(s, pos)` lexer loop is 1.15-1.17 of `re` after
  the header-probe and cursor refactor (was 1.18-1.22). The loop executes
  about 100 more instructions per token than the ASCII loop (305.2M against
  284.7M per 200K tokens; `re` 296M), from `text_window`'s unit count, the
  cursor write and the second character count; the ASCII loop executes
  fewer instructions than `re` and still runs 7% longer, so part of the gap
  is not instruction count (an experiment with relaxed atomics in the
  engine-cache handoff changed nothing). Untried: move the cursor to each
  match's end (about 2 ns), fold `utf8_of_filtered`'s `inspect` into the
  probe, shrink the `Match` object. Acted: `match` moves the cursor to its
  match's end, and the loop executes 0.7% more instructions than `re`
  (`report-1798018549-match-end-cursor.md`). A direct `m.end()` then takes it
  to 5.2% fewer (`report-1798032095-match-offset-calls.md`).
- [open] The window rows of the ticket table are still above `re`
  (`search(s, 900_000, 900_003)`: 1.23-1.31 on a match, 1.21-1.32 on a miss;
  the refactor took the miss row from 104 to 77 ns).
- [acted] The non-ASCII `search` row is marginal against `re` (9 runs span
  1.01-1.13; 2505 against 2272 instructions, 1.10). The fixed cost left is
  the same as for the lexer loop above: the header probe, `text_window`'s
  unit count, the cursor write and the second character count. Acted:
  `search_from` no longer copies its result through a closure, and the row is
  0.99-1.04 of `re`.
- [open] The ticket's absolute numbers (`re` 94 ns, a 35-55 ns gap) did not
  reproduce on macOS 27 with Python 3.15.2: `re`'s ASCII call is 114 ns here
  because `state_fini` frees its mark buffers through the system allocator
  (a third of its call). The before-change ASCII gap was 7 ns (121 ns against 114 ns). A comparison
  with `re` on Linux needs the benchmark host.

### Tooling/process

- [acted] Wall-time ratios on a laptop under load moved 0.04-0.05 between
  runs of the same build; instruction counts (`/usr/bin/time -l`, difference of two
  runs) were stable to 0.2%. Acted: the Evidence tables give ratios as ranges and
  backs the non-ASCII verdicts with instruction counts.
