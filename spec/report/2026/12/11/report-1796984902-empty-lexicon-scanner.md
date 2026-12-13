## Report on task: Document that Scanner accepts an empty lexicon

### Done

- `spec/docs/api.md:197-202`: the `Scanner objects` section now records
  the empty-lexicon constructor divergence from `re`: an empty lexicon
  is a valid empty sequence of `(pattern, action)` pairs, so
  `rurex.Scanner([]).scan("abc")` is `([], 'abc')`, while
  `re.Scanner([])` raises `RuntimeError: invalid SRE code` on 3.10
  through 3.15 — CPython builds a compound `BRANCH` with no
  alternatives, and `_sre.compile` rejects it. The section's other
  constructor divergences are listed under Future-task notes and keep
  their own issues.
- `tests/test_zero_width.py:75-86`:
  `test_scanner_empty_lexicon_is_accepted_where_re_raises` pins both
  sides next to the existing lexicon parity case: rurex's
  `([], 'abc')` and `([], '')`, `lexicon == []`,
  `scanner.pattern == ""` and `match is None`, plus the stdlib
  `RuntimeError`. Only the stdlib exception type is asserted, since a
  message rewording on a newer interpreter is not this project's
  contract.
- No `src/` change: issue #71 is a documentation task, and rurex's
  acceptance of an empty lexicon is the behaviour the issue asks to keep.
- No ADR: ADR-0009 already records the scanner design and its compound
  pattern; nothing is superseded, revised, or decided afresh here.
- Verified the divergence's cause, not only its symptom:
  `python3 -c` building `SubPattern(s, [(BRANCH, (None, []))])` and
  calling `re._compiler.compile(p)` raises `RuntimeError: invalid SRE
  code` from `_sre.compile` at `re/_compiler.py:764` (3.13.5), which is
  exactly what `re.Scanner([])` constructs.

### Docs checked

- `spec/docs/api.md:186` — "`rurex.Scanner(lexicon, flags=0)` mirrors
  `re.Scanner`" — kept, and scoped by the new paragraph at 197, because
  the lexicon parity divergences that remain are tracked separately
  (issues #52 and #53). Verified by reading
  `Scanner.__init__` in `$(python3 -c 'import sysconfig;
  print(sysconfig.get_path("stdlib"))')/re/__init__.py` and by
  `re.Scanner([])` on six interpreters.
- `spec/docs/api.md:194-195` — "Attributes: `scanner` (the compiled
  compound `Pattern`), `lexicon`, `match`" — still true for an empty
  lexicon (`scanner.pattern` is `""`, `lexicon` is `[]`, `match` is
  `None`); pinned by the new test.
- `spec/docs/architecture.md:311,357` — `Scanner.scan` takes CPython's
  `str` extraction before the layout — unchanged, no code path touched;
  `rg -n 'Scanner.scan' spec/docs/architecture.md` and a read of
  `src/regex.rs`'s `scan` confirm it still describes the code.
- `spec/docs/testing.md:20-40` — the Python suite lives in
  `tests/test_*.py` and compares against `re` where they agree — the new
  case is one more file in that layer, with the agreeing half asserted
  against rurex and the diverging half against the stdlib; no new
  command or layer, so the document needed no edit.
- `README.md:44` — mentions `Scanner` only for the possessive warning;
  untouched and still true (`rg -n 'Scanner' README.md`).
- `spec/docs/overview.md:34` — stale, unrelated to this change
  (`re.Scanner` and module-level caching are listed as not provided since
  ADR-0006 and ADR-0009 supplied them); tracked, not corrected here.
- `spec/docs/index.md:47` — the ADR-0009 catalog line says
  "`rurex.Scanner` mirrors `re.Scanner`", which the new api.md paragraph
  now qualifies; tracked, not corrected here.

### Spec/ADR amendments

- [acted] Issue #75: `spec/docs/overview.md:34` — the "Out of scope" list
  still says module-level caching and `re.Scanner` "are not provided",
  though ADR-0006 added the module functions and ADR-0009 the scanner.
  The list needs a rewrite naming only what is genuinely out of scope
  (backreferences, lookaround, recursion, locale-dependent matching).
  Resolved: the bullet now names locale-dependent matching and points at
  `api.md`'s "Semantic differences from `re`" list.
- [open] `spec/docs/index.md:47` — the ADR-0009 summary claims
  "`rurex.Scanner` mirrors `re.Scanner`"; it should name the empty
  lexicon and the lexicon-shape differences, or point at api.md's
  `Scanner objects` section for them.

### Future-task notes

- The remaining scanner constructor divergences are already separate
  issues: #52 (a `list` is required where `re` takes any sequence), #53
  (entries must be tuples where `re` unpacks any pair), #60 (a `#`
  comment in a `VERBOSE` entry breaks the compound pattern) and #61
  (pattern errors report positions in the compound pattern). None of
  them touch the empty-lexicon path.

### Tooling/process

- [open] Issue #74: `spec/skills/report_tracking.md:43,48` and
  `spec/skills/work.md:21` instruct
  `grep -rn "\[open\]|\[needs-decision\]" spec/report/`; GNU grep reads
  `|` in a BRE as a literal, so the command matches nothing and exits 1
  while `rg -n '\[open\]|\[needs-decision\]' spec/report/` finds 252
  lines. Both files should say `rg -n` or `grep -rnE`.
