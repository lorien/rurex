## Report on task: Negated classes compile in an `ASCII` `str` pattern like `re`

### Task (archived from .scratch/issues/15-ascii-negated-classes.md)

**What to build:** In a `str` pattern with `ASCII`, or inside `(?a:…)`, every negated class (`\S`, `\W`, `\D`, `[^\s]`, `[^a]`, …) failed with `PatternError: pattern can match invalid UTF-8`, because `ASCII` maps to the engine's `(?-u)`. `re` accepts them: `ASCII` only limits `\w`, `\d`, `\s`, `\b` and case folding. `bytes` patterns do not change.

**Status:** done

- [x] AC1: `\S \W \D [^\s] [^\w] [^\d] [^a] [^a-z]` compile under `ASCII` and in `(?a:…)` and agree with `re` for all code points.
- [x] AC2: `\w \d \s \b \B` and `IGNORECASE` under `ASCII` still agree with `re`, including inside classes and scoped groups.
- [x] AC3: `bytes` patterns do not change.
- [x] AC4: Error messages and positions do not change; `Pattern.pattern` stays the user's text.
- [x] AC5: Fixed ledger entries removed, the skip removed, and the one case that stays unsupported (a class needing Unicode with an unescaped `[`, `&&`, `--`, `~~`, or verbose whitespace before `^`) is documented in `api.md` "Semantic differences from `re`".

### Done

- `src/flags.rs`: `information_separators` became `engine_text(text, cfg)`.
  It keeps the ticket-12 scan (flag stack, verbose mode, class parsing) and
  adds a `Mode {unicode, verbose, icase}`. Where Unicode matching is off it
  rewrites constructs the byte-oriented engine refuses into Unicode islands,
  `(?u-i:…)`: negated classes, classes with `\S \W \D` or a member above
  U+007F, the `\S \W \D` escapes, `.` (as `(?u:.)`) and `\xHH` ≥ 0x80
  outside a class (as `\u00HH`). Inside an island `\w \d \s` are written as
  ASCII sets, and under `IGNORECASE` the other case of each ASCII letter and
  range is added, so folding stays ASCII-only (no K-sign or long-s folding).
  `\b`/`\B` stay native. A class holding an escape the pass does not know,
  a class escape as a range endpoint, or an unterminated class is left
  as written, so what `re` rejects still fails.
- `src/flags.rs` `parse_class`/`item_len`: `\xHH`, `\uHHHH` and `\UHHHHHHHH`
  are one class item. Fixed a ticket-12 panic (verbose mode, a class item
  followed by a multi-byte character: `skip_verbose_space` was given an
  offset inside the character).
- `src/regex.rs`: call site uses `engine_text`; `validate_pattern` parses
  with `.utf8(false)` so the invalid-UTF-8 artifact of a rewritten-away
  construct is never reported. Positions still come from the original text.
- `src/regexset.rs`: builds the set from rewritten text first. On failure it
  finds the first pattern whose engine text does not compile alone for a
  reason other than size and runs `validate_pattern` on its original text; a
  pattern that is only too big is passed over, so a later syntax error is
  not hidden behind it (review fix, below). If each pattern compiles alone,
  or every failure is a size limit, the error carries the engine's message.
  Upfront per-pattern validation is gone (it rejected `[^a]` under `(?-u)`).
- `tests/test_ascii_classes.py` (new, `re` is the oracle): code points, flag
  and scoped, folding, scoped flag groups, boundaries, search/findall,
  group names and references, errors and positions, `RegexSet`, lone
  surrogate haystacks, `bytes` unchanged over all 256 bytes. A scan marks
  matches with one `sub` per module instead of building a `Match` per
  match, once per pattern and flags. CI tests a debug build, about 15
  times slower than release, so a pattern is scanned over a sample, not
  over every code point: Latin-1, each probe and its neighbours, the ends
  of the planes and of the surrogates, and the first and last code point
  of every run that `isalnum`, `isspace`, `isdecimal` and case do not
  split. Three main patterns are also scanned over all code points. On
  Python before 3.14 `re` finds no `\B` in an empty string, so the 3.14
  answer stands in for it there (`tests/rustregex/EXPECTED.md`,
  `word-boundary/nb9`).
- `tests/test_whitespace_separators.py`: skip removed; the ASCII test covers
  `\S`, `[^\s]`, `[\S]`, `[^\S]`, `[a\S]`, `(?i)\S`, `(?a)\S`, `\S+`; new
  regression for the verbose-class panic.
- `tests/cpython/conftest.py` ledger: removed `test_ignore_case_range` and
  `test_ignore_case_set`. Kept four, with corrected reasons: `test_ascii_and_unicode_flag`
  and `test_re_escape_bytes` (a bytes pattern with a raw non-UTF-8 byte;
  pattern text must be UTF-8, by design), `test_scoped_flags` (error-message
  and position parity for malformed inline flags, a follow-up) and
  `test_special_escapes` (`\Z` is spelled `\z` by the engine, by design).
  The ASCII and negated-class lines of all four now pass.
- `tests/rustregex/EXPECTED.md`: three layer-B rows (`i429-2`, `-9`, `-12`).
  Their patterns use engine-only `(?-u:…)` groups with `.`; rurex used to
  reject them by accident (invalid UTF-8), and now compiles them like the
  other i429 rows (existing category, rurex superset).
- Docs: ADR-0039 (new), `index.md`, `architecture.md`, `api.md`.

- Review fixes (second pass):
  - `atom` reads any escaped ASCII character that is not a letter or a
    digit as that character (`[^\ ]`, `(?x)[^\ \#]`, `[\ \S]`, an escaped
    tab or line feed); the island hex-escapes it.
  - `parse_class` records `engine_differs` for a class holding `[`, `&&`,
    `--`, `~~`, or verbose whitespace before `^`. In a non-Unicode region
    the scan copies such a class as written up to the engine's own class
    end (`engine_class_end`, which nests `[` and knows `[:alpha:]`) and
    never emits an island in it, so `[[a].]` keeps its old meaning and
    `[[a]\S]` no longer yields broken engine text. Side effect: a class
    like `[^a&&b]` under `ASCII` that the previous pass compiled with
    `re`'s meaning (literal `&&`) now fails as before ADR-0039, since the
    engine would read the operator. Unicode regions are unchanged.
  - `validate_pattern` parses with the UTF-8 check off, then, for a `str`
    pattern, with it on, so an engine rejection of what stays as written
    gets the positioned error from the user's text that it had before the
    change; the message never shows rewritten text. `RegexSet` uses the
    same function.

- Review fixes (third pass, after the maintainer's review):
  - `RegexSet` reported an earlier pattern's size limit and never reached a
    later pattern's syntax error (the loop in `rejected` stopped at the first
    pattern that failed alone). It now skips a pattern that fails on size and
    stops at the first that fails otherwise, which is what the set did before
    it was built first. ADR-0039 decision 6 says so.
    `test_set_reports_a_syntax_error_behind_a_size_limit` (12 cases: with and
    without `ASCII`, three too-big patterns, the syntax error first and
    last) failed on the six cases with the syntax error last, for the reason
    that the error named the too-big pattern, and passes.
  - The rewrite's trigger is any non-Unicode region of a `str` pattern, not
    `ASCII`: the scan cannot tell a `(?-u:` that `inline_adjust` wrote for
    `(?a:` from one the user wrote. ADR-0039 decision 2, `api.md` and
    `architecture.md` say so, and
    `test_a_written_non_unicode_group_reads_like_a_scoped_ascii_group` (six
    patterns against the `(?a:` twin in `re`) and
    `test_a_written_non_unicode_dot_and_high_escape_are_characters` pin
    `(?-u:.)` and `(?-u:\xFF)`.
  - A comment in `tests/test_ascii_classes.py` says why the `\B` gate is
    local and not `tests/oracle_drift.py`.
  - The compile-time table below.

### Evidence per acceptance criterion

- AC1/AC2: `test_ascii_flag_agrees_on_every_code_point`,
  `test_scoped_ascii_group_agrees_on_every_code_point` (scoped form against
  the equivalent global-flag pattern, because `re`'s `finditer` ignores a
  scoped `(?a:` for start positions), `test_ignorecase_*`, `test_unicode_groups_*`,
  `test_boundaries_in_scoped_groups`. All failed on the old build with the
  invalid-UTF-8 error and pass now. The sweep over every code point
  compares the texts that `sub` returns, not the spans that `finditer`
  yields, so it no longer exercises `finditer` on a large text (`sub` runs
  `substitute`, not `finditer`). `test_search_and_findall_on_text`
  cross-checks spans, `findall`, `sub` and `split` against `re`, but only on
  small texts. That trade buys a scan of 1.1 million code points without a
  `Match` per match. A throwaway differential fuzz of about
  32k ASCII-flag patterns against `re` showed 0 differences; a scoped-group
  fuzz showed only the existing Unicode-mode `İ` plus IGNORECASE differences.
- AC3: `test_bytes_patterns_unchanged`.
- AC4: `test_error_message_and_position` (against rurex without `ASCII`,
  not against `re`; see the Future-task note on positions),
  `test_error_message_and_position_agree_with_re`, `test_set_error_names_the_failing_pattern`,
  `test_set_reports_a_syntax_error_behind_a_size_limit`,
  `test_what_re_rejects_stays_rejected`, `test_pattern_attribute_and_flags_are_the_users`.
- AC5: ledger and skip as above; the remaining unsupported classes are the `api.md` entry.

### Compile-time cost

The review asked for the compile cost of the scan that `flags::engine_text`
adds and of the `RegexSet` change. Release builds without the `counters`
feature, Python 3.14.7 (GIL build), Apple-silicon laptop; "before" is
upstream/main 50bb05e, "after" is this commit's `src/`. Best of 7, each
repeat the mean of enough calls to last 50 ms, microseconds per call, `gc`
off. `rurex.compile` and `rurex.compile_set` never read the module cache,
and `re` is called as `re._compiler.compile`, which is `re.compile` without
its cache. Values are from the third of three runs. In the first two runs
a single-compile row differs between before and after by 3 % at most, except
"no rewrite" in run 2 (92.8 and 100.3 µs, +8 %); the same row differs by 2 %
in run 3. The `compile_set` row with `\s` and `\w` patterns ran 20,096 and
18,699 µs before and 18,562 and 17,919 µs after in runs 1 and 2.

| compile | rurex before | rurex after | change | re |
| --- | ---: | ---: | ---: | ---: |
| literal | 2.7 | 2.8 | +0 % | 6.7 |
| `\s`/`\w`-heavy | 823.4 | 831.2 | +1 % | 28.8 |
| no rewrite | 89.7 | 91.3 | +2 % | 19.3 |
| `ASCII`, `\w` only | 32.2 | 32.3 | +0 % | 25.9 |
| `ASCII`, negated class | n/a | 28.6 | n/a | 22.0 |
| alternation, 200 words | 243.8 | 243.8 | +0 % | 696.9 |
| verbose | 189.1 | 193.8 | +2 % | 92.2 |
| compile_set, 100 patterns | 18,022.2 | 17,935.8 | -0 % | n/a |
| compile_set, 100 patterns, ASCII | 1,929.0 | 1,489.2 | -23 % | n/a |
| compile_set, 100 patterns, no `\s` or `\w` | 2,318.9 | 1,963.9 | -15 % | n/a |

Reading it:

- A single compile costs what it cost, to within the run-to-run spread (the
  same build varies by up to 4 % between runs), including the `\s`/`\w`-heavy pattern, where the scan also rewrites the
  `\s` and `\S`. The `ASCII` pattern with a negated class did not compile
  before, so it has no "before"; it costs about what the `\w`-only `ASCII`
  pattern does.
- `compile_set` is where the change should show, and it does for the sets
  without Unicode classes: 15 % for the plain set and 23 % for the `ASCII`
  set (the upfront parse of every pattern is gone, and an `ASCII` set builds
  cheaply, so the parse was a large share). It does not show for the set of
  `\s` and `\w` patterns (about 18 ms either way, -8 %, -4 % and 0 % in the
  three runs, inside the spread of the before build, 18.0 to 20.1 ms): the
  engine's Unicode `\w` class dominates the build, so the saved parse is
  small next to it.
- A Unicode `\w` or `\s` pattern costs about 30 times what `re` does; that is
  the engine's class compile, as in ADR-0015, and it is the same before.

Commands (`$PY` is the 3.14.7 interpreter that has `maturin`, `$B` a scratch
directory, and the script below is `$B/bench.py`):

```
mkdir -p $B/before/src $B/before/wheel $B/after/wheel
git archive 50bb05e | tar -x -C $B/before/src
(cd $B/before/src && CARGO_TARGET_DIR=$B/before/target \
  $PY -m maturin build --release --interpreter $PY --out $B/before/wheel)
# from the repository root
CARGO_TARGET_DIR=$B/after/target \
  $PY -m maturin build --release --interpreter $PY --out $B/after/wheel
for w in before after; do
  mkdir -p $B/$w/pkg && (cd $B/$w/pkg && unzip -q -o $B/$w/wheel/*.whl)
  PYTHONPATH=$B/$w/pkg $PY $B/bench.py > $B/run-$w.json
done
```

`bench.py`:

```
"""Best-of-7 compile cost of rurex (built from PYTHONPATH) and re."""
import gc
import json
import re
import re._compiler
import sys
import time

import rurex

ASCII = re.ASCII
WORDS = [f"word{i}" for i in range(200)]
VERBOSE = r"""
    (?P<year>\d{4}) -      # year
    (?P<month>\d{2}) -     # month
    (?P<day>\d{2})         # day
    \s+                    # separator
    (?P<time>[0-9:]+)\s*(?:am|pm)?
"""
CASES = [
    ("literal", "hello world", 0),
    ("\\s/\\w-heavy", r"\w+\s+\w+\s*=\s*\w+\s+\S+\s*\w*", 0),
    ("no rewrite", r"(foo|bar)[0-9]{2,4}x+y?", 0),
    ("ASCII, \\w only", r"\w+@\w+\.\w+", ASCII),
    ("ASCII, negated class", r"[^a-z]+\S+\W", ASCII),
    ("alternation, 200 words", "|".join(WORDS), 0),
    ("verbose", VERBOSE, re.VERBOSE),
]
SET = [rf"user{i}@host{i}\.(com|org)\s+\w+[a-z]*" for i in range(100)]
SET_PLAIN = [rf"user{i}@host{i}\.(com|org)[0-9]+" for i in range(100)]


def best(fn, repeats=7):
    n = 1
    while True:
        t = time.perf_counter()
        for _ in range(n):
            fn()
        if time.perf_counter() - t > 0.05:
            break
        n *= 2
    times = []
    for _ in range(repeats):
        t = time.perf_counter()
        for _ in range(n):
            fn()
        times.append((time.perf_counter() - t) / n)
    return min(times)


def try_time(fn):
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        return None
    return best(fn)


gc.disable()
out = {"python": sys.version.split()[0], "rurex": rurex.__file__}
res = {}
for name, pat, fl in CASES:
    res[name] = {
        "rurex": try_time(lambda: rurex.compile(pat, fl)),
        "re": try_time(lambda: re._compiler.compile(pat, fl)),
    }
res["compile_set, 100 patterns"] = {
    "rurex": try_time(lambda: rurex.compile_set(SET, 0)), "re": None}
res["compile_set, 100 patterns, ASCII"] = {
    "rurex": try_time(lambda: rurex.compile_set(SET, ASCII)), "re": None}
res["compile_set, 100 patterns, no \\s or \\w"] = {
    "rurex": try_time(lambda: rurex.compile_set(SET_PLAIN, 0)), "re": None}
out["results"] = res
print(json.dumps(out))
```

### Docs checked

Each claim was re-read at this commit and its tests were run on a
`--features counters` build of it (`RUREX_REQUIRE_COUNTERS=1 pytest -q
tests/test_ascii_classes.py tests/test_whitespace_separators.py
tests/test_check_docs.py`: 1766 passed and 6 skipped, with
`test_the_repository_passes_its_own_rule` failing on the wrap error and
the missing section that this commit fixes; then `tests/test_check_docs.py`
alone: 40 passed; `cargo test --lib`: 98 passed). After the review fixes
(third pass) the same three files give 1785 passed and 6 skipped on a debug
`counters` build with Python 3.14.7 (19 more cases than before), in 12 s,
and `cargo test --lib` 98 passed.
Interpreter: free-threaded 3.14.2. Line numbers are those of this commit.
"Before the change" probes ran on a build of the parent commit (the
ticket-12 commit) made in the session scratch directory; the throwaway
scripts there are not committed.

- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:6`
  (Context) — `ASCII` limits only `\w \d \s \b \B` and case folding;
  `\S \W \D [^a] [^\s] .` match any code point; `\xe9` and `[é]` name a
  character; `ASCII` maps to the engine's `(?-u)`, and before the change
  those constructs failed with "pattern can match invalid UTF-8", or
  "Unicode not allowed here" for a non-ASCII member — on the parent build,
  `compile` with `ASCII` of `[^a]`, `\S`, `\W`, `\D`, `[^\s]`, `.`, `\xe9`,
  `[a\S]` and `(?a:\S)` raises "pattern can match invalid UTF-8" and `[é]`
  raises "Unicode not allowed here"; all of them compile on this commit.
  The `re` side is `test_ascii_flag_agrees_on_every_code_point` and
  `test_ascii_flag_reads_non_ascii_characters_as_what_they_are`;
  `src/flags.rs:translate` maps `ASCII` to Unicode off (Rust test
  `ascii_disables_unicode_for_str`).
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:18`
  (Context, last paragraph) — the ADR-0038 rewrite already follows the
  `ASCII` flag, scoped flag groups and verbose mode — `src/flags.rs:
  engine_text` (the `Mode` stack, `(?x:`, `(?-u:`) at this commit; the
  ADR-0038 lines of report-1795790497 cover that commit's version.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:24`
  (decision 1) — "every pattern that compiles now is untouched" — checked
  as behaviour, not as engine text: 8,118 (pattern, flags) pairs (every
  ordered pair of 25 atoms with the first one unquantified or
  quantified by `+`, `*` or `?`, each atom alone plain and inside `(?a:`,
  and six longer patterns, under `ASCII`, `ASCII|IGNORECASE` and
  `ASCII|MULTILINE|DOTALL`) all compiled on the parent build; `finditer` spans over a mixed text equal
  on this commit for all 8,118 (0 differences). `engine_text` returns
  `None` when it rewrites nothing (`src/flags.rs:engine_text`, the
  `rewrote` flag), and `ascii_leaves_what_the_engine_accepts` covers
  the unrewritten forms.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:27`
  (decision 2) — the constructs rewritten, `\xHH` above 0x7F outside a class
  becomes `\u00HH`, `.` becomes `(?u:.)` and inherits `s`, nested to any
  depth with `(?u:` switching it back on — `src/flags.rs:engine_text`
  (`b'.'` and `b'['` arms), `ascii_escape`, `ascii_island` (`needed`);
  `compile(".", ASCII)` does not match `\n` and `compile(".", ASCII|DOTALL)`
  does, as in `re`; Rust tests `ascii_negations_become_unicode_islands` and
  `ascii_rewrite_follows_scoped_flags`; `test_unicode_groups_inside_ascii_patterns`,
  `test_scoped_ascii_group_agrees_on_every_code_point` (compared with the
  equivalent global-flag pattern, because `re`'s `finditer` ignores a
  scoped `(?a:` for start positions) and `test_ascii_flag_agrees_on_every_code_point`.
  The trigger is "any non-Unicode region of a `str` pattern", not `ASCII`
  alone (review): `engine_text` reads the group's text and not who wrote it,
  so `(?-u:.)` and `(?-u:\xFF)`, which `re` rejects, compile and match any
  code point and U+00FF; on the build of 50bb05e both raise "pattern can
  match invalid UTF-8" and on this commit both compile
  (`test_a_written_non_unicode_dot_and_high_escape_are_characters`;
  `test_a_written_non_unicode_group_reads_like_a_scoped_ascii_group` against
  the `(?a:` twin in `re`).
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:41`
  (decision 3) — inside an island `\w \d \s` are `0-9A-Z_a-z`, `0-9` and
  `\x09-\x0D\x20`, their negations nested negated classes, and every ASCII
  member a letter, a digit or a hex escape — `src/flags.rs:ASCII_WORD`,
  `ASCII_DIGIT`, `ASCII_SPACE`, `ascii_island`, `push_member`;
  `test_ascii_meaning_of_classes_and_boundaries` and
  `test_ascii_flag_agrees_on_every_code_point`.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:45`
  (decision 4) — the engine's Unicode folding folds `k` with U+212A, `s`
  with U+017F and non-ASCII letters with their other case; `re` folds none
  of them under `ASCII`; the island turns `i` off and adds the other case
  of ASCII letters and ranges (`[Z-b]` gains `A-B` and `z`) — a Unicode-mode
  `compile("(?i)k")` matches U+212A, `(?i)s` matches U+017F, `(?i)é` matches
  `É`, and none of them match with `ASCII|IGNORECASE` in rurex or `re`;
  `[Z-b]`, `[^Z-b]`, `[Z-b\W]`, `[é]`, `k` and `[^k]` with
  `ASCII|IGNORECASE` give the same `finditer` starts as `re` over all
  1,112,064 non-surrogate code points; `src/flags.rs:push_other_case`;
  `test_ignorecase_folds_only_ascii_letters`, `test_ignorecase_in_scoped_groups`
  and Rust `ascii_folding_adds_the_other_case_in_islands_only`. "That is
  `re`'s own rule: a character matches if its ASCII lowercase is in the
  set's lowercase" was not checked against CPython's `_sre` source here.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:53`
  (decision 5) — a class the pass cannot read stays as written: `[\w-a]`,
  `[\p{L}]`, `[\b]`, an octal escape and an unterminated class are left to
  the engine, and the rewrite never makes a pattern that `re` rejects
  compile — with `ASCII`: `[\w-a]` raises "bad character range" and `[a`
  "unterminated character set" as in `re`; `[\p{L}]` and `[^\p{L}]` raise
  "Unicode not allowed here" where `re` says "bad escape \p" (both reject);
  `[\b]` and `[^\b]` raise "invalid escape sequence found in character
  class" although `re` accepts `[\b]` (backspace), and so does rurex
  without `ASCII`: a divergence that predates this commit and that no
  document lists; `[\101]` raises "backreferences are not supported" where
  `re` accepts it. "never" rests on the sampled patterns of
  `test_what_re_rejects_stays_rejected`, not on an enumeration. The
  engine-class sentence is the `api.md:363` line below
  (`test_engine_classes_fail_as_written`,
  `test_set_with_an_engine_class_fails_as_written`,
  `test_dot_in_an_engine_class_stays_a_member`, Rust
  `the_engine_class_end_follows_the_engine`).
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:66`
  (decision 6) — the validator parses with the UTF-8 check off, then on for
  a `str` pattern; the message never shows rewritten text; a size-limit
  error is reported as the engine words it; `RegexSet` builds first and
  validates the first pattern that does not compile alone for a reason other
  than size, so a later syntax error beats an earlier size limit, and the
  error is the engine's own when every failure is size or each compiles
  alone —
  `src/regex.rs:validate_pattern` (`checks` is `[false, true]`, only `false`
  for `bytes`), `Regex::build` (`validate_pattern` only when
  `!e.size_limit`), `src/regexset.rs` (the `rejected` closure);
  `compile("(?:[^a]{1000}){1000}", ASCII)` and `compile_set` of it raise
  "Compiled regex exceeds size limit of 10485760 bytes." with `pos` `None`;
  `test_error_message_and_position`,
  `test_error_message_and_position_agree_with_re`,
  `test_set_error_names_the_failing_pattern`,
  `test_size_limit_error_is_the_engines`,
  `test_set_size_limit_error_is_the_engines`,
  `test_set_reports_a_syntax_error_behind_a_size_limit` (before the fix, a
  too-big pattern before `[z-a]` gave the size-limit error). "`RegexSet` used to validate
  every pattern before building" — the parent's `src/regexset.rs` loop over
  `validate_pattern`. Error positions after a scoped `(?a:` are one byte
  off, which the `[open]` note below records and which this ADR does not
  claim away.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:83`
  (decision 7) — a hex escape is one class item (`[\x41-\s]` is a range
  with a class-escape endpoint) and the same change fixes a panic in the
  ADR-0038 scan under verbose mode — `src/flags.rs:hex_escape` and
  `item_len`; `compile("[\x41-\s]", ASCII)` raises "bad character range"
  in `re` and rurex (the texts and positions differ: `re` `\x-\s` at 3,
  rurex `\x41-\s` at 1; the ADR does not claim parity); on the parent
  build, `compile("[a\u212a\s]", VERBOSE)` panics ("start byte index 3 is
  not a char boundary") and `[\sa\u00e9]` and `[a\u212a\u00e9-\u00ff\s]` panic
  likewise; on this commit all three compile and match;
  `test_verbose_class_followed_by_a_non_ascii_character` in
  `tests/test_whitespace_separators.py`.
- `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md:91`
  (alternatives rejected) — arguments, not measurements, except the last
  bullet's "no per-match cost": `findall` over 1 MB, best of 5 x 3 runs:
  `\S+` 9.79 ms with `ASCII` and 8.47 ms without, `[^a]+` 4.87 ms and
  4.88 ms, `\w+` 8.85 ms with `ASCII`. That is the island's engine class
  doing the work, not a per-match step added by the binding; `\S+` is about
  15 % slower than the Unicode-mode run. The other three alternatives
  (rewrite everything to ASCII classes, UTF-8 checking off, post-filter)
  were reasoned from the code, not run.
- `spec/docs/api.md:80` — `ASCII` and a scoped `(?a:` limit `\w \d \s \b \B`
  and case folding to ASCII and nothing else; `\S \W \D`, `[^a]`, `.` and
  non-ASCII characters or `\xe9` escapes match any code point;
  `IGNORECASE` folds only ASCII letters, not `K` with U+212A nor `é` with
  `É`, in any non-Unicode region of a `str` pattern, which includes an
  engine `(?-u:` that `re` rejects (`(?-u:.)` matches any code point,
  `(?-u:\xFF)` U+00FF) — probes on this commit equal `re`: `\w` with `ASCII` does not match
  `é`, `\W` does, `\xe9` does; `k` with `ASCII|IGNORECASE` does not match
  U+212A and `é` does not match `É`; tests
  `test_ascii_meaning_of_classes_and_boundaries`,
  `test_ignorecase_folds_only_ascii_letters`,
  `test_ignorecase_in_scoped_groups`,
  `test_ascii_flag_reads_non_ascii_characters_as_what_they_are`,
  `test_a_written_non_unicode_dot_and_high_escape_are_characters`. For the
  scoped form the oracle is the global-flag twin, see decision 2 above.
- `spec/docs/api.md:363` — under `ASCII` (or `(?a:`) a class that needs
  Unicode matching and holds an unescaped `[`, `&&`, `--` or `~~`, or, with
  `VERBOSE`, whitespace before its `^`, fails to compile although `re`
  accepts it; the escaped forms compile; without `ASCII` such a class
  compiles with the engine's meaning — `compile` with `ASCII` of `[^a&&b]`,
  `[^+--]`, `[a[^b]]` and, with `VERBOSE`, `[ ^a]` raises `PatternError`
  while `re` accepts all four; `[^a\&&b]`, `[^+\-\-]` and `[a\[^b]]` compile;
  the four compile without `ASCII`; `test_engine_classes_fail_as_written`.
  This commit also re-wrapped the bullet's first line (it was 104 columns
  and failed `tools/check_docs.py` wrap).
- `spec/docs/architecture.md:52` — the earlier passes move offsets (the
  parent commit corrected the claim that the rewrite is the only one):
  `src/flags.rs:inline_adjust` also moves
  offsets (see the `:18` line of the ADR-0038 entry in
  report-1795790497: `compile("(?a:a)(")` reports `pos` 7 where `re`
  reports 6, and a leading `(?i)` shifts it by 4); and the paragraph's
  "reported positions use the text from before the rewrite" holds for the
  rewrite only. The other claims in `:52-72`
  (`(?a:` becomes `(?-u:`, and so does any `(?-u:` the pattern holds, as
  `(?-u:` is the non-Unicode region; the islands are negated classes, `\S \W \D`,
  `.` and classes with a member above U+007F; ASCII-only folding is spelled
  out; the scan follows scoped groups and verbose mode; the two-pass
  validator; `RegexSet` builds first and validates the first pattern that
  fails alone) are the ADR-0039 lines above.
- `spec/docs/index.md:176` — the ADR-0039 catalog entry (negated classes,
  `\S \W \D`, `.` and non-ASCII members become Unicode islands with
  ASCII-only folding; the validator no longer reports invalid UTF-8) matches
  the ADR's decisions 2, 4 and 6 — read against the ADR;
  `python3 tools/check_docs.py` reports no `adr` or `links` finding.

- `spec/docs/api.md:372` — "This limit is intentional": `re` reads `[`,
  `&&`, `--` and `~~` in a class as literals, so a pattern from `re` that
  compiled with the engine's meaning would match different text without an
  error, and the compile error makes the user check the pattern — checked
  for the rejected classes only: without `ASCII`, `fullmatch` of `[^a&&b]`
  on `&`, `[a[^b]]` on `c` and `[^+--]` on `-` gives `False` in `re` and
  `True` in rurex (the engine's meaning), so those patterns do differ
  silently where they compile; `[^+--]` on `a` agrees. That the limit is a
  deliberate design choice, not only a consequence of what the engine
  accepts, is the author's statement and was not verified. The same silent
  difference also exists where the bullet does not apply: `[a&&b]` and
  `[a[b]]` (no negation, no non-ASCII member) compile with the engine's
  meaning with `ASCII` and without it (`fullmatch` on `a`: `re` `True` and
  `False`, rurex `False` and `True`), and no document lists it
  (`rg -n '&&|set operator|nested class' spec/docs` finds, apart from shell
  commands that contain `&&`, only the `api.md` bullet above and the two
  ADRs). The bullet's reason therefore explains
  the rejection but not why the other classes are accepted.

### Spec/ADR amendments

- [acted] New `spec/docs/adr/0039-ascii-str-patterns-use-unicode-islands.md`,
  cataloged in `index.md`; `architecture.md` (rewrite paragraph) and
  `api.md` (ASCII semantics paragraph) updated. The `[open]` item in
  `report-1795790497-whitespace-information-separators.md` is marked `[acted]`.

### Future-task notes

- [open] `(?ia:` and `(?ai:` (scoped groups with `a` and another flag) are
  "unknown extension"; only a lone `(?a:` is handled. That predates this task.
- [acted] The `inline_adjust` docstring said `(?a:` becomes `(?-u:` with the
  "same length". Its doc comment and the comment at the rewrite now say it
  is one byte longer and that every leading global group is removed
  (corrected in the ticket-12 commit, which owns them).
- [acted] Positions in an error after a leading flag group or a `(?a:` are
  wrong: the validator reads the text after `inline_adjust` (a leading
  `(?i)` moves them 4 back, each `(?a:` 1 forward; `architecture.md`). The
  fix must extend `ERROR_PATTERNS` in `tests/test_ascii_classes.py` and in
  `tests/test_whitespace_separators.py` with patterns that have an error
  after a leading flag group and after a `(?a:`, compared with `re`.
  `test_error_message_and_position` here compares rurex with `ASCII` to
  rurex without it, so it shares the defect and cannot show it; the
  comparison with `re` is `test_error_message_and_position_agree_with_re`,
  which covers a subset.
  (Fixed in 2026/12/25
  report-1798192892-error-positions-after-flag-folding: positions map back to the pattern
  as written, and both `ERROR_PATTERNS` lists hold the new cases.)
- [open] `\p{L}` in an `ASCII` `str` pattern still fails (the engine's
  Unicode property needs Unicode mode, and `re` has no such escape, so
  the rewrite leaves it alone). A user-written `(?-u:` is accepted, an
  existing superset; its non-Unicode region gets the same rewrite as
  `(?a:` (ADR-0039 decision 2).
- [open] Octal escapes and `\x{…}` forms are not interpreted by the scan;
  a class containing one is left as written.

### Tooling/process

- A bare `python3` heredoc triggers the uv hook, which reinstalls an old
  rurex over `make build-release`; scripts must use `.venv/bin/python`
  (same note as in report-1795790497).
- The full `tests/` run takes about 12 s on a release build with counters.
  `tests/test_ascii_classes.py` and `tests/test_whitespace_separators.py`
  take 12 s together on a debug counters build, which is what CI builds
  (`maturin develop --features counters`); they took 2 minutes 20 s
  before the sample.
