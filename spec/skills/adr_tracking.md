# ADR Tracking

Architecture decision records (ADRs) capture design decisions with real
alternatives at decision time. They live in `spec/docs/adr/` permanently —
a decision is never deleted; a later change supersedes or revises the
record.

## Format

The canonical format is `spec/docs/adr/0000-adr-format.md`: filename
`NNNN-short-title.md` (sequential from `0001`), header (title, date,
`Status: accepted`), then `Context` / `Decision` / `Alternatives
rejected`. A record is short — the current design lives in the topical
`spec/docs/` documents, which carry the current truth.

## Adding an ADR

Write an ADR when a decision with real alternatives is made — including
decisions backfilled after the fact. Number it `NNNN` (one above the
current highest record), name it `NNNN-short-title.md`, and place it in
`spec/docs/adr/`. Do it in the same change as the decision, updating the
topical documents in the same change (documentation sync, see `work.md`).

Two open branches may pick the same number. That is a merge defect, not a
permanent record: before or in the merge commit, renumber one record,
rename its file, update `spec/docs/index.md`, and rewrite every
`ADR-NNNN` reference in documents, code comments and reports.
`tools/check_docs.py` fails duplicate numbers and duplicate index links.

Supersession: a superseded or revised record keeps its number and notes
the successor or date on its `Status:` paragraph (e.g. "accepted
(superseded by ADR-NNNN)") — records are never renumbered. The annotation
belongs to the *old* record and lands in the same commit as the new one,
even when only one decision inside the old record changed. A `Status:`
paragraph may wrap; it ends at the first blank line.
`tools/check_docs.py` fails a record whose text says "revises" or
"supersedes ADR-NNNN" while NNNN's `Status:` paragraph does not name it
back, and the other way round for "revised by".

## Referencing

- Finished tasks record ADR changes in their report under
  `### Spec/ADR amendments` (see `report_tracking.md`).
- `spec/docs/index.md` catalogs the `adr/` directory.

## Reading

When a design decision needs background, read the referenced ADR; the
topical `spec/docs/` documents carry the current behavior.