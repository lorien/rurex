## Report on task: A/B workloads for the single-call shape (issue #5)

### Done

- Added `benchmarks/synthetic.py`: the single-call workload module, one
  named form per scenario (`literal-str`, `literal-bytes`, `group-str`,
  `group-nonascii`, `zero-width`, `mapped-sub`, `cold-ucs4`), documents
  built by `suite.script_text`/`regime_text` at one fixed character count
  and marker density, timed per call on the harness's own
  affinity/warm-up/rejection protocol.
- `ab.py`: registered `SCRIPTS["synthetic"]`, per-bench `FORMS_DEFAULTS`
  (pinned to the module registry by a test), and the checksum rule —
  `check_mismatch` compares a point's two sides only when both report a
  checksum, aborts the matrix otherwise, and records `check` /
  `check_compared` per row.
- `suite.py`: added the `surrogate` unit (UCS-4 because of the astral
  code point, uncacheable because of the lone surrogate) and made
  `script_text` reach exactly `chars` characters when a token is given by
  counting units from the shortest rendered unit.
- One UTF-8 cache warmer: `suite.warm_utf8_cache` (`PyUnicode_AsUTF8`),
  used by `synthetic.py` and re-exported by `tests/support.py`.
- Tests in `tests/test_bench_harness.py`: form registry, declared storage
  kind, exact character count, marker density, cold-vs-warm object
  identity, checksum stability, and the driver's abort/record/no-checksum
  behaviour driven through `ab.main()`.
- `dev.md`: one driver, one workload module per measurement shape, plus
  the checksum rule. ADR-0029 records the decision.

Evidence (review only, nothing published):

- `ab.py --bench synthetic --forms literal-str,group-str ... --aa` runs
  through the unmodified driver; `check_compared` is true on every row.
- Cold versus warm on the same document and operation
  (`search` of `.` on the UCS-4 haystack): 325.6 us/call cold against
  0.6 us/call warm, identical checksums — the cold form pays the encode,
  the warm form does not.

### Spec/ADR amendments

- ADR-0029 (`ab-result-checksums-and-workload-shapes`) added and
  catalogued in `spec/docs/index.md`.
- `spec/docs/dev.md` A/B section now states the one-module-per-shape
  layout, the `--bench synthetic` usage, and the checksum rule.
- `suite.script_text`'s docstring now claims what it delivers: an exact
  character count per kind, and marker equality only within the tail
  cut's tolerance (the marker replaces a word whose width is
  script-dependent).

### Future-task notes

- [open] The published encoding-regime rows (Tests 10-19) for `ucs2` and
  `ucs4` were measured before the exact-length fix, on documents about
  0.5% shorter than the `ascii` row they are compared against (the marker
  token there is shorter than the word it replaces, so the old unit count
  fell short). Republish `docs/benchmarks.md` on the benchmark host so the
  rows the page calls equal are in fact equal.
- [open] The corpus points still report no checksum: `telegram.py`
  reports `mentions` and `frontend_html.py` `matches`, counts that are
  blind to content. A digest over the collected results would close the
  same hole for those two benches; the driver already compares whenever
  both sides report one.
- [open] `var/pr1/bench_sub.py` (the scratch version this module
  replaces) states that a lone-surrogate document has UCS-4 storage; it
  has 2-byte storage. Worth deleting so the wrong claim cannot be cited
  again.
- [open] `synthetic.py` measures one document per form at 256 Ki
  characters. The cold transcode is size-sensitive (block check and GIL
  release threshold at 32 KB, ADR-0014), so a second size would show
  where the per-call cost stops being transcode-bound.

### Tooling/process

- `ab.py`'s `--forms` default was a module-agnostic `str,bytes`; a bench
  whose forms are scenarios could only fail on it. Defaults are now
  per-bench, with a test pinning the list to the workload module's
  registry rather than duplicating it silently.
- The driver is the place to keep the paired protocol; a scratch script
  that monkeypatches `SCRIPTS` works, but it silently stops tracking the
  driver (the copy in `var/` missed the checksum rule entirely).
