## Report on task: Make the instruction-ratio harness test independent of Linux perf

### Done

- Stubbed `ab.perf_required` beside `ab.run_point` in the `run_driver` test helper (`tests/test_bench_harness.py`), so `test_the_instruction_ratio_is_reported_next_to_the_wall_ratio` exercises the real ratio-reporting code on hosts without Linux `perf`.
- Verified the harness tests with an empty `PATH`, which makes `shutil.which("perf")` fail: 61 passed.
- `make check`, the fresh import, and the credential scan passed. No document or ADR changed.

### Spec/ADR amendments

- None. `spec/docs/testing.md` already assigns timing to `benchmarks/`; this change restores that property for a pure-Python harness test.

### Future-task notes

- The review note on PR #12 about the macOS failure is addressed on `main`; PR #12 inherits it when it next merges or rebases.

### Tooling/process

- [open] The Python CI matrix runs only on Ubuntu (`runs-on: ubuntu-latest` in `.github/workflows/ci.yml`), so a host-dependent unit test can be green in CI and still fail for a contributor on macOS. Prefer hermetic unit tests that stub both the work boundary and host preflights.
