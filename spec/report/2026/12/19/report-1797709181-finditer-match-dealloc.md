## Report on task: Profile the finditer per-match cost and cut the Match dealloc

### Done

- Profiled `deque(p.finditer(h), 0)` over 50K `\w+` matches, against
  `re`, on a GIL build and on a free-threaded build of CPython 3.14.2
  (python-build-standalone, Apple Silicon), with `xctrace` Time
  Profiler. Each sample was split into a phase: scan, `Match`
  construction, `Match` dealloc, or iterator protocol.
- On the GIL build, rurex is equal to or faster than `re` on every
  loop shape (`str` -15 ns, `bytes` +0.6 ns per match). On the
  free-threaded build, it is 16-33 ns slower. `findall`, which runs
  the same scan and builds no `Match`, is faster than `re` on both
  builds, so the scan is not the cause.
- Cause of the free-threaded gap: `pyo3-ffi` 0.30.1 sends each
  `Py_INCREF` and `Py_DECREF` to the out-of-line `_Py_IncRef` and
  `_Py_DecRef` when `Py_GIL_DISABLED` is set. That costs ~14-16 ns
  per match, most of it in PyO3's base `tp_dealloc`. Separately, `re`
  itself runs ~19 ns per match faster on the free-threaded build.
  PyO3/pyo3#6697 (open) inlines these calls on x86_64 and aarch64.
- `Match.re` and `Match.string` are `ManuallyDrop<Py<..>>`, and
  `impl Drop for Match` releases them with
  `Python::assume_attached()`, which skips `Py::drop`'s thread-local
  attach check. Per match: GIL `str` 89.3 to 85.2 ns (1748 to 1714
  instructions), GIL `bytes` 95.2 to 91.8 ns, free-threaded `str`
  102.6 to 100.4 ns, free-threaded `bytes` 110.7 to 107.9 ns. The A/A
  floor was ±3 instructions and ±0.8 ns. The `small_call.py` search
  and match rows were equal or 2-5 ns faster; `findall` and `sub` did
  not change.
- A debug build asserts in `Drop for Match` that the thread is
  attached (`PyThreadState_GetUnchecked()` is not null; skipped on
  `abi3`). `PyGILState_Check` was rejected, because it returns 1 for
  every thread once any sub-interpreter exists. A temporary drop
  inside `py.detach` made the assert fire on GIL and free-threaded
  3.14.2 debug builds.
- Added `test_match_releases_its_pattern_and_string` (`str` and
  `bytes`), which fails on a leak or a double decref of the pattern or
  the string.
- Rejected `#[pyclass(freelist = 64)]`: +18 to +95 instructions per
  match, because PyO3 takes a mutex on each alloc and free, and no
  wall-time gain. Removing GC tracking needs a PyO3 patch, because
  PyO3 0.30.1 sets `Py_TPFLAGS_HAVE_GC` on every pyclass.

### Docs checked

- `spec/docs/architecture.md:299` — the list of places that `unsafe` is
  limited to now names the `Match` drop and its rule: a `Match` is
  dropped only while attached, never inside a detached closure —
  checked every `Match::new` site and PyO3's `tp_dealloc` and
  initializer error paths (independent review); ran
  `python3 tools/check_docs.py`.
- `spec/docs/architecture.md` (Match sections), `spec/docs/api.md` —
  no claim about `Match` teardown, freelists or GC tracking — searched
  for `dealloc|teardown|ManuallyDrop|freelist|HAVE_GC` over
  `spec/docs`, `docs`, `README.md` and `AGENTS.md`.

### Spec amendments

- None separate from this change.

### Future-task notes

- [open] After a PyO3 release includes PyO3/pyo3#6697, upgrade and
  measure `finditer` again on a free-threaded build. The ~15 ns per
  match refcount overhead should go away without a rurex change.
- [open] An `abi3` wheel (`Py_LIMITED_API`) takes the same out-of-line
  refcount path on a GIL build, and #6697 keeps that path. Measure the
  per-match cost of the `abi3` wheel against a version-specific wheel
  before deciding which wheels the release ships.

- [open] The scan-ahead report's item on free-threaded `finditer`
  scaling (0.6x at 4 threads) stays open. This work measured one
  thread only. A likely cause is PyO3's dealloc, which does atomic
  refcount operations on the shared `Match` type object for each
  match. Profile at 4 threads to confirm.

### Tooling/process

- [open] PyO3 does not build for a free-threaded CPython older than
  3.14, so a matched GIL and free-threaded pair must be 3.14 or newer.
  `uv python install` gives a GIL build of the same patch version as an
  installed free-threaded build.
- [open] Release builds set `strip = true`, so profiles have no rurex
  symbols. `CARGO_PROFILE_RELEASE_STRIP=none maturin develop --release`
  keeps them without changing the generated code.
