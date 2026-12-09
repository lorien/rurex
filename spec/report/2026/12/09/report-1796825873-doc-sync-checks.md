## Report on task: Make documentation updates a checked step

### Task

The last two PRs shipped documentation errors that the existing rules
already forbade: "keep documents in sync" (`work.md`), "supersession is
noted on the `Status:` line" (`adr_tracking.md`), "docs describe intended
design, never known breakage" (`conventions.md`). Every one of them was
violated while being obeyed in spirit, because the rules were declarative,
unfalsifiable and unenforced, and because nothing recorded what had been
checked. Restructure the `spec/` files so a doc update is a procedure with
evidence, and mechanise the part that can be checked.

**Status:** done

### Done

- New `spec/skills/doc_sync.md`, the fourth skill file: the five-step
  procedure (name the change, search for it and for the claim vocabulary,
  open the code each hit describes, correct the doc and the records that
  depend on it, record the evidence), plus a table of what counts as
  evidence for a behaviour, a number, "unchanged", an absolute and a
  method-surface claim.
- `conventions.md` gains `## Claims` with the four rules the procedure
  applies, kept in one place so `doc_sync.md` and the topical doc cannot
  drift apart.
- `work.md` puts the sync before the report in the finish sequence, adds
  `doc_sync.md` to the reading list, and fixes the `aciton` typo.
- `report_tracking.md` gains `### Docs checked` (`path:line — claim — how
  verified`) and stops claiming reports are the only place a status lives:
  reports and issues are both trackers, so the marker grep covers the
  report side only.
- `adr_tracking.md` states that the `Status:` annotation belongs to the old
  record, lands in the same commit, and may wrap across lines.
- `tools/check_docs.py` runs five checks: the 80-column wrap, relative
  links, the ADR index and numbering, ADR `Status:` annotations in both
  directions, the artifact count in `dev.md` against the release workflow,
  and (with `--base`) the presence of a `Docs checked` section in the
  report of a change that touches `spec/docs/`.
- Every check was verified green on the tree before wiring, so this change
  adds assertions and needs no cleanup: 58 markdown files wrapped, 0 broken
  links, 34 ADRs indexed with no numbering gap, 0 annotation findings, and
  19 artifacts = 18 wheel rows + 1 sdist.
- The report gate was demonstrated rather than assumed: after the three
  code commits and before this report, `check_docs.py --base origin/main`
  failed with "spec/docs/ changed, but the change adds no report".
- Review follow-up: the gate moved out of `make check` into `make
  docs-report`. `work.md` writes the report after the final checks, so a
  gate that needs the report cannot live in the first step; `work.md` now
  names `make docs-report` beside the report step, and `make check` runs
  only the checks whose preconditions exist.
- `testing.md` gains the documentation checks as item 4 (the import,
  credentials and benchmark items renumber to 5-7), the sentence claiming
  that `make check` runs items 1-3 is corrected, and the CI paragraph now
  maps each job to the items it covers.
- Hardening from the same review: the gate requires a *new* report, so
  editing an old one no longer satisfies it; a `Docs checked` heading
  inside a fenced block is an example, not the section; and a stray
  markdown file in `spec/docs/adr/` is reported as "not an ADR record"
  instead of crashing the linter with a `ValueError`.
- `make check` and the CI `docs` job run the same command; the job needed
  `fetch-depth: 0` and an explicit fetch of the base branch, because a
  shallow clone makes the diff empty and the gate silently pass.
- Tests go from 26 to 36: one or more per check, including the tree-clean
  assertion now covering every check.

### Docs checked

- `spec/docs/conventions.md:11` — the wrap rule and its exemptions —
  re-read against `tools/check_docs.py`; unchanged by this work, which adds
  the `## Claims` section below it.
- `spec/docs/dev.md:52` — "`make check` runs ..." — updated to name the new
  checks; verified by `make -n check` and by running the checker.
- `spec/docs/testing.md:71` — the CI description — updated to name the
  checks; verified against `.github/workflows/ci.yml`.
- `spec/docs/adr/0012`, `0013`, `0004` — `Status:` paragraphs that a later
  record revises — re-read whole, and the new `adrs` check reports 0
  findings on all 34 records.
- `spec/docs/index.md` — ADR catalogue — unchanged; the `adrs` check
  confirms all 34 records are listed and numbering is contiguous.
- `spec/docs/testing.md:66` — "`make check` runs items 1–3 in order" — was
  stale once the documentation checks joined `make check`; re-read against
  `make -n check`, and the list now has four items with every job-to-item
  mapping corrected.
- `spec/docs/dev.md:52` — the `make check` description — re-read against
  the split targets (`docs-check` inside `make check`, `docs-report`
  after the report exists).
- `spec/skills/doc_sync.md`, `report_tracking.md` — the target names —
  re-read against the `Makefile` so the three files cannot disagree about
  which command runs the gate.
- Claims re-searched, no other occurrences to correct:
  `rg -n 'never|every|only|first|same as' spec/docs` for the sentences this
  work touches (the wrapper rule, the artifact count, the ADR annotation).

### Spec/ADR amendments

- [acted] New `spec/skills/doc_sync.md`, referenced from `AGENTS.md`,
  `work.md` and `conventions.md`.
- [acted] `spec/docs/conventions.md` gains `## Claims`.
- [acted] `spec/skills/report_tracking.md` gains `### Docs checked` and the
  reports-versus-issues correction; `adr_tracking.md` gains the annotation
  rule; `work.md` gains the sync step.
- No new ADR: this restructures how the existing rules are applied and
  checked, and the rules themselves are unchanged in substance. The
  mechanism (a lint in `make check` and CI) follows the precedent set for
  the wrap rule in the previous change.

### Future-task notes

- [open] The claim rules cannot be mechanized: the `Docs checked` gate
  proves the section exists, not that the claims in it were checked. A
  reviewer still has to read it.
- [open] The report gate only fires on a pull request, because it diffs
  against a base ref; a direct push to `main` sees an empty diff.
- [open] `spec/report/` still has 48 lines over 80 columns from archived
  task text; the wrap rule deliberately excludes it.

### Tooling/process

- The `docs` job needs `fetch-depth: 0` plus `git fetch` of the base
  branch. With the default shallow clone, `git diff base...HEAD` is empty,
  and a gate that passes because it saw no changes is worse than no gate.
- A check that reads the diff must be run against the PR base, not
  `origin/main` alone: in CI the base branch is `github.base_ref`, which is
  not always `main`.
- A gate whose precondition is created later in the documented workflow
  cannot sit in the earlier step. The report gate was in `make check`
  while `work.md` writes the report after the final checks, so following
  the documented order would have failed every time; the target split is
  what makes the order and the gate agree.
- Keeping every check in one script with pure finding functions made the
  tests cheap: each one feeds a small document or a fabricated change list,
  and only the tree-wide assertion touches the repository.
