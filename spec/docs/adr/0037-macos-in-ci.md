# macOS arm64 runs when code lands, not on every pull request

Date: 2026-12-09
Status: accepted

## Context

CI ran on `ubuntu-latest` only. The package ships manylinux wheels
(ADR-0005), the classifier says `Operating System :: POSIX :: Linux`, and
`README.md` tells everyone else to install from source with a Rust
toolchain. Nothing exercised that source path, and two things only exist
off x86_64 Linux:

- `src/utf8.rs` selects the scalar transcoder with
  `#[cfg(not(target_arch = "x86_64"))]` and compiles
  `src/utf8/simd.rs` only on x86_64. The `rust` job's `cargo test` is
  where the Rust unit tests run, so the scalar path was tested on Linux
  only when the CPU reported no AVX2.
- pyo3, the free-threaded builds and the aarch64 linker are platform
  builds, not a recompile of the same object files.

The first attempt at this change put macOS cells into the per-PR matrix.
That does not work: a hosted arm64 macOS job that cannot acquire a runner
within about 15 minutes is cancelled by the scheduler *before its first
step*. Observed while that version was in review: 3 of 8 macOS job
attempts, each cancelled at exactly 15m01s, `runner_name` null, `steps`
empty, no log, and the check-run annotation "The job was not acquired by
Runner of type hosted even after multiple attempts". Re-running the failed
jobs got runners within seconds every time.

Such a cell turns a branch red for a reason no commit can influence, and
its only remedy is a manual re-run, so an in-PR macOS matrix makes PR
checks non-deterministic.

## Decision

1. **macOS runs in its own workflow, `.github/workflows/macos.yml`, and
   not in `ci.yml`.** It triggers on `push` to `main` filtered to the
   paths that can change the answer (`src/`, `tests/`, `Cargo.toml`,
   `Cargo.lock`, `pyproject.toml`, the workflow itself), on a release tag
   (`tags: ["v*"]`, where path filters are not evaluated, so the shipping
   commit is always tested), and on `workflow_dispatch`. No cron.
2. **Cells.** The `rust` job runs `fmt`, the three clippy configurations
   and `cargo test` on `macos-latest` (arm64); the `python` job runs 3.10
   (the declared floor), 3.13 (which also builds the release wheel and
   reruns the suite from `dist/`) and 3.14t (the free-threaded build, the
   most platform-sensitive one). Other interpreters stay on Linux, where
   the interpreter axis is already covered.
3. **A capacity cancellation heals itself.**
   `.github/workflows/macos-retry.yml` listens for `workflow_run`
   completion of `macOS` and, when the run failed without any job
   reporting `failure` while at least one job is `cancelled`, calls
   `gh run rerun <id> --failed` with the built-in token. A real test
   failure is left alone, and `run_attempt < 3` bounds the loop.
4. **`ci.yml` and the release matrix are untouched.** The abi3 fallback
   wheel stays manylinux-only (ADR-0005); macOS is a source-install
   platform and no macOS wheel is built.
5. **3.10 on arm64 macOS is 3.10.11.** python.org stopped shipping macOS
   installers after that patch and `actions/python-versions` has no newer
   arm64 build. The cell pins the declared floor; the patch lag is stated
   in the workflow rather than worked around with a source build.

`README.md` carries the workflow badge, so the last macOS run's result is
visible without opening the Actions tab. A badge shows the last completed
run only; a cancelled run shows as failing until the retry finishes.

## Alternatives rejected

- **macOS cells in the per-PR matrix.** Non-deterministic red checks for a
  capacity reason, as measured above; the failure arrives with no signal
  the author can act on.
- **A cron-only schedule.** The answer changes when code changes; a
  nightly run re-tests yesterday's tree and adds up to a day of latency
  for a merge. A timer would only be useful as a canary for runner-image
  or toolchain drift, which the next code merge already surfaces.
- **`continue-on-error: true` on the jobs.** It suppresses a genuine
  macOS regression, and it is not documented to cover a job cancelled
  before it starts.
- **An Intel macOS runner (`macos-26-intel`).** The x86_64 code path,
  AVX2 transcoder included, is what the Linux cells compile.
- **macOS wheels in `release.yml`.** That changes the published artifact
  set and the count in `dev.md`, and claims support for a platform that
  does not need binary wheels to be usable. Revisit if they are wanted.
- **Leaving CI Linux-only.** The scalar transcoder and the aarch64 pyo3
  builds would keep shipping untested.
