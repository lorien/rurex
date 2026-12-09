## Report on task: Keep the tree-wide documentation checks out of pytest

### Task

PR#23 (a code change) came back with every interpreter cell red on one
test, `tests/test_check_docs.py::test_the_repository_passes_its_own_rule`
(`1 failed, 9227 passed` on 3.10), for two long lines in `spec/docs` and
three reports missing a `Docs checked` section. The `docs` job reported the
same wrap findings plus the report gate in 8 seconds. The tree-wide
assertion inside `pytest` was my addition, meant to stop the checker from
silently losing power, but every interpreter runs `pytest tests/`, so a
document failed nine jobs and made a documentation slip look like a broken
extension on every supported Python.

**Status:** done

### Done

- Removed the tree-wide assertion from `tests/test_check_docs.py` and left
  a comment saying where that run lives and why. The unit tests for the
  checker stay: 39 pass, against 40 before.
- `spec/docs/testing.md` item 4 now says that the tree-wide run is
  `make docs-check` (local) and the CI `docs` job, and that `pytest` keeps
  only the checker's unit tests, so an interpreter cell cannot fail for a
  document.
- Nothing else moved: `make check` still runs `docs-check`, CI still has
  the `docs` job with the report gate, and the checker itself is unchanged.
- Verified the effect on the reported failure: the only failing test in
  every python cell was the removed one, so with it gone those cells have
  no failures left, while the `docs` job still reports the two long lines
  and the three missing report sections.

### Docs checked

- `spec/docs/testing.md:53` — item 4, "the only place the tree is
  checked" — re-read against `Makefile` (`check: fmt docs-check ...`) and
  `.github/workflows/ci.yml` (the `docs` job), and against the removed
  test so the sentence matches what runs.
- `spec/skills/doc_sync.md:96` — "`make docs-check` (inside `make check`)
  and `make docs-report` run `tools/check_docs.py`" — still true; the
  change removes a pytest copy of that run, not the run.
- `spec/docs/dev.md:55` — the `make check` description — still true;
  grep for "pytest" and "tree" in `spec/` finds no other claim that the
  test suite checks the repository.

### Spec/ADR amendments

- [acted] `spec/docs/testing.md` item 4 states the layering: documents are
  checked by `make docs-check` and the `docs` job, code by the matrix.
- No ADR: this restores the layering `testing.md` already described; it
  does not decide anything new.

### Future-task notes

- [open] A contributor who runs only `pytest` will not see documentation
  problems, because `make check` is the documented entry point and the
  `docs` job gates the PR. Decide whether `pytest` should warn (not fail)
  when it runs on a tree that `docs-check` would reject.
- The checker's unit tests still exercise every check against synthetic
  input, and nothing in `pytest` proves the *repository* is clean. That is
  deliberate: the tree-wide run is `make docs-check` and the `docs` job,
  and the comment in the test file says so.

### Tooling/process

- A repository-wide assertion does not belong in a suite that runs once per
  interpreter: the failure is duplicated by the matrix and attributed to
  interpreters. The right home for a tree-wide check is the single job
  named after it, which also reports the whole set of findings rather than
  the first failing assertion.
- The cost was measurable: eight cells at about two minutes each, all red,
  for two documentation lines.
