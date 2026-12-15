# Surrogate-pass UTF-8 for text results and `sub` replacements

Date: 2026-11-26
Status: accepted

## Context

A lone surrogate in a `str` haystack is matched through a private-use
stand-in (U+F0000 plus the surrogate offset), because the engine reads
UTF-8, which cannot hold U+D800..U+DFFF. Result text must be what the
caller gave, so the stand-in is turned back into the surrogate when a
result is built.

The first implementation rebuilt a result through UTF-16 and decoded it
with `surrogatepass`, and `sub` restored stand-ins over its whole
output. Three parity bugs against `re` followed (found while testing
the literal `sub` path, ADR-0022):

- A stand-in-block character in the replacement text became a surrogate.
- A `str` `repl` or a callable result with a lone surrogate raised
  `TypeError` (`extract::<&str>()`); `re` accepts it.
- An adjacent lone high and low surrogate was merged into one astral
  character by the UTF-16 decode.

## Decision

1. **Text results are surrogate-pass UTF-8.** A restored surrogate is
   its own three-byte sequence, and the buffer is decoded with
   `PyUnicode_DecodeUTF8(.., "surrogatepass")`, which reads one code
   point at a time. This is the one route for `findall`, `split`, group
   results and `sub`; the UTF-16 rebuild is removed.
2. **Only haystack-derived text is restored.** `sub` restores the gaps
   and group copies (`utf8::push_restored`, which rewrites only the
   stand-in block and copies U+F0800.. unchanged). A `str` `repl` or
   callable result is used as given, stand-in-block characters
   included.
3. **Adjacent lone surrogates never merge.** Rule 1 guarantees it, so
   `a\ud800 \udfffb` keeps two code points in its result, as in `re`.
4. **Replacement text is read with `surrogatepass` too.**
   `str_surrogatepass` borrows the plain UTF-8 when the string has no
   lone surrogate and encodes through `PyUnicode_AsEncodedString`, the
   C API, so a `str` subclass cannot override the method. `substitute`
   parses these bytes directly.
5. **Template error positions are computed on a copy.** `template_error`
   replaces each surrogate in a copy of the template with U+FFFD, which
   has the same byte length, so that an error's byte offset maps to a
   character position and a surrogate counts as one character, as in
   `re`.

Non-ASCII and surrogate-bearing `sub` is 3-8% faster, because the output
no longer goes through `from_utf8`; ASCII `sub` is unchanged.

## Alternatives rejected

- **Keep the UTF-16 rebuild.** It merges adjacent surrogates and costs
  an extra pass over the result.
- **Restore over the whole `sub` output.** It cannot tell a stand-in
  from a real block character in the replacement.
- **`extract::<&str>()` for `repl` and callable results.** It raises
  `TypeError` on a lone surrogate, where `re` succeeds.
- **`str.encode("utf-8", "surrogatepass")` as a method call.** A `str`
  subclass may override `encode`.
- **`String::from_utf8_lossy` to map an error's byte offset to a
  character position.** It turns the three bytes of a surrogate into
  three replacement characters, so a position after a surrogate is
  shifted by two, where `re` counts one character.
