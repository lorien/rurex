# Per-pattern cache handoff instead of per-thread engine clones

Date: 2026-11-27
Status: accepted (supersedes the per-thread-clone design of ADR-0019 and
the scratch location of ADR-0017; ADR-0019's finding that the shared
`regex` pool stops free-threaded scaling still holds)

## Context

ADR-0017 and ADR-0019 gave each thread a table of four slots, keyed by
a never-reused pattern id, holding a clone of the engine and its capture
scratch. A miss took the next slot round-robin and rebuilt the clone and
its lazy DFA from cold. Two ids per pattern (the engine and the
anchored `fullmatch` variant) made the effective limit lower than four.

A program that rotates through more patterns than the table holds
misses on every call. With Unicode `\w` patterns, one `search` costs
50.7 µs with five rotating patterns and 233 ns with four, against 750 ns
in `re`. The measured cliff (macOS, GIL, ns per call):

| rotating patterns | HEAD | `re` |
|---|---:|---:|
| 4 | 142 | 488 |
| 5 | 46,231 | 617 |
| 8 | 48,040 | 928 |
| 16 | 41,874 | 886 |
| 32 | 29,180 | 945 |

A lexer, router or validator with many patterns hits it, and so does an
application that spreads 20 or more patterns over `asyncio.to_thread`
workers: each worker thread rotates through all of them.

## Measurements

Five designs were built and measured next to each other: HEAD, and four
prototypes on the same engine configuration. All figures are macOS M2
Pro, unpinned development-machine figures (3 to 7 processes per cell,
median), not benchmark-host results and not the figures in
`docs/benchmarks.md`. Python 3.15 with the GIL, and 3.14t where stated.
After the rebase onto the group-read work, the chosen design was
measured again against the parent commit in one session (Python 3.14.7
with the GIL, 3.14.2 free-threaded; Unicode `\w` patterns, ns per
`search`): 1 pattern 883 -> 934, 4 patterns 513 -> 497, 5 patterns
35,806 -> 452, 8 patterns 35,834 -> 452, 32 patterns 35,901 -> 464 (`re`
about 400 to 700). Free-threaded `is_match` on one shared pattern, slowest
worker: 1 worker 52-62 -> 49-55, 4 workers 418-531 -> 439-555 (run-to-run
noise is of that size).

- **A**: the per-thread table as an LRU with 16 slots.
- **B**: per-pattern storage, one `thread_local::ThreadLocal` per
  pattern.
- **E1**: per-pattern handoff with one slot per engine.
- **E4**: per-pattern handoff with four slots per engine (the decision).

All of A, B, E1 and E4 use `regex_automata::meta::Regex` with an explicit
`meta::Cache`. The `regex` crate hides its cache pool behind
`regex::Regex`.

Single thread, GIL, ns per call:

| case | HEAD | A | B | E1 | E4 |
|---|---:|---:|---:|---:|---:|
| `search` 1 pattern (uni1) | 124 | 124 | 125 | 122 | 123 |
| 4 rotating patterns (uni4) | 146 | 147 | 157 | 155 | 155 |
| 5 rotating patterns (uni5) | 47,655 | 156 | 173 | 167 | 166 |
| 8 rotating patterns (uni8) | 49,445 | 198 | 229 | 231 | 229 |
| 16 rotating patterns (uni16) | 42,649 | 206 | 245 | 242 | 236 |
| 32 rotating patterns (uni32) | 29,882 | **30,225** | 242 | 237 | 238 |
| 4 rotating alternations (alt4) | 26,330 | 108 | 111 | 114 | 110 |
| `search`, ASCII | 231 | 233 | 232 | 228 | 230 |
| `match` | 111 | 111 | 109 | 106 | 107 |
| `fullmatch` | 306 | 307 | 306 | 305 | 301 |
| `is_match` | 38 | 37 | 38 | 37 | 37 |

An application-shaped case, 24 patterns used by tasks on a thread pool
(`ThreadPoolExecutor`, `min(32, cpu + 4)` workers), task CPU ns per
call, batches of 10 and 100 calls:

| build | batch | HEAD | A | B | E1 | E4 |
|---|---|---:|---:|---:|---:|---:|
| GIL | 10 | 2,705 | 2,686 | 245 | 238 | 238 |
| GIL | 100 | 441 | 442 | 207 | 196 | 196 |
| 3.14t | 10 | 7,657 | 3,643 | 489 | 827 | 493 |
| 3.14t | 100 | noisy, about 1,600 to 2,500 for every build | | | | |

A cannot help this case: 24 patterns with their `fullmatch` and
start-anchored engines exceed 16 table entries, so it keeps missing.

Free-threaded `is_match` on one shared pattern, slowest worker, ns per
call:

| workers | HEAD | A | B | E1 | E4 |
|---|---:|---:|---:|---:|---:|
| 1 | 42 | 42 | 45 | 42 | 42 |
| 2 | 59 | 45 | 44 | 71 | 42 |
| 4 | 44 | 44 | 45 | 119 | 44 |

E1 fails because a single slot is busy 60% of the time at four workers,
and the busy path builds a cold cache often enough to show. Four rotating
Unicode patterns (uni8 and alt4 rows) at four workers:

| case | HEAD | A | B | E1 | E4 |
|---|---:|---:|---:|---:|---:|
| uni8 | 54,398 | 321 | 363 | 388 | 348 |
| alt4 | 29,320 | 289 | 287 | 333 | 287 |

Memory, 200 distinct Unicode `\w` patterns, each searched on every
thread (RSS, MiB; a cache bundle for such a pattern is about 136 KiB):

| threads | A | B | E1 | E4 |
|---|---:|---:|---:|---:|
| 1 | 2.3 | 26.8 | 26.6 | 26.5 |
| 4 | 2.3 | 106.5 | 26.6 (GIL), 36.6 (3.14t) | 106.2 (GIL), 107.4 (3.14t) |

B grows with patterns times threads, with no bound. E4 grows with
patterns times the number of slots in use (at most four) and stops
there however many threads run.

Cache-line padding: with the four slots of an engine in one cache line,
four workers on one shared pattern cost 181 ns per `is_match` against
44 ns with each slot padded to 128 bytes. Threads that swap on
neighbouring slots otherwise bounce the line between cores. 128 bytes
covers Apple's cache line and x86's adjacent-line prefetch.

Free-threaded `search` that builds a `Match` does not scale in any
variant, HEAD included: reference-count and allocation contention on the
shared pattern object dominates, as ADR-0019 found for `findall`.

The final code against HEAD, measured again after the prototypes were
folded into one design (same machine, ns per call, GIL):

| case | HEAD | final |
|---|---:|---:|
| `search`, ASCII | 227 | 224 |
| `match` | 106 | 107 |
| `fullmatch` | 297 | 300 |
| `is_match` | 36 | 35 |
| alt1 | 90 | 91 |
| uni1 | 119 | 121 |
| uni4 | 142 | 153 |
| uni5 | 46,231 | 170 |
| uni8 | 48,040 | 227 |
| uni16 | 41,874 | 235 |
| uni32 | 29,180 | 232 |

The final code matches the E4 prototype within noise on every case,
including free-threaded `is_match` at 1, 2 and 4 workers (40, 41 and 43
ns against 41, 43 and 44 for HEAD). Four rotating patterns on one thread
(uni4) are 8% slower than at HEAD (142 to 153 ns): the atomic take and put
costs more than a thread-local pointer. One pattern is within 2 ns. With
four free-threaded workers rotating over four shared patterns, five
unpinned runs measured 570 to 710 ns per call for the final code against
475 to 630 for HEAD (noisy):
a shared handoff has coherence traffic that a private clone does not,
and E4 measured the same.

## Decision

1. **The engine owns its caches.** Each compiled engine
   (`regex_automata::meta::Regex`) holds four slots, each an `AtomicPtr`
   to one boxed bundle: a `meta::Cache` and a capture-location scratch.
   A search takes a bundle out of a slot with an atomic swap, runs on
   it, and puts it back with a release store. Whoever holds the bundle
   owns it exclusively. No lock is taken, nothing is shared while a
   search runs, and the lazy DFA stays warm for a hot pattern across
   threads that come and go. Bundles are built on first use; a slot
   holds a marker until then.
2. **Four slots, each padded to 128 bytes.** Four lets four concurrent
   searches on one shared pattern each keep a warm cache, which is what
   the free-threaded measurements need (E1's one slot fails at two and
   four workers). The padding is required (see Measurements).
3. **A bounded per-thread table as the busy path.** A search that finds
   all four slots taken (four searches in flight on the engine, whether
   concurrent or nested inside one another: a nested search takes another
   free slot first, so it reaches this path only from the fifth level)
   uses a per-thread table of 16 bundles with
   least-recently-used eviction, keyed by a never-reused engine id (one
   id per engine, not two per pattern). The search takes its bundle out
   of the table for its duration and puts it back, so the table is never
   borrowed while user code runs. It never blocks and never shares a
   cache. A stale entry of a dropped engine is never hit again; it ages
   out by eviction or is freed when its thread exits.
4. **Three engines per pattern, two of them lazy.** The main engine, the
   anchored `fullmatch` engine and the start-anchored engine (ADR-0026)
   each own a handoff. The latter two are built on first use, so a
   pattern that never calls `fullmatch` or `match` pays for neither.
5. **The `regex` crate's own configuration.** `Engine::new` builds the
   `meta::Regex` with the settings `regex::Regex` uses (10 MiB size
   limit, 2 MiB hybrid cache, leftmost-first, UTF-8 empty-match
   splitting for `str` patterns) and the same flag translation, so
   matches and compile errors are identical. The size-limit message keeps
   the `regex` crate's text.
6. **Storage bound (AC3 of ticket 05).** At most four cache bundles per
   engine, freed when the engine is dropped, plus at most 16 busy-path
   bundles per thread. The 2 MiB hybrid-cache capacity applies to each
   lazy DFA separately (regex-automata 0.4.18, `meta/wrappers.rs`): the
   core strategy keeps a forward and a reverse lazy DFA in one
   `hybrid::regex::Cache`, so a bundle holds up to 4 MiB of lazy-DFA
   state, and the reverse-inner strategy adds a third (a reverse lazy DFA
   for the prefix) for up to 6 MiB; the reverse-suffix and
   reverse-anchored strategies wrap the core's two. The PikeVM,
   backtracker and one-pass caches and the capture scratch come on top,
   and scale with the pattern's NFA (its size limit is 10 MiB). So a
   bundle is bounded by about 6 MiB plus those, an engine's slots by
   about 24 MiB, and a thread's busy-path table by about 96 MiB, all
   reached only by patterns whose searches fill their lazy DFAs; the
   measured bundle of a Unicode `\w` pattern is 136 KiB. Dropping a
   pattern frees its slot bundles at once. Its busy-path copies, which
   exist only on threads that ran out of slots, stay in those threads'
   tables until LRU eviction or thread exit.
7. **Alignment.** `Engine` is over-aligned (128-byte slots). A
   `#[pyclass]` lives inside a `tp_alloc` object that PyO3 0.30 places
   at 16-byte alignment at best, so pyclass contents must not need more
   than 16 bytes of alignment, and over-aligned state goes behind a
   `Box`. `Regex` holds its start-anchored engine as `Box<Engine>`, and
   compile-time assertions at the end of the pyclass modules fail the
   build if a pyclass grows an alignment above 16.

## Consequences

- `RegexSet` is untouched: it still runs on the `regex` crate's own
  `RegexSet` and its mutex-guarded cache pool, so this record's handoff,
  its bounds and its scaling measurements cover `Regex` only.
- The cliff is gone: 5, 8, 16 and 32 rotating patterns cost 170, 227,
  235 and 232 ns per call, against 47,655, 48,040, 41,874 and 29,180 ns
  at HEAD.
- Slot memory is bounded per pattern, not per thread: 4 bundles at most
  per engine however many threads use it. Threads add only their
  busy-path copies, at most 16 each.
- `unsafe` is limited to `Handoff` and its guards: one `Box::from_raw`
  in `Handoff::drop`, the dereference of the held pointer in
  `Held::get`, and one `ManuallyDrop::take` in `Lent::drop`. They rely
  on the invariant that a non-null, non-marker pointer in a slot is a
  `Box::into_raw` pointer owned by the slot, and the swap that removes
  it makes the taker its only owner.
  Unit tests cover a panicking search, dropping a handoff after all four
  of its slots built a bundle (all four are freed), and eight threads
  taking and releasing one handoff without ever sharing a bundle.
- Each engine carries 512 bytes of slot storage (four slots of 128
  bytes). The `fullmatch` and start-anchored engines add theirs only
  when built.
- The capture scratch moves from a per-thread table keyed by the pattern
  id (ADR-0017) into the bundle. ADR-0017's reason for a per-thread
  scratch (avoid a `Captures` allocation per call) holds; only its
  location changes.
- A single shared pattern used by more than four threads at once at the
  same instant falls to the busy path for the extra ones. A busy-path
  hit costs one table lookup; a miss builds a cold bundle, as before.
- The matching layer now calls `regex-automata` directly instead of
  `regex::Regex`. ADR-0019 rejected `search_with` with an explicit
  cache because the clone was enough; the clone is what this record
  removes.
- Follow-up candidate: the main engine could serve start-anchored
  searches with `Anchored::Yes` instead of a second compiled program
  (ADR-0026 built a second one because the `regex` crate had no such
  search). Not done here.

## Alternatives rejected

- **A: a per-thread LRU with 16 slots.** It removes the cliff only up to
  16 live engine ids; at 32 patterns it is as slow as HEAD
  (30,225 ns). Counting the `fullmatch` and start-anchored engines the
  limit is lower than 16 patterns, and an application with 20 or more
  patterns over `asyncio.to_thread` workers hits it. It also keeps a
  cold clone-and-rebuild per thread per pattern. It survives only as the
  bounded busy-path fallback.
- **B: per-pattern thread-local storage (`thread_local::ThreadLocal`).**
  Speed and scaling match E4, but memory is unbounded across patterns
  times threads (106.5 MiB at four threads for 200 patterns, growing
  with the thread count), a thread that exits keeps its entry until the
  pattern is dropped, and it adds a dependency.
- **E1: one slot per engine.** At two and four free-threaded workers
  the slot is busy so often (60% at four) that the busy path dominates:
  71 and 119 ns per `is_match` against 42 and 44 ns.
- **Unpadded slots.** Measured at 181 ns against 44 ns at four workers.
- **A lock per engine.** It puts a mutex on the search path, the cost
  ADR-0019 removed.
