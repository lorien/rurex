# Work counters behind a Cargo feature replace wall-clock cost tests

Date: 2026-12-06
Status: accepted (revised 2026-12-07: added the `copied` counter; revised 2026-12-07: `copied` also counts haystack snapshots, and the `caches` and `detached` counters were added; revised 2026-12-08: added the `scanned` counter; revised 2026-12-10: the
feature also carries the `_layout_off` test hook, by ADR-0043)

## Context

Several tests guarded the cost of `match`, `search`, `fullmatch` and
`finditer` by timing them with `best()` and asserting a ratio (a miss on a
1M-character text within 10x of a miss on a 9-character one; a loop over
10x the text within 30x the time). They flaked on loaded CI runners: a
ratio of best-of-N timings still moves with scheduling, cache state and
debug builds, so the margins had to be wide (30x against a linear 10x and
a regressed 100x) and a failure said nothing about which work grew.

What those tests guard is structural: a miss asks the start-anchored
engine once, a `pos` near the end of an ASCII text is not walked, a loop
makes one engine call per step. rurex can count that work itself. It
cannot count the bytes an engine call reads, because the regex crate does
not report them.

## Decision

1. **A `counters` Cargo feature, off by default.** With it, `src/counters.rs`
   keeps eight thread-local counts and the extension gains a private
   `rurex._counters()` that returns them as a dict and resets them:
   `walked` (characters walked to map `pos`/`endpos` or spans to byte
   offsets), `transcoded` (characters transcoded to UTF-8), `anchored`
   (calls into the start-anchored engine), `searched` (single-step capture
   calls: `search`, `fullmatch`, `finditer` and scanner steps, and the
   per-match steps of `split` and a callable `sub`), `copied` (bytes
   copied out of a bytes-like haystack by `Match` reads, and whole when a
   call or an iterator takes a snapshot instead of reading in place),
   `caches` (search-state bundles built, each a cold lazy DFA),
   `detached` (scans that ran with the GIL released), `scanned`
   (stand-in-block scans of a UCS-4 haystack, ADR-0033: zero without a
   lone surrogate, one with). Without the
   feature `counters::add` is an empty inline function and `_counters`
   does not exist.
2. **Tests assert counts.** Each former timing test asserts exact or
   tightly bounded counts that separate the fixed behaviour from the
   regression: a `Match` read over a bytes-like haystack has
   `copied` equal to the sum of the piece lengths, not the haystack size;
   a one-shot call over a bytearray has `copied == 0`; a scan over
   `bytes` data has `detached == 1` and over a writable buffer `0`;
   rotating through 40 patterns builds 40 `caches` once, then none;
   a surrogate-free UCS-4 `search` has `scanned == 0` and one with a lone
   surrogate has `scanned == 1`;
   a miss has `anchored == 1`, `searched == 0`, `walked == 0`;
   a lexer loop over n positions has `anchored == n`; an ASCII `pos` near
   the end does the same work as `pos=0`; a `search` loop has one
   `searched` call per step and `walked == 0`. The cold non-ASCII
   transcode (ADR-0012) stays a strict `xfail`, now on
   `transcoded < len(text)`, so it fails for that reason alone.
3. **Skip-safety.** The `counted` fixture in `tests/conftest.py` skips when
   `_counters` is absent, unless `RUREX_REQUIRE_COUNTERS=1`, which
   turns the absence into a failure. CI sets it and builds with
   `maturin develop --features counters`; `make test-all` builds with
   `make build-test`, sets it, and reinstalls the plain release build
   afterwards so benchmarks never run against a counting extension.
   Release and wheel builds never enable the feature.

## Consequences

- The tests are deterministic and a failure names the work that grew.
- They check structure, not scan length: a regression inside one engine
  call (for example a slower pattern) is invisible to them and belongs to
  the benchmarks.
- A regression is caught only if the code that does the extra work
  reports it. A new character walk must go through `count_chars` or add to
  `Counter::Walked`; a walk that bypasses the counters passes the tests.
- `make test` against a plain build skips the counter tests silently;
  only `make test-all` and CI enforce them.
- The feature adds a clippy run (`cargo clippy --features counters`) to
  `make clippy` and the `rust` CI job, so the counting code stays
  warning-free.

## Alternatives rejected

- **Counters always compiled in.** `_counters` would exist in every build
  and the tests would never skip, but release wheels would pay a
  thread-local update on the per-call path and ship a private test hook;
  the project is benchmark-driven, so the first is a cost with no user
  benefit.
- **Wider wall-clock margins.** A looser ratio flakes less and still
  flakes, and it hides regressions smaller than the margin: the current
  30x bound already tolerates a 3x loss.
- **Moving the checks to `benchmarks/`.** Benchmarks report numbers on a
  chosen host and do not fail a pull request; the regressions these tests
  guard (quadratic loops) should break CI, and they are cheap to detect
  by counting.
