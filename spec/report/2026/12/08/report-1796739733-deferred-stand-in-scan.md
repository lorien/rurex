## Report on task: Defer the stand-in collision scan to the first surrogate (issue #2)

### Done

- Replaced the per-chunk / per-unit stand-in collision check with one
  whole-buffer scan, run when the first lone surrogate is about to be
  mapped: `has_stand_in` (AVX2 loop over the UCS-4 units, scalar
  fallback), the `scanned` flag threaded beside `mapped`, and the removal
  of the block branch from the AVX2 chunk loop, `scalar_into` and
  `transcode_scalar`. UCS-1/UCS-2 storage cannot hold the block and
  answers without reading.
- `has_stand_in` is a `#[target_feature(enable = "avx2")]` function.
  Without the attribute the target-feature helper it calls cannot inline
  and every 32-byte iteration becomes a call: the scan cost 24% of a call
  instead of 4.1% (28.7% of its instructions instead of 3.4%), which the
  measurement caught and the source did not show.
- Tests: `the_block_scan_runs_once_and_only_with_a_surrogate` (a
  thread-local scan counter under `cfg(test)`: zero scans without a
  surrogate, exactly one with many) and
  `stand_in_collision_is_found_across_many_chunks` (block character in
  the first chunk, surrogate 4096 units later, both orders), on top of
  the existing differential and 20k-case fuzz tests, which compare the
  AVX2 kernel against the scalar implementation.
- `tests/test_simd_target_features.py`: every function in
  `src/utf8/simd.rs` carries `#[target_feature(enable = "avx2")]` unless it
  is on a four-entry allowlist (dispatcher, scalar encoder, feature
  detection, the `const fn` table builder). The rule is inverted on
  purpose: a helper can reach an intrinsic through another helper, so no
  text search can decide whether the attribute is needed. The parser strips
  comments before any rule runs, reads attributes as a list of single-line
  `#[target_feature(...)]` lines, accepts comma-separated `enable` lists
  (`"avx2,bmi2"`, which rustc does enable), and reports a `cfg_attr`-wrapped
  attribute as an unsupported form instead of guessing whether its
  condition applies. `bmi2` is split: the use half binds every function,
  the call half exempts allowlisted ones. Twelve self-tests feed crafted
  sources to the rules, so a rule that stops firing fails CI; the file
  header and `dev.md` state the rule and the measured consequence.
- `Counter::Scanned` (ADR-0028, `testing.md`) makes the scan visible to
  Python, and the guard also runs the scan-count assertions through the
  real entry point (the AVX2 kernel where the host has it), not only the
  scalar encoder.
- ADR-0033 records the change with the measurements and the rejected
  alternatives; `architecture.md` states the rule, `index.md` catalogs
  the record, and the `[open]` measurement item in
  `report-1795710990-stand-in-collision.md` is `[acted]` with the new
  numbers.

Benchmark host, `benchmarks/synthetic.py --forms cold-ucs4`,
`ab.py --aa`/`--layout-floor`/`--instructions`:

| comparison | wall | instructions |
|---|---|---|
| `main` vs this change, surrogate-free | -9.80% [-10.62, -9.41] | -6.19% / -6.43% |
| this change vs a no-guard stub | +5.83% [+5.24, +6.14] (stub slower) | -0.08% / +0.94% |
| `main` vs this change, one lone surrogate | +4.1% (this change slower) | +3.4% |

Floors on this row: sampling +0.26%, layout -0.32%. `X vs Y` means Y
measured against X, so a positive number is Y slower and a positive
instruction count is Y executing more.

Re-measured after the review pass (`f04cdb8`, same builds and workload,
4 samples, raw file `final-a-d.json` and `final-d-b.json` on the host):

| comparison | wall | instructions |
|---|---|---|
| `main` vs this change, surrogate-free | -9.98% [-10.85, -9.14] | -6.02% |
| this change vs a no-guard stub | +5.61% [+5.32, +6.62] (stub slower) | +0.25% |

The instruction difference against the stub is zero within the ~2%
run-to-run noise for this workload (the stub executes 0.25% more), so the
deferred build does no more work than one with no check at all.

### Spec/ADR amendments

- ADR-0033 added and cataloged; `architecture.md` carries the rule.
- No `api.md` change: the behaviour it documents (raise when a haystack
  holds both a lone surrogate and a real block character, either order) is
  unchanged.

### Future-task notes

- [open] The ten cold-`ucs4` rows of `docs/benchmarks.md` (Tests 10-19)
  now run ~10% faster on the benchmark host. Republishing the page was
  already an open item; this adds a reason to do it.
- [open] A surrogate-bearing haystack pays one extra pass: +3.4%
  instructions on 256 Ki characters. A prefix scan at the first surrogate
  would not help the worst case (a surrogate near the end scans nearly
  everything) and would keep two code paths; not worth it unless
  surrogate-bearing haystacks turn out to matter.
- [open] The scalar (non-AVX2) path defers the same way, but its scan is a
  plain `u32` loop and its cost was not measured; it only matters on hosts
  without AVX2+BMI2.
- [open] If a second character ever aliases a mapped surrogate, the
  predicate gains a conjunct and `has_stand_in` must widen. ADR-0033 says
  so in one line.
- [open] The 5.6-5.8% wall advantage over the no-guard stub (two runs) is
  placement, not work (instructions equal within noise). Worth remembering
  as an example the next time a small wall delta is read as a win.

### Tooling/process

- Instruction counts are what turned "the guard costs 2.6-5.25%" and "the
  deferred pass costs 24%" into attributable facts; wall time alone would
  have called the missing `#[target_feature]` a property of the extra
  pass.
- Measuring four builds in one session (guard, stub, deferred, deferred
  with an alignment perturbation) made the floors and the effect
  comparable without re-deriving the protocol each time.
