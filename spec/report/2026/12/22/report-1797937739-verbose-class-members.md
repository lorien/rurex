## Report on task: read whitespace and `#` inside a class as members under VERBOSE

### Done

- Under `VERBOSE`, `re` reads whitespace and `#` inside a class as
  members. The engine skips them there (and starts a comment at `#`), so
  `[a ]` lost its space, `[a#]` and `[a #b]` were unterminated classes,
  `[ ^a]` was negated, and `[\s -a]`, `[A - \s]` were range errors.
- `flags::spell_verbose_members` (`src/flags.rs`) now spells each such
  member, range endpoints included, as an escape the engine reads as that
  member: `\x20`, `\x23`, and `\u00A0` for the Unicode whitespace the engine
  skips (`char::is_whitespace`, as `regex-syntax`'s `bump_space`). It runs
  for `str` and for `bytes` patterns (ASCII members only), follows scoped
  `(?x:`, `(?-x:` and `(?x)`, and in `compile_set` too. A class that the
  engine reads differently from `re` for another reason (nested `[`, `&&`,
  `--`, `~~`) is left as written, and the scan resumes at the engine's end
  of it (`engine_class_end`).
- `flags::engine_text(text, cfg, bytes_mode)` is the spelling followed, for
  `str`, by the old rewrite (now `rewrite_str`). `parse_class` keeps its
  `verbose` argument: `spell_verbose_members` passes `false`, which is how
  `re` reads a class, and `rewrite_str` passes the mode in effect, which
  changes nothing for a class that was spelled (it holds no whitespace or
  `#` any more) and reads a class that was left as written the way the
  engine does, so that class gets the text it always got (see "Review
  fix" below). The `[ ^` case of `engine_reads_differently` is gone,
  because such a class is spelled. For `bytes`, `Regex::src` now holds the spelled
  text (`Pattern::Bytes`), because `can_match_empty`, the prefilter and the
  retry engine re-parse `src` and must read what the engine read.
- The error path: `regex::validate_pattern` parses the text with the members
  spelled, maps the error's offset back with `flags::original_offset`, and
  builds the message from the text as written. `error::cppythonize_ast` and
  `cppythonize_hir` take the offset instead of the engine's span. A pattern
  rejected for another reason (an unclosed group after `[#]` or `[a #b]`,
  a bad escape after `[ ]`) now gives `re`'s message and position and no
  longer blames the class.
- Not changed: `inline_adjust`, `check_repeats`, `group_name_check` and
  `conditional_check` already read a class as `re` does (no verbose
  skipping inside `[...]`), and the prefilter, empty-match test and retry
  engine parse `src`, which is the engine's text. Capture groups, `flags`
  and `.pattern` are unchanged (tested).
- Tests: new `tests/test_verbose_class_members.py` (1975 cases, `re` as the
  oracle). Red on the old code with the first version of the test file (the
  source reverted with `git apply -R`, `make build-test`):
  `.venv/bin/python -m pytest tests/test_verbose_class_members.py -q` gave
  `1719 failed, 242 passed` (1961 cases then). Green on the change, same
  command, final file: `1975 passed`. Rust: `cargo test` gives `108 passed`; with the change in place
  and the old unit tests unchanged, three failed
  (`ascii_leaves_what_the_engine_accepts`,
  `separators_skip_verbose_comments`,
  `verbose_classes_skip_space_and_comments_before_a_range_dash`), each
  encoding the old reading, and were rewritten.
- Review fix, a regression of the first version. `rewrite_str` read a class
  that `spell_verbose_members` left as written (it holds `[`, `&&`, `--` or
  `~~`) without the engine's verbose skipping, in Unicode mode, so `\s` in
  it was rewritten where it used to be left alone, or the reverse:
  `[\s -c[d]]` compiled where it was an error, and `[ -\s[d]]` stopped
  matching `\x1c`. Red first: the Rust test
  `an_engine_read_class_keeps_the_engines_verbose_reading_in_unicode_mode`
  failed (`cargo test`: `108 passed, 1 failed`), and
  `test_an_engine_read_class_keeps_the_engines_verbose_reading` failed in
  5 of its 14 cases (`.venv/bin/python -m pytest
  tests/test_verbose_class_members.py -q -k engine_read_class`: `5 failed,
  9 passed`). Green after the fix: `cargo test` 109 passed, and the file
  1975 passed.
- One-off differential (not tracked), the commit before this work (a
  `git archive HEAD` build in the scratchpad) against this tree. The
  patterns were `[B]`, `[B]\s` and `[B] [ c ]\S`, with `B` every sequence
  of up to 4 (the first) or 3 (the others) of `[`, `]`, `&&`, `--`, `~~`,
  space, `#`, line feed, `-`, `^`, `\s`, `\S`, `a`, `é`; flags none, `A`,
  `I`, `A|I` and each with `X`; 378224 compiled patterns on each side, and
  per pattern the compile verdict with the error message and position, the
  flags, `fullmatch` of 19 probe characters (`\x1c`, `\x1f`, space, `#`,
  `[`, `]`, `é`, a no-break space, ...), and the spans of `finditer` over
  two haystacks. Before the fix, 500 of 108596 verbose runs of a pattern
  with an engine-read class (no class after it) differed. After it: 0 of
  those 108596 runs, and 0 of the 189112 runs without `X` (every
  pattern, so nothing changes without `VERBOSE`). The 1452
  verbose runs (463 patterns) that differ all hold a second class with a
  whitespace, `#` or line feed member after the engine-read one
  (`[&&][ ]`: an unterminated class before, `[ ]` read as `re` reads it
  now), the behaviour this change is for. The other 31674 verbose runs
  differ as intended (the spelled members).
- Existing tests that encoded the old behaviour, updated with intent:
  `tests/test_ascii_classes.py` `ENGINE_CLASSES` lost `(?x)[ ^a]` (it is no
  longer an engine-read class); `tests/test_whitespace_separators.py`
  `VERBOSE_RANGES` (`[\s -a]`, `[A - \s]`, ... were asserted to be errors,
  and `re` accepts them) became `VERBOSE_MEMBERS`, compared with `re`, and a
  new `VERBOSE_RANGES` keeps the cases that `re` rejects (`[\s- a]`,
  `[a -\s]`, ...); in `test_verbose_classes_still_get_the_separators` two
  patterns (`[a #c ]\n \s]`, `[ ^ \S ]`) were rewritten to read the way `re`
  reads them. No ledger changed: the rust-regex, divergence and CPython
  suites pass as they were (`make test-conformance`).
- `make check` passes (exit 0): `cargo fmt --check`, `cargo clippy
  --all-targets -- -D warnings` (also with `--features counters`), `cargo
  test` (109 passed), `tools/check_docs.py`, then `make test-all` (17866
  passed, 47 skipped with counters; 77 + 3484 passed in the conformance
  suites; 13101 passed, 4812 skipped on the plain release build).
  `make docs-report BASE=upstream/main` passes.

### Docs checked

- `spec/docs/api.md:417` — a class reads whitespace and `#` as members under
  `VERBOSE`, in `str` and `bytes`, `compile` and `compile_set`; the three
  remaining differences (Unicode whitespace outside a class, a class the
  engine reads differently, a non-ASCII `bytes` class) — read
  `flags::spell_verbose_members` and `flags::engine_text`; ran
  `tests/test_verbose_class_members.py` (table rows, `[ ^a]`, the bytes
  patterns, the sets, the documented difference outside a class) and
  checked the `bytes` claim by hand: `b"[a\xc2\xa0]"` under `re.X` matches
  neither `\xc2` nor `\xa0` in rurex.
- `spec/docs/api.md:414` — a class that starts with `]-` is a range in `re`
  and three members in the engine, with or without `VERBOSE` — ran `re`
  and rurex on `[]-a]` and `[^]-a]` with `^`, `-`, `]` and `_` as
  haystacks (they disagree on `^`, `-`, `_`).
- `spec/docs/api.md:392` — the `ASCII` class limit no longer lists the
  whitespace before a `^` — `(?x)[ ^a]` compiles under `ASCII` (test
  `test_a_leading_space_before_the_caret_is_a_member`).
- `spec/docs/architecture.md:58` — the two rewrites, the class the engine
  reads differently being left as written, and the validator parsing the
  spelled text and mapping the offset back — read `flags::engine_text`,
  `flags::spell_verbose_members`, `regex::validate_pattern`; ran the error
  tests of the new file against `re` (`ERRORS`).
- `spec/docs/testing.md:41` — the new test file, its exhaustive
  comparison, its floors (20797, 1235 and 588 accepted, rejected and
  skipped without a suffix; 1800, 46 and 38 with one), its three-part
  exclusion (a body with `--`, a body that starts with `]-` or `^]-`, the
  body `^` with a suffix) and the pinned answers for engine-read classes —
  ran the counting script from the test module and read `engine_differs`
  and `ENGINE_VERBOSE_READING`.
- `README.md:52` — Unicode whitespace is ignored outside a class only —
  `test_unicode_space_outside_a_class_is_still_ignored_by_the_engine`.
- `spec/docs/overview.md`, `spec/docs/dev.md` — searched `verbose`,
  `VERBOSE`, `(?x`, `engine_text`, `whitespace`; no claim about class
  members.
- `spec/report/2026/12/22/report-1797935113-fullmatch-verbose-comment.md:81`
  — the `[#]b` item is `[acted]`; `rg -n '\[open\]|\[needs-decision\]'
  spec/report/` and a search of the open items for verbose and class
  vocabulary found no other item this change resolves.

### Spec amendments

- None.

### Future-task notes

- [open] A class that starts with `]` and has a `-` right after it
  (`[]-a]`, `[^]-a]`) is a range from `]` in `re` and the three members
  `]`, `-` and `a` in the engine, with or without `VERBOSE`
  (`rurex.fullmatch("[]-a]", "^")` is a miss, `re`'s is a match). It is
  now listed in `api.md`, and the exhaustive comparison in
  `tests/test_verbose_class_members.py` excludes these bodies by an
  explicit rule (`engine_differs`); the engine's reading is not changed.
- [acted] An error that follows a leading global flag group or a `(?a:`
  still has a shifted position (known defect, `architecture.md`); the
  error tests of the new file avoid it by not starting with one. A
  position inside a class after `inline_adjust` stripped a leading comment
  is shifted the same way.
  (Fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding: errors map back
  through the moves of `inline_adjust`.)
- [acted] The message of a bad range inside a verbose class quoted the
  class up to its `]` (`bad character range z- a` for `[z- a]`, where `re`
  says `z- `). The position was not `re`'s either: it pointed at the class
  (`[a -\s]` gave 1, `re` gives 2).
  Resolved: rurex words and positions a bad range as `re` does, within
  limits. A leading flag group, leading verbose text or a `(?a:` still
  shifts the position (the item above). A class that rurex reads
  differently from `re`, or an escape that rurex rejects, can still give
  another error (`report-1798208400-bad-range-parity.md`).
  (The shift is fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding.)

### Tooling/process

- To get a red run with the final test file on the old source, save the
  source diff, revert it with `git apply -R`, rebuild, run the file, and
  apply the diff again; no stash or commit is needed.
