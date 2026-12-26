## Report on task: Report error positions in the user's pattern after flag folding

### Done

- `rurex.error` now reports `re`'s `pos`, `lineno` and `colno` after leading
  global flag groups, stripped verbose space and comments, and `(?a:`.
- The existing map (`src/flags.rs:Shifts`, `original_offset`) now covers the
  errors too. `src/regex.rs:scan_error` serves `group_name_check`,
  `scan_repeats` and `conditional_check`. `validate_pattern` maps the
  `regex-syntax` offset. The map itself did not change.
- `compile_set` passes an empty map, so its positions do not change.
- Tests: `tests/test_error_parity.py` compares each error source after each
  kind of prefix with `re`, `str` and `bytes`. Two rows of
  `test_verbose_space_before_a_modifier_is_a_second_repeat` recorded the old
  positions (3 and 6); they now record `re`'s (7 and 10). `pytest` of the
  four touched test files against a build of 4339fbc gives 866 failures.
- Rebased onto 4339fbc, which has lorien/rurex#125.
  `src/regex.rs:validate_pattern` now undoes two rewrites in the reverse of
  their order: the moves of `flags::spell_verbose_members` before it builds
  the message, then the moves of `inline_adjust` in `scan_error`. New rows
  in `tests/test_error_parity.py` put bad ranges and other errors in or
  after a class with members, behind each prefix. On 4339fbc they differ
  from `re` in position, not in message.
- A fuzz check found that a shifting prefix moves rurex's position by exactly
  the prefix length, over about 2.1 million comparisons with the error after
  the prefix and 0.86 million with it inside `(?a:`. The exceptions were
  messages that differ because of ASCII mode, at the same position, and the
  `(?a:(?i)` item below.
- Compile cost, release builds, CPython 3.13, macOS arm64,
  `/usr/bin/time -l`, minimum of 7 processes of 5000 compiles: plain, `(?i)`
  and `(?a:x)` patterns differ by less than 0.01% in instructions retired
  (about 2.0 million per compile on both builds). Each process compiled
  `prefix + r"(?P<y>\d{4})-(\d\d)[a-f]+%d" % i` for `i` in `range(5000)`,
  with `prefix` empty, `(?i)` or `(?a:x)`; the count of a process that only
  builds the strings was subtracted.

### Docs checked

- `spec/docs/architecture.md:52` — the compile path's position paragraph —
  replaced; read `src/regex.rs:scan_error`, `scan_repeats`,
  `validate_pattern`, `Regex::build_unwarned` and `src/regexset.rs:build`.
- `spec/docs/architecture.md:89` — the engine-text rewrite paragraph — "the
  reported positions use the text from before the rewrite" was stale and is
  corrected; read `src/flags.rs:engine_text`.
- `spec/docs/api.md:359` — "Errors" — "Positions are character indices for `str`
  patterns and byte indices for `bytes` patterns" was not true for every
  `bytes` pattern (first item below); left as the intended contract. It is
  checked again in report-1798204756-byte-positions-in-bytes-pattern-errors.
- `README.md` — searched for `position`, `(?a:`, `flag`; no claim about the
  old defect.

### Spec amendments

- [acted] A `bytes` pattern with non-ASCII bytes before an error reports a
  character index, not a byte offset, when the error comes from
  `group_name_check`, `scan_repeats`, `conditional_check` or the
  global-flags check: `b"\xc3\xa9**"` says 2 and `re` says 3. The
  `regex-syntax` path is right. `src/regex.rs:scan_error` is the one place
  for the first three.
  (Fixed in 2026/12/25
  report-1798204756-byte-positions-in-bytes-pattern-errors.)

### Future-task notes

- [open] `inline_adjust` still counts a flag group as leading after `(?a:`,
  so `(?a:(?i)x)` compiles where `re` says `global flags not at the start of
  the expression at position 4`. An error after the group then differs in
  message and position too: `(?a:(?i)*)`.
- [open] A message that quotes a malformed group name quotes the text after
  `inline_adjust`: `(?P<a(?a:b>x)` says `'a(?-u:b'` where `re` says
  `'a(?a:b'`. The position is right.
- [open] A parser error raises `pyo3_runtime.PanicException` instead of
  `rurex.error`: `(?\xe9` panics in `src/error.rs:group_name_error` (the
  literal character, not the escape). (`[\w-b\` panicked too; since
  lorien/rurex#125 it gives `re`'s `bad escape (end of pattern)`.)
- [open] A duplicate group name after non-ASCII text panics in
  `src/error.rs:group_redefinition`: `é(?P<n>a)(?P<n>b)`, where `re` says
  `redefinition of group name 'n' as group 2; was group 1`.
- [open] Under `VERBOSE`, `inline_adjust` drops a final backslash with the
  leading comment that holds it: `(?x)#\` compiles, where `re` says `bad
  escape (end of pattern)`.
- [open] In verbose mode `conditional_check` reads inside `#` comments, and a
  global flag group in a comment after an atom is rejected: `a # (?i)` under
  `VERBOSE` compiles in `re` and fails here.
- [open] Positions that differ from `re` with or without a prefix: `[[` says
  1 (`re` 0), `\p#\p` says 3 (`re` 0), `(?P<>((?(` says 9 (`re` 4), and
  `\x#\x` under `VERBOSE` says 3 (`re` 0).
