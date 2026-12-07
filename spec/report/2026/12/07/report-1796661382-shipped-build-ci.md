## Report on task: test the build we ship in CI (issue #4)

### Done

- New CI step, "Shipped configuration (release wheel, no counters)", in
  the `python` job and limited to the 3.13 and 3.14t cells: it builds the
  release wheel, force-installs it from the built file, asserts the
  imported module carries no `_counters`, and runs the suite again with
  `RUREX_REQUIRE_COUNTERS` cleared. The step's comment says why that
  variable must be cleared: the work-counting fixture fails rather than
  skips when it is set.
- `tests/test_build_config.py` gained a wheel-metadata test: when a wheel
  exists in `dist/`, it asserts the METADATA `Keywords:` line equals
  `pyproject.toml`'s `keywords` and that every declared classifier is
  present. It skips when no wheel is built, so a plain `pytest` run is
  unaffected.
- `Makefile`: `test-all` now runs the suite a second time after
  reinstalling the plain release build.
- `spec/docs/testing.md` (final check 3 and the CI paragraph) and
  `spec/docs/dev.md` describe the two runs and which cells install the
  wheel.

### Local evidence

The exact CI commands, run here: `maturin build --release --out dist`,
`pip install --force-reinstall dist/*.whl`, the no-counter assert, and
`RUREX_REQUIRE_COUNTERS= pytest tests/ -q` give 5826 passed, 39 skipped
against `site-packages/rurex`, not the develop build. The old 39-skip
count on a plain build was already established before the change.

### Spec/ADR amendments

- [acted] `testing.md` no longer implies every CI run uses the counting
  build; `dev.md`'s `make test-all` sentence matches the new order.

### Future-task notes

- [open] `release.yml` still never imports the wheel it publishes. The
  new step covers the same commands on a runner, so a publish-time import
  check is now redundant for import and metadata, but not for the upload
  path itself (signing, asset naming, the `abi3` variant).
- [open] The 3.14t cell now builds its own release wheel, so a
  free-threaded-only packaging failure shows up there; 3.15t is not in
  the set on purpose, to keep the matrix cost down. Add it if a 3.15t
  packaging regression ever appears.

### Tooling/process

- A `python - <<'PY'` heredoc cannot live inside a `run: |` step: YAML
  requires every line of the block to be indented, and bash requires the
  heredoc terminator to be unindented. The first version of this step had
  exactly that and would have hung. The metadata assertion moved into
  `tests/test_build_config.py`, which also made it runnable locally — a
  better place than an inline script.
- `maturin build --release` takes about 40 s here and the second suite run
  17 s, so the two selected cells pay roughly a minute each.
