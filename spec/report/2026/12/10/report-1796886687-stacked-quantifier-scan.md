## Report on task: Reject stacked quantifiers like re in compile

### Done

- `src/flags.rs:multiple_repeat`, the stacked-quantifier scan of
  `Regex::build`, follows `re` more closely:
  - it honours the `VERBOSE` flag (`src/regex.rs` passes
    `(flags | extra) & VERBOSE`) and scoped `(?x:...)`/`(?-x:...)` groups,
    and treats `\x0b` as verbose space (`is_verbose_space`, also used by
    `inline_adjust`);
  - whitespace or a comment between a quantifier and `+`, `?`, `*` or
    `{n}` raises `multiple repeat`: the scan remembers where the quantifier
    ended and reads a modifier only right after it;
  - a braced escape (`\x{41}*`) is one atom, and a counted quantifier ends
    at its first `}` (`a{2}1*`), so neither gives a false `multiple repeat`;
  - a `{` is a counted quantifier only where `counted_end` finds the shape
    `re` reads (`Lib/re/_parser.py`): digits, an optional comma and digits,
    `}`, no space, not `{}`. `{,3}` and `{,}` count, so `a*{,3}` raises
    `multiple repeat`; `a{2,3*` has no quantifier and is text;
  - every group opener (`(`, `(?:`, `(?i:`, `(?P<n>`, `(?=`, `(?<!`, the
    tail read by `skip_opener_tail`) and every self-closed flag group
    (`(?u)`) is no atom, so `(?:**)`, `(?P<n>**)`, `(?i:**)` and `(?u)**`
    say `nothing to repeat`, as `re` does. A look-around opener gets the
    engine's rejection.
- `src/flags.rs:inline_adjust`: a bare `(` now ends the leading state, so
  a global flag group after it is rejected as `re` rejects it. This fixes
  `(\x0b(?i)a)` under `VERBOSE`, which the `\x0b` change would otherwise
  have made compile, and the older `( (?i)a)` under `VERBOSE` (upstream
  issue 43), which compiled on `25cf0c9`.
- `src/flags.rs:open_group`: the group-opener logic of `engine_text` moved
  out so the scan shares it.
- `tests/test_stacked_quantifiers.py` (new, 93 tests), compared with `re`
  where `re` has an answer. The bare-`(` test is skipped before 3.11,
  where `re` only warns about mid-pattern global flags.
- Docs: ADR-0040 (new, with a "Divergences that remain" part), `index.md`,
  `api.md`.
- ADR-0040 "Divergences that remain" has one bullet for Python 3.10: `re`
  compiles `((?i)a)` and `( (?i)a)` and gives only a `DeprecationWarning`.
  rurex rejects them, as `re` does from 3.11, and compiled them before this
  change. On 3.10, `re` warns and compiles both, and rurex raises `global
  flags not at the start of the expression` at positions 1 and 2 (the second
  under `VERBOSE`). `api.md` already says "like Python 3.11+".
- No warning is emitted and nothing new is exposed: the scan still returns
  `Option<usize>` and `rurex.compile("a*+")` is silent.

### Docs checked

Each claim was re-read at this commit; line numbers are those of this
commit. Interpreter: free-threaded 3.14.2, `--features counters` build
(`RUREX_REQUIRE_COUNTERS=1`). "Base" is `25cf0c9` (upstream `main`), the
release extension of that commit probed with the same script as this
commit (`probe.py` in the session scratch directory, not committed). A
review of the first version of this commit found six gaps (group openers,
`{,n}`, an unterminated brace, the error order and position example, the
bare `(`); the entries for them were probed on the first version
(`efe7e98`, whose scan gives the same answers as base for these inputs) and
on this commit. Counts: `pytest tests/` 11088 passed, 29 skipped on 3.14t,
11058 / 58 on 3.10 and 11087 / 30 on 3.12; `make test-conformance` 77 and
3484 passed; `cargo test --lib` 98 passed;
`tests/test_stacked_quantifiers.py` 87 passed on 3.12 and 3.14t and 77
passed with 10 skipped on 3.10; 53 of its 87 fail on base. These counts
predate six later cases for #43 (`((?i)a)`, `(?:(?i)foo)` and
`a|((?i)b)` without `VERBOSE`, `str` and `bytes`); with them the file has
93 tests, and 93 passed on 3.14 with the GIL.
- `spec/docs/adr/0040-stacked-quantifier-scan.md` (the Python 3.10 bullet in
  "Divergences that remain"): probed on 3.10 as described under "Done".
  Base `25cf0c9` compiles `( (?i)a)`, which is upstream issue 43.

- `spec/docs/api.md:399-410` — stacked quantifiers are rejected as
  `multiple repeat` in `compile` and the module functions, and
  `compile_set` does not check for them — `src/regex.rs:Regex::build`
  calls `flags::multiple_repeat`; it is reached from `rurex.compile`
  (`src/lib.rs:234`), the module-function cache miss (`src/lib.rs:164`),
  `Pattern` (`src/regex.rs:1967`) and `Scanner` (`src/regex.rs:3394`);
  `src/regexset.rs` does not call it (`rg multiple_repeat src` finds two
  uses, `Regex::build` and the definition). Probe: `Pattern("a**")`,
  `Scanner([("a**", None)])`, `search("a* +", "x", X)` and
  `compile("a* ?", X)` raise `multiple repeat`, `compile_set(["a**"])`
  compiles.
- `spec/docs/api.md:402-404` — the scan reads `VERBOSE` and scoped `(?x:`
  groups, a modifier must directly follow its quantifier, `a* +` and
  `a* ?` under `VERBOSE` raise `multiple repeat` — probe: `re` and rurex
  both raise `multiple repeat at position 3` for each, and on base both
  compiled in rurex;
  `test_verbose_space_before_a_modifier_is_a_second_repeat` compares the
  message with `re` for 8 patterns.
- `spec/docs/api.md:405-408` — a `{` is a counted quantifier only as `re`
  reads one, `{,3}` included, `a{2,3*` has none, and the engine still
  reads some lone braces differently (`a{,3}` is rejected here) — probe,
  `re` / base / this commit: `a*{,3}` multiple repeat at 2 / engine
  `repetition quantifier expects a valid decimal at 3` / multiple repeat
  at 2; `a{,}*` multiple repeat at 4 / engine error at 2 / multiple repeat
  at 4; `a{2,3*` compiles / multiple repeat at 5 / engine `unclosed counted
  repetition at 1`; `a{,3}` compiles / engine error at 2 / the same engine
  error at 2. Tests: `test_counted_quantifier_may_omit_its_minimum` (7
  patterns, message and position compared with `re`),
  `test_brace_that_re_reads_as_text_is_no_quantifier` (9 patterns, with and
  without `VERBOSE`; `re` compiles each),
  `test_unterminated_brace_does_not_hide_a_later_repeat`. `re` reads
  `{,n}`, `{,}` and an unterminated `{2,3` the same on 3.10, 3.11, 3.12
  and 3.14 (probed on all four).
- `spec/docs/api.md:408-410` — `a*+` compiles as nested repetition and
  possessive semantics are unsupported: `rurex.compile("a*+")` compiles
  with no warning on this commit. The `(ADR-0002)` citation is the base
  text and was not re-read; ADR-0002 is not touched here.
- `spec/docs/api.md:411-414` — global inline flags must lead the pattern;
  `a(?i)b` and `((?i)a)` raise `global flags not at the start of the
  expression`, also under `VERBOSE` with space after the `(` — probe,
  `re` / `efe7e98` / this commit, `str` and `bytes`: `( (?i)a)` and
  `(\x0b(?i)a)` under `VERBOSE` raise at position 2 / compile / raise at
  position 2; `((?i)a)` raises at 1 on all three. Test:
  `test_global_flags_after_a_bare_paren_are_not_at_the_start` (8 patterns,
  with and without `VERBOSE`, `str` and `bytes`, message, position, line
  and column compared with `re`; skipped before 3.11, where `re` only
  warns). The patterns include `((?i)a)`, `(?:(?i)foo)` and `a|((?i)b)`
  from #43.
  `(?i)(?x)a`, ` (?i)(?x)a`, `\x0b(?i)a`, `# c\n(?i)a`, `(?x) (?i)a` and
  `(?i) (?x)a` still fold, with the same `.flags` as `re`
  (`test_leading_global_flags_still_fold`).
- `spec/docs/index.md:181-187` — ADR-0040 catalog entry: the scan reads the
  `VERBOSE` flag, scoped groups, braced escapes, counted quantifiers
  (`{,3}`, a `{` without its `}` as text) and group openers like `re`, and
  the divergences that remain are listed — as the ADR entries below.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:8-24` — what the old scan
  got wrong — each row probed on base against `re`: `(?x:a* *)`,
  `a* +` (VERBOSE) and `(?x)a*\x0b*` compiled where `re` raises
  `multiple repeat`; `\x{41}*`, `a{2}1*` and `a{2}}*` raised
  `multiple repeat`; `a{2,3*` raised `multiple repeat at position 5` where
  `re` compiles; `a*{,3}` gave the engine's error where `re` raises
  `multiple repeat`; `(?x)(?-x:a* *)` raised and `re` compiles; `(?u)**`
  said `multiple repeat at position 5` and `re` says `nothing to repeat`;
  `(?:**)`, `(?P<n>**)` and `(?i:**)` said `multiple repeat` at 4, 7 and 5
  where `re` says `nothing to repeat` at 3, 6 and 4. The "digits and `}`
  after a counted quantifier" cause is the base loop
  `b[i].is_ascii_digit() || matches!(b[i], b',' | b'}')`
  (`git show 25cf0c9:src/flags.rs`, `multiple_repeat`).
- `spec/docs/adr/0040-stacked-quantifier-scan.md:28-31` — the scan runs
  once per compile in `Regex::build`; `compile_set` does not run it —
  entry points as the `api.md:399-410` line; `compile_set(["a**"])`
  compiles.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:33-37` — the `VERBOSE`
  flag counts, scoped groups are followed through `open_group` —
  `src/regex.rs:Regex::build` (`(flags | extra) & flags::VERBOSE`);
  `src/flags.rs:open_group` is called by `engine_text` and
  `multiple_repeat`; `test_verbose_flag_rejects_stacked_quantifiers_like_re`,
  `test_scoped_verbose_decides_whether_a_space_is_ignored`.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:38-48` — whitespace and
  comments are skipped, a modifier is read only right after its
  quantifier; `\x0b` is verbose space and `\x0b(?i)a` compiles under
  `VERBOSE`; a bare `(` ends the leading state —
  `src/flags.rs:is_verbose_space` is used by `inline_adjust` and
  `multiple_repeat`; the last statement of `inline_adjust`'s loop sets
  `leading = false` for every character left, `(` included;
  `test_vertical_tab_is_verbose_space`; probe on base: `\x0b(?i)a` with
  `VERBOSE` raised `global flags not at the start of the expression at
  position 1`, now compiles; `re` compiles it. That `re` ignores `\x0b` and
  `u8::is_ascii_whitespace` does not: `re` is probed through
  `(?x)a*\x0b*` (raises `multiple repeat`); the `rustc` check of
  `0x0Bu8.is_ascii_whitespace()` was not run, and the Rust documentation
  lists the ASCII whitespace as space, tab, newline, form feed and
  carriage return. The `(\x0b(?i)a)` and `( (?i)a)` rows are the
  `api.md:411-414` probe.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:52-54` — a braced escape
  is one atom and a counted quantifier ends at its first `}` —
  `src/flags.rs:multiple_repeat`; `test_braced_escape_is_not_a_quantifier`
  (5 patterns) and `test_counted_quantifier_ends_at_its_first_brace` (5
  patterns, each also compiled by `re`).
- `spec/docs/adr/0040-stacked-quantifier-scan.md:55-60` — the counted
  quantifier shape (`counted_end`) — the grammar is read from the installed
  `Lib/re/_parser.py` (3.11, branch `elif this == "{"`): a `}` right after
  `{` makes a literal, then digits, an optional `,` and digits; anything
  but `}` after that makes the `{` a literal; `{,}` is `{0,}`. Space inside
  the braces is no digit, so it makes the `{` a literal under `VERBOSE`
  too: probe, `a*{ 2}` and `a*{2 }` compile in `re` with and without
  `VERBOSE` and the scan raises nothing
  (`test_brace_that_re_reads_as_text_is_no_quantifier`).
- `spec/docs/adr/0040-stacked-quantifier-scan.md:61-68` — a group opener
  and a self-closed flag group are no atom; the error is the engine's or
  the validator's; `(?:**)` says position 3 as `re` does; a look-around
  opener gets the engine's rejection; `compile` strips a leading `(?i)` but
  not `(?u)` — probe, `re` / `efe7e98` / this commit: `(?:**)` nothing to
  repeat at 3 / multiple repeat at 4 / nothing to repeat at 3; `(?P<n>**)`
  at 6 / 7 / 6; `(?i:**)` at 4 / 5 / 4; `(?=**)`, `(?!**)`, `(?<=**)` and
  `(?<!**)` nothing to repeat / multiple repeat / the engine's `look-around,
  including look-ahead and look-behind, is not supported at position 0`;
  `(?u)**` says `nothing to repeat at position 4` here, `multiple repeat at
  position 5` on base; `(?i)**` and `(?x)**` say `nothing to repeat at
  position 0` on both (the leading group is stripped before the scan).
  `test_repeat_after_a_group_opener_is_nothing_to_repeat` (8 patterns,
  whole message compared with `re`),
  `test_repeat_after_a_look_around_opener_gets_the_engines_rejection`,
  `test_repeat_after_a_self_closed_flag_group_is_nothing_to_repeat`. The
  test `test_flag_group_opener_keeps_its_repeat_errors` of the first
  version pinned `(?:**)` at `multiple repeat at position 4` with no `re`
  comparison and is replaced.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:70-90` — outcomes that
  differ from before — every row probed on base and here with the
  `probe.py` script; `a* {2}` (VERBOSE) compiled on base and raises here,
  as `re`; `\x{41}*` is rejected by `re` (`incomplete escape \x`) and
  compiles here, as the line says; `a{2,3*` no longer raises `multiple
  repeat` and gets the engine's `unclosed counted repetition at position 1`
  while `re` compiles it, as the line says; `( (?i)a)` under `VERBOSE`
  compiled on base and raises here.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:92-96` — the `multiple
  repeat` position is in the adjusted text — probe, base and here:
  `(?i)a**` says position 2 and `re` 6; `(?x)a* +` says 3 and `re` 7; a
  `bytes` pattern `(?i)é**` says 2 and `re` 7 (a character index, where
  `re` counts bytes); `architecture.md` is the cited record of the defect
  — not re-read for this claim (the same text is on base).
- `spec/docs/adr/0040-stacked-quantifier-scan.md:98-114` — divergences
  that remain — probe, `re` / this commit: `a{,3}` compiles / engine
  `repetition quantifier expects a valid decimal at position 2`; `a{2,3*`
  compiles / engine `unclosed counted repetition at position 1`;
  `?[a]{2,3}{2}` `nothing to repeat at position 0` / `multiple repeat at
  position 9`; `(?x)a* +` position 7 / 3. The engine's answers are the
  same on base for the first two, and the scan order is unchanged from
  base for the third. "Needs the positional parse of ADR-0015" is a design
  judgement: ADR-0015 runs that parse only after the engine rejects a
  pattern (`spec/docs/adr/0015-single-parse-compile.md:32-39`), so the
  scan that runs first cannot know the first error. "Several ways" is two
  examples (plus `a{}`, which gets the same engine error as `a{,3}`), not
  an enumeration.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:116-128` — alternatives:
  ADR-0015 runs the positional parse only after the engine rejects a
  pattern; the other two are design judgements with no test, not verified.
- `spec/docs/architecture.md:33-36` — "stacked quantifiers are refused" in
  the compile path — still true for `Regex::build`; the paragraph is about
  that path and does not mention `compile_set`. Unchanged.

### Spec/ADR amendments

- [acted] The `multiple repeat` position of `compile` still reports the
  adjusted text (the defect that `architecture.md` records), so it
  differs from `re` after a leading `(?i)` or `(?x)`: `(?x)a* +` says
  position 3 where `re` says 7. ADR-0040 names the example.
  (Fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding: `(?x)a* +` reports 7.)
- [open] The engine reads a lone `{` differently from `re` (`a{,3}`, `a{}`
  and `a{2,3*` get the engine's error where `re` compiles them). The scan
  only decides stacking; making those patterns compile needs a reading of
  the brace before the engine sees it.
- [acted] The scan runs before the engine and the validator, so a later
  stacked quantifier is reported when the pattern's first error is another
  one (`?[a]{2,3}{2}`); reporting the first error needs the positional
  parse of ADR-0015. Kept as a documented divergence: ADR-0040 and
  `api.md` name it, and issue #57's tests pin it.

### Future-task notes

- [open] `engine_text` and `multiple_repeat` share `open_group`, so a
  change to the flag letters it reads moves both.
- [open] `(?#...)` comment groups are not read by the scan: `(?#x)**` says
  `multiple repeat`, `re` says `nothing to repeat`. The engine has no
  comment groups and rurex rejects them (`missing ), unterminated
  comment`), so no accepted pattern is affected.
- [acted] `compile_set` does not run the scan: `compile_set(["a**"])`
  compiles, unlike `compile`. `compile_set` runs it as of the next
  commit (ADR-0040 amendment 2026-12-10).
