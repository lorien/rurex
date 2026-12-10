## Report on task: Build the macOS test extension in release mode

### Done

- `.github/workflows/macos.yml:102`: the "Build extension and run tests"
  step runs `maturin develop --release --features counters`, the same
  command `make build-test` and `ci.yml` use. It ran without `--release`,
  so the macOS cells tested a dev-profile extension while every other
  build the project makes (benchmarks, `make build-test`, the abi3 step,
  the shipped wheel) is release.
- `spec/docs/testing.md`: the macOS paragraph says both workflows build
  with `maturin develop --release --features counters`, as
  `make build-test` does.
- No ADR: this is a consistency fix inside ADR-0037, which already covers
  macOS in CI.

### Evidence

Run `48444022271` (temporary branch trigger, dropped before the final
head): four macOS jobs, all green, release build. The suite in the 3.13
cell reports 9038 passed, 223 skipped in 16.64 s; the debug build of the
same tree (`48428058850`, `main`) reports 9034 passed, 223 skipped in
13.25 s. On `main`'s 9k-test suite the profile makes no measurable
difference, and the job totals (147 s against 241 s for 3.13) are not
comparable because the rust-cache state differs between the runs.

The reason for the change is not speed on today's suite: it is that the
macOS cells should test the configuration that ships, and that the
exhaustive oracle tests of the pattern-rewrite branch turn the profile
into a large cost once they land. The identical `ci.yml` change took the
Linux build-and-test step from 226-464 s to 47-93 s per cell (run
`48405072365`), and those tests will run on macOS too.

### Docs checked

- `spec/docs/testing.md:98` — "Both build the extension with `maturin
  develop --release --features counters`, as `make build-test` does" —
  read against `.github/workflows/macos.yml` and `ci.yml`; the two cells'
  logs show a release build (`maturin develop --release`).
- `spec/docs/adr/0037-macos-in-ci.md` — the record's decisions (own
  workflow, triggers, cells, retry workflow, untouched `ci.yml` and
  release matrix) are unchanged by a build-flag fix; no amendment.
- `spec/docs/dev.md:42` — "`make build` is deliberately a release build.
  A debug extension left installed silently makes every measurement
  wrong" — unchanged and now true of the macOS cells as well.
- `spec/docs/conventions.md:11` — wrap at 80; `make docs-check` passes.

### Future-task notes

- [open] A cold macOS cell now compiles with `lto = "fat"` and
  `codegen-units = 1`. The first run after a cache miss is slower than a
  dev build; watch the first post-merge run of `macos.yml`.
- [open] The debug-profile-only `debug_assert!` in `src/regex.rs` (a
  `str` is a `PyString`) is no longer exercised by the Python suite in
  any CI job; `cargo test` in the `rust` job still runs in the dev
  profile but does not reach it. The same loss applies to `ci.yml` since
  its release switch.
- [open] `macos-retry.yml` only re-runs a run whose jobs were all
  cancelled; a release build that times out is a real failure and is
  left alone, as intended.

### Tooling/process

- A workflow that triggers only on `main` or on dispatch cannot be
  exercised from a pull request. Validation here used a temporary
  `push: branches: [ci/macos-release-build]`, which the final head drops;
  the macOS definition validated and the merged one differ only in `on:`.
- `workflow_run`, `schedule` and `workflow_dispatch` require the workflow
  file to exist on the default branch, so the retry workflow added with
  `macos.yml` could only be checked after its merge.
