## Report on task: Match.expand raises 'invalid piece' for a group holding a lone surrogate (issue 88)

### Done

- `Match.expand` (`src/match_.rs`) reads the text-mode template and each
  captured group through `crate::regex::str_surrogatepass` (ADR-0023)
  instead of `to_str()`, and builds the result with
  `decode_surrogatepass` instead of `from_utf8_lossy`. A lone surrogate
  in the group or in the template now survives, as in `re`; before, the
  call raised `TypeError: invalid piece` (group) or `invalid template`
  (template), and the lossy decode would have replaced any surrogate
  that got through.
- Template error positions: `Match::template_error` (`src/match_.rs`)
  now maps a byte offset through the same helper as the `sub` path — a
  new `crate::regex::template_text_for_positions` replaces each
  surrogate with a same-length U+FFFD stand-in, so `\ud800\g<9>`
  reports position 4, as `re` does, instead of 2 from
  `from_utf8_lossy`. `spec/docs/adr/0023-surrogate-pass-utf8-results.md`'s
  rejected-alternative note no longer says `Match.expand` still uses the
  lossy mapping.
- New test `test_expand_keeps_a_lone_surrogate_in_a_group_or_template` in
  `tests/test_match.py`: seven cases compared with `re` (group 1, `\g<0>`,
  surrounded text, a surrogate in the template, doubled reference, mixed
  with plain text), no U+FFFD, an adjacent high+low pair staying two code
  points, and three template-error positions after a surrogate compared
  with `re` (message, `pos`, `pattern`).

### Docs checked

- `spec/docs/api.md` `Match.expand` entry and "Bytes mode" — searched
  with `rg -n "expand" spec/docs`: it describes the template syntax and
  the mixed-type rule (issue 83), not surrogate handling, so nothing was
  stale there.
- `spec/docs/adr/0023-surrogate-pass-utf8-results.md:66` — the
  rejected-alternative note said `Match.expand` still mapped offsets
  with `from_utf8_lossy`; the parenthetical is removed now that it shares
  `template_text_for_positions`.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
