## Report on task: raise on lone surrogate plus real stand-in character

### Done

- The transcoder now raises `UnicodeEncodeError` when a UCS-4 haystack
  holds a lone surrogate and a real U+F0000..U+F07FF character, in either
  order. This matches what api.md already said. The issue was recorded
  in report-1795710444-sub-surrogate-parity.
  - Scalar kernel (`utf8.rs`): a block character that comes after a
    mapped surrogate now raises. A block character that comes first
    turns mapping off, so a later surrogate raises, as before.
  - AVX2 kernel (`utf8/simd.rs`): UCS-4 chunks with no surrogate get a
    block check, `has_stand_in_block` (`(v & 0xFFFFF800) == 0xF0000`).
    It runs only while mapping is still possible. `scalar_into` gets the
    same raise as the scalar kernel.
- Added `tests/test_surrogate_stand_in_collision.py` (829 cases): 9
  APIs, both orders, gaps up to 20000 characters (the GIL-released
  path), a block character alone (parity with `re`), and opted-out
  patterns. Before the fix, 325 cases failed (`DID NOT RAISE`).
- Added Rust tests: scalar verdicts, and an AVX2-vs-scalar comparison
  over every position pair up to length 48, plus a fuzz test. The AVX2
  tests run only on x86_64.
- arm64 timings (scalar kernel) are within 2–4% of the previous ones,
  which is in the noise range. The scalar loop does no extra work per
  unit.

### Spec/ADR amendments

- api.md: the stand-in note now says that a haystack holding both a lone
  surrogate and a real character from the stand-in block raises, in
  either order, and that a block character alone is ordinary text. The
  earlier wording ("a haystack that already contains a character from
  that stand-in block") described a raise the code never did.

### Future-task notes

- [acted] The AVX2 change was not compiled or run on the development
  host (arm64, no x86_64 std). CI (`ubuntu-latest`, x86_64) does the
  first build and runs the AVX2-vs-scalar tests. Check that job before
  you release. CI run 46404950338 built and tested it on x86_64.
- [acted] Measure the cost of the AVX2 per-chunk block check
  (`has_stand_in_block` in `src/utf8/simd.rs`) on an x86_64 host with
  AVX2. Measured on the benchmark host `regexus`: 2.6% of the cold
  UCS-4 transcode at 200k characters (95% CI [2.1, 3.9]) and 3.8% at
  50k, from a back-to-back comparison against a build of the same source
  with the check stubbed out. Done in ADR-0033: remeasured at 5.25% of a
  256 Ki-character cold UCS-4 call (6.99% of its instructions) and then
  removed from the hot loop by scanning the buffer once at the first
  surrogate, after which the build executes the same instructions as one
  with the check stubbed out (-0.08%, +0.94% on a repeat; run-to-run
  instruction noise for that workload is ~2%) and 6.0-6.4% fewer than
  `main` across two measurements (ADR-0033).
- [acted] The comment on `test_surrogates.py::test_stand_in_block_collision_raises`
  describes only the block-first order. The comment now states the
  rule: a lone surrogate plus a real block character, in either order.
- [open] When the cold-path prefilter (ADR-0013) rejects a haystack, it
  returns "no match" without a transcode. Thus a colliding haystack
  does not raise there. This is the same as `re`, which never raises,
  and it matches the existing behaviour for surrogates.

### Tooling/process

- None.
