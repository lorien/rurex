## Report on task: escape() parameter is named string instead of pattern (issue 46)

### Done

- Renamed `escape`'s parameter from `string` to `pattern` in
  `src/lib.rs`, matching `re.escape(pattern)`, so a keyword call ported
  from `re` works: `rurex.escape(pattern="a.b")` is `'a\\.b'`.
  `rurex.escape(string=...)` now raises `TypeError`, as `re` does.
- Updated the function's doc comment and the `rurex.escape` entry in
  `spec/docs/api.md` (it said `escape(text)`).
- New test `test_escape_keyword_is_pattern_like_re` in
  `tests/test_module.py` compares both keyword forms with `re`.

### Docs checked

- `spec/docs/api.md:16` — `rurex.escape(pattern) -> str | bytes` now
  names the same parameter as the code; searched with
  `rg -n "escape\(" spec/docs README.md tests`: no other document names
  the parameter.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
