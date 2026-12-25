## Report on task: Make the small-call rows a paired A/B bench

### Done

- `benchmarks/small_call.py`: exposes `FORM_NAMES`, a per-row
  `result_check` checksum (match span, miss, bool, token count) and a
  `point_payload` in the JSON shape `benchmarks/ab.py` reads. Adds the
  `--point ENGINE NTHREADS ROW OUT.json` child mode used by `ab.py`,
  preserving the standalone `--row` and report modes and the `map()`
  timing loop. The lexer helper returns its token count so the checksum
  needs no extra loop.
- `benchmarks/ab.py`: registers `small_call` in `SCRIPTS`, adds its seven
  rows to `FORMS_DEFAULTS`, and defaults `--threads` to `1` for
  `small_call` (other benches keep `1,4`).
- `tests/test_bench_harness.py`: pins the row list and default, tests the
  checksum result kinds, the `--point` payload contract, and the
  single-thread default.
- `spec/docs/dev.md`: documents `ab.py --bench small_call --instructions`,
  the single-thread default, and the Linux `perf stat` alternative to the
  macOS `/usr/bin/time -l` recipe.
- Smoke-tested `ab.py --bench small_call --forms search-ascii --samples 1
  --warmup 0 --aa` and the same with `--instructions` against the installed
  extension; `tests/test_bench_harness.py` passed (`86 passed, 12 skipped`).
- `benchmarks/ab.py`: hybrid-CPU `perf stat` rows carrying `<not counted>`
  for the inactive core type are skipped by `parse_perf_count` instead of
  failing the run; `test_a_perf_count_is_read_from_the_csv_row_of_its_event`
  pins the pinned-core output.
- Ran the paired `small_call` matrix on `regexus` (Linux 6.12 x86_64,
  i5-13500, CPU 0 pinned with `taskset`, 3 samples, `--instructions`) for
  CPython 3.10–3.15, 3.14t/3.15t, and the `abi3` build on 3.10:
  baseline `bb81444` (main) versus candidate `bench/small-call-ab-matrix`
  (release wheels built per interpreter with `uv`/`maturin`). Median across
  cells: `search-ascii` −10.29% instructions (−13.8% wall), `search-nonascii`
  −15.55% (−17.4%), `is-match-nonascii` −0.01% (−0.5%), `window-match`
  −22.50% (−30.5%), `window-miss` −22.29% (−32.2%), `lexer-200k` −16.95%
  (−24.9%), `lexer-ascii-200k` −11.84% (−16.7%). The `abi3` build shows the
  same direction on all rows except the `start`/`end` descriptor shortcuts
  that `abi3` omits.
- Final checks passed: `cargo fmt --check`, both `cargo clippy` feature
  sets, `cargo test` (119 passed), `make test-all`, `make docs-check` and
  `make docs-report`.

### Regexus matrix

All ratios are candidate against main; wall is layout-sensitive and no
layout floor was recorded for these rows, so the instruction ratios are
the result to read. Cells are CPython 3.10, 3.11, 3.12, 3.13, 3.14, 3.15,
3.14t, 3.15t, and `abi3` on 3.10.

| row | instructions (median) | instruction range | wall (median) |
| --- | ---: | ---: | ---: |
| `search-ascii` | −10.29% | −10.76% to −9.61% | −13.8% |
| `search-nonascii` | −15.55% | −15.78% to −14.88% | −17.4% |
| `is-match-nonascii` | −0.01% | −0.03% to +0.01% | −0.5% |
| `window-match` | −22.50% | −22.99% to −17.90% | −30.5% |
| `window-miss` | −22.29% | −23.42% to −14.85% | −32.2% |
| `lexer-200k` | −16.95% | −17.77% to −13.55% | −24.9% |
| `lexer-ascii-200k` | −11.84% | −12.81% to −7.68% | −16.7% |

Raw JSON and stdout are in `var/regexus-matrix-126-results-pinned/` locally
and `/web/benchmark/rurex-matrix-126/results-pinned/` on `regexus`; the
production `/web/benchmark/rurex` tree was untouched.

### Docs checked

- `spec/docs/dev.md:271` — `small_call.py` rows, `--row` recipe, paired
  `ab.py --bench small_call --instructions` run, and single-thread default —
  read `benchmarks/small_call.py:point_payload`, `_child_main`, and
  `benchmarks/ab.py:SCRIPTS`, `FORMS_DEFAULTS`, `main`; ran the two smoke
  commands above, and `tests/test_bench_harness.py` pins `FORM_NAMES`,
  checksums, payload, and thread default.
- `spec/docs/dev.md:310` — `--instructions` fixed iteration wording now
  names `--iterations` for `synthetic.py` and `small_call.py`'s own
  defaults — read `benchmarks/ab.py:run_point` and
  `benchmarks/small_call.py:_child_main`; ran `make docs-check`.
- `spec/docs/testing.md` — unchanged; searched `small_call|ab.py|synthetic`
  with `rg -n` and found no claims there that the new bench makes stale.

### Spec amendments

- None; the change is benchmark harness documentation and code.

### Future-task notes

- [acted] The paired `small_call` matrix has been run across the CPython
  3.10–3.15, free-threaded, and `abi3` cells on `regexus`; results are in
  `### Regexus matrix` and are review evidence, not a published page.
- [open] `benchmarks/floors.json` has no layout-floor records for the new
  `small_call` rows on `regexus`; use `--instructions` and record floors
  before quoting a wall delta from this bench as a published result.
- [open] `small_call` child mode uses its own `--calls`/`--repeat` defaults
  and currently ignores `ab.py --iterations` plus the shared CPU warm-up
  protocol; the matrix run pinned the whole driver with `taskset -c 0` to
  avoid hybrid-core `perf stat` mixing, and publication requires baking
  pinning/warm-up into the child.

### Tooling/process

- On Linux `perf stat -e instructions` (or `ab.py --instructions`) replaces
  the macOS `/usr/bin/time -l` instruction recipe; the `small_call` child
  keeps the `map()` loop so its per-call ratio is not distorted by Python
  harness bytecode.
