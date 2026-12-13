## Report on task: overview.md still lists module-level caching and re.Scanner as not provided (issue 75)

### Done

- Rewrote the "Out of scope" bullet in `spec/docs/overview.md`: it no
  longer names module-level caching or `re.Scanner` (both supplied by
  ADR-0006 and ADR-0009) and now reads "Being a drop-in replacement for
  `re`: locale-dependent matching is not provided, and `api.md` lists
  the semantic differences from `re`."
- Marked the matching `[open]` item in
  `spec/report/2026/12/11/report-1796984902-empty-lexicon-scanner.md`
  as `[acted]`, with a one-line note naming the resolution.

### Docs checked

- `spec/docs/overview.md:34` — the out-of-scope bullet — searched with
  `grep -rn "module-level caching\|drop-in replacement" --include=*.md`:
  the only remaining hits are the two reports quoting the old text.
- `spec/docs/api.md:359` ("Semantic differences from `re`") — the
  section the bullet now points at; it exists and enumerates the
  differences.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
