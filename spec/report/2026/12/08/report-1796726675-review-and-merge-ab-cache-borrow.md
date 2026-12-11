## Report on task: Review and merge of the cache-handoff and bytes-like borrowing work (PR #9)

### Done

- Reviewed PR #9 (per-pattern cache handoff, ADR-0030; in-place
  bytes-like haystacks, ADR-0031) against its ADRs and the code:
  handoff ownership and publishing, the busy-path LRU, nested `with`,
  `captures_anchored_at` with a stale `Captures`, engine-config parity
  with the `regex` crate, the GIL rule for borrowed buffers, and the
  export lifecycle. Posted the review as one comment.
- Pushed four review items to the PR branch: a guard that restores a
  cache slot whose bundle build panics (with a test that fails without
  it), a comment tying the hard-coded engine constants to the crate
  versions they copy, `overview.md` synced, and ADR-0030 scoped to
  `Regex` (not `RegexSet`).
- Added two forms to `benchmarks/synthetic.py` so the PR's claims became
  measurable with the project's own paired driver: `rotating-32` (a round
  over 32 compiled patterns) and `bytes-like-match` (`match(buf, pos)` at
  32 positions of a `bytearray`), with `Form.patterns`/`Form.mutable`,
  `digest_many` checksums, `ab.FORMS_DEFAULTS` and harness tests.
- Found and fixed a per-match cost the PR introduced: the general `sub`
  path entered `Engine::with` once per match. Hoisted one bundle around
  the loop (`spans_at_text`/`spans_at_bytes`), which halved
  `group-nonascii` (+11.76% to +5.45%), turned `zero-width` into a win
  (-4.43%) and removed the per-match GIL release churn.
- Measured everything on the benchmark host with the paired driver
  (`--aa` floors, 6-8 samples, checksums compared). The two claims hold:
  `rotating-32` 48.61 us to 0.27 us (-99.44%), `bytes-like-match`
  8.79 us to 0.17 us (-98.06%) at one thread, with the four-thread and
  free-threaded rows in the PR comments.
- Verified the two remaining deltas were build layout, not work: identical
  instruction counts (`cold-ucs4` 2,346.15M against 2,345.14M;
  `group-nonascii` 932.48M against 908.68M, i.e. 2.6% fewer), the same
  flat profile inside `utf8::simd::transcode_avx2`, a no-op source edit
  moving the rows by up to 1.6%, and an alignment-only rebuild
  (`-C llvm-args=-align-all-functions=5`) moving `group-nonascii` by
  -4.53%.
- Merged the PR as a rebase (five commits, `ecf147c`), rebuilt both
  virtualenvs so the installed extension is benchmark-ready again, and
  opened issue #10 for the floor problem the review exposed.

### Spec/ADR amendments

- None outstanding: ADR-0030, ADR-0031, `architecture.md`, `api.md`,
  `testing.md`, `overview.md`, `dev.md` and the ADR-0017/0019/0026/0028
  status lines all shipped inside the PR.
- Suggested by this work, not yet written: `dev.md`'s A/B paragraph should
  state that the `--aa` floor is a *sampling* floor only, and that a
  layout-shuffled floor is the one that bounds build-to-build deltas
  (issue #10).

### Future-task notes

- [open] Issue #10: the `--aa` floor cannot see build-layout noise. An A/A
  built with `-C llvm-args=-align-all-functions=5` moves `group-nonascii`
  by 4.5% on x86-64, so a sub-5% A/B claim needs an instructions
  comparison (`perf stat`) as second evidence, or must survive a re-layout
  (issue #10 records the numbers, the options and the PGO route).
- [open] `cold-ucs4` reads +4.9% on `regexus` and ~0% on the contributor's
  Apple Silicon host. Instruction counts say no extra work, so this is a
  per-target layout effect; it is unresolved only in the weak sense that
  no perturbation tried reproduced the exact 4.9% magnitude.
- [open] The general `sub` path now holds the GIL for its whole loop,
  because a callable `repl` runs inside it. The literal-template path
  still detaches. Worth measuring whether a group-reference template over
  a large document lost any thread scaling against the previous
  per-match detach (it removed 50k GIL release/acquire pairs, so the
  expectation is a gain, but it is unmeasured).
- [acted] `split_from` still enters `Engine::with` once per split through
  `captures_spans_text`. Same shape as the `sub` cost fixed here, small in
  practice, not measured. [acted — one bundle now wraps each split loop;
  measured on the benchmark host: -9.20% wall [-9.55, -8.89] and -4.79%
  instructions on one 256 KB split, -0.37% [-0.79, +0.10] on the telegram
  `--op split` row (ADR-0042).]
- [open] The contributor plans PGO release wheels. Note in that work that
  a checked-in profile is also the fix for the layout lottery, and that
  arm64 gains (up to ~30%) will not transfer verbatim to x86-64.

### Tooling/process

- `--aa` as a noise floor measures one build; an A/B compares two. Any
  structural change to `regex.rs` reshuffles layout under
  `lto = "fat"`/`codegen-units = 1`, so the honest floor needs a
  layout-shuffled build, not a rebuild of identical source.
- `perf stat -e instructions` is the cheapest layout-insensitive check and
  settled in one command what timing could not. Pin it (`taskset -c N`):
  the host mixes P and E cores and `perf` reports `cpu_core`/`cpu_atom`
  separately.
- The release profile strips symbols, so `perf annotate` needs a profiling
  build: `CARGO_PROFILE_RELEASE_STRIP=false
  CARGO_PROFILE_RELEASE_DEBUG=line-tables-only maturin build --release`.
- `rsync --delete` of a work tree onto the benchmark host deletes the
  side directories there (they hold only build artifacts, but it costs a
  rebuild); exclude `sides*` explicitly.
