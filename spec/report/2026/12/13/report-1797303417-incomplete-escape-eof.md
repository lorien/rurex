## Report on task: Incomplete escapes report 'bad escape (end of pattern)' instead of re's 'incomplete escape' (issue 85)

### Done

- `error::cppythonize_ast` (`src/error.rs`) now names the escape at the
  end of a pattern: an incomplete hex escape is `incomplete escape
  \x1` / `\u12` / `\U1234567` at the backslash (in a bytes pattern only
  `\x` is a hex escape, so `b"\u12"` is `bad escape \u`), and a `\p` or
  `\p{` there is `bad escape \p`. The engine's `UnicodeClassInvalid`
  kind (`\p` followed by more pattern) maps to the same `bad escape \p`.
- A dangling final backslash (an odd run of trailing backslashes) is
  CPython's first error, `bad escape (end of pattern)` at that backslash
  in the text as written, even inside a `VERBOSE` comment. A new
  `dangling_escape_pos` (`src/regex.rs`) checks it before any other
  validation, in `Regex::build_unwarned` and in the `compile_set` build,
  so it precedes a stacked quantifier, a bad range or a comment-stripped
  engine parse, as in `re`.
- New test `test_incomplete_escape_at_end_of_pattern_matches_re` in
  `tests/test_error_parity.py`: thirteen end-of-pattern escapes, eleven
  dangling-backslash forms (including the `VERBOSE` comment cases), an
  escaped backslash that is not dangling, and the set path.

### Docs checked

- `spec/docs/api.md` "Errors" and "Semantic differences from `re`" —
  searched with `rg -n "end of pattern|incomplete escape" spec/docs`: no
  document quotes these messages, so nothing was stale.
- `make docs-check` passes.

### Future-task notes

- `[open]` `\N` at the end of a pattern reports `bad escape \N` where
  `re` says `missing { at position 2`; `\N{name}` itself is issue 42.
