## Report on task: A layout floor and an instruction check for the A/B driver (issue #10)

### Done

- `benchmarks/ab.py` gained `--layout-floor DIR`: the same paired matrix
  runs a second time against a build of the same source whose layout has
  only moved (`RUSTFLAGS='-C llvm-args=-align-all-functions=5'`), rows are
  tagged `floor=layout`, and the summary prints each candidate row beside
  its floor. The driver refuses a directory whose extension is
  byte-identical to the baseline (it would measure sampling noise only)
  and warns when a build cannot be fingerprinted.
- `--instructions` wraps every child in `perf stat -e instructions` and
  prints the instruction ratio beside the wall ratio, per call where the
  module reports its call count (`synthetic.py` now does, honouring
  `RUREX_ITERATIONS` so the calibrated count cannot differ per side) and
  per pass otherwise. The warm-up is switched off in this mode because it
  adds a variable chunk of instructions. A missing `perf` is an error
  rather than a silent skip; a hybrid CPU's `cpu_core/instructions` and
  `cpu_atom/instructions` rows are summed.
- `dev.md` states what each floor bounds and that a delta below the layout
  floor is not a result.
- Harness tests cover the CSV parsing (plain, thousands-separated, hybrid),
  the identical-build refusal, the floor rows and the instruction ratio.

Evidence on the benchmark host, `265a67f` against its own alignment build,
`group-nonascii` and `cold-ucs4`, 4 samples, `--aa` in the same run:

| row | sampling floor | layout floor | instruction ratio, same build |
|---|---:|---:|---:|
| `group-nonascii` | -0.32% | -4.65% | +1.40% |
| `cold-ucs4` | -0.07% | +0.13% | -0.13% |

### Spec/ADR amendments

- `dev.md` A/B section: the two floors and the `--instructions` mode.
- No ADR: this changes measurement instrumentation only, and the decision
  it serves (wall time plus work, never wall time alone) is already
  ADR-0028's.

### Future-task notes

- [open] The layout floor is one perturbation, so it samples the lottery
  rather than bounding it. Several perturbations (`-align-all-functions`
  4, 5, 6, plus a source-order shuffle) would give a distribution; the
  flag is a plain directory, so that needs no interface change.
- [open] The instruction ratio on the baseline against a *perturbed* build
  is not meaningful — alignment padding executes NOPs — so a floor row's
  `ins` should be read as noise, not as work. Worth saying in `dev.md` if
  someone trips over it.
- [open] `--instructions` costs one `perf stat` per point and forces a
  fixed iteration count, so the wall numbers from such a run are not the
  ones to quote; run the wall A/B without the flag.
- [open] Only `synthetic.py` reports `calls`. The corpus points report
  none, so their instruction ratio is per pass — correct for those shapes,
  but a findall pile could also normalise per document if a reader wants
  it.

### Tooling/process

- `perf stat -x,` on a hybrid CPU prints one row per core type
  (`cpu_atom/instructions`, `cpu_core/instructions`): matching the event
  name by equality silently found nothing, and the first version of the
  parser failed on the benchmark host for that reason alone.
- The CPU warm-up is a fixed part of the wall protocol and a variable part
  of any instruction total; any instruction-counting mode has to switch it
  off or the ratio is dominated by frequency ramp-up.
- A calibrated iteration count is the second source of an incomparable
  instruction total: the faster side runs more iterations. Fixed counts
  (or a reported call count) are required before two totals can be
  compared.
