## Report on task: Malformed \g<...> group names raise re's pattern error (issue 37)

### Done

- `src/template.rs`: `parse` now validates the name inside `\g<...>`
  before looking it up. Empty names keep `missing group name`; names
  that are not identifiers (text mode: `str.isidentifier()`, bytes mode:
  ASCII identifier) raise `bad character in group name '...'` at the
  first character inside `<`, with `bytes` names shown as escaped bytes.
  A valid but unknown name still raises `IndexError: unknown group name`.
- `src/flags.rs` exposes `is_identifier` and `name_display` to the
  template parser; `src/regex.rs` passes the pattern's bytes mode into
  `template::parse`.
- `tests/test_error_parity.py`: added malformed-name rows to
  `TEMPLATE_EXPECTED` (str templates, including a valid unicode name)
  and `test_template_malformed_names_cover_expand_sub_and_bytes`, which
  covers `Match.expand`, `sub`, `subn` and bytes templates.
- `spec/docs/api.md`: the Template errors section now states that names
  are validated before lookup and describes the two error shapes.

### Docs checked

- `spec/docs/api.md:307` — Template errors paragraph said only the
  unknown-name `IndexError` quirk; updated to cover malformed-name
  `PatternError` and bytes display. Verified with `check_docs.py` and the
  new tests.
- `spec/docs/api.md:372` — conditional-group wording describes pattern
  `(?P<...>` group names; no change needed (template names are a
  different syntax). Verified by reading the section.
- `python3 tools/check_docs.py` and `python3 tools/check_docs.py --base
  origin/main` pass.

### Tooling/process

- `cargo test` cannot link on this box (`unable to find library
  -lpython3.12`); Python tests ran against a debug `maturin develop`
  build: 2737 passed in the touched suites.
