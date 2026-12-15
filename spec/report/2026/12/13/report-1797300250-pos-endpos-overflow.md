## Report on task: pos/endpos overflow message differs from re (issue 79)

### Done

- `pos` and `endpos` are now extracted as a new `WindowIdx` type
  (`src/regex.rs`) whose `FromPyObject` performs CPython's own conversion
  — `PyNumber_Index`, then `PyLong_AsSsize_t` — so an int beyond
  `Py_ssize_t` raises `OverflowError: Python int too large to convert to
  C ssize_t`, and an object whose `__index__` raises keeps its own
  error (PyO3's `isize` extraction would have said "C long").
  Every windowed method (`search`, `match`/`prefixmatch`, `fullmatch`,
  `findall`, `finditer`, `scanner`, `count`) takes it, and the in-range
  behaviour is unchanged.
- Because the default is no longer a literal, each of those signatures
  carries `text_signature = "($self, string, pos=0, endpos=None)"`: the
  `$self` keeps PyO3's shape, so the unbound signature is
  `(self, /, string, pos=0, endpos=None)` and the bound one
  `(string, pos=0, endpos=None)`.
- New tests in `tests/test_error_parity.py`:
  `test_pos_endpos_overflow_uses_cpython_ssize_message` (every windowed
  method, `pos` and `endpos`, both signs, plus `re`'s exact text),
  `test_pos_endpos_keeps_the_index_protocol_errors` (a raising
  `__index__`, a float, a str and `None`, compared with `re` where it has
  the method, plus bool and int-subclass windows) and
  `test_window_signatures_still_show_their_defaults`.

### Docs checked

- `spec/docs/api.md:123` (`search(text, pos=0, endpos=None)`) and the
  `pos`/`endpos` paragraph (an int beyond `Py_ssize_t` raises
  `OverflowError`) — searched with
  `rg -n "Py_ssize_t|OverflowError|pos = 0" spec/docs`: the type is
  documented, the wording is not, and the signature the document shows is
  preserved (pinned by the new signature test), so no edit was needed.
- `make docs-check` passes.

### Future-task notes

- `[open]` `endpos=None` passed explicitly is accepted, while `re`
  raises `TypeError`; that is the remaining half of the same argument
  handling (recorded in
  `report-1797129385-start-end-span-none.md`, needs a sentinel for
  `endpos`).
