## Report on task: sub/subn lone-surrogate parity

### Done

- Fixed three text `sub`/`subn` parity bugs with lone surrogates. They
  were recorded in report-1795708249-sub-literal-fast-path.
  - Stand-ins are now restored only in haystack text (the gaps and group
    copies), not in replacement text.
  - A `str` `repl` or callable result can hold a lone surrogate. It is
    read as UTF-8 with `surrogatepass`.
  - An adjacent lone high and low surrogate in a result stays two code
    points.
- Text results are now "surrogate-pass UTF-8": each surrogate is a
  separate 3-byte sequence. They are decoded with
  `PyUnicode_DecodeUTF8(..., "surrogatepass")`, which never merges a
  pair. `text_result` uses this route for `findall`, `split` and the
  group results too, and the UTF-16 rebuild is removed.
- Added `utf8::push_restored`, which copies a haystack slice and
  rewrites only the U+F0000..U+F07FF stand-ins.
  - `replace_literal` and `template::expand` restore haystack pieces
    only when the haystack was mapped.
  - The literal fast path and the general path are both kept.
- The `str_surrogatepass` encode uses the C API, so a `str` subclass
  cannot override it.
- Template error positions count a surrogate as one character.
- Added `tests/test_sub_surrogates.py`, with 823 parity cases against
  `re`. They cover the literal, template and callable paths, mapped and
  unmapped haystacks, U+F0800 outside the block, and haystacks over
  32 KiB (detach path). Before the fix, 628 of the first 707 cases
  failed.
- Release build, 265 KB, µs per call. ASCII literal, group and callable
  `sub` are unchanged. Non-ASCII and surrogate-bearing `sub` are 3–8%
  faster, because the `from_utf8` validation of the output is gone.

### Spec/ADR amendments

- [acted] api.md: the lone-surrogate note says that `sub` restores only
  haystack text and uses the replacement as given.

### Future-task notes

- [acted] The transcoder can map a lone surrogate and also keep a real
  stand-in-block character in the same haystack. Then the two become
  indistinguishable.
  - Scalar UCS-4 path (`utf8.rs`): when the surrogate comes first,
    `compile("x").sub("y", "\ud800" + "\U000F0000")` gives
    `'\ud800\ud800'`. `findall` is also wrong.
  - AVX2 path (`utf8/simd.rs`): a block character in an earlier 8-lane
    chunk is not checked. This applies to x86_64 only.
  - api.md says such a haystack raises. Make both kernels raise
    whenever both are present, in either order. This existed before
    this work. Fixed: both kernels raise in either order
    (report-1795710990-stand-in-collision).
- [open] `Match.expand` rejects a `str` template that has a lone
  surrogate ("invalid template"). It also rejects a group that holds one
  on a mapped haystack. Reuse `str_surrogatepass`, `decode_surrogatepass`
  and the surrogate-aware `template_error` from `regex.rs`.
- [acted] Template parity gaps found while testing (fixed: `\g<N>`
  position in report-1797137304, empty/trailing `\g<` in
  report-1797136816, malformed names in report-1797402838):
  - `\g<\ud800>` and `\g<a-b>` raise `IndexError` "unknown group name".
    For the surrogate case the name is also garbled. `re` raises
    `re.error` "bad character in group name".
  - `\g<9>` and a trailing `\g<` report a different position and
    message than `re`.
- [open] A callable `repl` that returns `None` raises `TypeError`, but
  `re` treats `None` as an empty string. The message for a non-`str`
  result also differs from `re`.

### Tooling/process

- [open] On Python 3.15, the compiler merges a source literal such as
  `'\ud800\udfff'` into one astral character. Tests must build adjacent
  surrogates with `chr()` or concatenation. Add this to testing.md.
