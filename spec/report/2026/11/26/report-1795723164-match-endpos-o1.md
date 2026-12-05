## Report on task: O(1) `Match.endpos`, and fix it for strings with lone surrogates

### Task (archived from .scratch/issues/03-match-endpos-o1.md)

**What to build:** When no `endpos` was given, `Match.endpos` reads the
string length from the object in O(1). Today it counts the characters of
the whole text each time a new `Match` is read, and as a side effect it
fills CPython's UTF-8 cache. Reading `m.endpos` for each match of a
`finditer` is therefore quadratic: 50 K matches take 577 ms in rurex and
7.5 ms in `re`.

Correctness bug: on a `str` that contains a lone surrogate, `endpos` is
`0`. For `compile('c').search('ab\ud800cd')`, `re` returns `5` and rurex
returns `0`.

**Status:** done

- [x] AC1: `[m.endpos for m in p.finditer(s)]` scales linearly with the number of matches.
- [x] AC2: `endpos` equals `len(string)` for ASCII, non-ASCII, lone-surrogate, and `str`-subclass haystacks, and for `bytes` and bytes-like haystacks. A regression test covers the lone-surrogate case.
- [x] AC3: Reading `endpos` does not fill the haystack's UTF-8 cache.
- [x] AC4: An explicitly given `endpos` is reported as given when in range and clamped like `re` otherwise (the original wording, "still reported as given", was superseded by the owner: `Match.endpos` matches `re` exactly).

### Done

- `Match.endpos` is now a plain `usize` fixed at construction, as in
  `re`: the given `endpos` clamped to the haystack length, or the length
  when none was given. `Endpos`, its `OnceLock` and the read-time path
  are gone. A `str` haystack's length is `code_point_len()` (PyO3's
  `PyUnicode_GET_LENGTH`; O(1), no UTF-8 view, so no cache fill and a
  lone surrogate counts once; no `__len__` dispatch on a subclass);
  a bytes-mode haystack's is `b.len()` of the buffer the call already
  holds, so it is in bytes for bytearray/memoryview/array and survives a
  later resize or `release()`.
- Helpers `clamp_endpos` and `text_endpos` in `src/regex.rs`; every
  `Match` construction site (`search`, `match`, `fullmatch`, `finditer`,
  scanner, `sub` callbacks, `Scanner.scan`) passes the value;
  `FindIter` and `SreScanner` compute it once.
- The eight `endpos` parameters of the `Pattern` methods are
  `Option<isize>` and go through `window_end`: a negative value reads as
  0 and an int beyond `Py_ssize_t` raises `OverflowError`, as `re` does
  (`search('abcd', 0, -5)` used to raise `OverflowError` in rurex too).
  This also fixes the window itself, not only the attribute.
  `group_value` uses `code_point_len` instead of its own FFI call.
- New `tests/test_match_endpos.py` (429 tests): parity with `re` over
  `str`, subclass, lone-surrogate, `bytes`, bytes subclass, bytearray,
  memoryview and array haystacks; every `Match` producer; explicit
  `endpos` over in-range, past-the-end, negative and out-of-`ssize_t`
  values for `search`/`match`/`fullmatch`/`finditer` and several
  haystack types; bytearray resized after the match; memoryview released
  after the match; bytes `sub` callback; `finditer` and scanner over a
  bytearray/memoryview; no UTF-8 cache fill (`sys.getsizeof`); linear
  scaling. 207 of them fail on the original code.
- Local timing (release build, ASCII `"ab" * n`, one `finditer` pass
  reading `m.endpos`): n=50,000 matches 193 ms before, 5.1 ms after
  (`re` 3.9 ms).
- `pos`, same treatment (owner decision): the eight `pos` parameters are
  `isize` via `window_start`; `Match.pos` is the clamped window start
  (`pc` for `str`, `pb` for bytes) fixed at construction; `FindIter` and
  the scanner store it. `tests/test_match_endpos.py` gains a `pos` x
  `endpos` differential test over `search`/`match`/`fullmatch`/
  `finditer`/`findall`/`count`/`scanner` for `str`, lone-surrogate `str`,
  `bytes`, bytearray and memoryview, comparing results, `Match.pos`,
  `Match.endpos`, spans and exception types with `re` (43 new tests fail
  on the code before the `pos` change).
- `architecture.md` and `api.md` describe the clamped, construction-time
  values and the argument handling.

### Spec/ADR amendments

- [acted] `architecture.md` and `api.md` describe the O(1), clamped,
  construction-time value. No ADR: there was no alternative design,
  only a defect.

### Future-task notes

- [acted] An explicit `endpos` past the end, a negative one, and an int
  beyond `Py_ssize_t` now behave as in `re` (clamp, 0, `OverflowError`).
- [acted] A bytearray resized, or a memoryview released, after the match
  keeps the match-time `endpos`, as in `re`.
- [open] A `str` subclass that holds a lone surrogate cannot be searched
  at all (`rurex.compile("c").search(Sub("ab\ud800cd"))` raises
  `UnicodeEncodeError`; an exact `str` works). Found while writing the
  `endpos` tests, which skip that combination. Separate from `endpos`.
- [acted] `pos` now behaves as in `re` too: negative reads as 0, an int
  beyond `Py_ssize_t` raises `OverflowError`, and `Match.pos` is the
  clamped window start, fixed at construction (owner decision, same
  branch).
- [acted] `re` lets `match` (and the scanner's first `match()`) succeed
  on an empty window that ends before it starts, for some patterns only
  (`compile("").match("abcd", 1, 0)` and `\b` match at `(1, 1)`; `x*`
  does not). rurex returns `None`, as the `re` docs say: deliberate
  divergence (owner decision), documented in `api.md` and covered by
  `test_inverted_window_match_finds_nothing`.
- [open] `Match` still carries a `pos` and an `endpos` (see
  `report-1792536315-per-match-objects.md`); the `endpos` is now a
  plain `usize`, which does not close that item.

### Tooling/process

- [acted] The 3 CPython-harness failures (`test_deprecated_modules`,
  Python 3.15 has no `sre_*` modules) and the 9 corpus/divergence
  failures are identical before and after this change; `make check`
  stops at the first of them, so the rustregex and divergences suites
  were run by hand.
