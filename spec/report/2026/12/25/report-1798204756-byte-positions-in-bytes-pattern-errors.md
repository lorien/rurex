## Report on task: Report byte offsets in errors on bytes patterns

### Done

- Errors on a `bytes` pattern from `group_name_check`, `scan_repeats`,
  `conditional_check` and the global-flags check now give `re`'s byte offset
  in `pos`, `lineno` and `colno`. `compile_set` runs only `scan_repeats` of
  these, and gives byte offsets there too. This is the `bytes` sentence of
  lorien/rurex#58.
- `src/error.rs:position` is now the one `str`/`bytes` conversion for pattern
  errors. `src/regex.rs:scan_error` uses it, and the global-flags check and
  `validate_pattern` now report through `scan_error`.
- Tests: `tests/test_error_parity.py` adds non-ASCII errors after each prefix,
  and `compile_set` cases, compared with `re`. `pytest` of that file against
  a build of the previous commit gives 79 failures, all on `bytes`.
- A throwaway fuzz check compared `bytes` patterns with non-ASCII text on the
  four paths with `re`. Where the messages agree, 56 positions differ. They
  come from reading flag groups, not from the conversion: the `(?a:(?i)x)`
  and verbose-comment items of
  report-1798192892-error-positions-after-flag-folding, and the first item
  below.
- A second throwaway comparison ran after the rebase onto 4339fbc, on
  708020 generated `str` and `bytes` cases, with this change and with
  4339fbc. The two builds give the same verdict and the same message in
  every case. 397 cases differ from `re` here and not on 4339fbc. Each of
  them also differs when nothing is left to shift (`[[`, `\p`, `\x`,
  `nothing to repeat`): there the missing shift had cancelled the error.

### Docs checked

- `spec/docs/api.md:359` — "Errors" — "byte indices for `bytes` patterns" — read
  `src/error.rs:position`, `src/regex.rs:scan_error`, `scan_repeats` and
  `validate_pattern`; template errors convert in `src/match_.rs` and
  `src/regex.rs:template_error`, which already branch on `bytes`.
- `spec/docs/architecture.md:52` — the compile path's position paragraph —
  updated; read the same functions and `src/regexset.rs:build`.

### Future-task notes

- [open] `inline_adjust` reads a flag group inside a `(?#...)` comment, so
  `(?#(?i)` reports `global flags not at the start of the expression` where
  `re` compiles it.
- [open] `conditional_check` does not know the pattern type: a `bytes`
  pattern with a non-ASCII reference name says `unknown group name` where
  `re` says `bad character in group name`. The position is right.
