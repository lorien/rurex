## Report on task: Check unique ADR numbers and catalog entries

### Done

- `tools/check_docs.py:adr_findings` now reports two records that use the
  same `ADR-NNNN` number, naming both files, and reports an
  `spec/docs/index.md` ADR link listed more than once. The ADR bullet in
  the module docstring and the success line say numbers are unique.
- `tests/test_check_docs.py` gains four tests: duplicate record numbers,
  duplicate index links, link-based listing, and duplicate numbers without
  extra revision findings. The suite is 43 tests, up from 39.
- `spec/skills/adr_tracking.md` states that a number collision between
  open branches is a merge defect: renumber one record, rename its file,
  update the index, and rewrite every `ADR-NNNN` reference before or in
  the merge commit.
- Review follow-up: index links are parsed with the checker's existing
  `LINK` regex and normalized with `removeprefix("./")`, so `./adr/`
  duplicates are caught. Listing is link-based, so a prose mention no
  longer satisfies "listed once". Revision and supersession loops skip
  duplicated numbers, so a collision does not also emit a misleading
  revision finding from one of the two records.
- No ADR was added: this changes how existing records are checked.

### Docs checked

- `tools/check_docs.py:278` — the ADR check — re-read against
  `tests/test_check_docs.py` and exercised with synthetic collisions,
  `./adr/` links, prose-only mentions, and a duplicate number with a
  supersession claim; `pytest tests/test_check_docs.py -q` gives 43
  passed.
- `spec/skills/adr_tracking.md:18` — the new uniqueness and merge rule —
  re-read against the checker's duplicate-number and duplicate-index
  findings; the two tests pin both messages.
- `spec/docs/index.md` — ADR catalog — unchanged by this work;
  `python3 tools/check_docs.py --base origin/main` passes on the tree.
- The motivating case was checked against the two open PRs at this task's
  start: PR#28 had merged as ADR-0037 (macOS), while PR#27 still adds
  ADR-0037 (information separators) and ADR-0038 (ASCII islands).

### Spec/ADR amendments

- [acted] `spec/skills/adr_tracking.md` states the uniqueness rule and
  the merge-time renumbering procedure.
- No new ADR; no catalog entry to add.

### Future-task notes

- PR#27 must renumber its records to ADR-0038 and ADR-0039 before merging
  onto current `main`, where ADR-0037 is already taken by the macOS
  workflow record. Rename both files, update `spec/docs/index.md`, and
  rewrite every `ADR-0037`/`ADR-0038` reference in that PR.
- The checker detects duplicates but does not renumber anything; the merge
  agent still has to decide which parallel record keeps the number.

### Tooling/process

- A gap check alone cannot see duplicates: a tree with two ADR-0037 files
  has every number from 0000 to the maximum. The uniqueness check is
  separate and its tests use synthetic records, like the other pure
  finding functions.
- Duplicate index links and listing are checked from Markdown link
  targets, not by substring presence, so a stale extra entry or a prose
  mention misread as a catalog entry is reported. One link parser serves
  both this check and the link-resolution check.
