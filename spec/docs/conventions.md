# Conventions

## Documents

- One focused topic per document under `spec/docs/`; `index.md` catalogs
  them.
- Docs describe the intended design, never known breakage. Fix the code,
  not the truth.
- Keep documents in sync with the implementation at every commit (see the
  Documentation Sync rule in `spec/skills/work.md`).
- Non-obvious settled constraints are recorded as current rules in the
  affected topical document.
- `spec/report/` files are immutable once their PR is merged (or the task
  is committed to `main`). Each PR adds one new report and may revise that
  report while open so it describes the PR's final result; later work must
  not edit a merged report, adds a new report for new work, and tracks
  live follow-ups in GitHub issues.
- Prose wraps at 80 columns; `tools/check_docs.py` enforces it, and
  `make check` and the CI `docs` job run that script. Exempt: fenced code,
  indented code blocks (a run of lines indented four or more columns that
  starts after a blank line), table rows, ATX headings, a link or image
  target, and an unbreakable token.
- `spec/report/` and vendored directories are out of scope for the wrap
  rule: reports quote historical task text, and vendored files are not
  ours to reflow.

## Claims

A document states what is true; a claim it cannot back is a defect.

- An absolute ("never", "every", "only", "first") names the set it
  ranges over, or the place where that set is enumerated.
- A number names the command that produced it, runnable from the repo.
- "same as" and "unchanged" name the baseline and the date it was taken.
- A claim about the method surface lists the entry points, and where each
  dispatches.
- A claim about behaviour names the code path (`file:function`), so a
  reader can check it without searching.

The procedure that applies these at the finish point is
`spec/skills/doc_sync.md`; `tools/check_docs.py` enforces the part that
can be checked mechanically.

## Rust

- Edition and toolchain versions follow `rust-toolchain.toml` /
  `Cargo.toml`; build with stable Rust.
- `cargo fmt` formatting is mandatory; `cargo clippy -- -D warnings` must
  pass.
- Public items get `///` doc comments; binding code never `unwrap()`s on
  Python-controlled input — errors go through `PyResult`.
- One module per source file as laid out in `spec/docs/overview.md`;
  unit tests live in `#[cfg(test)]` modules next to the code.

## Python (tests and packaging)

- Test files are `tests/test_*.py`, run by pytest; style: stdlib only,
  function-based tests, no fixtures unless truly shared.
- The package exposes only what `spec/docs/api.md` lists; no extra public
  names without updating that document first.

## Commits

Short imperative subject line (e.g. "Add flag mapping to RegexBuilder"),
one logical change per commit.
