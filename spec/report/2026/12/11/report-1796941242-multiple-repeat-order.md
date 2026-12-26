## Report on task: Keep the later multiple-repeat error order for issue #57

### Done

- Kept `check_repeats` ahead of `Regex::build` and the `regex-syntax`
  validator (ADR-0015). No `src/` change: issue #57's first-error case is
  recorded as a retained divergence, not fixed.
- ADR-0040: extended the "Divergences that remain" bullet with `)[a]**`
  and `\x[a]**`, added `## Amendment 2026-12-11: the order is kept`, and
  annotated its `Status:` line with the amendment date. The amendment
  names engine-first as the rejected reordering, qualitatively, with no
  rate or proxy measurement.
- `spec/docs/api.md:404-417`: replaced the false "one divergence in
  stacking" sentence with the two remaining divergences: the later
  `multiple repeat` when another error comes first, and unsupported
  possessive semantics.
- `tests/test_stacked_quantifiers.py`: added
  `test_a_later_repeat_hides_the_first_error`. It pins `compile` and
  `compile_set([pattern])` for all three diverging rows. The existing
  `test_unterminated_brace_does_not_hide_a_later_repeat` already pins
  `a{2,3*{1}`, which agrees with `re`, so it is unchanged.
- Corrected the reviewed plan's wording: all three parametrized rows
  diverge from `re`; `a{2,3*{1}` is the one that agrees and is already
  pinned. No rate, sample count, `/tmp` script or `var/` artifact is
  claimed or committed.
- History, if used in the PR body: `729da30` introduced the scan as
  `multiple_repeat`; `9b94d5f` renamed it `check_repeats` and extended it.
  Verified with `git log -S 'multiple_repeat' -- src/flags.rs` (both
  commits), `git log -S 'check_repeats' -- src/flags.rs` (`9b94d5f`
  only), and `git log -S 'Reporting the first' --
  spec/docs/adr/0040-stacked-quantifier-scan.md` (`9b94d5f`).
- Reconciled the originating report marker at
  `spec/report/2026/12/10/report-1796886687-stacked-quantifier-scan.md:240`
  from `[open]` to `[acted]`. The position-defect and lone-brace `[open]`
  items are untouched.

### Docs checked

- `spec/docs/adr/0040-stacked-quantifier-scan.md:108-115` — the scan runs
  before the engine and validator, so the three counterexamples report a
  later `multiple repeat`; the bullet now names all three with exact
  messages and positions. Verified by
  `test_a_later_repeat_hides_the_first_error` and the probe values in the
  PR table.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:157-181` — the 2026-12-11
  amendment keeps the scan first, retains the positional-parse limit of
  ADR-0015, and rejects engine-first qualitatively. Verified against
  `src/flags.rs:check_repeats` and its calls in `src/regex.rs`; no code
  path changed.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:4` — `Status: accepted
  (amended 2026-12-11: the order is kept)` is the dated Status note for
  the amendment, with no ADR number and no "revises"/"supersedes" text.
  Verified by `python3 tools/check_docs.py`.
- `spec/docs/api.md:404-417` — the public bullet names the later
  `multiple repeat` divergence, with `?[a]{2,3}{2}` and `)[a]**`, and
  still names possessive semantics; it no longer calls possessive the
  only stacking divergence. Verified by the same test, including
  `compile_set`, and by `python3 tools/check_docs.py`.
- `spec/report/2026/12/10/report-1796886687-stacked-quantifier-scan.md:240-245`
  — the issue #57 item is now `[acted]` and says ADR-0040 and `api.md`
  name the divergence and the new tests pin it. Verified by reading the
  marker back and by `rg -n '\[open\]|\[needs-decision\]' spec/report/`.
- No change to `spec/docs/index.md`: no new ADR, so its ADR list and
  numbering are unchanged. `python3 tools/check_docs.py` confirms the
  index, uniqueness and Status cross-checks still pass.

### Spec/ADR amendments

- ADR-0040 is amended in place; there is no ADR-0042. Its `Status:` line
  carries the dated amendment note. This is a deliberate deviation from
  the earlier plan's "leave Status alone", made to satisfy the reviewer's
  dated-record requirement; the amendment uses no "revises" or
  "supersedes" wording, and `tools/check_docs.py` passes.
- No change to `architecture.md`: it already says the scan runs before
  the engine and validator and only decides which error is reported.

### Future-task notes

- [open] First-error reporting remains unimplemented. It needs the
  positional parse of ADR-0015, and issue #57 deliberately keeps the
  current order. This is a scope boundary, not a regression.
- [open] The `multiple repeat` position in adjusted text is still the
  old defect (`(?x)a* +` reports 3 where `re` reports 7), and the engine's
  lone-brace answers (`a{,3}`, `a{2,3*`, `a{}`) are unchanged. Both remain
  tracked by the originating report's existing `[open]` items.
  (The position part is fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding;
  the lone-brace answers stay open.)

### Tooling/process

- Local `date +%F` is 2026-12-11, so the report directory and amendment
  use that date; the earlier amendment in ADR-0040 keeps its 2026-12-10
  heading.
- No rate or proxy script is committed. If a rate is wanted later, it
  needs a deterministic script under `tools/` whose command is runnable
  from the repo; this change claims none.
