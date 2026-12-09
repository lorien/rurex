# Documentation Sync

`spec/docs/` carries the current truth, an ADR carries the history of a
decision, and `spec/report/` carries one session. A change is not done
until every claim it touches is either verified or corrected: the code and
the documents move in the same commit, never in a follow-up.

`work.md` requires the sync at the finish point; this file is the
procedure. The rules the procedure applies (how a claim must be written)
live in `spec/docs/conventions.md`, "Claims"; the mechanical half is
`tools/check_docs.py`, which `make check` and the CI `docs` job run.

## The procedure

1. **Name the change in words a document could contain**: the API name,
   the flag, the entry point, the error message, the number, the property.
   One word per item is enough to search for.
2. **Search the documents for it**, and for the claim vocabulary around
   it:

       rg -n '<symbol>|never|every|only|first|same as|unchanged' \
           spec/docs docs README.md AGENTS.md

3. **Open the code each hit describes** and decide: still true, stale, or
   true only in a narrower scope. A sentence that reads correctly can
   still be false because the scope moved; "never fills the cache" stays
   true for an exact `str` and became false for a subclass.
4. **Correct the topical document in this commit**, and the records that
   depend on it:
   - a revised or superseded ADR: annotate the *old* record's `Status:`
     paragraph with this record's number (`adr_tracking.md`);
   - a new ADR: add it to `spec/docs/index.md`;
   - `testing.md` or `dev.md` when the steps they describe changed;
   - `api.md` when the public contract changed, `architecture.md` when a
     path changed.
5. **Record the evidence in the report** under `### Docs checked` (see
   `report_tracking.md`), one line per document: what was checked and how.

## What counts as verified

| the document says | the evidence is |
| --- | --- |
| a behaviour | the code that does it, named as `file:function` |
| a number | the command that produced it, runnable from the repo |
| "unchanged" or "same as" | the same measurement on the base commit |
| "never", "every", "only", "first" | one counterexample search, or the enumeration itself |
| "every method" | the entry points listed, with where each dispatches |

A claim that cannot be verified is not ready to be written: narrow it
until it can be, or say what would test it.

## The mechanical half

`make docs-check` (inside `make check`) and `make docs-report` run
`tools/check_docs.py`, which checks what prose cannot be trusted to carry:
the 80-column wrap, relative links, the ADR index and numbering, ADR
`Status:` annotations against the records that revise them, and the
artifact count in `dev.md` against the release workflow. `docs-report`
adds the one check that needs the report to exist: a change touching
`spec/docs/` must add a report with a `### Docs checked` section, compared
against `BASE` (`origin/main` by default). It cannot check whether the
words are true; that is the review.
