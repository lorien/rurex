## Report on task: Incomplete escapes report 'bad escape (end of pattern)' instead of re's 'incomplete escape' (issue 85)

### Done

- `error::cppythonize_ast` (`src/error.rs`) now names the escape at the
  end of a pattern: an incomplete hex escape is `incomplete escape
  \x1` / `\u12` / `\U1234567` at the backslash (in a bytes pattern only
  `\x` is a hex escape, so `b"\u12"` is `bad escape \u`), and a `\p` or
  `\p{` there is `bad escape \p`. The engine's `UnicodeClassInvalid`
  kind (`\p` followed by more pattern) maps to the same `bad escape \p`.
- A dangling final backslash *immediately after* the escape is reported
  instead of that escape's own error (`\x1\`, `\q\`, `\p\` are `bad
  escape (end of pattern)` at the backslash), matching CPython's
  tokenizer lookahead; with content in between (`\qbc\`, `\x1bc\`) the
  escape's own error stands. A new `dangling_follows` helper decides it.
- New test `test_incomplete_escape_at_end_of_pattern_matches_re` in
  `tests/test_error_parity.py`: twelve end-of-pattern escapes, six
  dangling forms (message, `msg` and `pos`), five cases where an earlier
  error wins, an escaped backslash, and `compile_set`'s
  earliest-invalid-pattern order.

### Docs checked

- `spec/docs/api.md:309` (a "Template errors" example, `bad escape \q`)
  and `spec/docs/adr/0040-stacked-quantifier-scan.md:114,171` (a
  still-correct `\x[a]**` example) — the only hits of
  `rg -n "end of pattern|incomplete escape" spec/docs`; both remain
  true, so no edit.
- `make docs-check` passes.

### Future-task notes

- `[open]` A dangling backslash that does not directly follow the
  offending construct still loses to that construct's error here, where
  `re` reports the dangling escape first: `a**\`, `a{2,1}\`, `*\` and a
  `VERBOSE` comment ending in `\` (`(?x)a # \` compiles here). CPython
  raises the dangling error while tokenizing the *next* token, which the
  engine's error kinds do not expose.
- `[open]` With a leading inline flag the position is in the adjusted
  text (`(?x)a\` reports 1, `re` 5), the known shift defect recorded in
  `spec/docs/architecture.md`.
- `[open]` `\N` at the end of a pattern reports `bad escape \N` where
  `re` says `missing { at position 2`; `\N{name}` itself is issue 42.
- `[open]` In a bytes pattern a mid-pattern `\p` (`b"\p{L}"`) reports the
  engine's `Unicode not allowed here`; `re` says `bad escape \p`. The
  mapping would go in the HIR path, which has no mode argument yet.
