## Report on task: macOS arm64 in CI, off the per-PR gate

### Done

- `.github/workflows/macos.yml` (new): `rust` job (fmt, three clippy
  configurations, `cargo test`) and `python` cells 3.10, 3.13 (release
  wheel from `dist/`) and 3.14t on `macos-latest`. Trigger: `push` to
  `main` filtered to `src/**`, `tests/**`, `Cargo.toml`, `Cargo.lock`,
  `pyproject.toml` and the workflow file, `tags: ["v*"]`, plus
  `workflow_dispatch`. No cron: the answer changes when code changes, and
  path filters are not evaluated for tag pushes, so a release tag always
  tests the shipping commit.
- `.github/workflows/macos-retry.yml` (new): `workflow_run` on `macOS`
  completion; if no job reported `failure` and at least one is
  `cancelled`, `gh run rerun <id> --failed` with `actions: write`, bounded
  by `run_attempt < 3`. A real failure is left alone.
- `.github/workflows/ci.yml` unchanged: the per-PR matrix stays Linux-only.
- `README.md:4`: the `macOS` workflow badge next to `CI` and `PyPI`.
- `spec/docs/adr/0037-macos-in-ci.md` (new): the decision, the measured
  cancellation, and the rejected alternatives (in-PR cells, cron-only,
  `continue-on-error`, Intel runner, macOS wheels, Linux-only).
- `spec/docs/index.md:167` catalog entry, `spec/docs/testing.md:91` macOS
  paragraph, `spec/docs/dev.md:316` "Repository and CI" bullet.
- Validation of `macos.yml` in this PR: a temporary `push` trigger on the
  branch (dropped before the final head) produced run `48418216002`, all
  four jobs green on the first attempt: `rust` and `python (3.13)`
  finished within ~2.5 min, `python (3.10)` and `python (3.14t)` within
  ~7 min including their queue.

### Docs checked

- `spec/docs/testing.md:91` — "macOS arm64 runs in its own workflow ...
  on a push to `main` that touches `src/`, `tests/` or a build file, on a
  release tag, and on `workflow_dispatch`; never on a pull request" — read
  against `.github/workflows/macos.yml` (`on.push.branches`,
  `on.push.paths`, `on.push.tags`, `on.workflow_dispatch`) and against
  run `48418216002`, which the temporary branch trigger produced.
- `spec/docs/testing.md:91` (second half) — ".github/workflows/
  macos-retry.yml re-runs the failed jobs when every non-successful job
  was cancelled, and leaves a real failure alone" — read against
  `macos-retry.yml`'s `if:` and the two `jq -e` guards.
- `spec/docs/dev.md:316` — "it is portability coverage for the source
  install, not a wheel platform and not a PR gate ... `release.yml` stays
  manylinux-only" — checked against `release.yml` (unchanged:
  `wheels-x86_64`, `wheels-aarch64`, `sdist`) and
  `tools/check_docs.py`, whose artifact count still reads 19.
- `spec/docs/index.md:167` — catalog entry matches the record;
  `python3 tools/check_docs.py` reports the index and annotations clean.
- `spec/docs/adr/0037-macos-in-ci.md:1` — the decision list (own
  workflow, triggers, cells, retry workflow, untouched `ci.yml`/release)
  matches both workflow files; the "3 of 8 macOS job attempts cancelled at
  15m01s" sentence matches the runs of the earlier in-PR version
  (`48389934120` and `48401617416`), where every cancelled job shows
  `runner_name` null and empty `steps`.
- `README.md:4` — the badge URL uses the workflow file name
  (`actions/workflows/macos.yml/badge.svg`), which renders for `ci.yml`
  and `release.yml` on the live repository; the `macOS` display name in
  the path returns `Not Found`.
- `spec/docs/conventions.md:11` — wrap at 80; `make docs-check` passes.

### Spec/ADR amendments

- [acted] New `spec/docs/adr/0037-macos-in-ci.md`, cataloged in
  `index.md`; `testing.md` and `dev.md` now describe the workflow split.

### Future-task notes

- [open] `macos-retry.yml` cannot run before it is on the default branch:
  `workflow_run` only fires for a workflow that exists on `main`. After
  merge, dispatch `gh workflow run macos.yml` and read the retry
  workflow's log to see its "no failure here" path execute.
- [open] Intel macOS (`macos-26-intel`) is not covered; the x86_64 code
  path is what the Linux cells compile.
- [open] No macOS wheel is built; the macOS workflow tests the source
  install only (ADR-0005).
- [open] 3.10 on arm64 macOS is pinned at 3.10.11 (python.org stopped
  shipping macOS installers). The cell passes; if a patch-level `re`
  divergence ever fails it, drop 3.10 from the macOS cells or build it
  from source.
- [open] `tests/test_one_shot_bytes_like.py::test_export_is_held_across_a_scan_that_releases_the_gil`
  is a known free-threaded flake (issue 21) and is not part of this task.

### Tooling/process

- Cancellation signature: `conclusion: cancelled`, `runner_name: null`,
  `steps: []`, no log archive, elapsed 15m01s, annotation "The job was not
  acquired by Runner of type hosted even after multiple attempts" plus the
  macOS arm64 capacity notice. A job that has started is not affected.
- The `macOS` workflow badge reports a cancelled run as "failing" (seen on
  the live repository), so the badge is red between the cancellation and
  the retry's success, a few minutes at most.
- `workflow_run`, `schedule` and `workflow_dispatch` all require the
  workflow file to be on the default branch, which is why the retry
  workflow cannot be exercised from the pull request.
- The trigger set costs nothing on days without code changes: only pushes
  touching `src/`, `tests/` or the build files start the workflow, and a
  release tag starts it once.
