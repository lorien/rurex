## Report on task: escape rejects a str containing a lone surrogate (issue 35)

### Done

- `rurex.escape` (`src/lib.rs`) now escapes a `str` through its
  surrogate-pass bytes and decodes the result the same way (the
  `crate::regex::str_surrogatepass` / `decode_surrogatepass` pair,
  ADR-0023), so a lone surrogate survives the per-character translate as
  it does in `re.escape`. Before, `to_str()` failed on such a string and
  the call raised `TypeError: invalid str argument`; the
  `from_utf8_lossy` result build would also have replaced a surrogate
  had it been reached.
- The non-str path now follows `re.escape`'s own route
  (`str(pattern, "latin1")`): an exact `bytes` is escaped directly, any
  other contiguous bytes-like object (`bytearray`, `memoryview`,
  `array.array`, a `bytes` subclass) is read through `memoryview` and
  escaped to `bytes`, a non-contiguous view is refused, and a non-buffer
  argument gets `re`'s message (`decoding to str: need a bytes-like
  object, X found`). Before, bytes-like arguments raised `TypeError` and
  the message was rurex's own.
- Tests in `tests/test_module.py`:
  `test_escape_keeps_a_lone_surrogate_and_reads_bytes_like` (six
  surrogate strings, an adjacent high+low pair staying two code points,
  no U+FFFD, the length arithmetic, three bytes-like kinds and three
  refusals compared with `re`) and an updated
  `test_escape_type_error`.

### Docs checked

- `spec/docs/api.md:16-18` ("`rurex.escape(pattern) -> str | bytes` ...
  mirroring `re.escape` for both types") — now true for the argument
  kinds too; `rg -n "escape" spec/docs` returns 28 lines over 9 files,
  all about escaping in other contexts or this entry, none contradicting
  the change.
- `make docs-check` passes.

### Future-task notes

- `[open]` A `str` subclass that overrides `translate` is escaped through
  its code points, where `re.escape` calls the overridden method; no
  issue tracks this.
