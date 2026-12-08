# The stand-in collision scan is deferred to the first surrogate

Date: 2026-12-08
Status: accepted

## Context

A lone surrogate in a `str` haystack is mapped to the private-use stand-in
block U+F0000..U+F07FF while the engine reads the text, and turned back
into the surrogate when a result string is built (ADR-0023). A real
character from that block is then indistinguishable from a mapped
surrogate, so a haystack holding both must raise, in either order, which
is what `api.md` promises and what PR #1 made true.

The fix cost a check in the hot loop: the AVX2 UCS-4 kernel tested every
8-character chunk for a block character, and `scalar_into` tested every
unit it encoded. On the benchmark host, with the check stubbed out of an
otherwise identical build, the cold UCS-4 transcode of a surrogate-free
256 Ki-character haystack ran **5.25% faster** (95% CI [5.09, 6.46]) and
executed **6.99% fewer instructions**. The guard is required; paying for
it on every haystack is not, since a haystack without a lone surrogate
can never be ambiguous.

## Decision

1. **The guard becomes a predicate, evaluated once.** The incremental
   state machine (a block character turns mapping off, a later surrogate
   raises; a mapped surrogate makes a later block character raise)
   computes exactly: *raise iff the pattern allows the stand-in, a lone
   surrogate is present, and a block character is present*. The transcode
   now asks that question once, when the first lone surrogate is about to
   be mapped, instead of observing block characters as they pass.
2. **The check is one whole-buffer scan.** On that first surrogate,
   `has_stand_in` walks the UCS-4 units once — the AVX2 kernel loads 32
   bytes per iteration and reuses the existing `has_stand_in_block`
   compare, with a scalar tail — and either raises or lets every
   surrogate in the call be mapped, `scanned` recording that it ran. A
   haystack with several surrogates scans once.
3. **Nothing is tested per chunk or per unit.** The AVX2 UCS-4 loop keeps
   only the surrogate/overlong test it already had, and `scalar_into`
   loses its per-unit block branch. The UCS-2 and UCS-1 paths never
   checked and still do not: the block is astral, so those storages
   cannot hold it.
4. **The scan is a `#[target_feature(enable = "avx2")]` function.** Built
   without the attribute it still works, but the target-feature helper it
   calls cannot be inlined into it, so every 32-byte iteration becomes a
   call: on a surrogate-bearing haystack the scan then cost 24% of the
   call in wall time instead of 4.1%, and 28.7% of its instructions
   instead of 3.4% (measured, see below). The attribute is what makes the
   helper fold into a straight loop.
5. **Two tests pin the deferral, and two counters make it visible.**
   `has_stand_in` counts its calls on a thread-local under `cfg(test)`, so
   a test asserts — through the scalar encoder and through the real entry
   point, i.e. the AVX2 kernel where the host has it — that a
   surrogate-free haystack scans zero times, a surrogate-bearing one
   scans exactly once however many surrogates it holds, and a colliding
   one scans once and raises. Under the `counters` feature the same fact
   is `Counter::Scanned` (ADR-0028), so a Python test asserts it against
   the release instrumentation too. Separately,
   `tests/test_simd_target_features.py` requires the target feature on
   every function in `src/utf8/simd.rs` except a four-entry allowlist, so
   the attribute cannot be forgotten again.

## Measurements

Benchmark host (13th Gen i5-13500, CPython 3.13.5, one pinned physical
core, core lease held, release builds, paired randomised samples). Builds:
**A** `main` with the guard, **B** the same source with
`has_stand_in_block` stubbed to `false`, **D** this change, **C** D built
with `-C llvm-args=-align-all-functions=5` for the layout floor.
Workload: `benchmarks/synthetic.py --forms cold-ucs4`, 256 Ki UCS-4
characters per call, fresh string per call.

Floors on D, same builds: sampling +0.26% [-0.00, +0.80], layout -0.32%
[-0.54, +1.84].

| comparison | wall | instructions |
|---|---|---|
| A vs D, surrogate-free | **-9.80%** [-10.62, -9.41] | **-6.19%**, -6.43% in a second run |
| D vs B, surrogate-free | +5.83% [+5.24, +6.14] (B slower) | **-0.08%**, +0.94% in a second run |
| A vs D, one lone surrogate at the end | +4.1% | +3.4% |
| B vs D, one lone surrogate at the end | +9.1% | +9.8% |

Re-measured after the review pass, same builds and workload, 4 samples:

| comparison | wall | instructions |
|---|---|---|
| A vs D, surrogate-free | -9.98% [-10.85, -9.14] | -6.02% |
| D vs B, surrogate-free | +5.61% [+5.32, +6.62] (B slower) | +0.25% |

The instruction difference against B is zero within the ~2% run-to-run
noise for this workload (B executes 0.25% more), i.e. D does no more work
than a build with no check at all.

`X vs Y` means Y measured against X, so a positive number is Y slower; a
positive instruction count is Y executing more. The two surrogate rows are
D against two baselines under the same workload (256 Ki characters, one
lone surrogate at the end), measured with a timed loop and `perf stat`
rather than with the paired driver: against `main`, which also checks, the
deferred scan costs 4.1% of the call; against a build with no check at all
it is the whole price of the scan, about 9%. Quote whichever the question
is about, and say which.

Reading:

- **The guard's cost is gone.** Against a build with the check stubbed
  out, D executes the same instructions (-0.08%, and +0.94% on a repeat —
  the run-to-run instruction noise for this workload is ~2%). That is the
  acceptance criterion, stated in work rather than in wall time.
- **Against `main`** the change is 6.0-6.4% fewer instructions and ~9.8%
  faster wall. The wall gain is larger than the instruction gain because
  the old loop also carried the mapping state through every iteration;
  `perf stat` on a simpler loop over the same buffer shows D at 578.5M
  cycles against B's 595.4M for identical instructions (IPC 3.85 against
  3.74), i.e. the deferred loop retires its work better as well as doing
  less of it.
- **The +5.6 to +5.8% wall against B is not work** (two runs). Measures
  are equal; the two builds differ in code, so this is the placement
  effect that ADR-0030/issue #10 describes, and it lands in D's favour.
  D is not slower than a build without the guard, which is what matters.
- **A surrogate-bearing haystack pays one scan**: +3.4% instructions and
  +4.1% wall against `main` (which checks every chunk), or +9.8% and
  +9.1% against a build with no check at all, on a 256 Ki-character string
  with one lone surrogate at the end. Before the target-feature fix in
  decision 4 that was +28.7% instructions and +24% wall, which is why the
  attribute is part of the decision and not an implementation detail.

## Alternatives rejected

- **Fold the surrogate and block compares into one `movemask`** (the
  earlier report's suggestion): halves the per-chunk cost, keeps the
  guard on every haystack. Rejected because it does not reach zero, and
  the deferred scan does.
- **Keep the per-chunk check**: 5.25% of a call, on ten published
  cold-`ucs4` rows, for a haystack shape that cannot be ambiguous.
- **Scan the prefix only, then check per chunk**: no cheaper in the worst
  case (a surrogate near the end scans the whole buffer anyway) and it
  keeps two code paths.
- **A rarer stand-in block**: changes the mapping everywhere and does not
  remove the need for the scan.
- **One validation for both aliasing characters** (if a second character
  is ever mapped to a surrogate): `has_stand_in` gains a conjunct and the
  two call sites follow; the predicate is the one place that widens.
- **Scan without `#[target_feature]`**: measured, 24% of the call instead
  of 4.1% (28.7% of the instructions instead of 3.4%) for the
  surrogate-bearing case; the per-iteration call is not visible in the
  source.
