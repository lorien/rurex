# The stacked-quantifier scan reads a pattern the way re does

Date: 2026-11-30
Status: accepted (amended 2026-12-11: the order is kept)

## Context

`re` rejects a quantifier after a quantifier (`a**`, `a*{1,2}`) as
`multiple repeat`. The engine reads the same text as nested repetition,
so `Regex::build` scans the pattern for it before the engine builds
(`check_repeats` in `src/flags.rs`, ADR-0015). The scan was a rough
reader and gave answers that differ from `re`:

- It saw only an inline `(?x)`, not the `VERBOSE` flag or a scoped
  `(?x:`/`(?-x:` group.
- It read `\x0b` as a literal where `re` ignores it under `VERBOSE`.
- It read the braces of `\x{41}` as a counted quantifier, and the digits
  and `}` that follow a counted quantifier as part of it (`a{2}1*`).
- It read a `{` before a digit as a counted quantifier even when no `}`
  closes it, so `a{2,3*` said `multiple repeat` where `re` reads `{2,3` as
  text, and it did not read `{,3}`, which `re` reads as `{0,3}`.
- It counted a group opener (`(?:`, `(?i:`, `(?P<n>`) and a self-closed
  flag group such as `(?u)` as an atom, so `(?:**)` and `(?u)**` said
  `multiple repeat` where `re` says `nothing to repeat`.

## Decision

`compile`, `Pattern`, `Scanner` and the module functions run the scan
once per compile (`Regex::build`, or `Regex::build_unwarned` for
`Scanner`); `compile_set` runs it on each pattern
(see the amendment below). Verbose mode reaches the scan as `re` reads it:

- The `VERBOSE` flag counts: `Regex::build` passes
  `(flags | extra) & VERBOSE`, where `extra` holds a leading inline
  `(?x)`.
- The scan follows scoped `(?x:` and `(?-x:` groups through `open_group`,
  the group-opener reader that `engine_text` uses.
- Whitespace (including `\x0b`) and comments are skipped between tokens,
  but `re` reads a `+` or `?` modifier only as the character right after
  its quantifier. In verbose mode `a* +`, `a* ?` and `a*  # note\n +` are
  therefore a second repeat and raise `multiple repeat`.
- Verbose whitespace includes the vertical tab (`\x0b`), which `re`
  ignores and `u8::is_ascii_whitespace` does not. The leading-flag rule in
  `inline_adjust` uses the same test, so `\x0b(?i)a` compiles under
  `VERBOSE`, as in `re`. A bare `(` ends that rule's leading state, so
  `( (?i)a)` and `(\x0b(?i)a)` under `VERBOSE` raise `global flags not at
  the start of the expression`, as in `re`; `(?i)(?x)a` and verbose space
  before a leading group still fold.

The scan also reads these atoms and quantifiers as `re` does:

- A braced escape (`\x{41}`, `\u{2603}`, `\U{1F600}`) is one atom, and a
  counted quantifier ends at its first `}`, so `\x{41}*` and `a{2}1*` are
  no second repeat.
- A `{` is a counted quantifier only when the text up to its `}` has the
  shape `re` reads (`Lib/re/_parser.py`): digits, then an optional comma
  and digits, then `}`, with no space inside even under `VERBOSE`, and not
  the empty `{}`. The minimum may be missing: `{,3}` and `{,}` read as
  `{0,3}` and `{0,}`, so `a*{,3}` and `a{,}*` raise `multiple repeat`. Any
  other `{` (`a{2,3*`, `a{ 2}`) is a literal atom, as in `re`.
- A group opener (`(`, `(?:`, `(?i:`, `(?P<n>`, `(?=`, `(?<!`) and a
  self-closed flag group (`(?i)`, `(?x)`) hold nothing yet, so none is an
  atom: an operator after one has nothing to repeat and is no second
  repeat. The scan leaves the error to the engine and the validator, which
  say `nothing to repeat`, at `re`'s position when no leading flag group
  moves offsets (`(?:**)` says position 3, as `re` does). A look-around
  opener (`(?=**)`) gets the engine's rejection of look-around instead.
  `compile` strips a leading `(?i)` before the scan, but not `(?u)`.

Outcomes that differ from before. Each equals `re`'s answer except where
a bullet says otherwise:

- These used to compile and now raise `multiple repeat`: the
  verbose-space-before-modifier patterns above (also under `(?x)` and
  `(?x:`); `a* *` and `a* {2}` under the `VERBOSE` flag, which the scan
  ignored; `(?x:a* *)`, for the same reason; and `(?x)a*\x0b*`, where the
  scan read `\x0b` as a literal.
- `(?x)(?-x:a* *)` used to be rejected and now compiles.
- `\x{41}*`, `a{2}1*`, `a{2}}*` and `a{2,3*` no longer give a false
  `multiple repeat`. `re` rejects `\x{41}` itself, which rurex accepts as
  the engine's escape; `re` compiles `a{2,3*`, which gets the engine's
  error (see below).
- `a*{,3}` and `a{,}*` used to give the engine's `repetition quantifier
  expects a valid decimal` and now raise `multiple repeat`.
- `(?u)**`, `(?:**)`, `(?i:**)` and `(?P<n>**)` say `nothing to repeat`,
  not `multiple repeat`.
- `\x0b(?i)a` under `VERBOSE` used to raise `global flags not at the
  start of the expression` and now compiles.
- `( (?i)a)` under `VERBOSE` used to compile and now raises `global flags
  not at the start of the expression`, as in `re`.

The `multiple repeat` position is unchanged: it is an offset in the text
`inline_adjust` returns, not in the pattern as written. `(?i)a**` says
position 2 where the second `*` is at 6, `(?x)a* +` says 3 where `re` says
7, and a `bytes` pattern gets a character index. That defect is recorded
in `architecture.md` and is left as it was.

## Divergences that remain

The scan decides only whether a quantifier is stacked. It does not make
the pattern compile like `re` in these cases:

- The engine reads a lone `{` differently from `re` in several ways, and
  the scan does not change that. `a{,3}` alone compiles in `re` and gets
  the engine's `repetition quantifier expects a valid decimal`. A brace
  that is text for `re`, as in `a{2,3*`, passes the scan and gets the
  engine's own answer (`unclosed counted repetition`).
- The scan runs before the engine and the validator, so when the first
  error of a pattern is another one, a later stacked quantifier is
  reported instead: `?[a]{2,3}{2}` says `multiple repeat at position 9`
  where `re` says `nothing to repeat at position 0`; `)[a]**` says
  `multiple repeat at position 5` where `re` says `unbalanced parenthesis
  at position 0`; `\x[a]**` says `multiple repeat at position 6` where
  `re` says `incomplete escape \x at position 0`. Reporting the first
  error needs the positional parse of ADR-0015.
- The `multiple repeat` position is in the adjusted text, as the last
  paragraph says: `(?x)a* +` says 3, `re` says 7.
- On Python 3.10, `re` compiles `((?i)a)` and `( (?i)a)` and gives only a
  `DeprecationWarning`. rurex rejects them, as `re` does from 3.11, and
  compiled them before this change.

## Amendment 2026-12-10: `compile_set` runs the scan

`compile_set` runs the same scan on each of its patterns
(`regex::scan_repeats`, shared with `Regex::build`). `compile_set(["a**"])`
used to compile as nested repetition and now raises `multiple repeat`, as
`compile` does.

- A set does not run `inline_adjust` (the engine reads its patterns as
  written), so the scan reads each pattern as written and its position is
  in that text: `compile_set(["(?i)a**"])` says position 6, as `re` does,
  where `compile("(?i)a**")` says 2 (see above); a `bytes` pattern gets a
  character index, as in `compile`. A leading inline `(?x)`
  reaches the scan through `open_group`, so `compile_set(["(?x)a* *"])`
  raises.
- A self-closed flag group is no atom in a set either:
  `compile_set(["(?i)**"])` says `nothing to repeat at position 4`, as
  `re` does. Group openers and braces are read as `compile` reads them.
- The divergences above hold for a set too, except the position, which a
  set reports in the text as written: `compile_set(["(?x)a* +"])` says 7,
  as `re` does, and `compile_set(["?[a]{2,3}{2}"])` says `multiple repeat`
  at position 9 where `re` says `nothing to repeat`.
- A rejected set reports the error of its earliest invalid pattern,
  whether the scan or the engine finds it, as `RegexSet` has done for the
  engine since ADR-0038 and ADR-0039. The scan holds back its first
  `multiple repeat` with the pattern's index and stops there. When the
  engine rejects the set, the explanation loop in `src/regexset.rs:build`
  returns the held error on reaching that index, and a pattern before it
  that the engine cannot compile alone (for a reason other than size)
  gives its own error first. When the engine accepts the set, the held
  error is raised. So `compile_set(["(", "a**"])` says `missing ),
  unterminated subpattern` for `(`, as before the scan existed, and
  `["a**", "("]` says `multiple repeat`. The price is one engine build on
  an error path: a set whose only fault is a stacked quantifier is built
  before the error is raised.

## Amendment 2026-12-11: the order is kept

Issue #57 observed that when a pattern's first error is not a stacked
quantifier, the scan reports a later `multiple repeat`. Reporting `re`'s
first error needs a positional parse of every pattern, which ADR-0015
deliberately avoids. The decision is to keep `check_repeats` ahead of the
engine and validator, and to list the divergence here and in `api.md`,
with tests pinning the current answers. No code path changes.

Counterexamples, pinned by `tests/test_stacked_quantifiers.py`:
`?[a]{2,3}{2}` says `multiple repeat at position 9` where `re` says
`nothing to repeat at position 0`; `)[a]**` says `multiple repeat at
position 5` where `re` says `unbalanced parenthesis at position 0`;
`\x[a]**` says `multiple repeat at position 6` where `re` says
`incomplete escape \x at position 0`. `a{2,3*{1}` says `multiple repeat
at position 6` in both and stays covered by
`test_unterminated_brace_does_not_hide_a_later_repeat`.

The rejected reordering is engine-first: run the engine and the validator
before the scan. It would need a second pass after a successful build,
would still not report `re`'s first error without the positional parse,
and would move the scan's cheap rejection of patterns the engine accepts
behind an engine build. It is not adopted, and no measurement of it is
claimed here.

## Alternatives rejected

- **Reject stacked quantifiers from the engine's parse tree.** The engine
  accepts them, so a tree check needs a parse of every pattern, and
  ADR-0015 runs that parse only after the engine rejects one. The textual
  scan stays ahead of the engine build.
- **Copy the flag-letter reading into the scan.** The scan has to know
  which `(?x:` scope it is in, the same question `engine_text` answers.
  Two copies drift when a flag letter changes; `open_group` is one
  reader for both.
- **Read `a* +` under `VERBOSE` as a possessive `*+`.** `re` reads the
  modifier only as the character right after its quantifier and raises
  `multiple repeat` for `a* +`; rurex would accept what `re` rejects.
- **Raise a stacked quantifier in a set before the engine builds it.** It
  is one pass and needs no held error, but `compile_set(["(", "a**"])`
  then explains the second pattern while the first is the invalid one.
