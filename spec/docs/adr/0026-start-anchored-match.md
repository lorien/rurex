# Start-anchored `match`: an anchored engine, not a search plus a filter

Date: 2026-11-26
Status: accepted (the non-ASCII window-conversion cost under Consequences was reduced by ADR-0027)

## Context

`match`/`prefixmatch` and the scanner's `match` ran the unanchored
search and kept the result only if it started at the window start. A
failed `match` therefore scanned to the next match or to the end of the
text: `p.match("x" + "a" * 1_000_000)` took 652 µs against 2 µs in `re`,
and a lexer loop (`while pos < n: m = tok.match(s, pos)`) over 120K
characters took 16.2 s against 14 ms, because every miss rescanned the
remaining text. The `pos` clamp also counted every character of the
string.

`fullmatch` already has a lazily built `\A(?:pattern)\z` variant, but it
runs that variant on the sliced window, so the text before `pos` is
invisible to `^`, `\b` and the other look-around assertions. That is
wrong for `match`: `re.compile(r"\bb").match("ab", 1)` is `None`, and the
unanchored path this replaces kept the context.

## Decision

1. **A lazily built start-anchored engine**, `Regex::start_anchored`,
   built like the `fullmatch` variant (first use, never at compile time,
   so the single-parse compile of ADR-0015 holds). It is the
   `regex-automata` meta engine that the `regex` crate wraps, built from
   the same source and flag configuration, because the `regex` crate has
   no "match starting exactly here" search. The call passes the whole
   text up to `endpos` as the haystack and `pos` as the start of an
   `Anchored::Yes` input span, so look-behind still sees the text before
   `pos` and `endpos` still acts as the text end.
2. **Leftmost-first is unchanged**: the anchored answer at a position is
   the match an unanchored search reports there, so results do not move.
3. **Same per-thread cache as the other engines** (ADR-0017, ADR-0019):
   one clone and one `Captures` scratch per pattern per thread, in its
   own thread-local keyed by the pattern id.
4. **GIL held for the step.** A miss ends where the pattern stops
   matching, so the call is a per-step scan (`per_step`), not a
   window-sized one that would pay for `py.detach`. A long successful
   anchored match therefore also runs with the GIL held, as it does in
   `re`.
5. **ASCII `pos` clamp without a character walk.** An ASCII `str`
   (O(1) from the PEP 393 state) maps `pos`/`endpos` to byte offsets
   directly. The whole-string `chars().count()` is gone.
6. **The scanner's `match` is one anchored step**, and a miss ends the
   scanner, as in CPython's `SRE_Scanner.match` (its cursor becomes
   `NULL`). The previous implementation searched and rejected a match
   that did not start at the cursor while still advancing past it, so a
   later `search()` could return a match CPython no longer yields
   (`scanner("baa")` of `a`: `match()` is `None`, then CPython's `match()`
   stays `None` where rurex returned `(2, 3)`).

## Consequences

- A failed `match` on ASCII `str` and on `bytes` costs the same on a
  1M-character haystack as on a 10-character one (ASCII 0.07 µs against
  0.07 µs, `bytes` 0.06 µs against 0.07 µs on the development machine),
  and a lexer loop scales linearly.
- A non-ASCII `str` still costs O(max(`pos`, `endpos`)) per call, warm
  or cold: `window_bytes` walks characters up to the farther of the two
  bounds (an explicit `endpos` at or past the end walks the whole
  string), and `to_py_spans` counts characters from offset 0 up to the
  match. A cold one also costs O(len): the whole text is transcoded to
  UTF-8 before the engine runs (ADR-0012). A lexer loop over non-ASCII
  text is therefore quadratic, with a warm CPython UTF-8 cache only
  removing the transcode term. Later window-conversion and window-bounded
  transcode changes own this cost, each with its own decision record.
- The engine variant costs one more compiled program per pattern, built
  only when `match`, `prefixmatch` or a scanner's `match` is first
  called.

## Alternatives rejected

- **Reuse `\A(?:pattern)` on the sliced window.** Loses the text before
  `pos` for `^`, `\b`, `\B` and `(?m)^`, which changes results.
- **Keep the search and bound it.** The engine's unanchored search cannot
  be told to give up after the first position.
- **Prefix the pattern with a lookbehind-style anchor.** The `regex`
  crate has no `\G` or sticky anchor.
- **Keep the scanner's search-and-reject.** It keeps the quadratic miss
  and returns results that differ from CPython after a miss.
