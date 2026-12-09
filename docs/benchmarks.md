# Benchmarks: `rurex` vs `re`

Nine single-variable benchmark tests comparing the linear-time engine
to the standard library's backtracking engine, measured end to end from
Python — including every bit of object construction a real user pays
for. Every test varies exactly one parameter (stated in its title) and
every chart has two axes: the **variable parameter** on X and **time
per operation** on Y.

- **Test 1 — Scan vs haystack size:** rurex **×33–42 faster**, and
  both engines scale linearly.
- **Test 2 — Scan vs needle position:** with the needle in the very
  first bytes both engines answer in well under a microsecond (`re`
  67 ns, rurex 128 ns); from a quarter of the text onward rurex is
  ×38 faster.
- **Test 3 — Extraction vs haystack size:** rurex ahead ×1.8–1.9 at
  match-dense fixed density.
- **Test 4 — Extraction vs match density:** rurex ahead at every
  measured density — ×4.4 when matches are sparse, ×1.4 at the densest.
- **Test 5 — Pathological:** `re` never finishes (the last point hits
  the timeout); rurex answers in **under 100 ns** at any size.
- **Test 6 — Threads on GIL Python:** a fixed pile of 8000 scans
  split across 1–8 workers — `re` sits at 7.9–8.1 s at every worker
  count (the GIL serializes it), while rurex drops from 0.19 s to
  0.040 s because its scans run without the GIL.
- **Test 7 — Threads on free-threaded Python:** the same pile on
  3.14t (GIL off) — both engines scale (rurex 0.19 s → 0.040 s,
  `re` 8.1 s → 1.1 s) and rurex keeps a 28–42× lead at every point.
- **Test 8 — Needle position × 4 threads on GIL Python:** Test 2's
  8 MB haystack as a 1000-search pile across 4 workers — `re` pays
  its serialized per-op cost at every position (×101–139 slower);
  rurex's scans do use the workers, gaining 2.6–3.6× over its
  serialized work.
- **Test 9 — Needle position × 4 threads on free-threaded Python:**
  the same pile on 3.14t — both engines scale with the workers
  and rurex stays ×27–36 ahead at every position.

All benchmark runners hold `/tmp/core4.lock` for the whole matrix, so
two runs cannot share the designated physical cores. The lease is
host-local, mode 0666, and records user, PID, host, CPU list, start time
and command; a waiter prints the owner and fails after the timeout.
Each point also tracks CPU efficiency and retries contaminated points
before failing.

A standalone HTML twin of this page (images embedded) is written
alongside it: `python benchmarks/make_charts.py` produces
`docs/benchmarks.html`. It embeds the charts as base64, so it is a
self-contained snapshot and is only as fresh as its last run — always
regenerate it together with the charts (`--no-html` opts out).

Two real-world complements, each one cold run per measured point:
@mention extraction over 1M Telegram posts (short texts, extraction
bound) in [`telegram-benchmark.md`](telegram-benchmark.md), and
frontend HTML `href`/`src` extraction (long documents, dense grouped
extraction) in [`homepage-benchmark.md`](homepage-benchmark.md).

A third-party check lives in
[`rebar-benchmark.md`](rebar-benchmark.md): the same library measured by
[rebar](https://github.com/BurntSushi/rebar) against stdlib `re` and the
Rust engine it embeds, across 44 curated tasks.

## Methodology

- **One variable per test.** Each test fixes its context (haystack
  size, density, ...) as stated in the title and sweeps a single
  parameter; charts plot parameter vs time.
- **End-to-end timing.** The Python-visible operation is timed
  (method call → returned objects), not the engine in isolation.
  rurex's per-match Python-object construction is included — that is
  the honest number a user experiences.
- **Timing protocol.** `timeit`-style auto-calibrated iteration counts
  (≥ 0.2 s of work per measurement), median of 3 repeats, in one
  complete run (see `dev.md`; the real-world pages use the median of
  three runs). The
  pathological test is single-shot under a 2 s timeout guard on `re`,
  because its runtime explodes.
- **Release build.** All rurex numbers use `maturin develop
  --release` (opt-level 3, fat LTO).
- **Build check.** `make bench` rebuilds both the GIL and the
  free-threaded extension before measuring, because a debug or stale
  extension silently skews the rurex side and leaves `re` untouched.
  `results.json` records the CPU and, per interpreter, the extension's
  path, size, mtime and sha256; a run whose extension is older than the
  Rust sources prints a warning. Verify a published row by comparing
  that hash with the installed `.so`.
- **Deterministic inputs.** Haystacks are generated from fixed seeds;
  needle positions and densities are stated per test.
- **Threading protocol (Tests 6–9).** A fixed pile of searches is
  split evenly across barrier-started worker threads; the chart
  plots wall-clock time for the whole pile, so a dropping line means
  threads turned into throughput. One measurement per point (each is
  an aggregate of thousands of ops); Tests 7 and 9 run in a
  free-threaded 3.14t subprocess orchestrated by the harness. Tests
  6–7 sweep the worker count (pile of 8000 over a 1 MB haystack);
  Tests 8–9 fix 4 workers and sweep the needle's position (pile of
  1000 over Test 2's 8 MB haystack). Position 0% is excluded from the
  threaded sweeps: a ~160 ns `re` op gives the whole pile ~0.2 ms of
  work — thread startup alone costs milliseconds, so that point
  would time the harness, not the engines. Both haystacks (1 MB and
  8 MB) fit this CPU's 24 MB L3, which flatters absolute scan
  throughput equally for both engines; the four pinned workers of
  Tests 8–9 scale to 3.4–3.9× of the ideal 4×, short of it because
  each call also touches memory outside the document.

Tests 1-4 are measured on both forms: the haystack as ASCII `str` and
the same document as UTF-8 `bytes`, shown as columns and as solid
(`str`) and dashed (`bytes`) lines. The documents are ASCII, so no
transcoding is involved. `re`'s two forms coincide everywhere; rurex's
do not always: scanning favours `bytes` (a byte-literal prefix match),
and class-based extraction favours `bytes` only while the scan
dominates, because `\d` and `\w` are ASCII-only there.

Tests 10-19 sweep the haystack's **encoding regime** instead of a size
or a density: the same document (1024 K characters, word and match
counts equal within 2%) rendered as compact ASCII, Latin-1 (UCS-1 non-
ASCII), Cyrillic (UCS-2) and Cyrillic plus one astral character (UCS-4),
each `str` measured with CPython's UTF-8 cache cold and warm, plus the
same characters as UTF-8 `bytes`. rurex matches UTF-8 and its transcode
path never writes that cache, so a cold `str` pays one UCS-to-UTF-8
encode per call while
`re`, which matches the UCS buffer directly, pays nothing; the warm row
is what the borrow path looks like once anything in the process has
encoded the string. Rows are compared at equal character count, not
equal bytes. The cold and warm `re` columns are the control: they must
agree, and a run that disagrees aborts instead of publishing (ADR-0025).

## Environment

| | |
|---|---|
| CPU | 13th Gen Intel Core i5-13500 (10 cores / 20 threads) |
| OS | Linux 6.12 (Debian 13) |
| Python | CPython 3.13.5 |
| rurex | 0.2.0, release profile (opt-level=3, LTO=fat) |
| opponent | stdlib `re` (same interpreter; Tests 6–7 also on
  free-threaded CPython 3.14.8) |

Numbers are machine-specific; expect different absolute values and
somewhat different ratios elsewhere.

---

## Test 1 — Scan: haystack size (needle at the end)

A plain literal search for a single needle occurring once, with the
needle at the very end of the text — the worst case, the whole
haystack must be scanned. Variable: haystack size from 64 KB to
16 MB. This is the classic log-grep workload: rurex scans with
SIMD-accelerated prefilters, `re` steps its backtracking VM character
by character.

The same sweep runs a second time on the same document as UTF-8 `bytes`,
shown as the dashed lines and the extra columns. The documents are
ASCII, so no transcoding is involved: `re`'s two forms coincide to
within noise, and rurex's `bytes` row is 10 to 20 percent faster because
the needle is then a byte-literal prefix match instead of a UTF-8 one.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — first match anywhere; timed per call.

**Data example** (word filler, one needle at the end)

```
jumps delta data node item brown lorem fox alpha item world alpha text
amet node lazy fox alpha the the-needle-string …
```

![Scan vs size](img/bench_scan_size_data_size.png)

| Size | `re` str | `re` bytes | rurex str | rurex bytes | rurex/re str | rurex/re bytes |
|---:|---:|---:|---:|---:|---:|---:|
| 64 KB | 55.3 µs | 55.0 µs | 1.63 µs | 1.43 µs | rurex ×33.9 | rurex ×38.3 |
| 256 KB | 241 µs | 242 µs | 5.76 µs | 5.31 µs | rurex ×41.8 | rurex ×45.6 |
| 1024 KB | 981 µs | 986 µs | 24.1 µs | 21.6 µs | rurex ×40.8 | rurex ×45.6 |
| 4096 KB | 3.99 ms | 3.96 ms | 104 µs | 87.7 µs | rurex ×38.3 | rurex ×45.2 |
| 16384 KB | 16.0 ms | 16.0 ms | 442 µs | 373 µs | rurex ×36.1 | rurex ×42.9 |

Both engines scale linearly; rurex' constant is more than an order of
magnitude smaller. The advantage eases at 16 MB (×36) as scanning
becomes memory-bound — the prefilter's CPU advantage stops mattering
when both engines wait on RAM.

---

## Test 2 — Scan: needle position (fixed 8 MB haystack)

The same single-needle literal search as Test 1, but the haystack is
fixed at 8 MB and the variable is where in the text the needle sits,
from the first bytes (0%) to the very end (100%). Position 0% favors
`re`'s instant fast path; every later position is scan-bound.

The same sweep runs a second time on the same document as UTF-8 `bytes`,
shown as the dashed lines and the extra columns. The documents are
ASCII, so no transcoding is involved: `re`'s two forms coincide to
within noise, and rurex's `bytes` row is 10 to 20 percent faster because
the needle is then a byte-literal prefix match instead of a UTF-8 one.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — first match anywhere; timed per call.

**Data example** (needle mid-text, as at position ~50%)

```
… dog lorem beta jumps the-needle-string gamma alpha data sit lorem …
```

![Scan vs position](img/bench_scan_position_match_position.png)

| Needle at | `re` str | `re` bytes | rurex str | rurex bytes | rurex/re str | rurex/re bytes |
|---:|---:|---:|---:|---:|---:|---:|
| 0% | 67.0 ns | 70.3 ns | 127 ns | 115 ns | `re` ×1.9 | `re` ×1.6 |
| 25% | 1.96 ms | 1.97 ms | 52.4 µs | 43.0 µs | rurex ×37.4 | rurex ×45.8 |
| 50% | 3.96 ms | 3.97 ms | 105 µs | 102 µs | rurex ×37.9 | rurex ×38.9 |
| 75% | 5.93 ms | 5.95 ms | 156 µs | 129 µs | rurex ×38.1 | rurex ×46.3 |
| 100% | 7.93 ms | 7.93 ms | 206 µs | 206 µs | rurex ×38.4 | rurex ×38.6 |

The closest point of the race is a needle in the very first bytes:
`re`'s fast path answers in 67 ns and rurex in 128 ns — both well
under a microsecond, both invisible to any real workload. Past the
first quarter of the text, rurex' scan speed dominates by ×38.
(An earlier build showed a ~0.7 ms floor here — every `search` call
was counting the characters of the whole haystack to fill
`Match.endpos` even when the match sat in the first bytes; `endpos` is
now computed lazily, on first read.)

---

## Test 3 — Extraction: haystack size (fixed density, 80 matches/KB)

Digit-run extraction (`findall`) over word filler at a fixed density
of 80 matches per KB. Variable: haystack size from 64 KB to 4 MB (the
match count grows with it). This is the match-dense regime, where
building the returned values — not scanning — dominates.

The same sweep runs a second time on the same document as UTF-8 `bytes`.
At this fixed density the two forms nearly coincide for both engines:
with a match every few words, building the result objects dominates and
the class vocabulary barely matters.

**Pattern**

```python
r"\d{3,4}"
```

**Method:** `.findall(text)` — one call returns every match, as a list of
strings.

**Data example** (digits in word filler at 80/KB)

```
7685 value word word beta beta lorem node alpha word value text value
alpha word value value node al …
```

![Extraction vs size](img/bench_extract_size_data_size.png)

| Size | `re` str | `re` bytes | rurex str | rurex bytes | rurex/re str | rurex/re bytes |
|---:|---:|---:|---:|---:|---:|---:|
| 64 KB | 615 µs | 627 µs | 320 µs | 313 µs | rurex ×1.9 | rurex ×2.0 |
| 256 KB | 2.55 ms | 2.55 ms | 1.30 ms | 1.28 ms | rurex ×2.0 | rurex ×2.0 |
| 1024 KB | 10.7 ms | 10.9 ms | 5.79 ms | 5.69 ms | rurex ×1.8 | rurex ×1.9 |
| 4096 KB | 41.1 ms | 44.3 ms | 24.4 ms | 24.0 ms | rurex ×1.7 | rurex ×1.8 |

At this density rurex is steadily ×1.8–1.9 ahead: `findall` builds only
the returned values (strings, or one string per group) in one pass —
no intermediate match objects.

---

## Test 4 — Extraction: match density (fixed 1 MB haystack)

The same digit-run extraction as Test 3, but the haystack is fixed at
1 MB and the variable is match density, from 5 to 160 matches per KB.
This isolates the per-match cost from the scan cost: sparse
matches are scan-bound, dense matches are extraction-bound.

The same sweep runs a second time on the same document as UTF-8 `bytes`.
Here the forms diverge, and the shape of the gap is the point: at low
density the scan dominates and rurex's `bytes` rows are several times
faster, because `\d` there is an ASCII byte class (a cheap byte-class
scan) while `str` pays the Unicode class; as density rises result
construction takes over and the two forms converge; at the highest
density the `bytes` row is slightly slower, where building byte slices
replaces character-converted strings.

**Pattern**

```python
r"\d{3,4}"
```

**Method:** `.findall(text)` — one call returns every match, as a list of
strings.

**Data example** (digits in word filler at 160/KB)

```
7685 4432 9766 word alpha 6210 5510 text lorem 5965 8533 word value …
```

![Extraction vs density](img/bench_extract_density_match_density.png)

| Density | `re` str | `re` bytes | rurex str | rurex bytes | rurex/re str | rurex/re bytes |
|---:|---:|---:|---:|---:|---:|---:|
| 5 /KB | 7.15 ms | 7.42 ms | 1.60 ms | 344 µs | rurex ×4.5 | rurex ×21.6 |
| 20 /KB | 7.87 ms | 8.13 ms | 2.40 ms | 1.32 ms | rurex ×3.3 | rurex ×6.1 |
| 80 /KB | 10.7 ms | 10.0 ms | 5.80 ms | 5.76 ms | rurex ×1.8 | rurex ×1.7 |
| 160 /KB | 13.2 ms | 13.9 ms | 9.63 ms | 11.5 ms | rurex ×1.4 | rurex ×1.2 |

With sparse matches, scanning dominates and rurex is up to 4.4×
faster; as matches multiply, the per-match cost of building the
returned values takes over and the lead narrows to ×1.4 — rurex still
wins at every measured density, but the margin is extraction-bound.

---

## Test 5 — Pathological: catastrophic backtracking

The pattern `(x+x+)+y` never matches a run of x's — and for a
backtracking engine, the number of ways to distribute the x's across
the nested groups grows exponentially: `re`'s time doubles with every
two extra input characters. A finite-automata engine cannot backtrack,
so rurex' time is flat. This is a **safety property** (ReDoS
resistance), not a speed feature: no pattern and no input can make
rurex blow up.

**Pattern**

```python
r"(x+x+)+y"
```

**Method:** `.search(text)` — one single call per point, no timed loop
(`re` wrapped in a 2 s timeout guard).

**Data example**

```
xxxxxxxxxxxxxxxxxxxxxxxx    (n = 24 of the sweep; no y — nothing matches)
```

![Pathological vs length](img/bench_pathological_input_length.png)

| n | `re` | rurex | Speedup |
|---|---:|---:|---:|
| 8 | 12.8 µs | 76.3 ns | rurex ×168 |
| 10 | 37.6 µs | 77.9 ns | rurex ×483 |
| 12 | 125 µs | 75.9 ns | rurex ×1,642 |
| 14 | 484 µs | 78.2 ns | rurex ×6,183 |
| 16 | 1.99 ms | 77.6 ns | rurex ×25,626 |
| 18 | 7.66 ms | 81.3 ns | rurex ×94,250 |
| 20 | 31.3 ms | 84.2 ns | rurex ×371,543 |
| 22 | 123 ms | 86.3 ns | rurex ×1,422,390 |
| 24 | 489 ms | 87.8 ns | rurex ×5,574,253 |
| 26 | 1.96 s | 90.0 ns | rurex ×21,750,104 |
| 28 | *≥ 2 s — still running at the timeout* | 92.7 ns | — |

Extrapolating `re`'s doubling curve, n=40 would take longer than the
age of the universe. rurex answers every input in at most 100 ns
across the sweep, and would keep doing so at n=40, n=400, n=4 million.

---

## Test 6 — Concurrency: threads on GIL Python

The scan workload of Test 1 as one fixed pile — 8000 whole-haystack
searches over a 1 MB haystack, needle at the end — split evenly
across N barrier-started worker threads. Y is wall-clock time for
the whole pile: a dropping line means threads became throughput.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — 8000 calls split across N threads;
Y is the wall-clock for the whole pile.

![Threads on GIL Python](img/bench_threads_gil_threads.png)

| Workers | `re` | rurex | Speedup |
|---|---:|---:|---:|
| 1 | 7.87 s | 200 ms | rurex ×39.4 |
| 2 | 8.09 s | 106 ms | rurex ×76.3 |
| 4 | 8.06 s | 61.5 ms | rurex ×131 |
| 8 | 8.09 s | 46.5 ms | rurex ×174 |

`re` never buys throughput from threads on GIL Python: its pile is
flat at 7.9–8.1 s at every worker count, because the GIL serializes
every search and contention only adds overhead. rurex releases the GIL
around its scans (1 MB haystacks sit far above the 4 KB release
threshold), so its pile shrinks 4.9× from one worker to eight — the
scans overlap across the pinned cores while only the per-call result
building is serialized. The lead grows from ×40 at one worker to ×204
at eight.

---

## Test 7 — Concurrency: threads on free-threaded Python

The same pile as Test 6 — 8000 searches, split across N workers,
wall-clock for the pile — on free-threaded CPython 3.14t with the
GIL off.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — 8000 calls split across N threads;
Y is the wall-clock for the whole pile.

![Threads on free-threaded Python](img/bench_threads_free_threads.png)

| Workers | `re` | rurex | Speedup |
|---|---:|---:|---:|
| 1 | 8.09 s | 189 ms | rurex ×42.8 |
| 2 | 4.17 s | 125 ms | rurex ×33.5 |
| 4 | 2.09 s | 67.6 ms | rurex ×30.9 |
| 8 | 1.10 s | 45.8 ms | rurex ×24.0 |

Without the GIL both engines scale: `re` chews the pile 7.3× faster
at 8 workers than at 1, rurex 4.1× (the four pinned cores are the
limit). And rurex keeps its single-thread lead at every point —
0.040 s vs 1.11 s at 8 workers. The single-worker columns also show
what the free-threaded build costs: essentially nothing for rurex
(0.19 s here vs 0.19 s on GIL Python, within run-to-run noise) because
both extensions are rebuilt from the same source before a run, and `re`
moves only 8.1 s vs 7.9 s.

---

## Test 8 — Concurrency: needle position on GIL Python (4 workers)

Test 2's scan workload as one fixed pile — 1000 whole-haystack
searches over the 8 MB haystack, split evenly across 4 barrier-
started workers — with the needle's position as the variable
(25–100%). Position 0% is excluded: a ~160 ns `re` op gives the whole
pile ~0.2 ms of work, less than thread startup itself, so that point
would time the harness, not the engines.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — 1000 calls split across 4 fixed threads;
Y is the wall-clock for the whole pile.

![Threads × needle position on GIL Python](img/bench_threads_pos_gil_match_position.png)

| Needle at | `re` | rurex | Speedup |
|---|---:|---:|---:|
| 25% | 2.03 s | 19.6 ms | rurex ×104 |
| 50% | 4.02 s | 36.8 ms | rurex ×109 |
| 75% | 6.06 s | 53.3 ms | rurex ×114 |
| 100% | 8.03 s | 63.2 ms | rurex ×127 |

`re`'s wall equals its serialized per-op cost — Test 2's column ×
1000 plus a few percent of contention: the GIL serializes every
search, so four workers buy nothing and the pile grows with the
needle's position. rurex stays ×103–139 ahead at every position, and
the four workers do help its scans: 2.6–3.6× over its serialized work
(52 ms → 20 ms at 25%, 209 ms → 58 ms at 100%), because the GIL
is released for the scan itself. The gain is smallest at the near
positions, where the serialized Python side — building the `Match`,
converting spans — is most of the call; at 100% the scans dominate
and the four cores show up.

---

## Test 9 — Concurrency: needle position on free-threaded Python (4 workers)

The same pile as Test 8 — 1000 searches over the 8 MB haystack, 4
workers, needle position 25–100% — on free-threaded CPython 3.14t
with the GIL off.

**Pattern**

```python
"the-needle-string"
```

**Method:** `.search(text)` — 1000 calls split across 4 fixed threads;
Y is the wall-clock for the whole pile.

![Threads × needle position on free-threaded Python](img/bench_threads_pos_free_match_position.png)

| Needle at | `re` | rurex | Speedup |
|---|---:|---:|---:|
| 25% | 531 ms | 19.6 ms | rurex ×27.1 |
| 50% | 1.08 s | 36.3 ms | rurex ×29.7 |
| 75% | 1.57 s | 54.9 ms | rurex ×28.6 |
| 100% | 2.16 s | 57.3 ms | rurex ×37.8 |

Without the GIL both engines turn the four workers into throughput at
every position — 1000 searches over 8 MB finish in 65 ms for rurex
and 2.09 s for `re` at 100% — and rurex keeps a ×27–36 lead. Both
scale 3.3–3.6× against the GIL interpreter's serialized cost, short of
the ideal 4×
because each call also touches memory outside the document. The lead
is narrower than Test 8's because the GIL is what `re` cannot
parallelize there; once the GIL is gone, four workers help `re` as
much as they help rurex.

---

## Test 10 — Encoding regime: search, matching

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is a matching search: the
pattern starts with a class, so no required first byte can skip the
transcode, and the first word matches immediately. `re` matches the UCS
buffer directly and pays nothing, so its cold and warm columns are the
control: they must agree.

**Pattern**

```python
r"\S+"
```

**Method:** `.search(text)` — first match anywhere; timed per call.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

![Encoding regime: search](img/bench_enc_search_match_regime.png)

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 108 ns | 169 ns | `re` ×1.6 |
| bytes | 130 ns | 199 ns | `re` ×1.5 |
| latin1-cold | 120 ns | 241 µs | `re` ×2,012 |
| latin1-warm | 120 ns | 188 ns | `re` ×1.6 |
| ucs2-cold | 163 ns | 370 µs | `re` ×2,265 |
| ucs2-warm | 165 ns | 212 ns | `re` ×1.3 |
| ucs4-cold | 168 ns | 508 µs | `re` ×3,027 |
| ucs4-warm | 168 ns | 212 ns | `re` ×1.3 |

The gap between the cold and warm rows is the UCS-to-UTF-8 encode, paid
once per call because none of these operations fills that cache; how visible it
is depends on how much work the operation does besides it. The `bytes`
row is the same characters already encoded, so it pays nothing. `re`
matches the UCS buffer directly, which is why its two rows are flat.

---

## Test 11 — Encoding regime: search, no match

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is a search that cannot match:
the class matches no code point, so the whole haystack is scanned and
nothing is returned. `re` matches the UCS buffer directly and pays
nothing, so its cold and warm columns are the control: they must agree.

**Pattern**

```python
r"[^\s\S]"
```

**Method:** `.search(text)` — first match anywhere; timed per call.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 4.38 ms | 1.32 ms | rurex ×3.3 |
| bytes | 6.56 ms | 2.42 ms | rurex ×2.7 |
| latin1-cold | 5.28 ms | 1.86 ms | rurex ×2.8 |
| latin1-warm | 5.28 ms | 1.62 ms | rurex ×3.3 |
| ucs2-cold | 8.60 ms | 2.77 ms | rurex ×3.1 |
| ucs2-warm | 8.57 ms | 2.41 ms | rurex ×3.6 |
| ucs4-cold | 8.27 ms | 3.04 ms | rurex ×2.7 |
| ucs4-warm | 8.26 ms | 2.52 ms | rurex ×3.3 |

With nothing to return, the row isolates the scan plus, on the cold
rows, the encode: the cold-to-warm gap is that encode and nothing else.
The `bytes` row shows the same scan without it, and `re`'s flat columns
confirm that the cache manipulation did not change what the engines were
asked to do.

---

## Test 12 — Encoding regime: findall, matching

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is a dense extraction: one four-
digit token every eight units, so the per-match result objects are part
of the measurement. `re` matches the UCS buffer directly and pays
nothing, so its cold and warm columns are the control: they must agree.

**Pattern**

```python
r"\d{3,4}"
```

**Method:** `.findall(text)` — every match, one Python string per match.

**Data example** (UCS-2 regime, 400 characters)

```
1234 мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет м …
```

![Encoding regime: findall](img/bench_enc_findall_match_regime.png)

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 7.24 ms | 1.58 ms | rurex ×4.6 |
| bytes | 13.6 ms | 351 µs | rurex ×38.8 |
| latin1-cold | 7.20 ms | 2.09 ms | rurex ×3.4 |
| latin1-warm | 7.26 ms | 1.85 ms | rurex ×3.9 |
| ucs2-cold | 8.71 ms | 2.92 ms | rurex ×3.0 |
| ucs2-warm | 8.69 ms | 2.54 ms | rurex ×3.4 |
| ucs4-cold | 9.05 ms | 3.30 ms | rurex ×2.7 |
| ucs4-warm | 9.21 ms | 2.65 ms | rurex ×3.5 |

The gap between the cold and warm rows is the UCS-to-UTF-8 encode, paid
once per call because none of these operations fills that cache; how visible it
is depends on how much work the operation does besides it. The `bytes`
row is the same characters already encoded, so it pays nothing. `re`
matches the UCS buffer directly, which is why its two rows are flat.

---

## Test 13 — Encoding regime: findall, no match

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is the same extraction with no
digits in the document: the scan runs to the end and nothing is
returned. `re` matches the UCS buffer directly and pays nothing, so its
cold and warm columns are the control: they must agree.

**Pattern**

```python
r"\d{3,4}"
```

**Method:** `.findall(text)` — every match, one Python string per match.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 6.76 ms | 1.32 ms | rurex ×5.1 |
| bytes | 13.6 ms | 41.4 µs | rurex ×329 |
| latin1-cold | 6.69 ms | 1.86 ms | rurex ×3.6 |
| latin1-warm | 6.77 ms | 1.62 ms | rurex ×4.2 |
| ucs2-cold | 8.00 ms | 2.79 ms | rurex ×2.9 |
| ucs2-warm | 7.97 ms | 2.42 ms | rurex ×3.3 |
| ucs4-cold | 8.22 ms | 3.17 ms | rurex ×2.6 |
| ucs4-warm | 8.38 ms | 2.51 ms | rurex ×3.3 |

With nothing to return, the row isolates the scan plus, on the cold
rows, the encode: the cold-to-warm gap is that encode and nothing else.
The `bytes` row shows the same scan without it, and `re`'s flat columns
confirm that the cache manipulation did not change what the engines were
asked to do.

---

## Test 14 — Encoding regime: split, matching

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is a split on every run of
whitespace, one part per word. `re` matches the UCS buffer directly and
pays nothing, so its cold and warm columns are the control: they must
agree.

**Pattern**

```python
r"\s+"
```

**Method:** `.split(text)` — every split point, one Python string per part.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

![Encoding regime: split](img/bench_enc_split_match_regime.png)

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 17.4 ms | 14.5 ms | rurex ×1.2 |
| bytes | 25.7 ms | 14.1 ms | rurex ×1.8 |
| latin1-cold | 21.1 ms | 18.9 ms | rurex ×1.1 |
| latin1-warm | 20.8 ms | 18.6 ms | rurex ×1.1 |
| ucs2-cold | 24.3 ms | 22.1 ms | rurex ×1.1 |
| ucs2-warm | 24.2 ms | 21.3 ms | rurex ×1.1 |
| ucs4-cold | 25.7 ms | 23.2 ms | rurex ×1.1 |
| ucs4-warm | 25.6 ms | 22.4 ms | rurex ×1.1 |

The gap between the cold and warm rows is the UCS-to-UTF-8 encode, paid
once per call because none of these operations fills that cache; how visible it
is depends on how much work the operation does besides it. The `bytes`
row is the same characters already encoded, so it pays nothing. `re`
matches the UCS buffer directly, which is why its two rows are flat.

---

## Test 15 — Encoding regime: split, no match

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is a split that cannot match:
the result is the whole document. `re` matches the UCS buffer directly
and pays nothing, so its cold and warm columns are the control: they
must agree.

**Pattern**

```python
r"[^\s\S]"
```

**Method:** `.split(text)` — every split point, one Python string per part.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 4.37 ms | 1.35 ms | rurex ×3.2 |
| bytes | 6.53 ms | 2.46 ms | rurex ×2.6 |
| latin1-cold | 5.28 ms | 2.43 ms | rurex ×2.2 |
| latin1-warm | 5.27 ms | 2.19 ms | rurex ×2.4 |
| ucs2-cold | 8.60 ms | 4.04 ms | rurex ×2.1 |
| ucs2-warm | 8.57 ms | 3.68 ms | rurex ×2.3 |
| ucs4-cold | 8.31 ms | 4.27 ms | rurex ×1.9 |
| ucs4-warm | 8.30 ms | 3.63 ms | rurex ×2.3 |

With nothing to return, the row isolates the scan plus, on the cold
rows, the encode: the cold-to-warm gap is that encode and nothing else.
The `bytes` row shows the same scan without it, and `re`'s flat columns
confirm that the cache manipulation did not change what the engines were
asked to do.

---

## Test 16 — Encoding regime: sub, literal template, matching

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is the literal fast path
(ADR-0022): one whole-scan pass and one pre-expanded replacement. `re`
matches the UCS buffer directly and pays nothing, so its cold and warm
columns are the control: they must agree.

**Pattern**

```python
r"\s+"
```

**Replacement**

```python
" "
```

**Method:** `.sub(repl, text)` — every match replaced, one result string.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

![Encoding regime: sub](img/bench_enc_sub_literal_match_regime.png)

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 21.6 ms | 6.71 ms | rurex ×3.2 |
| bytes | 31.7 ms | 7.11 ms | rurex ×4.5 |
| latin1-cold | 23.8 ms | 6.96 ms | rurex ×3.4 |
| latin1-warm | 23.5 ms | 6.70 ms | rurex ×3.5 |
| ucs2-cold | 27.3 ms | 8.56 ms | rurex ×3.2 |
| ucs2-warm | 27.6 ms | 8.11 ms | rurex ×3.4 |
| ucs4-cold | 28.2 ms | 8.80 ms | rurex ×3.2 |
| ucs4-warm | 28.2 ms | 8.08 ms | rurex ×3.5 |

The gap between the cold and warm rows is the UCS-to-UTF-8 encode, paid
once per call because none of these operations fills that cache; how visible it
is depends on how much work the operation does besides it. The `bytes`
row is the same characters already encoded, so it pays nothing. `re`
matches the UCS buffer directly, which is why its two rows are flat.

---

## Test 17 — Encoding regime: sub, literal template, no match

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is the literal path with no
match: the document is copied and nothing is replaced. `re` matches the
UCS buffer directly and pays nothing, so its cold and warm columns are
the control: they must agree.

**Pattern**

```python
r"[^\s\S]"
```

**Replacement**

```python
" "
```

**Method:** `.sub(repl, text)` — every match replaced, one result string.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 4.39 ms | 1.38 ms | rurex ×3.2 |
| bytes | 6.53 ms | 2.53 ms | rurex ×2.6 |
| latin1-cold | 5.29 ms | 2.47 ms | rurex ×2.1 |
| latin1-warm | 5.32 ms | 2.23 ms | rurex ×2.4 |
| ucs2-cold | 8.61 ms | 4.10 ms | rurex ×2.1 |
| ucs2-warm | 8.58 ms | 3.71 ms | rurex ×2.3 |
| ucs4-cold | 8.27 ms | 4.34 ms | rurex ×1.9 |
| ucs4-warm | 8.28 ms | 3.68 ms | rurex ×2.2 |

With nothing to return, the row isolates the scan plus, on the cold
rows, the encode: the cold-to-warm gap is that encode and nothing else.
The `bytes` row shows the same scan without it, and `re`'s flat columns
confirm that the cache manipulation did not change what the engines were
asked to do.

---

## Test 18 — Encoding regime: sub, group reference, matching

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is the general `sub` path with a
group reference, one match per eight units. `re` matches the UCS buffer
directly and pays nothing, so its cold and warm columns are the control:
they must agree.

**Pattern**

```python
r"(\w+)@"
```

**Replacement**

```python
r"\1 at"
```

**Method:** `.sub(repl, text)` — every match replaced, one result string.

**Data example** (UCS-2 regime, 400 characters)

```
user42@host мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
п …
```

![Encoding regime: sub](img/bench_enc_sub_group_match_regime.png)

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 34.7 ms | 462 µs | rurex ×75.1 |
| bytes | 16.8 ms | 563 µs | rurex ×29.8 |
| latin1-cold | 35.6 ms | 1.23 ms | rurex ×29.0 |
| latin1-warm | 35.8 ms | 1.03 ms | rurex ×34.8 |
| ucs2-cold | 39.7 ms | 1.95 ms | rurex ×20.4 |
| ucs2-warm | 39.8 ms | 1.58 ms | rurex ×25.2 |
| ucs4-cold | 40.0 ms | 1.96 ms | rurex ×20.4 |
| ucs4-warm | 40.1 ms | 1.44 ms | rurex ×27.8 |

The gap between the cold and warm rows is the UCS-to-UTF-8 encode, paid
once per call because none of these operations fills that cache; how visible it
is depends on how much work the operation does besides it. The `bytes`
row is the same characters already encoded, so it pays nothing. `re`
matches the UCS buffer directly, which is why its two rows are flat.

---

## Test 19 — Encoding regime: sub, group reference, no match

One document of 1024 K characters, rendered in each storage kind, with
CPython's UTF-8 cache cold and warm for the `str` kinds, and as UTF-8
`bytes`; word and match counts agree across the scripts within 2%.
Variable: the encoding regime. This row is the general `sub` path with
no match: the template is expanded zero times. `re` matches the UCS
buffer directly and pays nothing, so its cold and warm columns are the
control: they must agree.

**Pattern**

```python
r"(\w+)@"
```

**Replacement**

```python
r"\1 at"
```

**Method:** `.sub(repl, text)` — every match replaced, one result string.

**Data example** (UCS-2 regime, 400 characters)

```
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет мир данные здесь и
привет …
```

| Regime | `re` | rurex | Speedup |
|---|---:|---:|---:|
| ascii | 34.9 ms | 79.6 µs | rurex ×439 |
| bytes | 15.5 ms | 145 µs | rurex ×107 |
| latin1-cold | 35.8 ms | 867 µs | rurex ×41.3 |
| latin1-warm | 35.8 ms | 632 µs | rurex ×56.6 |
| ucs2-cold | 40.8 ms | 1.71 ms | rurex ×23.9 |
| ucs2-warm | 41.3 ms | 1.34 ms | rurex ×30.9 |
| ucs4-cold | 40.8 ms | 1.71 ms | rurex ×23.8 |
| ucs4-warm | 40.7 ms | 1.21 ms | rurex ×33.7 |

With nothing to return, the row isolates the scan plus, on the cold
rows, the encode: the cold-to-warm gap is that encode and nothing else.
The `bytes` row shows the same scan without it, and `re`'s flat columns
confirm that the cache manipulation did not change what the engines were
asked to do.

---

## Reproducing

Run this on the benchmark host, not on a development laptop (see
"Benchmarks" in [`spec/docs/dev.md`](../spec/docs/dev.md)): the machine
is part of the measurement and `results.json` records it.

```sh
make venv && source .venv/bin/activate   # or: python -m venv .venv + pip install
maturin develop --release          # release build — mandatory

# Test 7 needs a free-threaded interpreter with a release rurex:
uv venv --python 3.14t .venv-t
VIRTUAL_ENV=.venv-t uv pip install maturin pytest
.venv-t/bin/maturin develop --release

python benchmarks/run.py           # runs all 7 tests (spawns .venv-t for Test 7)
python benchmarks/make_charts.py   # charts + docs/benchmarks.html twin
```

`benchmarks/suite.py` defines the nine tests (patterns, data
generators, the single variable and fixed context per test);
`benchmarks/run.py` is the harness (auto-calibration, medians,
timeout guard, environment capture); `benchmarks/make_charts.py`
regenerates the charts and the HTML render from `results.json`. This
page's numbers come from the environment above; regenerate on your own
hardware before making decisions that depend on them.

---

*Raw results: [`benchmarks/results.json`](../benchmarks/results.json).
Numbers on this page were measured on 2026-10-21 on the benchmark
host (`regexus`, i5-13500) with rurex 0.2.0; `results.json` records
each interpreter's extension sha256.*
