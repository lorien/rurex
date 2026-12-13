## Report on task: Match.expand rejects bytes-like templates that re accepts (issue 33)

### Done

- `Match.expand` (`src/match_.rs`) reads a bytes-mode template through
  `Cow`: an exact `bytes` is still borrowed in place, a `str` is still
  rejected with "cannot use a str template on a bytes match", and any
  other template (`bytearray`, `memoryview`, ...) is copied through its
  buffer with `bytes_like`, as `re` and `sub` accept it.
- `test_match_bytes_repr_and_expand` (`tests/test_match.py`) now
  compares `bytearray` and `memoryview` templates with `re`.

### Docs checked

- `spec/docs/api.md` `Match.expand` entry ("expand an `re`-style
  template") and "Bytes mode" (templates and bytes-like inputs) —
  searched with `rg -n "expand|bytes-like" spec/docs/api.md`: no
  document restricted the template to exact `bytes`, so nothing was
  stale; the behavior now matches the documented `re` model.
- `make docs-check` passes.

### Future-task notes

- A mixed-type template stays rejected (a `str` literal template on a
  bytes match), where 3.13 `re` joins it when the result is
  homogeneous; that is issue #83, not this one.
- The text path still uses `to_str()` and `from_utf8_lossy`, so a
  surrogate template or group raises "invalid piece"; that is #88.
