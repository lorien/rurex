# A cold non-ASCII `str` is transcoded for the call's window, and cached on reuse

Date: 2026-11-27
Status: accepted (the warm `pos` walk that kept the lexer loop quadratic,
under Consequences, was replaced by ADR-0035; decision 9's "whole text
when the layout was not validated" became the window, by ADR-0043)

## Context

A call on a non-ASCII `str` whose CPython UTF-8 cache is cold transcoded
the whole string to UTF-8 first (ADR-0012), so every call cost O(len)
before the engine ran, even `search(s, pos, pos + 8)` on a 1M-character
string (1.1 ms for the same window). The
prefilter (ADR-0013) also scanned the whole UCS storage for the required
first byte. `finditer` filled CPython's cache at its first step, because
it re-extracted `&str` from the object every step, and the one-shot calls
never did. The cost was measured on the development machine (Apple
silicon, so the scalar transcoder, release build, Python 3.15).

After ADR-0032 an exact `str` and a subclass share one cold path, so the
window and the prefilter cover both. The cache fill differs: a subclass
instance is non-compact and fills its own UTF-8 cache on its first read
through the end that passes the prefilter (ADR-0032), so the reuse fill
below applies to an exact `str` only. A subclass call with an earlier
`endpos` neither fills nor probes (decision 5).

## Decision

1. **Transcode `[pos - 1, endpos)`, clamped to the string.** In UCS
   storage a character index is a unit index, so the bounds cost nothing
   (`Window::units` in `src/utf8.rs`). `utf8_of_filtered` now takes the
   window; `split`, `sub`/`subn`, `is_match` and the regex set pass none and
   read the whole string. The one character before `pos` is the only
   context the engine needs: its look-arounds (`^`, `\b`, multiline and CRLF
   line anchors) look back one character. Nothing after `endpos` is read,
   because `re` treats `endpos` as the end of the text and the call sites
   already scan `&s[..eb]`, so there is no trailing context character. An
   `endpos` before `pos` is lifted to `pos`, so `text_window` still sees an
   empty window.
2. **The view records where it starts.** `Utf8Scratch::base` is the
   character index of the first transcoded character and `Hay::Text`
   carries it. `text_window` shifts `pos`/`endpos` by `base` for its walk
   and shifts the returned character index back, so spans, `Match.pos`
   and `endpos` stay indices into the whole string. A borrowed view
   (ASCII, warm cache) has base 0.
3. **The prefilter looks at the window only.** A match starts inside
   `[pos, endpos)`, which the window contains, so a required first byte
   missing from the window means no match. A small window on a big string
   no longer scans the whole storage.
4. **A lone surrogate or stand-in collision outside the window does not
   matter.** The transcode, the stand-in mapping (`api.md`, surrogates) and its
   collision check see only the window, so a string that cannot be
   transcoded whole can still be read through a window that avoids the
   collision, and `re` agrees with the answer. The collision check is the
   deferred scan of ADR-0033: it runs over the units being transcoded, at
   the first lone surrogate in them, so its scope is the window. A
   subclass instance that holds a lone surrogate skips the ADR-0032 fill
   and takes this windowed transcode, not a whole-string one.
5. **Fill CPython's cache when the same cold exact `str` is read through its
   end twice in a row.** A read that would transcode to the end of the string
   (no `endpos`, or one at or past the end) records the string's address,
   length and width in a thread-local cell. If the next such read on that
   thread finds the same record, it calls `PyUnicode_AsUTF8AndSize` once
   and borrows the result; that call and every later one take the warm path.
   The first read on a string only records it, so a one-off call on a short
   string pays nothing and leaves no UTF-8 copy behind. A call with an
   explicit `endpos` below the end never fills, because the filled string
   would have made its next window cost the O(pos) walk of a warm string
   (ADR-0027). ADR-0035 made that read cheap, but a fill still buys such a
   call nothing, so the rule stays. The same rule holds for a subclass
   instance, which needs no record: its ADR-0032 fill runs, with the probe
   for a lone surrogate, only on a read through the end. A windowed call
   goes straight to the windowed transcode, so a lexer loop
   `p.search(s, pos, pos + 64)` on a subclass instance that holds a
   surrogate does not read the string up to the surrogate on every call.
   A prefiltered no-match records nothing.
6. **The record is an address, nothing reads through it.** The cell holds
   no reference and no pointer that is dereferenced. A different string
   allocated at the same address with the same length and width makes
   `fill_on_reuse` fill that string's cache one call early. That cannot
   change an answer, because the fill always runs on the live `bound`
   string of the current call, but it is not free: it costs one CPython
   encode (slower than the Rust transcode, ADR-0012) and a UTF-8 copy for a
   string that may be used only once. It happens at most once per run of
   reads with the same address, length and width, because the record keeps
   `tried` set. A stream of equal-length strings that the allocator keeps
   putting at one address (`for line in f: pat.search(line.rstrip())`) pays
   it once. The same sticky `tried` also stops every later string at that
   key from filling, even one that is then read in a loop: in a lexer loop
   per equal-length line, only the first line fills, and the later lines
   keep the cold-tail cost (about 2× the filled cost in the table above).
7. **A failed fill is not retried.** A lone surrogate makes
   `PyUnicode_AsUTF8AndSize` fail. `fill_on_reuse` clears the pending
   `UnicodeEncodeError`, keeps the record marked as tried, and the call
   transcodes with the stand-in as before. The string is not filled again.
8. **The fill is sound on free-threaded builds.** In CPython 3.13t, 3.14t
   and main, `PyUnicode_AsUTF8AndSize` fills the cache in a double-checked
   section under the object's critical section: it stores the length, then
   publishes the pointer with a release store. `inspect` loads that pointer
   with acquire ordering before it reads the length, so a thread that sees
   the pointer sees the matching length, and two threads that fill at once
   leave one cache. `tests/test_window_transcode.py` runs eight threads on one
   cold string, on 3.15 and 3.14t, and checks that every answer equals `re`'s
   and that the string ends with the same single cache a one-thread fill
   leaves.
9. **`finditer` and the scanner keep the view they were built from.**
   They used to drop the transcode and re-extract `&str` from the object on
   every step, which filled CPython's cache at the first step (measured:
   +1,000,005 bytes after one `next()` on a 1M-character string). The
   iterator now keeps the `Utf8Scratch` it was built from (the window, or the
   whole text when the layout was not validated), so byte bounds computed at
   creation stay valid for every step, and its own steps write nothing to
   the string. Creating an iterator is still a read like any other: a second
   `finditer(s)` (or `search(s)`) in a row on the same cold string, with no
   `endpos` below the end, fills the cache by decision 5, and the iterator
   created after the fill borrows it. When the creation view was a borrow
   (ASCII, a warm cache, or a fill), a step extracts the same borrow again.
   The old transcode-per-step fallback for a lone surrogate is gone.

## Measured effect

Release build, Python 3.15, Apple silicon (scalar transcoder). "Before" is
the parent commit of this change.

`search(s, pos, pos + 8)` on a cold 1M-character non-ASCII string, against
a 40-character string:

| call | window at | before (1M / 40) | after (1M / 40) |
| --- | --- | --- | --- |
| `a+` | start | 698.8 µs / 0.34 µs | 0.29 µs / 0.29 µs |
| `a+` | middle | 1084.1 µs / 0.33 µs | 0.24 µs / 0.27 µs |
| `a+` | end | 1527.7 µs / 0.33 µs | 0.26 µs / 0.27 µs |
| `q+` (prefilter miss) | any | 10.7 µs / 0.10 µs | 0.06 to 0.07 µs / 0.10 µs |
| `next(finditer(s, mid, mid + 8))` | middle | 431.2 µs | 0.31 µs |
| `findall(s, mid, mid + 8)` | middle | 434.0 µs | 0.38 µs |

A lexer loop, `m = tok.match(s, pos); pos = m.end()` with `\w+|.` over
`"éa+ " * k`, in seconds for the whole loop:

| characters | `re` | before, cold | before, warm | after, cold | after, warm |
| --- | --- | --- | --- | --- | --- |
| 20 000 | 0.002 | 0.379 | 0.159 | 0.161 | 0.160 |
| 40 000 | 0.004 | 1.510 | 0.633 | 0.636 | 0.638 |
| 80 000 | 0.008 | 5.896 | 2.519 | 2.534 | 2.531 |
| 160 000 | 0.016 | 23.52 | 10.13 | 10.22 | 10.21 |
| 320 000 | 0.032 | 93.36 | 40.70 | 40.85 | 41.00 |

Other one-shot costs did not move: a first `findall`/`count`/`search` on a
cold 1M-character string (18.8, 16.6 and 0.62 ms before; 18.6, 17.4 and
0.62 ms after), 40-character distinct strings (0.31 µs both), and a full
`finditer` pass over 1M characters (61.7 ms before, 57.3 ms after, and no
cache bytes added instead of 1,000,005).

## Consequences

- AC1 holds: a small window costs the same at any string length, for a
  subclass instance too. The first read of a surrogate-free subclass
  instance through its end pays CPython's whole-string encode, once. A
  subclass instance that holds a surrogate pays the probe on a read
  through the end only.
- AC2 did not hold when this ADR was written, and holds with ADR-0035. The
  lexer loop was 2.3 times faster than before, and a cold string cost what a
  warm one did, but doubling the text still multiplied the time by four. A
  no-`endpos` `match(s, pos)` loop fills the cache on its second call and
  then reads a warm string, whose `pos` to byte offset walk was O(pos) per
  call (ADR-0027); the table above shows that quadratic state. ADR-0035
  replaced the walk with a count over the UCS units from a per-thread
  cursor: the same loop over 200k characters takes 0.027 s instead of
  16.7 s, ten times the text takes 9.9 to 10.3 times the time, and cold
  and warm cost the same.
- A string that is read through its end twice in a row keeps a UTF-8 copy
  until it is freed: up to 4 bytes per character (typically 1 to 3; Latin-1
  accented text 2, most other BMP text 2 to 3), on top of the UCS storage.
  The one-shot calls on a string used only once are unchanged.
- The fill runs CPython's encoder, which holds the GIL. A string of
  32 KiB or more therefore holds the GIL for one encode on its second
  read through the end, where ADR-0014 released it around the transcode.
  Later reads borrow the cache and encode nothing. If the encoder fails
  for any reason other than a lone surrogate (an allocation failure),
  the error is raised, because a Rust transcode after it would abort.
- A lone-surrogate string is never filled; it transcodes the window or tail
  on every call.
- A string whose transcode used to raise because of a stand-in collision now
  answers when the window avoids the collision.
- An iterator's own steps no longer write CPython's UTF-8 cache, so one
  `finditer` pass over a string does not leave it warm. The same rule as for
  any other call applies to its creation: a second whole-tail `finditer(s)`
  in a row fills it, exactly like a second `search(s)`.
- A benchmark that times one `str` object many times measures a warm string
  from its second call on. The harness rotates over equal copies, so no two
  consecutive reads hit the same object, and it clears the thread's record
  before timing, because a new string at the address of a freed one with
  the same length and width reads as the same string and is filled by its
  first call. It checks the cold strings after the timing. ADR-0025
  records this.
- Known limitation: the record keys on address, length and kind, so a new
  string at a freed string's address can be taken for it and filled on its
  first through-end read. The cost is memory (a UTF-8 copy that is freed
  with the string) and one CPython-encoder pass. The answers cannot change,
  because the fill is CPython's own encoding of the live string. A
  successful fill clears the record, so a filled string's address cannot
  keep a later string at that address from being filled.

## Alternatives rejected

- **A liveness probe with a lazy DFA, to find where a match can end.**
  It would let `match(s, pos)` transcode only the bytes the engine reads. It
  adds a second engine and cache per pattern, and the hybrid DFA gives up on
  non-ASCII input whenever the pattern has a Unicode word boundary (the
  `unicode_word_boundary` documentation in `regex-automata` 0.4.18 shows
  it quitting on a non-ASCII byte next to `\b`), which is the case this
  change exists for.
- **A bound from the pattern's maximum match length.** Only patterns with a
  bounded width get one. Of seven typical token patterns, measured with
  `re._parser.parse(...).getwidth()` as a stand-in for `regex-syntax`'s
  `maximum_len`, five are unbounded (identifier, number, string literal,
  whitespace, `\w+|.`) and two are bounded (`[-+*/=<>]=?`, `\d{4}-\d{2}`),
  so a lexer would gain on its operators only.
- **Chunked transcoding that doubles until the engine stops.** A match
  that needs distant text after a short one is lost: for `a(?:b{1000}c)?`
  the first chunk finds `a` and misses the longer match, so doubling would
  need the liveness probe above to be sound.
- **A per-thread cache of the last transcoded string, holding a strong
  reference.** It matches the "warm" columns above at best, since it hands
  the same view to the same walk, so it cannot reach linear time either. It
  keeps an arbitrary string alive until the thread overwrites the entry,
  and it needs its own invalidation. CPython's own cache is tied to the
  string's lifetime and needs nothing. (ADR-0035 later accepted the lifetime
  cost for a different cache: the last large warm string's `pos` to byte
  offset, which does make the loop linear.)
- **Fill CPython's cache on the first read.** A one-off call on a short
  string would pay CPython's encoder (about 0.45 GB/s, ADR-0012) and leave
  a UTF-8 copy behind for nothing.
- **Fill for explicit-window calls too.** A loop over small windows would
  turn the O(window) transcode into the O(pos) walk of a warm string.
- **Transcode `[pos - 1, endpos + 1)`.** The extra trailing character is
  never read: `re` ends the text at `endpos`.
