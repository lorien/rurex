## Report on task: `\s` and `\S` match U+001C-U+001F like `re`

### Task (archived from .scratch/issues/12-whitespace-information-separators.md)

**What to build:** In a Unicode `str` pattern, `re` gives `\s` the same meaning as `str.isspace()`. That set contains the information separators U+001C–U+001F. The engine's `\s` is the Unicode `White_Space` property, which does not contain them. Thus `re.compile(r"\s").fullmatch("\x1c")` matches, but rurex returns `None`. `\S`, `[\s]` and `[^\s]` disagree with `re` in the same way. These 4 code points are the only difference. `bytes` patterns and the `ASCII` flag already agree with `re`. Make rurex agree with `re` for all of these forms. rurex validates patterns today but does not rewrite them, so this ticket adds the first pattern-rewrite step.

**Blocked by:** None.

**Status:** done

- [x] AC1: For each code point from U+001C to U+001F, `\s` and `[\s]` match, and `\S` and `[^\s]` do not match, in a Unicode `str` pattern. This is the same as `re`.
- [x] AC2: These forms agree with `re`: `\s` and `\S` inside a larger class (for example `[a\s]` and `[^a\s]`), with `IGNORECASE`, and inside a scoped flag group.
- [x] AC3: For all code points, `\s`, `\S`, `[\s]` and `[^\s]` in a `str` pattern agree with `re`.
- [x] AC4: `bytes` patterns and `str` patterns with `ASCII` do not change: U+001C–U+001F and the bytes 0x1C–0x1F do not match `\s`, the same as `re`.
- [x] AC5: A literal escaped backslash before `s` (`\\s`) does not change, and an error in a pattern still gives the same message and position as before.

### Done

- `src/flags.rs`: `information_separators(text, unicode, verbose)` rewrites
  `\s` to `[\s\x1C-\x1F]` and `\S` to `[^\s\x1C-\x1F]` in a `str` pattern,
  where Unicode matching is on. It tracks the setting through scoped flag
  groups (`(?u:`, `(?-u:`, `(?x:`, `(?flags)`) with a stack, skips escapes,
  class bodies and verbose comments, and leaves a class escape that is a
  range endpoint (`[\s-a]`) unchanged. Under verbose mode it skips
  whitespace and `#` comments inside a class the way the engine's parser
  does (`bump_space`/`peek_space`), including before and after a range
  `-`, so `[\s -a]` and `[A - \s]` stay errors. Five Rust unit tests.
- `src/regex.rs`: `Regex::build` rewrites after all checks, builds the
  engine from the rewritten text, and validates the text from before the
  rewrite when the engine rejects the pattern, so error messages and
  positions are unchanged. `Regex.src` holds the rewritten text, so the
  prefilter, the empty-match test and the retry engine agree with the
  engine; `Pattern.pattern` is the original.
- `src/regexset.rs`: the same rewrite on the text handed to the engine,
  after per-pattern validation of the original.
- `tests/test_whitespace_separators.py` (233 tests, `re` as oracle). On 3.10
  `\s*+*` and `\s(?x) a` are compared with their `\w` twin, because `re` 3.10
  reads them differently from 3.11 and later and from rurex.
- Docs: ADR-0038, `index.md`, `architecture.md`, `api.md`.
- Review follow-up (comments and prose only): the doc comment of
  `inline_adjust` and the comment at its `(?a:` rewrite said that positions
  are preserved and that `(?a:` keeps its length; they now say that every
  leading global group is removed and that `(?a:` grows by one byte, so an
  error position after either is wrong. ADR-0038 and the doc comment of
  `information_separators` say that the scan reads any `(?-u:` group as
  non-Unicode, because it cannot tell one that `inline_adjust` wrote for
  `(?a:` from one the user wrote. The ADR gives Unicode 16.0 as the version
  of its claim about the four code points.

### Evidence per acceptance criterion

- AC1: `test_separator_is_whitespace` (4 code points x `\s`, `[\s]`, `\S`,
  `[^\s]`, `[\S]`, `[^\S]`); the 24 cases failed before the change.
- AC2: `test_forms_agree_with_re` (35 patterns x 3 flag sets: larger
  classes, leading `]` and `-`, trailing `-`, escaped backslashes, non-ASCII
  neighbours, verbose comments with `(` and `[`), IGNORECASE both as a flag
  and inline, and scoped groups in `test_scoped_flag_groups_agree`
  (`(?u:`, `(?a:`, nesting, with and without the `ASCII` flag).
- AC3: `test_every_code_point_agrees` scans all 1,114,112 code points (lone
  surrogates included) with `\s` and `[\s]` and compares match positions
  with `re`; `test_sampled_code_points_agree` scans a sample (Latin-1, every
  whitespace character and its neighbours, the ends of the surrogates and
  the planes) with all four patterns. The negations are not scanned over all
  of them, because CI tests a debug build where that takes seconds a scan.
- AC4: `test_bytes_patterns_unchanged` (all 256 bytes) and
  `test_ascii_flag_keeps_separators_out_of_whitespace`.
- AC5: `test_error_message_and_position_unchanged` (22 patterns with an
  `\s` before the error, a class-range error, and non-ASCII text: message,
  `pos`, `lineno`, `colno`, `pattern` equal to `re`'s); passing before and
  after. Validating the rewritten text instead made 10 of them fail.
  `test_pattern_attribute_is_the_original` covers `Pattern.pattern`.
  `test_verbose_class_range_with_a_class_escape_stays_an_error` (8 verbose
  patterns, including `#` comments and newlines around the `-`) checks the
  message and position against the unrewritten twin (`\w` for `\s`) and
  that `compile`, `compile_set` and inline `(?x)` all raise; it failed before
  the review fix because they compiled. `test_verbose_classes_still_get_the_separators`
  covers the valid verbose forms.
  `\\s`, `\\\s` and `[\\s]` are in the agreement list.
- Speed: `\s+`, `\S+` over 1 MB with `findall` take the same time as the
  hand-written class (6.8 ms against 6.7 ms) on a development laptop.

### Docs checked

Each claim was re-read at e6e8940 (the commit that owns this report) and
its tests were run on a `--features counters` build of it
(`RUREX_REQUIRE_COUNTERS=1 pytest -q tests/test_whitespace_separators.py
tests/test_check_docs.py`: 273 passed; `cargo test --lib`: 91 passed).
Interpreter: free-threaded 3.14.2. Line numbers are those of e6e8940.

- `spec/docs/adr/0038-information-separators-in-whitespace.md:6` (Context)
  — in a Unicode `str` pattern `re`'s `\s` is `str.isspace()`, U+001C-U+001F
  are the only code points the engine's `\s` lacks, `[\s]`, `\S` and
  `[^\s]` disagreed in the same way, and `bytes` patterns and `ASCII`
  already agree — `test_separator_is_whitespace` (24 cases that failed
  before the change); `test_every_code_point_agrees` (all 1,114,112 code
  points, `\s` and `[\s]`, against `re`: equal after the rewrite, which adds
  those four and nothing else) and `test_sampled_code_points_agree` (the four
  patterns over a sample); `test_bytes_patterns_unchanged` (256 bytes)
  and `test_ascii_flag_keeps_separators_out_of_whitespace`. "the same call
  returned `None`" was not re-run on the base.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:18` (Context,
  last sentence) — was NOT TRUE as written, now corrected. "folding leading global flags and
  renaming `(?a:` to `(?-u:`, both of which keep every offset": the leading
  group is removed and `(?a:` (4 bytes) becomes `(?-u:` (5 bytes), so
  `src/flags.rs:inline_adjust` moves offsets. Run on this commit,
  `compile("(?i)ab(")` reports `pos` 2 where `re` reports 6, and
  `compile("(?a:a)(")` reports 7 where `re` reports 6. The `inline_adjust`
  comment "(same length)" is wrong in the same way. The offset shift predates
  this commit. It came from `200105b`, which strips the leading group, and
  `729da30`, which reports validator positions in the stripped text. The
  ADR now says that both passes move offsets and that the defect is older.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:24` (decision
  1) — `\s` becomes `[\s\x1C-\x1F]` and `\S` becomes `[^\s\x1C-\x1F]`, one
  class item that is right outside a class, inside one and under
  `IGNORECASE`; no per-match cost — `src/flags.rs:push_separator_class` and
  `information_separators`; Rust tests
  `separators_rewrite_outside_and_inside_classes` and
  `separators_leave_other_text_alone`; `test_forms_agree_with_re` and
  `test_inline_ignorecase_and_flag_groups_agree`. Cost: `findall` over a 1 MB
  string takes 7.34 ms for `\s+`, 7.42 ms for `[ \t\n\r\f\v\x1c-\x1f]+` and
  7.08 ms for `[\s\x1c-\x1f]+` (best of 5 x 3 runs, an ad hoc script in the
  session scratch directory, not committed). That the engine's optimizations
  "see a class with one more range" was not inspected.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:32` (decision
  2) — the rewrite is on only where Unicode matching is on, follows scoped
  groups, and `bytes` patterns are not scanned — `src/flags.rs:
  information_separators` (the `unicode` flag and its stack);
  `src/regex.rs:Regex::build` (`bytes_mode` gives `None`) and
  `src/regexset.rs` (same); `separators_follow_scoped_flags`,
  `test_scoped_flag_groups_agree`, `test_bytes_patterns_unchanged`,
  `test_ascii_flag_keeps_separators_out_of_whitespace`. The verbose-comment
  skipping is covered by `separators_skip_verbose_comments`.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:39` (decision
  3) — the rewrite runs after every check, the validator reads the text from
  before it, `Regex.src` holds the rewritten text, `Pattern.pattern` is the
  original, `RegexSet` rewrites too — `src/regex.rs:Regex::build` (`text`
  goes to `validate_pattern`, `engine_text` to `Engine::new`, `src` is
  replaced by the rewrite), `Regex::cold` and `anchored` read `self.src`;
  `src/regexset.rs` (validation first, then the rewrite);
  `test_error_message_and_position_unchanged`,
  `test_pattern_attribute_is_the_original`, `test_set_agrees_with_re`. "no
  reported position moves" holds for the rewrite itself only; see the
  `:18` line for the pre-existing shift from `inline_adjust`.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:48` (decision
  4) — `[\s-a]` and `[a-\s]` stay errors; the nested form
  `[[\s\x1C-\x1F]-a]` compiles; in verbose mode the scan skips whitespace and
  `#` comments like the engine's parser — run on this commit: `compile` of
  `[\s-a]` and `[a-\s]` raises "bad character range" in both `re` and
  rurex, and `compile` of `[[\s\x1C-\x1F]-a]` succeeds in both; tests
  `test_verbose_class_range_with_a_class_escape_stays_an_error` and
  `test_verbose_classes_still_get_the_separators`; Rust test
  `verbose_classes_skip_space_and_comments_before_a_range_dash`. That the
  engine itself (not rurex's scan) accepts the nested form was not isolated.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:60`
  (alternatives rejected) — arguments, not measurements: the position map,
  the leading `]` or `-` merge, the whole-pattern rewrite, the per-match
  post-filter and the "document it" option were reasoned from the code and
  the class grammar, not run. The one number in the report, that validating
  the rewritten text made 10 of 22 error cases fail, was not repeated.
- `spec/docs/api.md:74` — `\s` and `\S` follow `str.isspace()`, the compile
  step rewrites them, `Pattern.pattern` returns the text passed, `bytes`
  and `ASCII` mean `[ \t\n\r\f\v]` — same tests as the ADR context and
  decision 3 lines (`test_separator_is_whitespace`,
  `test_pattern_attribute_is_the_original`, `test_bytes_patterns_unchanged`,
  `test_ascii_flag_keeps_separators_out_of_whitespace`).
- `spec/docs/architecture.md:52` — the rewrite was "the only one that
  moves offsets" — NOT TRUE, for the reason on the `:18` line:
  `inline_adjust` also moves offsets. Corrected: a new paragraph before it
  says that both earlier passes change the length of the text and that
  error positions after them differ from `re`. The rest of the paragraph (the engine,
  the prefilter, the empty-match test and the retry engine read the rewritten
  text; the validator and `Pattern.pattern` use the text from before it;
  `RegexSet` rewrites too) is the decision 3 line above and holds.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:10` — as of
  Unicode 16.0, U+001C-U+001F are the only difference between
  `str.isspace()` and the engine's `\s` — a script compared the code points
  that `isspace()` accepts with the `White_Space` list (U+0009-U+000D,
  U+0020, U+0085, U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F,
  U+205F, U+3000) on 3.14.7 (Unicode 16.0) and 3.10 (13.0): the extra
  code points are U+001C-U+001F, and none is missing. The engine side is
  `test_every_code_point_agrees`.
- `spec/docs/adr/0038-information-separators-in-whitespace.md:37-40` — the scan
  turns Unicode matching off for any `(?-u:` group, one `inline_adjust`
  wrote for `(?a:` or one the user wrote — `flags::information_separators`
  reads the group's text only, and the unit test `sep(r"(?-u:\s)\s")`
  leaves the group's `\s` alone.
- `spec/docs/index.md:172` — the ADR-0038 catalog entry matches the ADR's
  decisions (rewrite of `\s`/`\S`, U+001C-U+001F, validation of the
  unrewritten text) — read against the ADR; `python3 tools/check_docs.py`
  reports no `adr` or `links` finding for it.

### Spec/ADR amendments

- [acted] New `spec/docs/adr/0038-information-separators-in-whitespace.md`,
  cataloged in `index.md`; `architecture.md` and `api.md` describe the
  rewrite.

### Future-task notes

- [acted] `\S` and `[^\s]` in an `ASCII` (or `(?a:`) `str` pattern fail to
  compile ("pattern can match invalid UTF-8") although `re` accepts them.
  That predates this task and is not covered here.
  Fixed by ticket 15 (ADR-0039, report-1795793290-ascii-negated-classes.md).
- [open] Under `re.ASCII`, `re` itself answers `(?u:\s)` differently for
  `fullmatch` (matches U+001C) and `finditer` (does not), so the tests
  compare only `fullmatch` there. If CPython fixes that, extend the test.
- [open] The scan treats `[` as starting a Python-style class, like the
  other passes. Engine-only syntax that nests classes in a pattern (for
  example POSIX classes `[[:alpha:]]`) is scanned as Python would read it.
- [acted] The position defect after a leading flag group or a `(?a:` (see
  `architecture.md`) is in the error tests here too. When the defect is
  fixed, extend `ERROR_PATTERNS` in `tests/test_whitespace_separators.py`
  with patterns that put an `\s` and then an error after a leading flag
  group and after a `(?a:`, and compare them with `re`, as
  `test_error_message_and_position_unchanged` does for the others. No
  pattern there has the error after either today.
  (Fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding: the defect is fixed and
  `ERROR_PATTERNS` holds the two cases, compared with `re`.)

### Tooling/process

- A bare `python3` heredoc triggers the uv hook, which reinstalls an old
  rurex over `make build`; use `.venv/bin/python` and rebuild before the
  final run (the same note as in the previous report).
