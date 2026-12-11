# Spec Index

Catalog of the documents under `spec/docs/`. Recommended reading order:

1. [overview.md](overview.md) — what rurex is, scope, repository layout.
2. [conventions.md](conventions.md) — document, code, and commit
   conventions; the ADR convention.
3. [architecture.md](architecture.md) — crate structure, compilation and
   matching paths, error handling, safety rules.
4. [api.md](api.md) — the Python-visible API contract and its
   differences from `re`.
5. [dev.md](dev.md) — prerequisites and the local build/run loop.
6. [testing.md](testing.md) — the two test layers and the per-session
   final checks.

## Decision records

- [adr/0000-adr-format.md](adr/0000-adr-format.md) — the ADR format
  itself.
- [adr/0001-pyo3-maturin-toolchain.md](adr/0001-pyo3-maturin-toolchain.md)
  — PyO3 for bindings, maturin for build/packaging.
- [adr/0002-mirror-python-re-api.md](adr/0002-mirror-python-re-api.md) —
  API modeled on Python's `re`, Rust `regex` semantics underneath.
- [adr/0003-pypi-name-rurex.md](adr/0003-pypi-name-rurex.md) —
  distribution/import/crate name `rurex`; name claimed on PyPI with
  placeholder 0.0.1.
- [adr/0004-v0-api-surface.md](adr/0004-v0-api-surface.md) — the six
  v0 API surface decisions: no module functions, `prefixmatch`,
  `pos`/`endpos`, flag set, minimal `RegexSet`, `error(Exception)`.
- [adr/0005-hybrid-wheel-strategy.md](adr/0005-hybrid-wheel-strategy.md) —
  version-specific wheels for speed plus an abi3-py310 fallback wheel
  for rolling-release resilience; speed-tuned release profile.
- [adr/0006-module-functions-and-cache.md](adr/0006-module-functions-and-cache.md) —
  `re`-style module-level functions backed by a bounded FIFO pattern
  cache; supersedes ADR-0004 decision 1.
- [adr/0007-match-method.md](adr/0007-match-method.md) —
  `match` ships alongside `prefixmatch` with identical behavior,
  mirroring Python 3.15's dual naming; supersedes ADR-0004
  decision 2's "no `match` alias" clause.
- [adr/0008-pattern-class-name.md](adr/0008-pattern-class-name.md) —
  the compiled class is `Pattern` (no `Regex` in the public surface),
  with `re.Pattern` value semantics: equality/hash, weakref, typing
  subscription, read-only `groupindex`, `scanner`. Its scanner
  semantics (a `match()` miss consumes the rejected match) were revised
  by ADR-0026: a miss ends the scanner.
- [adr/0009-scanner-and-conformance-suite.md](adr/0009-scanner-and-conformance-suite.md) —
  `rurex.Scanner` mirrors `re.Scanner`; CPython's `test_re.py`
  vendored (pinned v3.13.5) as a conformance harness with an
  EXPECTED ledger accounting for every test.
- [adr/0010-rustregex-corpus-suite.md](adr/0010-rustregex-corpus-suite.md) —
  rust-lang/regex's `testdata/` corpus vendored (pinned to the
  Cargo.lock regex version) and run in two layers: binding
  conformance vs the corpus's expected spans, and parity vs
  stdlib `re` on identical inputs; EXPECTED ledger as in ADR-0009.
- [adr/0011-divergences-corpus-suite.md](adr/0011-divergences-corpus-suite.md) —
  `regex-engine-divergences` constructs vendored as inputs (not
  oracles): hard parity vs live `re` (mode L) and a discussion-mode
  engine-contract report vs recorded Rust answers (mode E).
- [adr/0012-simd-transcoder-and-detected-layout.md](adr/0012-simd-transcoder-and-detected-layout.md) —
  hand-written AVX2 UCS→UTF-8 transcoder (no new dependency) plus
  runtime-detected, self-validated PEP 393 offsets instead of
  hard-coded ones.
- [adr/0013-cold-str-required-prefix-prefilter.md](adr/0013-cold-str-required-prefix-prefilter.md) —
  compile-time required-first-byte prefilter over the UCS storage skips
  the cold transcode when no match is possible.
- [adr/0014-gil-released-transcode.md](adr/0014-gil-released-transcode.md) —
  releases the GIL around the cold transcode for source buffers of at
  least 32 KB, so long-document encodes overlap across threads.
- [adr/0015-single-parse-compile.md](adr/0015-single-parse-compile.md) —
  compiles first and validates only on rejection, and derives the
  first-byte prefilter on the first cold transcode, so an accepted
  pattern is parsed once.
- [adr/0016-per-match-object-cost.md](adr/0016-per-match-object-cost.md) —
  inline spans for up to four groups, group text built with the direct
  `str`/`bytes` constructors, and a name table only for patterns that
  name a group; the remaining per-match gap is PyO3 call machinery.
- [adr/0017-thread-local-capture-locations.md](adr/0017-thread-local-capture-locations.md) —
  one `CaptureLocations` per pattern per thread, keyed by a never-reused
  pattern id, so `search`/`finditer`/`sub` steps and grouped `findall`
  matches stop allocating a `Captures` per call (the scratch lives in
  the engine's cache bundle since ADR-0030).
- [adr/0018-free-threaded-per-call-cost.md](adr/0018-free-threaded-per-call-cost.md) —
  per-thread engine clones were measured and reverted: the shared engine
  pool is not what stops the free-threaded rows from scaling, per-call
  Python reference traffic is.
- [adr/0020-pattern-count.md](adr/0020-pattern-count.md) —
  `Pattern.count`, the one API addition beyond `re`: a counting call
  that builds no result object, defined as the length of the same
  iteration.
- [adr/0019-per-thread-engines.md](adr/0019-per-thread-engines.md) —
  supersedes ADR-0018: a cache the thread owns, not the shared pool, is
  what makes short-haystack scans scale on free-threaded Python;
  ADR-0018's refutation rested on a probe that recreated threads per
  round. Its per-thread clone design is superseded in part by ADR-0030.
- [adr/0021-conformance-suites-on-every-python.md](adr/0021-conformance-suites-on-every-python.md) —
  conformance suites run on every CI cell: the 3.13-triaged ledgers
  plus per-version drift tables for the live `re` oracle, and
  version-ranged skips for stdlib-only vendored tests.
- [adr/0022-whole-scan-literal-sub.md](adr/0022-whole-scan-literal-sub.md) —
  `sub`/`subn` with a literal template on a pattern that cannot match
  empty text take one `find_iter` scan that collects spans only; "can
  match empty" is the HIR's minimum length, computed lazily on first
  use.
- [adr/0023-surrogate-pass-utf8-results.md](adr/0023-surrogate-pass-utf8-results.md) —
  text results are surrogate-pass UTF-8 decoded one code point at a
  time, replacing the UTF-16 rebuild: only haystack-derived text is
  restored, and adjacent lone surrogates never merge.
- [adr/0024-pattern-error-name-by-version.md](adr/0024-pattern-error-name-by-version.md) —
  one pattern-error class under `error` and `PatternError`, named `error`
  before Python 3.13 and `PatternError` from 3.13, like `re`.
- [adr/0025-benchmark-encoding-regimes.md](adr/0025-benchmark-encoding-regimes.md) —
  Tests 10-19 sweep the haystack's storage kind and UTF-8 cache state
  (ASCII, UCS-1/2/4 cold and warm, `bytes`) at a fixed document, because
  the nine older tests only ever measure the zero-copy ASCII path.
- [adr/0026-start-anchored-match.md](adr/0026-start-anchored-match.md) —
  `match`/`prefixmatch` and the scanner's `match` ask a lazily built
  start-anchored engine instead of searching and filtering, so a miss
  stops at the start position; a scanner miss ends the scanner, as in
  CPython.
- [adr/0027-window-conversion.md](adr/0027-window-conversion.md) —
  one `pos`/`endpos` window helper for every text method: O(1) on ASCII
  `str`, and offset conversion counted from the window start. The
  non-ASCII `pos` walk was replaced by ADR-0035.
- [adr/0028-work-counters-test-hook.md](adr/0028-work-counters-test-hook.md) —
  a `counters` Cargo feature exposes `rurex._counters()`; the cost tests
  assert work counts instead of wall-clock ratios, and CI makes a missing
  counter a failure.
- [adr/0029-ab-result-checksums-and-workload-shapes.md](adr/0029-ab-result-checksums-and-workload-shapes.md) —
  every A/B point may report a result checksum, and the driver aborts
  when the two sides disagree; workload modules are one per measurement
  shape (findall-shaped corpus runs, single-call synthetic ones), with
  the `surrogate` document unit and one engine-independent UTF-8 warmer.
- [adr/0030-engine-cache-handoff.md](adr/0030-engine-cache-handoff.md) —
  supersedes the per-thread clone design of ADR-0019 and the scratch
  location of ADR-0017: each engine hands out up to four cache bundles
  through padded atomic slots, with a bounded per-thread table as the
  busy path, so rotating through many patterns no longer rebuilds a
  cold cache per call.
- [adr/0031-borrow-bytes-like-one-shot.md](adr/0031-borrow-bytes-like-one-shot.md) —
  one-shot calls read a bytes-like haystack in place through a held
  `Py_buffer` export instead of copying it, releasing the GIL only when
  the buffer is immutable; iterators keep a snapshot, strided views and
  the abi3 wheel still copy.
- [adr/0032-str-subclass-same-path.md](adr/0032-str-subclass-same-path.md) —
  a `str` subclass instance is read through the validated layout's
  non-compact `data` pointer, so stand-ins, the cold-`str` prefilter and
  the Rust transcode apply to it as to an exact `str`.
- [adr/0033-deferred-stand-in-collision-scan.md](adr/0033-deferred-stand-in-collision-scan.md) —
  the check that a UCS-4 haystack holds both a lone surrogate and a real
  stand-in-block character runs as one scan at the first surrogate, not
  per chunk, so a surrogate-free haystack pays nothing for it.
- [adr/0034-window-bounded-transcode.md](adr/0034-window-bounded-transcode.md) —
  a cold non-ASCII `str` is transcoded (and prefiltered) for the call's
  `[pos - 1, endpos)` window only, and CPython's UTF-8 cache is filled when
  the same string is read through its end twice in a row; the warm `pos`
  walk that kept the non-ASCII lexer loop quadratic was replaced by ADR-0035.
- [adr/0035-warm-pos-from-ucs-units.md](adr/0035-warm-pos-from-ucs-units.md) —
  on a warm non-ASCII `str` the byte offset of `pos`/`endpos` is counted over
  the string's UCS units, from a per-thread cursor that holds a strong
  reference to the last large string (at least 16,384 units), so a
  `search(s, pos)` loop is linear at the cost of keeping that string alive.
- [adr/0036-constant-per-call-costs.md](adr/0036-constant-per-call-costs.md) —
  `RegexSet` scans release the GIL only from the 4 KB gate up, the module
  cache's per-thread front reuses its key buffer so alternating patterns
  allocate nothing, and parsed replacement templates are cached per
  pattern.
- [adr/0037-macos-in-ci.md](adr/0037-macos-in-ci.md) —
  macOS arm64 runs in its own workflow when code lands on `main`, on a
  release tag, or on dispatch, and a run whose jobs were cancelled before
  starting is re-run automatically, because an in-PR macOS cell would be
  red at random; the wheel matrix stays manylinux.
- [adr/0038-information-separators-in-whitespace.md](adr/0038-information-separators-in-whitespace.md) —
  a compile-time rewrite of `\s`/`\S` in `str` patterns adds the
  information separators U+001C-U+001F to match `re`, validating the
  unrewritten text so error positions do not move.
- [adr/0039-ascii-str-patterns-use-unicode-islands.md](adr/0039-ascii-str-patterns-use-unicode-islands.md) —
  in an `ASCII` `str` pattern (or `(?a:`) the same rewrite turns negated
  classes, `\S` `\W` `\D`, `.` and non-ASCII members into Unicode
  islands with ASCII-only folding, so they compile and match like `re`;
  the validator no longer reports invalid UTF-8.
- [adr/0040-stacked-quantifier-scan.md](adr/0040-stacked-quantifier-scan.md) —
  the `multiple repeat` scan of `compile` and `compile_set` reads the
  `VERBOSE` flag and scoped `(?x:` groups, braced escapes, counted
  quantifiers (`{,3}`, and a `{` without its `}` as text) and group
  openers the way `re` does, so a modifier separated from its quantifier
  by verbose space is a second repeat; a set reports its earliest invalid
  pattern; the divergences that remain are listed.
- [adr/0041-possessive-quantifier-warning.md](adr/0041-possessive-quantifier-warning.md) —
  a possessive quantifier still compiles as nested repetition but emits
  `rurex.PossessiveQuantifierWarning` for each modifier once the pattern
  has compiled, in `compile`, `compile_set` and `Scanner`.
- [adr/0042-split-holds-one-cache-bundle.md](adr/0042-split-holds-one-cache-bundle.md) —
  `split` takes one cache bundle for its whole loop like `sub`: -9.2%
  wall on a single 256 KB split, while the telegram `--op split` row has
  about one piece per call and cannot show a per-piece cost.
- [adr/0043-str-without-layout-reads-code-points.md](adr/0043-str-without-layout-reads-code-points.md) —
  when the PEP 393 layout is not validated, a `str` is read one code
  point at a time and transcoded like UCS-4, so lone surrogates keep `re`
  parity; a counting-build hook turns the layout off for tests.

Workflow files (report/ADR lifecycle, session workflow) live in
`spec/skills/`.
