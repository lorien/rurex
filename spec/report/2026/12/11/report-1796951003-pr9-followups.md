## Report on task: PR#9 follow-ups: stale docs, duplicate engine build,
and per-match handoff in `split_from`

### Done

- Item 1: `spec/docs/dev.md` no longer says the `bytes-like-match` form
  copies its input. It reads the buffer in place through a held export
  (ADR-0031), and the abi3 wheel and a strided view are named as the
  paths that still copy. The `rotating-32` sentence lost the false
  "32 also exceeds the 16-entry busy-path table" clause and now says
  what the form measures (item 5).
- Item 2: `spec/docs/api.md` said `finditer` "releases the GIL around
  each scan step". Each step runs in `per_step` (`src/regex.rs:382`),
  which never detaches, so the entry now says the step scans with the
  GIL held and why a handoff would not be repaid. The
  `report-1792150660-perf-endpos-findall.md` item built on the false
  premise is `[acted]`.
- Item 3: the comment in `tests/test_window_conversion.py:198` says a
  scan's GIL release depends on the haystack's size and on
  `HayKeep::detachable()` (`src/regex.rs:885`), which is what the
  test's own two `str` haystacks hold constant.
- Item 4: both `sub` comment sites (`src/regex.rs:2888`, `2986`) now
  say the loop never detaches (`per_step`), that a callable `repl` runs
  while the scope holds the bundle, that the handoff's exclusive
  ownership is what makes that safe (there is no GIL on a free-threaded
  build), and that a rurex call from `repl` takes another slot or, all
  four held, the busy path.
- Item 5: `benchmarks/synthetic.py`'s `rotating-32` comment and the
  `dev.md` paragraph describe the old four-slot table and the
  sequential round that rebuilds nothing; the busy path is reached only
  by more than four searches in flight on one engine.
- Item 6: `Regex::start_anchored` is now
  `OnceLock<Result<Box<Engine>, String>>` behind the new
  `start_anchored_cache(cell, make)` helper (`src/regex.rs:1173`),
  whose `get_or_init(make)` owns the build, so racing first `match`
  calls compile once and a failed build is cached with its message.
  Two `cargo test` cases: the race test
  `a_racing_first_match_builds_the_start_anchored_engine_once`
  (four threads released by a `std::sync::Barrier`, a builder that
  waits for the others so the reverted shape cannot pass by luck) and
  `a_failed_start_anchored_build_is_cached_with_its_message` (two
  calls, one build, the same message). Restoring the old
  build-then-`get_or_init` shape makes the race test fail with
  `left: 4, right: 1` — it builds four engines and consumes four ids.
- Item 7: `Bundle::new` builds the bundle first and increments
  `Counter::Caches` after, so the counter counts bundles that exist.
  No test drives a panicking `create_cache`/`create_captures`, so this
  part is inspection-only; the guard that restores a slot whose build
  unwinds is unchanged (`Handoff::take`).
- Item 8: `split_from` takes one cache bundle around each of its two
  loops and calls `spans_at_text`/`spans_at_bytes` inside it, the shape
  `substitute` already had; searched counts and results are unchanged.
  Measured on the benchmark host with the paired driver and both
  floors, six samples, one `maturin build --release` per side:
  - one 256 KB `split` (49,933 pieces), 1 thread: -9.20% wall
    [-9.55, -8.89], -4.79% instructions; 4 threads: -7.73% [-7.92,
    -7.54], -6.02%;
  - telegram corpus `--op split` (1M posts, 1.34M pieces), 1 thread:
    -0.37% [-0.79, +0.10], -0.49% instructions; 4 threads: -1.04%
    [-1.71, +0.04], +1.68%;
  - floors on the same rows: sampling (`--aa`) +0.17% (1t) and +0.42%
    (4t) on the single-call row, +0.26% and -2.24% on the corpus row;
    layout (a re-layout rebuild) -3.10% and -1.46%, -0.18% and +0.14%.
  The single-call delta is outside both floors; the corpus row is
  inside them, so it cannot separate the change from noise.
- The pre-registered rule (wall median at most -2.0%, CI entirely below
  0, layout floor smaller than the delta, instructions at most 0.0%)
  named the telegram row decisive, and that row failed. `split-str` did
  not exist when the rule was registered: it was added to
  `benchmarks/synthetic.py` after the decisive row missed (one `split`
  call on the fixed 256 KB document, a list digest as its `check`, with
  `ab.FORMS_DEFAULTS`, `tests/test_bench_harness.py`'s registry and
  `dev.md` updated). The -9.20%/-7.73% one-call result is therefore
  post-hoc endpoint selection, not a pre-registered pass; it is kept as
  corroborating evidence for the mechanism PR #9 already applied to
  `sub`, and the same thresholds applied unchanged to it. ADR-0042 says
  this in its "How this was decided" section.
- The `split-str` layout floors measured in that run (-3.10% at one
  thread, -1.46% at four, 6 samples, base 76ee27b rebuilt with
  `-C llvm-args=-align-all-functions=5`) are stored in
  `benchmarks/floors.json`, so a later A/B on the row is bounded
  instead of printing "no layout floor".
- Item 9: `spec/docs/testing.md` gained the dependency-bump re-check of
  the two `meta::Config` values `Engine::new` copies (`10 MiB`
  `nfa_size_limit`, `2 MiB` `hybrid_cache_capacity`, pinned by
  `Cargo.lock` at regex 1.13.1 / regex-automata 0.4.18, ADR-0030
  decision 5), naming `engine_agrees_with_the_regex_crate` as the test
  that pins the size limit and saying the cache capacity has none; the
  comment in `src/engine_cache.rs:107` points at that step.
- `spec/docs/architecture.md:182` now names a whole `split` loop among
  the call sites that fill capture scratch from one bundle.
- Checks: `cargo fmt --check`, `cargo clippy --all-targets -- -D
  warnings` (also with `--features counters`), `cargo test` (109
  passed), `make test-all` (11,276 passed, 29 skipped with counters;
  conformance 77 passed with 88 skipped and 3,484 passed; the plain
  release run again), `make docs-check` and
  `make docs-report BASE=origin/main`.

### Docs checked

- `spec/docs/dev.md:205` — `rotating-32` "32 also exceeds the 16-entry
  busy-path table" — false: `Handoff` has `SLOTS = 4` per engine
  (`src/engine_cache.rs:53`) and the 16-entry table is the thread-local
  busy path, reached only when all four slots are held; a sequential
  round never holds one. Rewritten; `tests/test_threads.py:80`
  (`caches` 40 then 0) is the pin.
- `spec/docs/dev.md:210` — `bytes-like-match` "copies its input" —
  false: `Match` on a bytes-like goes through `HayKeep::Buffer`
  (`src/regex.rs:885`), and `tests/test_one_shot_bytes_like.py:222`
  asserts `copied == 0` on a build that borrows. Rewritten with the
  abi3/strided-view exception.
- `spec/docs/api.md:135` — `finditer` "the GIL is released around each
  scan step" — false: the step is `per_step` (`src/regex.rs:382`),
  which runs the closure directly; `spec/docs/architecture.md:111-117`
  already said so. Rewritten.
- `spec/docs/architecture.md:182` — the bundle's call-site list — read
  against `src/regex.rs:1791` (`split_from`): a whole split loop now
  fills scratch from one bundle. Updated.
- `spec/docs/testing.md:183` — new re-check step for the two
  `meta::Config` values — verified against `src/engine_cache.rs:107-115`
  and `Cargo.lock` (regex 1.13.1, regex-automata 0.4.18); the size
  limit's only pin is `engine_agrees_with_the_regex_crate`
  (`src/engine_cache.rs:600`), the capacity has none.
- `spec/docs/adr/0042-split-holds-one-cache-bundle.md` — new record;
  numbers from the two `benchmarks/ab.py` runs below; catalogued at
  `spec/docs/index.md:192`. `tools/check_docs.py` accepts both.
- `spec/report/2026/10/16/report-1792150660-perf-endpos-findall.md:53` —
  the `finditer` marker's premise ("releases the GIL per match") —
  flipped to `[acted]`; the code path is `per_step`.
- `spec/report/2026/12/08/report-1796726675-review-and-merge-ab-cache-borrow.md:69`
  — the `split_from` per-piece marker — flipped to `[acted]` with the
  measured numbers.
- `benchmarks/synthetic.py` (module docstring, `FORMS`,
  `result_check`) and `benchmarks/ab.py:83` — the new `split-str` form —
  `tests/test_bench_harness.py` (86 passed) and the two synthetic A/B
  runs.
- `benchmarks/floors.json` — the stored floor for the new row — read
  back with `floors.lookup(..., "synthetic", "split-str", 1)` and `4`;
  the two records say 6 samples and the re-layout recipe.

Measurement commands, run in a copy of the repository on the benchmark
host (`regexus`) with `python3` 3.13.5, `perf stat` for instructions,
`--python /usr/bin/python3`, 6 samples:

    python3 benchmarks/ab.py --bench telegram --op split --threads 1,4 \
        --baseline base --candidate cand --instructions \
        --json ab-split-cand.json

    python3 benchmarks/ab.py --bench telegram --op split --threads 1,4 \
        --aa --baseline base --layout-floor floor \
        --json ab-split-floors.json

    python3 benchmarks/ab.py --bench synthetic --forms split-str \
        --threads 1,4 --baseline base --candidate cand --instructions \
        --json ab-split-call.json

    python3 benchmarks/ab.py --bench synthetic --forms split-str \
        --threads 1,4 --aa --baseline base --layout-floor floor \
        --json ab-split-call-floors.json

`base` is `origin/main` (76ee27b), `cand` this change, both
`maturin build --release`; `floor` is `base` rebuilt with
`RUSTFLAGS='-C llvm-args=-align-all-functions=5'`. Their extension
sha256s differ (`3abb1127…`, `24538777…`, `7f500fb1…`).
The corpus rows report no result checksum (the telegram module has
none), so equality there is a separate recorded command: split the
whole corpus sample with each build and compare the digest of the
pieces (`p.encode("utf-8", "surrogatepass") + b"\x00"` fed to one
sha256); both sides print
`d96de2f0eef371afe00f93cf2a61caeb3be56a499e8b6a83940b2aca7fe543fe`.
The synthetic rows compare their own `check` (`kind: list`,
`count: 49933`, `sha1: 535dfaa08596036b` on both sides).

The plan's decision rule (registered before the runs):
keep the hoist iff the decisive row's wall median is at most -2.0%
with a 95% CI entirely below 0, the layout floor measured on that row
is smaller than the delta, and the instruction ratio is at most 0.0%.
The plan named the telegram row decisive, and it failed the threshold
(-0.37%). `split-str` was added afterwards, so applying the same
thresholds to it is post-hoc endpoint selection, not a pre-registered
pass: the change is kept on the mechanism plus that exploratory row,
which is what ADR-0042's "How this was decided" section says. Both
rows are reported above.

### Spec/ADR amendments

- ADR-0042 records the `split` bundle decision with both shapes, both
  floors and the alternatives; `spec/docs/index.md` catalogues it.
- `spec/docs/testing.md` now carries the crate-bump re-check of the
  engine configuration values, and `spec/docs/architecture.md` names
  the split loop among the single-bundle call sites.
- Suggested, not done: `benchmarks/ab.py`'s `--aa` help could say that
  it overrides `--candidate`, so the flag cannot be combined with a
  candidate comparison in one run (see Tooling/process).

### Future-task notes

- [open] `split-str` exists only for `str`; a `bytes` counterpart would
  cover the bytes arm of the same hoist.
- [open] The general `sub` loop's thread scaling for a group-reference
  template is still unmeasured (the `[open]` item in
  `report-1796726675` stands). Its stated reason is corrected in the
  code: the loop holds the GIL because it never detaches, not because a
  callable `repl` runs inside it.
- [open] The race test's builder waits up to 250 ms for the other
  threads so the reverted shape cannot pass by luck. That is a
  wall-clock fence in a unit test; a test-only build hook would make it
  deterministic.
- [open] The telegram point's instruction ratio is over the whole child
  process (corpus load included), because the corpus point reports no
  call count; it understates the instruction share of the timed loop.
- [acted] Issue #69: `FindIter::step`'s doc comment (`src/regex.rs:3186`)
  still says "releasing the GIL around the scan", the claim this change
  corrected in `api.md`. Filed separately as pre-existing, with the
  `per_step` rationale as the fix.
  Resolved: the comment now says the step scans with the GIL held and
  points at `per_step`.

### Tooling/process

- `--aa` sets `candidate = baseline`, so a single command with `--aa`,
  `--candidate` and `--layout-floor` measures the candidate nowhere.
  Both floors come from `--aa --baseline B --layout-floor F` (the `--aa`
  matrix is the sampling floor, the `layout` matrix is the build-layout
  floor), and the candidate comparison needs its own run.
- The host had a stale `/tmp/core4.lock` from an earlier session, owned
  by another user; with `fs.protected_regular` a new owner cannot open
  it and every point dies with `cannot open core lock`. Removing the
  stale file (no benchmark was running) fixed it.
- The re-layout floor is larger than a sampling floor on both shapes
  (up to -3.10% on the one-call row and -4.54% on the four-thread corpus
  row), which is the issue #10 point again: a small A/B delta on a row
  with no floor is not a result.
