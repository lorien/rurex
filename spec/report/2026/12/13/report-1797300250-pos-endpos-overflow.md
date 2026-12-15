## Report on task: pos/endpos overflow message differs from re (issue 79)

### Done

- `pos` and `endpos` are now extracted as a new `WindowIdx` type
  (`src/regex.rs`) whose `FromPyObject` remaps only the overflow: it
  still extracts `isize` (so the `TypeError` for a non-index argument and
  the in-range behaviour are unchanged), and an `OverflowError` becomes
  CPython's wording, `Python int too large to convert to C ssize_t`, as
  `PyNumber_AsSsize_t` produces it. Every windowed method
  (`search`, `match`/`prefixmatch`, `fullmatch`, `findall`, `finditer`,
  `scanner`, `count`) takes it.
- Because the default is no longer a literal, each of those signatures
  carries `text_signature = "(string, pos=0, endpos=None)"`, so
  `inspect.signature` still reads like `re`'s.
- New tests in `tests/test_error_parity.py`:
  `test_pos_endpos_overflow_uses_cpython_ssize_message` (nine call sites,
  `re`'s exact text where the interpreter has the method, the `TypeError`
  for a float and an in-range window) and
  `test_window_signatures_still_show_their_defaults`.

### Docs checked

- `spec/docs/api.md` (the `pos`/`endpos` contract: `OverflowError`
  beyond `Py_ssize_t`) — searched with
  `rg -n "Py_ssize_t|OverflowError" spec/docs`: the type is documented,
  the message is not, so nothing was stale. The signature rendering the
  document shows (`search(string, pos=0, endpos=None)`) is preserved and
  pinned by the new test.
- `make docs-check` passes.

### Future-task notes

- `[open]` `endpos=None` passed explicitly is accepted, while `re`
  raises `TypeError`; that is the remaining half of the same argument
  handling (recorded in
  `report-1797129385-start-end-span-none.md`, needs a sentinel for
  `endpos`).
