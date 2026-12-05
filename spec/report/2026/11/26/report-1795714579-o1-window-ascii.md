## Report on task: O(1) `pos`/`endpos` windows on ASCII `str`; offsets counted from the window start

### Done

- `text_window` in `src/regex.rs` replaces `window_bytes` for `search`,
  `match`/`prefixmatch`, `fullmatch`, `findall`, `finditer`, `count` and
  the scanners. A compact ASCII `str` takes the clamped indices as byte
  offsets with no character walk; a non-ASCII `str` takes the existing
  single walk and also returns the character index of the window start.
- `search`, `fullmatch` and `match` pass that (byte, char) start to
  `to_py_spans`; `finditer` and the scanner start `bytes_seen`/`chars_seen`
  there, so neither re-counts the characters before `pos`.
- Before/after on a 1M-character ASCII string, `pos=1_000_000`
  (release build): `search` 3095 us to 0.17 us, `fullmatch` 3111 to 0.14,
  `findall` 3148 to 0.15, `finditer` first match 3134 to 0.18 (`re`
  0.10 to 0.25). `while m := p.search(s, pos)` over 20,000 matches: 1.78 s
  to 3.4 ms (`re` 1.7 ms); 10x the text costs 10.5x the time.
- New `tests/test_window_conversion.py` (differential vs `re` for ASCII,
  non-ASCII, astral and lone-surrogate text over every window shape,
  clamping cases, scaling tests) and Rust unit tests for `text_window`.
  ADR-0027 added; `architecture.md`, `index.md` and ADR-0026's status
  line updated.

### Spec/ADR amendments

- [acted] ADR-0027 added; `architecture.md` describes the shared window
  helper and the remaining non-ASCII cost.

### Future-task notes

- [open] A non-ASCII `str` still walks characters to max(`pos`, `endpos`)
  to find the window's byte offsets (UTF-8 has no character index), so
  one call costs O(pos + window) and a `search(s, pos)` loop over
  non-ASCII text stays quadratic, warm or cold. Only the span conversion
  now counts from the window start. Ticket 07 (window-bounded transcode)
  covers only cold strings, so the `pos` to byte walk on a warm non-ASCII
  `str` has no owning ticket yet. A character-to-byte index per string
  was rejected in ADR-0027 as the way to remove it.
- [acted] AC3's "does not re-count the characters before `pos`" was
  verified by code inspection, not by a test: every caller passes
  `(pb, pc)` to `to_py_spans`, and `FindIter`/the scanner seed
  `bytes_seen`/`chars_seen` at the window start. Differential tests
  cannot detect a `(0, 0)` start that is still correct, and a timing
  test cannot separate it from the remaining walk.
- [open] `fullmatch` runs on the sliced window, so `^`, `\A`, `\b` and
  `\B` see a text start at `pos` where `re` sees the preceding text:
  `compile(r"^b").fullmatch("abc", 1, 2)` matches in rurex and not in
  `re`. Existed before this work; `tests/test_window_conversion.py` skips
  those patterns for `fullmatch` with `pos > 0` (`LOOKS_BEFORE_POS`).
  A fix can reuse the start-anchored engine (ADR-0026) with a `\z`-style
  end check.

### Tooling/process

- [acted] The 3 CPython-harness and 9 corpus/divergence failures are identical to
  those recorded in `report-1795712520-start-anchored-match.md`; none is caused by this work.
