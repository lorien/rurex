# One window conversion for every `pos`/`endpos` method, counted from the window start

Date: 2026-11-26
Status: accepted

## Context

ADR-0026 gave `match`/`prefixmatch` an O(1) ASCII `pos`/`endpos` mapping,
but `search`, `fullmatch`, `findall`, `finditer`, `count` and the scanner
still called `window_bytes`, which walks `pos` characters on every call
even when one character is one byte. `search(s, pos=1_000_000)` took
3.1 ms against 0.1 µs in `re`, so `while m := p.search(s, pos): pos =
m.end()` was quadratic (20,000 matches: 1.78 s against 1.7 ms in `re`).
For a non-ASCII `str`, `search` and `fullmatch` also converted the match
spans from byte 0, and `finditer` and the scanner counted the characters
before the first match from byte 0 even for ASCII, re-counting everything
before `pos` once per call.

## Decision

1. **One helper, `text_window`**, returns `(start byte, end byte, start
   character index)` for every text method. A compact ASCII `str`
   (`utf8::is_ascii_obj`, O(1) from the PEP 393 state) takes the clamped
   indices as bytes with no walk; the character index equals the byte
   offset. A non-ASCII `str` takes the existing single walk to the farther
   bound and reports the character index it reached. `window_bytes` is
   folded into it, so `match` uses the same code as the other methods.
2. **Conversion starts at the window start.** `search`, `fullmatch` and
   `match` pass `(start byte, start char)` to `to_py_spans`;
   `finditer` and the scanner begin `bytes_seen`/`chars_seen` there. No
   group span lies before the window start, which `to_py_spans` already
   requires of a start position.
3. **A `pos` past the last character** reports the character count as the
   start index, not `pos`, because the window then starts at the text end
   and a zero-width match there must be reported at that position.

## Consequences

- ASCII `str`: a call costs the same at `pos=1_000_000` as at `pos=0` on a
  short string, and a `search(s, pos)` loop scales linearly (10x text:
  11x time, `re` 10x).
- Non-ASCII `str`: the conversion no longer re-counts characters before
  `pos`, but locating `pos` as a byte offset still walks them, because
  UTF-8 has no character index. The call stays O(max(`pos`, `endpos`)),
  so a `search(s, pos)` loop over non-ASCII text stays quadratic; a cold
  string also still pays the whole-text transcode (ADR-0012), which the
  window-bounded transcode change (cold strings only) will address. The
  `pos` walk on a warm non-ASCII `str` has no owning change yet.

## Alternatives rejected

- **Cache a character-to-byte index per string.** It would make a
  non-ASCII `pos` O(1) after the first call, but it costs O(n) memory per
  string, needs a keyed side table (strings are immutable but have no
  slot for it), and is not needed to meet the ASCII target.
- **Convert only match spans in `search`/`fullmatch` and leave the
  clamp.** It leaves the ASCII walk, which is the quadratic part of the
  loop.
