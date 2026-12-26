## Report on task: Warn on possessive quantifiers that rurex reads as nested repetition

### Done

- `src/flags.rs`: `multiple_repeat` became `check_repeats`. It still
  rejects stacked quantifiers (ADR-0040) and now returns the possessive
  modifiers (`*+`, `++`, `?+`, `{m,n}+`) it passes over, as `Possessive {
  at, operator }`. `inline_adjust` records every offset move in `Shifts`,
  and `original_offset` maps an offset back to the pattern as written.
  Only the warning uses the mapping; the `multiple repeat` position of
  `compile` is unchanged (the defect that `architecture.md` records). A
  bare `(` ends the leading state of `inline_adjust` (commit 1), so
  nothing after it is stripped and no shift is recorded there.
- `src/regex.rs`: `scan_repeats` takes the adjusted text and the pattern
  as written, runs `check_repeats`, raises `multiple repeat` and returns
  the possessive modifiers with their positions mapped back
  (`warn_possessive` takes them); `warn_possessive` emits one
  `rurex.PossessiveQuantifierWarning` per modifier with stacklevel 1. Its
  `in_set` argument is the pattern's index in a `compile_set` list, which
  the message names; `compile` passes `None`. `Regex::build` calls both
  after the pattern compiled. `src/error.rs` and `src/lib.rs` define and
  register the class.
- The message reads `possessive quantifier '*+' at position 1 is read as
  the nested repetition '(?:X*)+'; rurex has no possessive semantics, so it
  can match differently from re`. It no longer says "not supported", since
  the pattern compiles. A set's message reads `... at position 1 of the
  pattern at index 2 is read as ...`.
- `src/regexset.rs`: `compile_set` collects the possessive modifiers of its
  patterns with each pattern's index and calls `warn_possessive` after the
  set compiled, so a rejected set warns for none of them. A set does not
  run `inline_adjust`, so its positions are in each pattern as written.
- `src/regex.rs`: `Regex::build_unwarned` returns the regex and its
  possessive modifiers without a warning, and `Regex::build` calls it and
  then warns. `Scanner::new` builds its compound pattern `(p1)|(p2)|...`
  with `build_unwarned`, so the compound never warns. It records the start
  of each entry in the compound, in characters, finds the entry that holds
  each modifier, and warns with the position in that entry and the entry's
  index through `warn_possessive(..., Some(index))`. Before, `Scanner([("a",
  None), ("b*+", None)])` warned "at position 6", a position in `(a)|(b*+)`,
  and named no entry. Now it warns "at position 1 of the pattern at index
  1". The positions from `scan_repeats` are already in the compound as
  written, so flags, a leading `(?a:` and verbose text need no extra map.
  A rejected lexicon warns for no entry.
- `src/flags.rs` tests: two unit tests for the scan. `{,3}+` and `{,}+`
  are possessive operators; `a{2,3+` has no possessive operator, since
  `{2,3` is text and the `+` repeats the `3`. The engine rejects a lone
  `{,3}`, so no Python test can show the `{,n}+` warning.
- `tests/test_possessive_warning.py` (new, 142 tests, 22 of them for
  `compile_set` and 19 for `Scanner`) plus one row each in `tests/test_error_parity.py` and
  `tests/test_module.py`. The `re` comparisons in it are gated:
  `POSSESSIVE_IN_RE` skips the ones that need `re` to read `*+` as
  possessive on Python 3.10. `tests/test_stacked_quantifiers.py` gets a
  `pytestmark` that ignores the warning, since some of its patterns are
  possessive.
- Docs: ADR-0041 (new), `index.md`, `api.md`, `README.md`. ADR-0040 names
  `check_repeats` in its context instead of the removed `multiple_repeat`.
- Split: the branch was one commit and is now three. The stacked-quantifier
  scan changes (the `VERBOSE` flag and scoped groups, `\x0b`, braced
  escapes, `a{2}1*`, self-closed flag groups, `open_group`) and `compile_set`
  rejecting stacked quantifiers went into two commits before this one, with
  ADR-0040 and their own reports, and the tests that cover them moved to
  `tests/test_stacked_quantifiers.py`. The warning ADR, written as
  ADR-0040 in the single commit, is ADR-0041 here.
- Rebase: before the split, the commit was rebased onto `main` after #27
  merged (ADR-0038 and ADR-0039), so its ADR moved from 0036 to 0040. The
  conflicts in `src/error.rs` and `src/lib.rs` kept both sides, and the
  `inline_adjust` comments combine the two versions. It was then rebased
  again onto #32 and #38; those merged without a textual conflict, and a
  probe with `bytes` and `str` subclasses as patterns (`compile`,
  `compile_set`) warned and raised as for the exact types.
- Review: the three commits were rebuilt on `25cf0c9` after the review of
  PR 41, each review fix in the commit that owns it: scan and
  `inline_adjust` fixes in commit 1, the set tests and amendment in
  commit 2, and the message, the set index and the ADR-0041 price note
  here. A later review item, a set-level error that named the whole
  `patterns` argument, was fixed in commit 2 and carried forward here.

### Docs checked

Each claim was re-read at this commit; line numbers are those of this
commit. Interpreter: free-threaded 3.14.2, `--features counters` build
(`RUREX_REQUIRE_COUNTERS=1`). "Base" is `25cf0c9` (upstream `main`), whose
release extension was probed with the same scripts as this commit (the
throwaway scripts are in the session scratch directory, not committed).
Counts: `pytest tests/` 11247 passed, 29 skipped on 3.14t, 11217 / 58 on
3.10, 11226 / 49 on 3.11 and 11246 / 30 on 3.12;
`tests/test_possessive_warning.py` and `tests/test_stacked_quantifiers.py`
237 passed on 3.14t, 3.11 and 3.12 and 227 passed with 10 skipped on 3.10,
the first alone 123 on each; `make test-conformance` 77 and 3484 passed;
`cargo test --lib` 100 passed; 90 of the 123 tests of
`tests/test_possessive_warning.py` fail on base and 78 on the parent
commit.

The `Scanner` fix came after those counts. At the tip, `pytest -q` gives
11071 passed and 230 skipped on 3.14 with the GIL.
`tests/test_possessive_warning.py` gives 142 passed on 3.14 with the GIL
and on 3.10. `cargo test --lib` gives 100 passed, and `cargo fmt --check`
and `cargo clippy --all-targets` are clean. 11 of the 19 `Scanner` tests
fail on the code before the fix (`20ab83d`). The other suites were not
run again after the fix.

The `Pattern("a*+")`, `Scanner` and `compile_set` caller probe was run
again at this commit: each warning names the probe script and its own
line, and `Scanner` reports position 2 because it joins the lexicon as
`(a*+)`. Not verified: the pytest `filterwarnings` half of the ADR's
error-filter claim has no test (see the `:54-61` entry). Claims that say
"on base" were measured on `25cf0c9`.

- `README.md:42-46` — a possessive quantifier compiles as nested repetition
  and each one, in `compile` and in `compile_set`, emits
  `rurex.PossessiveQuantifierWarning`; `warnings.simplefilter("error", ...)`
  turns it into an error —
  `test_warning_as_error_propagates_and_does_not_poison_the_cache`
  (`rurex.search("a*+", "aa")` raises twice under the filter) and
  `test_compile_set_warning_as_error_raises_every_time`;
  `src/regex.rs:warn_possessive` emits the warning, called from
  `Regex::build` and `src/regexset.rs:build`. The README does not quote
  the message, so the rewording leaves it unchanged.
- `spec/docs/api.md:21-22` — `rurex.PossessiveQuantifierWarning` is a
  `UserWarning` subclass — `test_warning_is_a_user_warning`; `src/lib.rs`
  registers it.
- `spec/docs/api.md:409-416` — `a*+` compiles as nested repetition, each
  modifier emits one warning naming the operator, its position and the
  nested repetition, for every pattern of `compile_set` too, with the
  pattern's index in the list — on this commit
  `compile_set(["a*+", "é++b", "(?i)c?+", "x{2,3}+"])` gave 4 warnings at
  positions 1, 1, 5, 1 of the patterns at index 0, 1, 2, 3, and 0 on base;
  `test_compile_warns_once_naming_operator_position_and_nesting`,
  `test_each_modifier_warns`, `test_compile_set_warns_per_modifier_across_patterns`
  (`str` and `bytes`), `test_compile_set_warning_names_the_pattern_by_its_index`
  (the whole message for two patterns). `compile_set(["(?i)a*+"])` warns at
  position 5 of the pattern at index 0, the position in the text as
  written, and `compile("(?i)a*+")` warns at position 5 with no index
  (`test_compile_set_position_after_a_leading_flag_group_is_as_written`,
  `test_compile_warning_has_no_pattern_index`).
- `src/regex.rs:warn_possessive` — the message no longer reads as a
  rejection and keeps the operator, position and nested form — probe on
  this commit: `compile("a*+")` warns `possessive quantifier '*+' at
  position 1 is read as the nested repetition '(?:X*)+'; rurex has no
  possessive semantics, so it can match differently from re`;
  `compile_set(["a", "bb", "c*+"])` warns `... '*+' at position 1 of the
  pattern at index 2 is read as ...`; base says `... is not supported:
  rurex reads it as the nested repetition '(?:X*)+', which can give
  characters back and match differently from re`.
  `test_message_names_the_nesting_and_does_not_read_as_a_rejection` compares
  the whole message and checks that "not supported" is absent.
- `spec/docs/api.md:417-420` — the warning reports the caller's file and
  line, also for the module functions and `compile_set`; a pattern served
  from the module cache does not warn again —
  `test_warning_reports_the_caller_of_compile`,
  `test_warning_reports_the_caller_of_module_functions`,
  `test_compile_set_warning_names_the_caller_of_compile_set`,
  `test_cached_module_compile_does_not_warn_again` (cache-miss build,
  `src/lib.rs:164`). `rurex.compile` has no cache (`src/lib.rs:234`) and
  `compile_set` has none (`src/lib.rs:241`); the text claims neither.
- `spec/docs/api.md:421-424` — `-W error::rurex.PossessiveQuantifierWarning`
  works only when `rurex` is importable at start — probe from a directory
  outside the repository: the option printed `Invalid -W option ignored:
  invalid module name: 'rurex'` and `compile('a*+')` only warned; with the
  site-packages directory on `PYTHONPATH` it raises
  (`test_dash_w_error_raises_from_the_command_line`, run on all four
  interpreters).
- `spec/docs/api.md:424-428` — under `VERBOSE`, `a* +` and `a* ?` raise
  `multiple repeat` and `a *+` warns — probe on 3.14: `a* +`, `a* ?` and
  `a*  # note\n +` raise with 0 warnings; `a *+` and `a  # note\n *+` warn
  once (positions 2 and 11)
  (`test_verbose_warns_and_skips_whitespace_and_comments_elsewhere`,
  `test_scoped_verbose_decides_whether_a_modifier_warns`; the raising half
  is `test_verbose_space_before_a_modifier_is_a_second_repeat` in
  `tests/test_stacked_quantifiers.py`, ADR-0040).
- `spec/docs/index.md:188-191` — ADR-0041 catalog entry: still compiles as
  nested repetition, a warning per modifier once the pattern compiled, in
  `compile` and `compile_set` —
  `test_compile_result_is_nested_repetition`,
  `test_compile_set_result_is_nested_repetition`; the warnings come after
  the build (`src/regex.rs:Regex::build`, `src/regexset.rs:build`).
- `spec/docs/adr/0041-possessive-quantifier-warning.md:8-16` — `re` 3.11+
  reads `*+`, `++`, `?+`, `{m,n}+` as possessive, the engine as nested
  repetition — probe: `re.search("a*+a", "aa")` is `None`,
  `rurex.search("a*+a", "aa")` is `<Match span=(0, 2)>`.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:12-13` — "Until now
  `api.md` documented the divergence" — `git show upstream/main:spec/docs/api.md`
  line 400 has the `a*+` bullet saying it compiles as nested repetition
  with unsupported possessive semantics.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:14-15` — many
  possessive patterns give the same results (`a++` alone) — probe:
  `re.finditer` and `rurex.finditer` gave the same spans for `a++` and
  `a*+` over all 63 strings of length 0 to 5 over `{a, b}`; `a?+` differed
  on 31, so the claim holds for the example it names.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:15-16` — atomic
  groups are already rejected with `PatternError` — `rurex.compile("(?>a)")`
  raised `PatternError: unknown extension ?> at position 1`.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:20-30` — one
  warning per modifier, naming the operator, its position (character
  index for `str`, byte offset for `bytes`), the nested form and that
  rurex has no possessive semantics, plus the pattern's index for
  `compile_set` and none for `compile`, for every possessive modifier —
  probe with `compile`: `é(?a:x)y{1,2}+` gives `str` 8, `bytes` 9;
  `☃(?i:x)☃*+` gives `str` 8, `bytes` 12; each position is the index of the
  quantifier's first character in the pattern as written. For
  `compile_set` see the `api.md:409-416` and `:43-46` entries.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:32-42` —
  `check_repeats` returns the modifiers; escaped and class-internal `+`
  and the lazy `?` are never reported; the braced escape and the counted
  quantifier of ADR-0040 make no false warning; a `{` without its `}`
  of digits is text; `{,3}+` is possessive but the engine rejects `{,3}` —
  `src/flags.rs:check_repeats`; 0 warnings for the patterns of
  `test_no_warning_without_a_possessive_modifier`,
  `test_braced_escape_is_not_a_quantifier` and
  `test_counted_quantifier_ends_at_its_first_brace`;
  `test_counted_quantifier_still_warns_before_its_modifier`; the Rust tests
  `a_modifier_after_a_counted_quantifier_without_a_minimum_is_possessive`
  and `an_unterminated_brace_is_text_and_makes_no_possessive_modifier`
  (both fail on the parent commit's scan: it returned no possessive for
  `a{,3}+` and `{2,3+` for `a{2,3+`); probe: `a{,3}+` raises the engine's
  `repetition quantifier expects a valid decimal at position 2` and warns
  nothing.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:43-46` —
  `compile_set` warns for each modifier once the set compiled, and a
  rejected set warns for none; the position is in each pattern as written
  — `src/regexset.rs:build` collects `(index, modifiers)` in the scan loop
  and calls `warn_possessive` after the engine build and the held-error
  check; probe: `compile_set(["a*+", "b**"])` raised `multiple repeat` and
  `compile_set(["a*+", "("])` raised `missing )`, each with 0 warnings
  (`test_compile_set_error_does_not_warn_for_the_possessive_modifiers_before_it`,
  `test_compile_set_rejected_by_the_engine_warns_for_no_pattern`, 4 cases;
  `test_compile_set_stacked_quantifier_error_warns_nothing`, 6 cases). A
  leading inline `(?x)` reaches the set's scan: `(?x)a # *+ note\n b`
  raises no warning (`test_compile_set_leading_inline_verbose_is_read_like_re`;
  `(?x)a *+` warns once).
- `spec/docs/adr/0041-possessive-quantifier-warning.md:47-51` — warnings
  come after the pattern compiled, so a rejected pattern raises its own
  error; stacklevel 1 names the caller — `src/regex.rs:Regex::build` calls
  `warn_possessive` after the engine build and its `Err` return;
  `src/regex.rs:warn_possessive` calls `PyErr::warn(..., 1)`;
  `test_errors_do_not_change_and_do_not_warn` (`a*+(`, `a**+`, `a*+*`,
  `(?>a)`).
- `spec/docs/adr/0041-possessive-quantifier-warning.md:52-53` — module
  functions emit from the cache-miss compile only — as `api.md:417-420`.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:54-61` — under an
  error filter `compile` raises; a failed build is not cached, so each
  module call raises again; `-W` needs `rurex` importable at start —
  `test_warning_as_error_propagates_and_does_not_poison_the_cache`; `-W` as
  `api.md:421-424`. The pytest `filterwarnings` half is not verified: no
  test sets an error filter with it (`tests/test_error_parity.py` and
  `tests/test_stacked_quantifiers.py` use a `filterwarnings` mark to
  ignore the warning, which is not the claim).
- `spec/docs/adr/0041-possessive-quantifier-warning.md:62-66` — under an
  error filter the engine build cost comes before the raise —
  `src/regex.rs:Regex::build` calls `warn_possessive` after
  `Engine::new` and after `Regex` fields are prepared, and the same order
  holds in `src/regexset.rs:build`. Not measured; the sentence claims an
  order, not a size. The "Raising first would report a pattern the engine
  then rejects" reasoning is the pre-existing decision of the previous
  bullet, `test_errors_do_not_change_and_do_not_warn`.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:67-70` — a modifier
  is read only right after its quantifier; `a *+` and `a  # note\n *+`
  warn, `a* +`, `a* ?` and `a*  # note\n +` raise and never warn — as the
  `api.md:424-428` line.
- `spec/docs/adr/0041-possessive-quantifier-warning.md:71-79` — the warning
  position is in the pattern as written; `inline_adjust` strips leading
  flag groups and verbose space and lengthens `(?a:`; a bare `(` ends the
  leading state, so nothing after it is stripped; `Shifts` and
  `original_offset` map back; the `multiple repeat` position of `compile`
  stays in the adjusted text — probe: `compile("(?i)a*+")` warns at 5 and
  `compile("(?i)a**")` says `multiple repeat at position 2` (the second `*`
  is at 6); `compile("( a*+)", VERBOSE)` warns at position 3 and
  `compile("(?x)( a*+)")` at 7, both the index in the text as written;
  `src/flags.rs:inline_adjust`, `original_offset`;
  `test_position_is_in_the_pattern_as_written` (16 patterns, `str` and
  `bytes`, including `( a*+)` under `VERBOSE`).
- `spec/docs/adr/0041-possessive-quantifier-warning.md:81-92` —
  alternatives — `a++` as lines 14-15; "grep your codebase for `*+`, `++`,
  `?+`" is in the pre-change README (`git show upstream/main:README.md`, line
  43); the "analysis is not complete" and "plain `UserWarning`" points are
  design judgements with no test, not verified.
- `spec/docs/adr/0040-stacked-quantifier-scan.md:11` — the context names
  `check_repeats` in `src/flags.rs` — `rg multiple_repeat src` finds
  nothing at this commit, and `rg check_repeats src` finds the definition,
  its test helper and `src/regex.rs:scan_repeats`.
- `spec/docs/api.md:409-412` — `(ADR-0002)` no longer cited for the
  possessive divergence — `rg -ic possessive spec/docs/adr/0002-mirror-python-re-api.md`
  gives 0.

### Doc claims to resolve

- [acted] The README, `api.md` and the ADR said the warning applies to
  "each" and "every" possessive modifier while `compile_set` did not warn:
  `compile_set` now warns (`src/regexset.rs:build`), and the three
  documents say so.
- [acted] `api.md` cited ADR-0002 for the possessive divergence, which
  ADR-0002 does not mention: the citation is dropped and ADR-0041 says
  `api.md` documented it.
- [acted] ADR-0040 named `multiple_repeat` after the rename to
  `check_repeats`; the context now names the current function.

### Spec/ADR amendments

- [acted] The `multiple repeat` position of `compile` still reports the
  adjusted text (see the same item in the ADR-0040 report), so it differs
  from `compile_set` after a leading `(?i)` or `(?x)`: `(?x)a* +` says
  position 3 in `compile` and 7 in `re` and `compile_set`. `Shifts` and
  `original_offset` hold the mapping; applying it to that error is the
  follow-up.
  (Fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding: `scan_repeats` maps the
  error offset through `original_offset`.)
