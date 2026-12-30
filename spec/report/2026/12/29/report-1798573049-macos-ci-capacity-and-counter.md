## Report on task: macOS CI capacity retries and uncounted instructions

### Done

- `.github/workflows/macos-retry.yml`: added `GH_REPO`/`--repo` so
  `gh run rerun` no longer fails without a checkout; triggered on
  `failure` and `cancelled` runs; classified jobs by the check-run
  annotation `The job was not acquired by Runner of type hosted` (empty
  runner and zero steps alone also match a concurrency cancel); left real
  failures and concurrency cancels alone; added 10/20/30-minute backoff
  by attempt with a 60-minute job timeout and a pre-rerun status/attempt
  check; retries with `gh run rerun --failed`, which reruns the cancelled
  zero-step jobs. Added `checks: read` to the token permissions, capture
  the annotations before matching instead of piping through `grep -q`
  under `pipefail`, and fail loudly when the annotations or status
  request itself fails.
- `.github/workflows/macos.yml`: triggers now schedule (Monday 03:00 UTC),
  release tags `v*`, and `workflow_dispatch`; `runs-on: macos-15`;
  collapsed the four jobs (rust plus Python 3.10/3.13/3.14t) into one
  `macos` job that runs the Rust checks and the Python 3.13 counters
  build, conformance suites, and shipped release wheel; set
  `cancel-in-progress: false`.
- `.github/workflows/ci.yml`: `rust` job runs on `ubuntu-latest` and
  `ubuntu-24.04-arm` with a per-runner cache key; new `python-arm64` job
  runs Python 3.13 on `ubuntu-24.04-arm` with the counters build, pytest,
  the two-process conformance suites, and the shipped release wheel.
- `benchmarks/measurement.py`: `instructions_retired()` returns `None`
  when `_rusage()` is `None` or `ri_instructions == 0`; the docstring
  names the virtual-machine case.
- `benchmarks/worker.py`: `Gates.follow` assigns `instructions` only when
  both readings are not `None`.
- `benchmarks/ab.py`: `perf_required()` refuses `--instructions` on a
  macOS host with no reported counter, and reports the
  `proc_pid_rusage` error itself when the call raises; `instruction_count()`
  exits clearly on a `None` count; module docstring and `--instructions`
  help updated.
- `tests/test_bench_harness.py`: added
  `macos_is_virtual_machine()` (`sysctl -n kern.hv_vmm_present`, then a
  `hw.model` `Virtual*` fallback, failing closed as bare hardware); the
  instruction-growth test skips only on a detected virtual machine
  reporting no counter, otherwise requires a positive count and growth;
  the Darwin worker test requires a positive count on bare hardware and
  accepts `None` or a positive count on a detected virtual machine. Added
  tests for the VM probe (both signals, empty output, timeout and missing
  `sysctl`, and non-Darwin), zero-to-`None`, the Darwin refusal, the
  `OSError` refusal, the Darwin accepted path, a gate with one missing
  instruction reading, and `instruction_count` on `None`.
- `src/utf8.rs`: `fill_on_reuse` casts the cached UTF-8 pointer with
  `ptr.cast::<u8>()` instead of `ptr as *const u8`; on aarch64 Linux
  `c_char` is `u8`, so the first `rust (ubuntu-24.04-arm)` clippy run
  rejected the unnecessary cast.

### Docs checked

- `spec/docs/testing.md:157` — CI matrix, `rust` arm64 matrix and
  `python-arm64` job (including its shipped-wheel step) — read
  `.github/workflows/ci.yml` and compared the job names, runners, Python
  versions, conformance steps, and shipped configuration step.
- `spec/docs/testing.md:178` — macOS workflow triggers, single
  `macos-15` job, 3.13 scope, and retry rule — read
  `.github/workflows/macos.yml` and `macos-retry.yml` and compared the
  triggers, job name, steps, and annotation check.
- `spec/docs/testing.md:120` — macOS VM reports 0 for
  `proc_pid_rusage` `ri_instructions`; the skip is gated by
  `tests/test_bench_harness.py:macos_is_virtual_machine`, a host not
  detected as a VM must report a positive counter in the growth and
  worker tests, a VM with a positive counter is tested, and
  `--instructions` is refused — read `benchmarks/measurement.py`,
  `benchmarks/ab.py:perf_required`, and the new tests; run `make check`
  and `make docs-report`.
- `spec/docs/dev.md:214` — macOS per-process runnable-time wording kept
  as the original description of `measurement.py:process_times_s`, which
  returns a reading rather than treating zero as unavailable.
- `spec/docs/dev.md:448` — macOS instruction counter bullet names the VM
  zero case, `None`, and the `perf_required` refusal — compared with
  `measurement.py:instructions_retired` and `ab.py:perf_required`.
- `spec/docs/dev.md:565` — Repository and CI macOS bullet matches the
  weekly/tags/dispatch schedule, single job, Linux arm64 PR coverage, and
  annotation-based retry — read the three workflow files.
- `tools/check_docs.py:1` — wrap, links, counts pass on the tracked tree
  and the new report; `make docs-report` run against `origin/main`.

### Spec amendments

- [acted] Updated `spec/docs/testing.md` and `spec/docs/dev.md` for the
  Linux arm64 cells, the single weekly macOS job, the annotation-based
  retry, and the uncounted macOS VM instructions.

### Future-task notes

- [open] `.github/workflows/macos-retry.yml` and the weekly `macos.yml`
  schedule cannot be exercised from a PR branch (both need the default
  branch). After merge, dispatch `macos.yml`, confirm the new counter
  gate reads the runner's VM signals, and read the retry log to confirm
  the no-capacity-miss path; the capacity-miss retry path itself needs a
  real capacity cancellation to observe.
- [open] macOS Python 3.10 and 3.14t cells were dropped in the collapse
  to one job; Linux x86 covers both and Linux arm64 covers 3.13. If
  Darwin-specific coverage of those versions becomes needed, add them as
  Linux arm64 cells or separate weekly macOS steps rather than restoring
  four macOS runner acquisitions.
- [open] `macos-15` is scheduled for retirement on 2027-11-29; before that
  move the job to `macos-26` (or a then-current arm64 label).
- [open] The first `python-arm64` runs on the vendored conformance suites
  may expose pre-existing aarch64 behavior differences; scope those as
  separate fixes rather than weakening the gate.

### Tooling/process

- A capacity miss in this repository is a job with conclusion `cancelled`,
  empty `runner_name`, zero `steps`, and check-run annotation `The job was
  not acquired by Runner of type hosted even after multiple attempts`;
  its run conclusion is usually `failure` (runs `52103492241`,
  `51848548019`, `50055251808`). A concurrency cancel has annotation
  `Canceling since a higher priority waiting request for ... exists` and
  run conclusion `cancelled` (run `49445543520`). Classify by annotation,
  not by run conclusion alone.
- `gh run rerun --failed` reruns cancelled zero-step jobs as well as
  failed ones; `gh run rerun --job <databaseId>` exists for one job, but
  each call creates a separate attempt.
- In bash, `IFS=$'\t' read` collapses an empty tab field (the empty runner
  name); the retry loop uses the non-whitespace unit separator (`\x1f`)
  via `jq join("\u001f")` to keep empty fields aligned.
- The old retry workflow never ran a successful rerun because its job had
  no checkout and `gh` could not infer the base repository; setting
  `GH_REPO` (and `--repo`) fixes that.
- Adding `rust (ubuntu-24.04-arm)` to CI immediately caught an aarch64-only
  clippy failure in `src/utf8.rs:1100`: `c_char` is `u8` there and `i8`
  on x86_64, so the pointer cast was unnecessary on one target only.
- During validation the collapsed `macos-15` job was cancelled before
  starting twice (15m01s each) with the exact hosted-runner capacity
  annotation the retry workflow now classifies.
- The check-run annotations endpoint allows public resource reads without
  `checks: read`, so `actions: write` alone works for this public repo;
  the workflow grants `checks: read` defensively for private-repo or
  permission-policy changes. The annotation call must not be piped into
  `grep -q` under `bash -eo pipefail`: `grep` can exit early and SIGPIPE
  `gh`, turning a match into a failed pipeline.
- `benchmarks/measurement.py:process_times_s` has no unavailable sentinel
  for `ri_runnable_time`; a zero value is returned as a real wait, so the
  document describes the code rather than implying the VM case is handled.
- On macOS, `sysctl -n kern.hv_vmm_present` reports `1` under a
  hypervisor; some Apple Virtualization guests also expose an `hw.model`
  starting with `Virtual`. The test gate checks both and fails closed to
  the strict hardware expectation when probes fail, because a virtual
  machine that reports a positive counter is still a working counter.
