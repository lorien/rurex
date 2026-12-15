## Report on task: escape rejects a str containing a lone surrogate (issue 35)

### Done

- `rurex.escape` (`src/lib.rs`) now escapes a `str` through its
  surrogate-pass bytes and decodes the result the same way (the
  `crate::regex::str_surrogatepass` / `decode_surrogatepass` pair,
  ADR-0023), so a lone surrogate survives the per-character translate as
  it does in `re.escape`; before, `to_str()` failed and the result was
  built with `from_utf8_lossy`, which would have replaced it.
- A bytes-like argument (`bytearray`, `memoryview`, `array.array`) is now
  read through its buffer and escaped to `bytes`, as `re.escape` does;
  before it was a `TypeError`.
- New test `test_escape_keeps_a_lone_surrogate_and_reads_bytes_like` in
  `tests/test_module.py` compares both with `re`.

### Docs checked

- `spec/docs/api.md:16` (`rurex.escape(pattern) -> str | bytes`) — still
  accurate: a bytes-like argument returns `bytes`, and nothing in the
  document restricted the argument to an exact `bytes`. Searched with
  `rg -n "escape" spec/docs`: one hit, unchanged.
- `make docs-check` passes.

### Future-task notes

- A non-buffer argument keeps rurex's own `TypeError` message
  (`escape() argument must be str or bytes, not ...`) where `re` says
  `decoding to str: need a bytes-like object, X found`; the type is the
  same, the wording is not.
