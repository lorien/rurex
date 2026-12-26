## Report on task: a faster paired A/B harness

### Done

- `benchmarks/ab.py` takes each pair from two new `benchmarks/worker.py`
  processes and times one burst in each, instead of one child per point
  with five rounds, warm-ups and calibrations. Iterations are calibrated
  once per row and shared by both sides.
- Pairs stop when the half-width of the bootstrap 95% interval of the
  median ratio is at most `--ci` percent (0.5), between `--samples` (8)
  and `--max-samples` (30).
- `--instructions` works on macOS through `proc_pid_rusage`, around the
  burst only. Linux keeps `perf stat` over the whole worker.
- `synthetic.py`, `telegram.py` and `frontend_html.py` each give the
  workers a `workload(form)`.
- Long-lived workers, the first design, were dropped: a process keeps a
  timing offset that pairs from the same two processes cannot average
  out. A/A medians of different process pairs ranged from -1.0% to +1.6%
  (`finditer-words`), -3.9% to +1.1% (`finditer-first`) and -1.7% to
  +1.5% (homepage `bytes`), with intervals that did not overlap. With a
  new pair per sample, five A/A repeats of 12 pairs stayed within 0.7%
  and every interval covered zero.
- Review fixes: the macOS counter read `ri_cycles`, one field past
  `ri_instructions`, and now reads the right one (94.19 G for a Python
  loop against 94.21 G instructions retired from `/usr/bin/time -l`, which
  also reported 13.4 G cycles). A Ctrl-C during a burst left the worker,
  and so the driver with the core lock, waiting for ever; the worker now
  breaks its barriers, and the driver kills a worker that does not exit
  within 30 s.

### Old and new driver

Same two builds (`upstream/main` against `feature/finditer-scan-ahead`),
forms and threads, on an Apple M2 Pro, 2026-12-22. The `finditer-*` forms
come from the candidate branch and ran from a scratch copy of the harness.
Ratios are percent, candidate over baseline.

| form | threads | A/B old | A/B new | A/A old | A/A new |
| --- | --- | --- | --- | --- | --- |
| words | 1 | +3.1 [+2.5, +4.4] | +2.9 [+2.4, +3.2] | +0.2 [-0.4, +0.8] | +0.2 [-0.5, +0.5] |
| markers | 1 | +2.0 [+1.8, +2.3] | +2.2 [+1.9, +2.8] | +0.0 [-1.7, +0.1] | -0.2 [-0.4, +0.5] |
| first | 1 | +5.9 [+3.8, +9.3] | +5.9 [+5.4, +6.4] | +1.1 [-0.9, +2.8] | +0.3 [-0.1, +1.2] |
| words | 4 | -45.2 [-46.1, -43.7] | -46.2 [-46.3, -45.4] | -0.4 [-1.0, +0.4] | -0.2 [-0.6, +0.9] |
| markers | 4 | -69.8 [-70.1, -69.5] | -70.4 [-70.8, -70.0] | -0.0 [-1.1, +0.3] | +0.1 [-0.4, +1.1] |
| first | 4 | +4.4 [-1.7, +13.5] | +4.7 [+4.2, +5.1] | -2.8 [-8.0, +0.7] | -0.0 [-0.5, +0.7] |

| wall time | old (6 samples) | new (8 to 30 pairs) |
| --- | --- | --- |
| A/B matrix | 722 s | 144 s |
| A/A matrix | 739 s | 259 s |

The standard matrix (`literal-str`, `group-str`, `zero-width`,
`cold-ucs4`, `rotating-32`, `split-str` at 1, 4 and 8 threads, default
options) took 568 s at a load average near 5; 12 of its 18 rows ran to the
cap. With `--max-samples 8`, 8 pairs in every row, it took 216 s at a load
average of 3.8 to 5.6; 16 rows ended with a half-width above `--ci`. The
matrices above and the 568 s run were timed before the first pair of a row
started its workers one after the other and before the review fixes; the
216 s run includes both.

### Instruction counts on macOS

`--instructions` at 50 iterations, `literal-str` and `group-str` at 1 and 4
threads, the same two builds. A/B and A/A each ran 8 pairs per row.

| form | per call | burst from its side's median | A/B | A/A |
| --- | --- | --- | --- | --- |
| `literal-str` | 34.0 M | at most 0.04% | -0.00% to +0.00% | -0.00% |
| `group-str` | 0.65 M | at most 0.8% | +0.02% to +0.09% | -0.4% to +0.1% |

### Docs checked

- `spec/docs/dev.md:203` — a rejected pair is retried — read
  `ab.py:paired_bursts` and its tests.
- `spec/docs/dev.md:216` — pair order, one process per burst, start order
  of the workers, warm-ups — read `ab.py:measure_cell`, `ab.py:Side`,
  `worker.py:serve`; lifecycle test.
- `spec/docs/dev.md:228` — calibration and corpus bursts — read
  `worker.py:Bursts.calibrate` and the three `workload` functions.
- `spec/docs/dev.md:235` — stopping rule and `--aa` — read
  `ab.py:stop_reason` and `ab.py:main`; stopping tests.
- `spec/docs/dev.md:282` — `check` field per burst — read
  `worker.py:Bursts.run` and `ab.py:check_mismatch`.
- `spec/docs/dev.md:304` — instruction counts per host — read
  `measurement.py:instructions_retired` and `ab.py:Side`; ran
  `--instructions` on macOS and checked the counter against
  `/usr/bin/time -l`; the Linux path ran only against a stand-in
  `perf`.
- `spec/docs/testing.md:59` — what the harness tests cover — ran
  `pytest tests/test_bench_harness.py` and `make check`.

### Future-task notes

- [open] `feature/finditer-scan-ahead` adds forms to `synthetic.py`. A
  three-way merge onto the new module had no conflicts; run
  `tests/test_bench_harness.py` after that rebase, and update
  `FORMS_DEFAULTS` if the test asks.
- [open] The Linux `perf` path has no run on a real `perf` host. Check
  one `--instructions` row on `regexus`.
- [open] A telegram worker takes about 5 s to load the corpus, so a
  telegram pair takes about 8 s. A parsed cache would cut most of it.
- [open] The corpus caches are written through a fixed `.part` name
  (`telegram.py:resolve_data`, `frontend_html.py:build_corpus`), so two
  processes that build one at once can corrupt it. `ab.py` starts a row's
  first workers one after the other for this reason.
- [open] Under `--instructions` the row stops on the instruction ratio but
  prints only the wall interval, so a `(cap)` row does not show how wide
  the instruction interval was.
- [open] At 50 iterations a `group-str` burst lasts about 2 ms. At a load
  average near 5 the efficiency check rejected three such pairs in a row
  once, which aborted the run; the same command passed on the next try. A
  higher `--iterations`, or a floor on the burst length, would avoid it.
