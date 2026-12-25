## Report on task: fullmatch on a verbose pattern that ends in a comment

### Done

- `Pattern.fullmatch` on a pattern whose last line is a verbose comment
  (`rurex.compile("a|ab # c", rurex.X).fullmatch("ab")`) returned `None`
  where `re` matches `(0, 2)`. The whole-window engine was built from the
  text `\A(?:` + pattern + `)\z`; under verbose mode the comment swallowed
  `)\z`, the build failed, `.ok()` hid it, and a search with a span check
  answered from the leftmost-first match.
- Added `Engine::new_whole` (`src/engine_cache.rs`), which parses the
  pattern and wraps the parsed pattern in `\A` and `\z` before building, so
  no text can swallow the wrap. `new` and `new_whole` share one builder and
  one error mapping.
- `Regex::anchored` and its `Option<Inner>` cell are now `Regex::whole`
  over a cached `Result<Box<Engine>, String>`, built by `Regex::variant`
  together with `start_anchored`. A failed build raises `RuntimeError`
  with the message cached, like the start-anchored engine; the search
  fallback is removed from the text and the bytes paths of `fullmatch_from`.
- `start_anchored_cache` is now `variant_cache`; its two unit tests keep
  their meaning.
- Added `tests/test_fullmatch_verbose_comment.py` (explicit cases for str
  and bytes, the `X` flag, leading `(?x)`, group spans, windows, a
  non-verbose trailing `# c`; a corpus comparison with `re` that counts
  what it compared; a size-limit edge test for str and bytes) and a Rust
  unit test for `new_whole`.
- Red evidence. On the old code (`git archive HEAD` built with
  `maturin develop --release --features counters`),
  `.venv/bin/python -m pytest tests/test_fullmatch_verbose_comment.py -q
  -k "not size_limit"` gave 23 failed, 8 passed, 2 deselected (the corpus
  test among the failures, first on `(abc)+? # c` under `VERBOSE`). The two
  size-limit tests did not finish within 100 s on the old code (the cause
  was not investigated). The file has 33 tests.
- Size limit. The wrap adds two assertions, so a pattern just under the
  10 MiB NFA limit (`a{326334}\pL`) compiled but its whole-window engine
  did not. With the limit still applied, the final size-limit tests failed
  for str and bytes with `RuntimeError: ... Compiled regex exceeds size
  limit of 10485760 bytes`. `Engine::new_whole` now builds with no NFA
  size limit, since `Engine::new` has already applied it to the same
  pattern. With that, the two tests pass at the largest N that compiles
  and the three below it, so no other limit (reverse NFA, one-pass, DFA)
  fails the build there.

### Docs checked

- `spec/docs/api.md:388` — `fullmatch` with `pos > 0` anchors an explicit
  `^`/`\A` at the window start; the variant is the whole-window engine —
  read `src/regex.rs:fullmatch_from`, which runs the engine over
  `hay = &s[pb..eb]`, and ran `tests/test_fullmatch_verbose_comment.py`.
- `spec/docs/architecture.md:234` — the whole-window engine is composed on
  the parsed pattern, built with no NFA size limit, and a failed build
  raises — read `Engine::new_whole`, `Regex::variant`, and ran the
  size-limit edge tests.
- `spec/docs/architecture.md:136` — `search_from` and `fullmatch_from`
  (the whole-window engine) pass `eb - pb` to `maybe_detach`, with no
  anchored/fallback branch — read `src/regex.rs:fullmatch_from`, which
  passes `hay.len()` for `hay = &s[pb..eb]` and `&b[pb..eb]`.
- `spec/docs/architecture.md:318` — "The `fullmatch` and start-anchored
  engines are built on first use and own their own slots" — still true:
  `Regex::whole` and `Regex::start_anchored` are `OnceLock` cells.
- `spec/docs/testing.md:31` — the new test file, its skip rule and its
  floors — read the test; ran `pytest tests/test_fullmatch_verbose_comment.py`
  (counts printed once: 6595 compared, 3111 matched, 1174 compile skips,
  256 baseline skips). A pair is skipped when either side rejects the
  pattern, with or without the comment, or when rurex and `re` disagree on
  `fullmatch` of the pattern without the comment.
- `spec/docs/testing.md:203` — the engine-config values to re-check on a
  crate bump are `NFA_SIZE_LIMIT` and `Engine::builder`, not a line range
  — read `src/engine_cache.rs`.
- `spec/report/2026/10/16/report-1792104576-test-suite.md:66` — the
  untested `fullmatch` fallback item is `[acted]`; `rg -n
  '\[open\]|\[needs-decision\]' spec/report/` found no other item this
  change resolves (the `fullmatch`-on-window item in
  `2026/11/26/report-1795714579-o1-window-ascii.md` is a different issue).
- `README.md`, `spec/docs/overview.md`, `spec/docs/dev.md` — searched for
  `fullmatch`, `anchored`, `fallback`, `span check` and `\A(?:`; no claim
  about the whole-window engine's construction.

### Spec amendments

- None.

### Future-task notes

- [acted] In verbose mode `rurex.compile("[#]b", rurex.X)` raises
  "unterminated character set", where `re` compiles it: the engine reads
  `#` inside a class as a comment. This is a compile-verdict gap in the
  verbose translation, separate from `fullmatch`; the corpus test skips
  such pairs. Resolved by `report-1797937739-verbose-class-members.md`:
  a class reads whitespace and `#` as members under `VERBOSE`.

### Tooling/process

- The new test and the other oracle-based tests need the genuine stdlib
  `re`: run them in a pytest process that does not collect
  `tests/cpython` (`make test-all` does).
