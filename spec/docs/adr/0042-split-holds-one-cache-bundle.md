# `split` holds one cache bundle around its whole loop

Date: 2026-12-11
Status: accepted

## Context

`Engine::with` lends a search one of an engine's four cache bundles and
takes it back when the closure returns: two atomic operations on a
padded slot per use (ADR-0030). The general `sub` path took one bundle
per match until PR #9 moved the take outside the loop (`spans_at_text` /
`spans_at_bytes`). `split_from` kept the old shape: each piece called
`captures_spans_text`/`captures_spans_bytes`, which enters `Engine::with`
for one capture search and returns it.

A split of one large document pays that per piece, and so does a corpus
run over many short posts, but a post also costs a Python method call, a
window conversion and a result list, so the per-piece share of that row
is small. Both shapes were measured on the benchmark host with the
paired driver and its two floors, 6 samples. `one call` is the
`synthetic` form `split-str` (256 KB, 49,933 pieces per call), `corpus`
is `telegram --op split` (1M posts, 1.34M pieces):

| row | wall | instructions |
|---|---|---|
| one call, 1 thread | -9.20% [-9.55, -8.89] | -4.79% |
| one call, 4 threads | -7.73% [-7.92, -7.54] | -6.02% |
| corpus, 1 thread | -0.37% [-0.79, +0.10] | -0.49% |
| corpus, 4 threads | -1.04% [-1.71, +0.04] | +1.68% |

The floors, measured in the same runs on the same rows: sampling
(`--aa`) +0.17% at one thread and +0.42% at four on the one-call row,
+0.26% and -2.24% on the corpus row; layout (the same source rebuilt
with `-C llvm-args=-align-all-functions=5`) -3.10% and -1.46% on the
one-call row, -0.18% and +0.14% on the corpus row. The one-call delta is
outside both floors on both thread counts; the corpus delta is inside
them, so that row cannot separate the change from noise either way. Its
instruction ratio is over the whole point process, corpus load included,
so it understates the loop's share.

## Decision

1. **`split_from` takes one bundle for the whole loop**, in both the
   text and the bytes arm, and calls `spans_at_text`/`spans_at_bytes`
   inside it, exactly as `substitute` does. The step is the same
   `cpython_step` over the same helper; only the take/put moves out of
   the loop, so searched counts and results are unchanged.
2. **The pieces are built while the bundle is held.** A `split` result
   allocates Python objects, so a garbage-collector finalizer can run
   inside the held scope and call back into the same pattern. That is
   safe because the scope owns the bundle exclusively, not because of
   the GIL: a nested call takes another slot, or the busy path when all
   four are held (ADR-0030), and never this bundle.
3. **The per-piece cost is measured on the one-call shape**, because the
   corpus row cannot see it. `split-str` was added to
   `benchmarks/synthetic.py` for that, and the results above are from
   `benchmarks/ab.py --bench synthetic --forms split-str`.

## Alternatives rejected

- **Keep one bundle per piece.** Measured above: 9.2% of a single 256 KB
  split at one thread, well outside both floors, and nothing gained on
  the corpus row. PR #9 removed the same shape from `sub`.
- **Decide on the corpus row alone.** It fails a pre-registered -2%
  threshold and sits inside both floors; it says the corpus workload is
  call-bound, not that the change does nothing.
- **Detach the GIL around the whole split loop.** The loop builds Python
  values per piece, and `split` has no literal-template path that scans
  without calling back. A release would need the spans collected first,
  which is the shape ADR-0022 rejected for the general `sub` path.
