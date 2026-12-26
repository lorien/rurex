# Testing

Two test layers: Rust unit tests next to the code, and a Python pytest
suite that exercises the module the way users do.

## Rust unit tests

Run: `cargo test`

- Live in `#[cfg(test)]` modules in `src/`.
- Cover flag translation, error mapping, and any pure-Rust helpers (e.g.
  backslash-substitution for `sub`).
- Must not require a Python interpreter.

## Python test suite

Run: `make test` (or `make build && pytest`; the extension must be
built into the running environment first). `make build` installs the
release build by default; `make build-debug` is available for a debug
artifact. `make build-test` installs a release build with the `counters`
feature, which the work-counting tests need (see "Work-counting tests").

- Files: `tests/test_*.py`.
- Cover every public name in `spec/docs/api.md`: compilation, flags,
  search/match/fullmatch/is_match, findall/finditer, split/sub/subn,
  Match accessors, `rurex.error` on bad patterns, and `str`/`bytes` modes.
- Where `re` and `rurex` agree on semantics, compare outputs against the
  `re` module in the test to lock in compatibility.
- Where they differ (no backreferences/lookaround), assert the documented
  failure mode (`rurex.error`).
- `tests/test_fullmatch_verbose_comment.py` compares `fullmatch` with `re`
  on a verbose pattern that ends in a comment, over the rust-regex corpus
  (`tests/rustregex/corpus.py`) with ` # c` appended. It needs the genuine
  stdlib `re`, so like the other oracle-based tests it never shares a
  process with `tests/cpython` (see "Oracle guard"). A pair is skipped when
  either side rejects the pattern, with or without the comment, or when
  rurex and `re` disagree on `fullmatch` of the pattern without the
  comment; the test counts what it compared and fails below a floor.
  The same file pins a pattern at the engine's size limit, where
  `fullmatch` must still work.
- `tests/test_verbose_class_members.py` compares whitespace and `#` as
  class members under `VERBOSE` with `re`: the reported rows, ranges, the
  characters the engine skips (ASCII and Unicode), scoped `(?x:` and
  `(?-x:` groups, `bytes` patterns, `compile_set`, errors elsewhere in the
  pattern, the message and position of a bad character range (with and
  without `VERBOSE`), and every class body of up to four atoms of a fixed
  alphabet (for `VERBOSE` alone and with `ASCII` and `IGNORECASE`). The
  last counts what it compared and fails below a floor. It excludes only
  the bodies the engine reads differently from `re` for a reason other
  than verbose mode (`engine_differs` in the file: a body with `--`, a
  body that starts with `]-` or `^]-`, and the body `^` when a suffix
  with a `[` follows). The same file pins the answers for classes that
  the engine reads differently from `re` (`ENGINE_VERBOSE_READING`): they
  are the answers from before verbose members were spelled. Like the other
  oracle tests it needs the genuine stdlib `re`.

When a test compares an error message with the running interpreter's
`re`, run it on Python 3.10 as well before you push. The wording of `re`
differs between versions, and CI runs 3.10.

### Work-counting tests

Cost guards (a miss stops at the start position, a `pos` near the end of
an ASCII text is not walked, a loop does one engine call per match,
`finditer` and a scanner's `search` release the GIL once per batch and
not for the first match, a stop at the last match does not search the
text after it, a `search` of a short window of a large haystack keeps the
GIL, a `Match` read copies only its piece of a bytes-like haystack, a
one-shot call reads one in place, only `bytes` data releases the GIL in a
one-shot call, a rotation through many patterns builds no new search
state) assert counts, not wall-clock time. They use the `counted(fn)`
fixture from `tests/conftest.py`, which runs `fn` and returns the
`rurex._counters()` dict (`walked`, `transcoded`, `anchored`, `searched`,
`copied`, `caches`, `detached`, `scanned`, `waited`).
`_counters` exists only in a build with the `counters` Cargo feature, so
the tests skip on a plain build; with `RUREX_REQUIRE_COUNTERS=1` the
skip becomes a failure. CI and `make test-all` set it. Do not add
`perf_counter` ratios to `tests/`; time belongs in `benchmarks/`.

The same build carries `rurex._layout_off(bool)`, which makes the PEP 393
layout detection answer "failed", so the path a `str` takes
without it is tested on an interpreter where detection succeeds. The
`layout_off` fixture in `tests/conftest.py` sets and clears it, and the
skip and `RUREX_REQUIRE_COUNTERS` rules above apply to it.
`tests/test_no_layout.py` runs the differential surrogate and `str`
subclass tests again under it.
`tests/test_legacy_str.py` covers the one such path that needs no hook, a
legacy `str` that was never readied (`Stored::Unknown`); it exists only on
CPython 3.10 and 3.11, so the test skips elsewhere.

### Benchmark harness tests

`tests/test_bench_harness.py` tests the pairing, the worker lifecycle and
the stopping rule of `benchmarks/ab.py` with stand-ins, and drives real
`benchmarks/worker.py` processes through their protocol, with no timing
assertion. The tests that start a worker skip under the `counters` build,
which a worker refuses to time, so in `make test-all` they run in the last
pass, on the plain release build.

## Final checks (per session, before committing)

1. `cargo fmt --check` and `cargo clippy --all-targets -- -D warnings`
   (also with `--features counters`) — clean.
2. `cargo test` — pass.
3. `make test-all` — pass. It builds the counting test extension, runs
   the pytest suite with `RUREX_REQUIRE_COUNTERS=1`, runs each
   conformance suite in its own process (see "Oracle guard" below),
   reinstalls the plain release build and runs the suite against it once
   more, which leaves the installed extension benchmark-ready; the
   work-counting tests skip in that last run.
4. `make docs-check` — the documentation checks: the 80-column wrap,
   relative links, and the artifact count in `dev.md`. Once the report
   exists, `make docs-report` adds the gate that the change's report
   carries a `Docs checked` section (see `skills/doc_sync.md`). The
   tree-wide run is item 4, not `pytest`: the
   unit tests read no document contents (one of them lists the tracked
   files to check the exclusion list), so an interpreter cell cannot fail
   for a document.
5. `python -c "import rurex"` — imports cleanly in a fresh interpreter.
6. No hard-coded credentials anywhere in the change.
7. If the work publishes benchmark numbers: they were measured on the
   benchmark host (`web@regexus`), not on a development machine, and
   `benchmarks/results.json` names that host and the extension hashes.
   See "Benchmarks" in `dev.md`.

`make check` runs items 1–4 in order.

CI runs the same checks on every push and PR to `main`
(`.github/workflows/ci.yml`): the `rust` job covers items 1–2, the
`python` job builds the extension with `maturin develop --release
--features counters` (as `make build-test` does), runs `pytest` with
`RUREX_REQUIRE_COUNTERS=1` (item 3), and
runs the conformance suites (below) on every matrix cell, Python
3.10–3.15 plus the free-threaded builds. The `docs` job runs
`tools/check_docs.py` (item 4): the wrap rule, links, the artifact
count, and the `Docs checked` section of the
change's report (`skills/doc_sync.md`). The 3.13 and 3.14t cells then
build the release wheel, install it from the built file, check that it
carries no `_counters` and that its metadata still names the declared
keywords and classifiers, and run the suite again: that is the
configuration users install (issue #4). Runs and logs:
https://github.com/lorien/rurex/actions

macOS arm64 runs in its own workflow (`.github/workflows/macos.yml`), on
a push to `main` that touches `src/`, `tests/` or a build file, on a
release tag, and on `workflow_dispatch`; never on a pull request. A
hosted arm64 macOS job that cannot acquire a runner within about 15
minutes is cancelled before its first step, so a per-PR cell would be red
at random. The workflow runs the `rust` steps above plus the
3.10, 3.13 and 3.14t cells of the `python` job, and 3.13 also builds the
release wheel. Both build the extension with `maturin develop --release
--features counters`, as `make build-test` does. It tests the source
install `README.md` documents, since no macOS wheel ships.
`.github/workflows/macos-retry.yml` re-runs the failed jobs when every
non-successful job was cancelled, and leaves a real failure alone.

## Oracle guard: never share a process with the `re` shim

`tests/cpython/conftest.py` replaces `sys.modules["re"]` with rurex
for the rest of the process. The parity layers (Layer B, Mode L) use
stdlib `re` as their oracle, so in a shared process they would
compare rurex with itself and pass vacuously — green, and no longer
testing anything. Run the CPython harness and the oracle-based suites
as separate pytest invocations; `make test-conformance` does exactly
that, one process per line.

`tests/re_guard.py` fails loudly if `re` is not the module CPython
ships (provenance via `__spec__`/`__file__`, plus CPython-only
attributes), independent of what replaced it. It runs at conftest
import (`tests/conftest.py`) and, authoritatively, where the oracle is
bound (`tests/rustregex/parity.py`, `tests/divergences/red_live.py`):
the shim is installed during collection, after the root conftest has
run, so the binding site is the check that catches a mixed
invocation. `tests/test_re_guard.py` covers the detector against
non-rurex fakes.

## CPython conformance harness

Run:

    .venv/bin/python -m pytest tests/cpython/vendored_test_re.py -q

CPython's own `test_re.py` (plus its `re_tests.py` data), vendored
verbatim from the `v3.13.5` tag with a provenance header.
`tests/cpython/conftest.py` installs a shim so `import re` resolves
to rurex (`__name__="re"`, `Pattern`/`Match`/`Scanner`, module
functions, `_compile`) and stubs the `test.support` helpers the file
imports. Not collected by a plain `pytest` run — invoke explicitly,
and never in the same pytest process as an oracle-based suite (see
"Oracle guard" above).

The vendored file is 3.13's, so a test that fails only because the
running interpreter's stdlib lacks the behavior it probes is skipped
outside the versions that have it (`INTERPRETER_VERSIONS` in the
conftest, one reason each).

Every other test either passes or is listed in the `EXPECTED` ledger in
the conftest with a bucketed reason: by-design (citing
`spec/docs/api.md`),
CPython internals, harness artifacts, or a named follow-up task
(error-message parity, buffer-protocol haystacks). Closing a gap
means removing the ledger entry in the same commit. When bumping the
vendored tag, re-triage and refresh the ledger.

## rust-regex corpus conformance (two layers)

Run:

    .venv/bin/python -m pytest \
      tests/rustregex/vendored_corpus_engine.py \
      tests/rustregex/vendored_corpus_parity.py -q

rust-lang/regex's own `testdata/` corpus (1,203 TOML cases), vendored
verbatim at the tag matching the `Cargo.lock` regex version — see
`tests/rustregex/PROVENANCE.md`. Not collected by a
plain `pytest` run. Two layers:

- **A — binding conformance** (`vendored_corpus_engine.py`): rurex's
  Python-visible results vs the corpus's expected byte-offset spans;
  exercises the glue upstream CI never runs (flag translation,
  anchored/VERBOSE pattern wraps, `pos`/`endpos` windows, byte→char
  span conversion, iteration advancement, str/bytes duality).
- **B — parity** (`vendored_corpus_parity.py`): the same inputs
  through rurex and stdlib `re`; both must agree on the compile
  verdict and the full match iteration. A disagreement is a bug or a
  ledger row.

Every non-passing case is a row in `tests/rustregex/EXPECTED.md`
(bucketed: unmapped / by-design python-parity / by-design
engine-semantics / by-design rurex-superset / corpus-ahead-of-pinned
-crate / follow-up); the harness enforces exhaustiveness in both
directions. Regenerate the ledger with
`python tests/rustregex/gen_expected.py` after driver changes or
corpus re-vendoring, then re-review the diff. When `Cargo.lock`'s
regex version bumps, re-vendor the corpus at the matching tag and
re-triage, and also re-check the two engine-config values `Engine::new`
copies from the crate (`NFA_SIZE_LIMIT` and `Engine::builder` in
`src/engine_cache.rs`) against the new `regex::builders`: the 10 MiB
`nfa_size_limit` and the 2 MiB `hybrid_cache_capacity`. The size limit
is pinned by `engine_agrees_with_the_regex_crate` (the `\pL{1000}`
case trips it); the cache capacity is observable from no test at all,
so that line is read by hand.

The ledgers are the Python 3.13 baseline, and `gen_expected.py` runs
only on 3.13. The live-`re` oracle answers some cases differently on
other versions (3.10 lacks possessive quantifiers and atomic groups;
3.14 added `\z` and `\B` on the empty haystack). Those cases are
listed in the `DRIFT` table of `tests/rustregex/expected.py` and
`tests/divergences/red_expected.py`, applied by `tests/oracle_drift.py`.
Add an entry when a new Python version changes an oracle
answer; the suite fails on a missing or stale entry.

Any other test that gives one pattern to both `re` and rurex must use
syntax that both accept on every supported Python. For the end of the
text, write `$` on a haystack with no newline: `re` accepts `\z` only from
3.14, and rurex rejects `\Z`. Run a new parity test on a Python older than
3.14 before you push it.

## regex-engine-divergences corpus (two modes)

Run:

    .venv/bin/python -m pytest \
      tests/divergences/vendored_divergences_live.py \
      tests/divergences/vendored_divergences_engine.py -q

539 curated constructs from
`Kristofp/regex-engine-divergences` (MIT, pinned snapshot — see
`tests/divergences/PROVENANCE.md`), each chosen because real engines
disagree on it. Not collected by a plain `pytest` run. The tests are
**inputs, not oracles**.

- **Mode L — live parity:** each construct through rurex and
  stdlib `re` on this interpreter (finditer; i/m/s/x flags). Hard
  comparison with EXPECTED-ledger discipline; a mismatch is a bug or
  a ledgered by-design family.
- **Mode E — engine contract:** rurex vs the upstream-recorded Rust
  answers (byte indices normalized to characters), as a *discussion*
  report — mismatches are classified as documented adjustments or
  version drift, never auto-failures; only unexplained `discuss`
  rows would require a ledger entry.

Regenerate the ledger with `python tests/divergences/gen_expected.py`
after driver changes or re-vendoring, then re-review the diff.
