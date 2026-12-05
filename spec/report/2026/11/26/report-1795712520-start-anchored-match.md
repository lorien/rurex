## Report on task: start-anchored `match` / `prefixmatch`

### Done

- `Pattern.match`, `Pattern.prefixmatch`, the module-level `match` and
  `prefixmatch`, and the scanner's `match()` ask a lazily built
  start-anchored engine for the match at the window start instead of
  running an unanchored search and discarding a match that starts later.
  A failed `match` stops where the pattern stops matching.
- The engine is the `regex-automata` `meta::Regex` under the `regex`
  crate, built on first use from the same source and flags
  (`Regex::start_anchored`). The `fullmatch` variant (`\A(?:p)\z` on the
  sliced window) could not be reused: it hides the text before `pos` from
  `^`, `\b`, `\B` and `(?m)^`. The search passes the text up to `endpos`
  with `pos` as the start of an `Anchored::Yes` span.
- Per-thread engine and `Captures` scratch in `ANCHORED_CACHE`, as in
  ADR-0017/0019. The step holds the GIL (`per_step`).
- ASCII `str` converts `pos`/`endpos` to byte offsets without a
  character walk (`is_ascii_obj`); the whole-string `chars().count()`
  clamp is gone. Dead `Match::start0` removed.
- Scanner behavior change: a `scanner().match()` miss now ends the
  scanner, as in CPython's `SRE_Scanner.match`. Before, rurex searched,
  rejected the later match and advanced past it, so
  `compile("a").scanner("baa")` gave `None` then `(2, 3)` where `re`
  gives `None` throughout. `api.md` quirk text updated.
- New `tests/test_match_anchored.py` (differential vs `re` over
  `pos`/`endpos` windows, look-behind before `pos`, empty matches,
  scanner cursor sequences, scaling tests); ADR-0026; `architecture.md`,
  `api.md` and `index.md` updated.

Acceptance criteria (release build, Python 3.15.2):

- AC1, ASCII and `bytes`: met. `a+b` against `x` plus a's, failed
  `match`: ASCII 0.07 µs at 10 characters and 0.07 µs at 1M; `bytes`
  0.06 µs and 0.07 µs. Test:
  `test_failed_match_cost_does_not_follow_haystack_length`
  (`t(1M) < 10*t(10) + 20 µs`). Failed on the old build (warm non-ASCII
  case: 691 µs against 0.09 µs).
- AC1, non-ASCII `str`: **met only at `pos=0` with no `endpos` and a
  warm CPython UTF-8 cache** (tested through ctypes `PyUnicode_AsUTF8`).
  A cold one is **unmet**: `"é" + "a"*1M` costs 656 µs against 0.15 µs
  at 10 characters. A non-ASCII `str` also pays an O(max(`pos`,
  `endpos`)) character walk and an offset conversion from the text
  start, warm or cold, so any `pos` or `endpos` far into the text is
  O(that) too. A strict xfail records the cold gap.
- AC2, ASCII and `bytes`: met. 10× the input (12K to 120K characters)
  takes 8.8× (ASCII), 9.6× (`bytes`), 8.6× (multi-token lexer); `re`
  takes 10.1×. These release-build measurements are the evidence for
  the 12× target. The test `test_lexer_loop_scales_linearly[str|bytes]`
  asserts < 30× only as a guard against quadratic growth (about 100×),
  so it holds on a debug build on shared CI; the old build ran over two
  minutes on it.
- AC2, non-ASCII `str`: **unmet, warm or cold.** Cold: 340 ms at 12K
  characters, 33.9 s at 120K (ratio 99.6), because the whole text is
  transcoded on every call. Warm: the `pos` walk and offset conversion
  stay O(pos) per call, so the loop is still quadratic, only without the
  transcode term (not measured separately).
- AC3: no result moved. The differential tests (19 patterns, 6 texts,
  `str` and ASCII `bytes`, `pos`/`endpos` windows, both method names)
  passed on the old and new builds. `pytest tests/`: 2078 passed,
  4 skipped, 2 xfailed. Conformance suites show the same failures before
  and after (below).
- AC4: met for ASCII `str` and `bytes`: no character count, `pos` is the
  byte offset. For a non-ASCII `str` the whole-string `chars().count()`
  is gone, but `window_bytes` walks to max(`pos`, `endpos`), so an
  explicit `endpos` at or past the end still walks the whole string.
- AC5: met. `test_scanner_cursor_equals_re` (11 pattern/text cases,
  4 call sequences, `str` and `bytes`, including empty matches) matches
  `re`; about 14 of its cases failed on the old build.

Pre-existing conformance failures, identical at c7d7ca1 (stashed
changes, rebuilt, rerun): `tests/cpython/vendored_test_re.py` 3 failed
(`test_deprecated_modules[sre_compile|sre_constants|sre_parse]`, the
modules are gone on Python 3.15); rustregex corpus plus divergences 9
failed (`regression/i969`, `word-boundary/nb9`, `nb21`, `nb23`, `nb29`,
`nb31`, `nb33`, `nb37`, `anchor-end-string-only`). `make test-all` stops
at the first, so its second conformance command was run by hand.

### Spec/ADR amendments

- [acted] ADR-0026 added; `architecture.md`, `api.md` and `index.md`
  describe the anchored engine and the scanner miss.

### Future-task notes

- [open] A cold non-ASCII `str` is transcoded whole on every call
  (ADR-0012), so a failed `match` costs O(len). Together with the walk
  below, a lexer loop over non-ASCII text is quadratic. AC1 (cold) and
  AC2 are unmet for it. A later window-bounded transcode change owns
  this, with its own ADR. The
  strict xfail `non-ascii (cold)` in `tests/test_match_anchored.py`
  fails on XPASS once it is fixed; remove the marker then.
- [acted] `window_bytes` walks characters to max(`pos`, `endpos`) for a
  non-ASCII `str` in `match`, `search`, `fullmatch`, `findall`,
  `finditer` and `count`, so an explicit `endpos` at or past the end
  walks the whole string; `to_py_spans` converts from offset 0 in
  `search`/`match`. Only the ASCII `match` path skips the walk. A loop
  of `match(s, pos)` or `search(s, pos)` on non-ASCII text stays
  quadratic, warm or cold. A later window-conversion change owns this.
  Resolved by ADR-0027: ASCII `str` takes no walk, and conversion counts
  from the window start; the non-ASCII `pos` walk itself stays and is
  recorded as open in `report-1795714579-o1-window-ascii.md`.
- [acted] `Match.pos` returns the `pos` argument unclamped; `re` returns
  the clamped value (`compile("a").match("a", 5).pos` is 1 in `re`).
  Existed before this work. `Match.pos` is now the clamped window start,
  as in `re`; see `report-1795723164-match-endpos-o1.md`.

### Tooling/process

- [acted] `re.Pattern.prefixmatch` exists only on 3.15+, so the new tests
  compare both rurex names with `re`'s `match`; they run on every CI
  Python.
- [open] `.venv` is now Python 3.15.2, not the 3.13 that
  `report-1792152140-match-method.md` records. That item's stated
  condition (compare `prefixmatch` directly on 3.15) is not acted on:
  `tests/test_match.py` still maps it to `match`, so it stays `[open]`.
