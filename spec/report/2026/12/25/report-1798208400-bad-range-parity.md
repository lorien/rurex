## Report on task: give a bad character range `re`'s message and position

### Done

- `bad character range` quoted the class from its `[` to its `]` and
  pointed there. `re` quotes the two ends of the one bad range, and points
  at the end of the range less the length of that quote: `[xz-a]` is `z-a`
  at 2, and `[b-\x20]` is `b-\x` at 3.
- `flags::bad_range` (`src/flags.rs`) reads the class again as `re` does
  and returns the two ends of its first bad range.
  `error::bad_character_range` words and positions the error from them.
  It follows `re` in these cases too:
  - the first bad range need not be the one the engine stopped at:
    `[]-Az-a]` is `]-A` at 1, and `[\<-zz-a]` is `z-a` at 5;
  - a `bytes` pattern is read byte by byte, so `[é-a]` in UTF-8 is
    `\xa9-a`;
  - a backslash that ends the pattern right after the range is `bad escape
    (end of pattern)`;
  - where `re` reports no bad range (it accepts `[\b-z]`, and it rejects
    `\A` in `[\A-z]` first), rurex keeps the engine's wording.
- The walk that finds classes is now `flags::classes`, used by
  `spell_verbose_members` and `bad_range`.
- `api.md`: the `]-` item now names only `[]-a]` and `[^]-a]`. `[]-a ]`
  has four members in the engine.
- Tests in `tests/test_verbose_class_members.py` compare message, position,
  line and column with `re`. The final file on the old source gave
  `199 failed, 2021 passed`. On the change it gives `2220 passed`.
- CI fix: Python 3.10 `re` quotes a non-ASCII byte raw, so there the `bytes`
  test escapes `re`'s message first. 14 rows failed on 3.10 without this.
- Review fixes. The first version returned the range the engine stopped
  at, and read a `bytes` class by characters. New rows failed on it first:
  17 for the first bad range, then 4 for `[z-é-ab-a]` and `[]-é-.b-a]` in
  `bytes`. A row that `re` accepted, `(?x:[z -a])`, passed through an
  `else` branch; the branch is gone. Then 2 rows failed: an escape past
  U+10FFFF, `[\<-z\U00110000-a]`, was quoted in a bad range where `re`
  rejects the escape.
- One-off comparison with `re` (not tracked): 877848 generated `str` and
  `bytes` patterns, 370230 of them a bad range in `re`, some with two
  ranges in one class.
  - No pattern gave a bad range on both sides with a different message or
    position, and rurex gave none where `re` accepts the pattern.
  - Where `re` has a bad range and rurex can differ, the cause is one of
    these: the engine reads the class differently (a nested `[`, a set
    operator, `]-`, non-ASCII space in a verbose `bytes` class), or the
    pattern holds an escape that rurex rejects or reads differently
    (octal, `\b`, `\N`, an escaped non-ASCII character, `\<`, `\>`).
  - The patterns held no leading flag group and no leading verbose text,
    which shift positions (a known defect).
    (Fixed in 2026/12/25
    report-1798192892-error-positions-after-flag-folding.)
- `make check` passes: `cargo test` 109 passed; `make test-all` 18111
  passed, 47 skipped with counters; 77 and 3484 passed in the conformance
  suites; 13346 passed, 4812 skipped on the release build.
  `make docs-report BASE=upstream/main` passes.

### Docs checked

- `spec/docs/api.md:414` — `[]-a]` and `[^]-a]` differ from `re` — ran `re`
  and rurex on them, with and without `VERBOSE`, on `]`, `-`, `a`, space,
  `^` and `_`; the same run showed four members for `[]-a ]`.
- `spec/docs/api.md:321` and `:346` — error messages and positions follow
  `re` — `tests/test_verbose_class_members.py`
  (`test_a_bad_range_has_the_message_and_position_of_re` and the `bytes`
  and set tests) and `tests/test_error_parity.py`, in `make test-all`.
- `spec/docs/architecture.md:96` — a bad range is read again through
  `flags::classes` — read `flags::bad_range`,
  `flags::spell_verbose_members` and `error::bad_character_range`.
- `spec/docs/architecture.md:68` — the member spelling resumes where the
  engine's class ends — read `flags::classes`.
- `spec/docs/testing.md:45` — the test file compares bad ranges — the tests
  named above.
- `README.md`, `spec/docs/overview.md`, `spec/docs/dev.md` — searched `bad
  character range`, `bad range`, `range error`; no claim.

### Spec amendments

- None.

### Future-task notes

- [open] Under `VERBOSE`, `re` does not end a comment at a newline that
  follows a backslash, and the engine does: `a # \` + newline + `b` matches
  `a` in `re` and `ab` in rurex.

### Tooling/process

- None.
