# Architecture

## Components

The repository is a single Rust crate that produces one CPython extension
module, `rurex`.

    regex-automata (crates.io) the engine (regex only for RegexSet)
        |
    src/engine_cache.rs Engine a compiled meta::Regex that owns its caches
    src/regex.rs  Regex        Python-visible type; owns Engines (str and
        |                     bytes patterns differ only in how it is built)
    src/regexset.rs  RegexSet  multi-pattern membership in one scan
    src/match_.rs  Match       span/group view over one match
    src/prefilter.rs           lazily derived first-byte prefilter for cold str
    src/flags.rs               flag bit constants -> engine configuration
    src/error.rs               regex::Error -> rurex.error (Exception subclass)
    src/counters.rs            test-only work counters (`counters` feature, ADR-0028)
        |
    src/lib.rs  #[pymodule]    module init, module-level functions (compile, escape)

## Compilation path

`rurex.compile(pattern, flags=0)` validates inputs in Python types,
maps flag bits to `regex::RegexBuilder` options in `src/flags.rs`
(mirroring CPython's `fix_flags`, including its error messages and
the `UNICODE`-forced-on normalization for `str` patterns), and builds
the compiled regex once, storing it inside the `Regex` pyclass as a
Rust struct field. Bytes patterns are built with the engine's Unicode
mode off, so classes are ASCII-only single bytes exactly like `re`.

The pattern text first goes through the cheap textual passes that
enforce `re`'s own rejections: leading global inline flags are folded
into flag bits, scoped `(?a:` groups are rewritten to the engine's
`(?-u:`, group names are checked against `re`'s rules, stacked
quantifiers are refused, and conditional groups are validated the way
CPython validates them (their reference, name and branch count) so an
invalid one reports `re`'s message and position instead of the engine's
"unknown extension ?(" — the engine rejects every conditional, valid or
not, so the scan only decides *which* error is reported. Those run on every
pattern, accepted or not, because they reject constructs the engine would
accept. The engine then builds the program, which parses the pattern
itself — that is the compile path's only parse. The `regex-syntax` pass
(the engine's own parser, under the same flag configuration) runs only
when the engine rejects the pattern, so syntax errors still carry
structured positions; `src/error.rs` turns them into `rurex.error`
instances with the full `re.error` attribute set (`msg`, `pattern`, `pos`,
`lineno`, `colno`).
A rejection that the validator accepts is an engine limit (compiled
program too large) and maps to `rurex.error` with `None` positions.
Parsing every accepted pattern twice is what made rurex 1.4–2.5× the
engine's compile time; [adr/0015-single-parse-compile.md](adr/0015-single-parse-compile.md)
records the ordering.

Each thread also keeps a one-entry front for the module cache: the
most recent (pattern bytes, flags, handle) is compared by slice, with
no lock, no hash and no key allocation, and a generation counter bumped
by `purge()` invalidates it everywhere. Module functions call the same
Rust implementation as the `Regex` methods instead of dispatching
through Python, so a module call costs a handful of instructions more
than a compiled-pattern call rather than a method lookup.

`rurex.compile_set` does the same for `regex::RegexSet`,
storing one program that answers membership for all patterns in a
single scan. Compilation cost is paid once; matching methods reuse the
stored program.

## Matching path

- `Regex` holds the compiled engine; it is immutable after construction.
- Text inputs are accepted as `str` (Unicode) or `bytes`. The engine is a
  `regex_automata::meta::Regex` built in text or byte mode, which is fixed
  at compile time by the pattern's/flag's character mode, not per call.
- Matching calls release the GIL around the scan when the window is
  large enough to pay for the handoff (`py.detach` above the measured
  4 KB threshold): the borrowed text reference is obtained before the
  release and no Python objects are touched inside the closure. Short
  scans stay GIL-held, matching `re`'s own behavior and avoiding a
  lock convoy across threads. This gates single-window scans
  (`search`, `fullmatch`, `findall`, `is_match`); the per-match loops
  (`finditer`, the scanners, `split`, the general path of `sub`) and
  the anchored `match` hold the GIL per step, because a step normally
  ends a few bytes past the previous match (or, for `match`, where the
  pattern stops matching at the start position) and a handoff cannot be
  paid back (see `per_step`). The literal `sub` path below is a
  whole-scan loop and does gate.
- `match`/`prefixmatch` and the scanner's `match` ask a lazily built
  start-anchored engine (the `regex-automata` meta engine under the
  `regex` crate, same source and flags) for the match starting exactly
  at the window start, with the text before `pos` still visible to
  `^`/`\b`, so a miss costs what the pattern needs to fail there rather
  than a scan to the next match
  ([adr/0026-start-anchored-match.md](adr/0026-start-anchored-match.md)).
- `pos`/`endpos` become byte bounds in one place (`text_window`) for
  `search`, `match`, `fullmatch`, `findall`, `finditer`, `count` and the
  scanners. ASCII `str` and `bytes` take the clamped indices as byte
  offsets directly, so a call costs the same at any `pos`. A non-ASCII
  `str` walks characters to the farther of the two bounds and reports the
  character index of the window start; span conversion counts from
  there, never from the text start. That walk is still O(max(`pos`,
  `endpos`)) per call, and a cold string also pays the whole-text
  transcode; the scanner and `finditer` convert incrementally
  ([adr/0027-window-conversion.md](adr/0027-window-conversion.md)).
- `sub`/`subn` take a whole-scan literal path when the parsed template
  has no group reference and the pattern cannot match empty text: one
  `find_iter` scan (spans only, no captures) appends each gap and the
  pre-expanded replacement to one buffer and counts in the same loop,
  under the same 4 KB detach gate as `findall`. Without empty matches
  the CPython zero-width rule never applies, so the result equals the
  general path's. "Can match empty" (`minimum_len() == Some(0)` of the
  engine source's HIR) is computed lazily on the first literal `sub`,
  like the prefilter and the retry engine, to keep the single-parse
  compile (ADR-0015). Every other `sub` takes the general path, which
  expands templates directly into the output buffer and counts
  characters only for a callable `repl` (see
  [adr/0022-whole-scan-literal-sub.md](adr/0022-whole-scan-literal-sub.md)).
- Results are converted back to Python objects (`Match`, tuples, lists)
  after the scan, under the GIL.
- On free-threaded CPython a whole-scan `findall` is the one workload
  that does not scale: stdlib `re`'s `findall` keeps scaling (208 -> 195
  ns per 470-byte post from one to four workers) while rurex's degrades
  (167 -> 302 ns), because the per-value Python objects sit on CPython's
  shared reference-count paths. The engine does scale (`is_match`:
  1.04× at four workers), so the remaining lever is fewer Python objects
  per call, which is an open API question.
- Every engine owns the caches it searches with (`src/engine_cache.rs`,
  ADR-0030). A search takes a bundle (a lazy-DFA `meta::Cache` plus a
  capture-location scratch) out of one of the engine's four
  cache-line-padded atomic slots, runs on it exclusively, and puts it
  back: no lock, no shared cache. A shared `regex::Regex` serves all
  threads but its owner through a mutex-guarded pool, which is what
  stopped short-haystack scans from scaling (134 ns per `is_match` at
  four free-threaded workers against 89 ns with a cache the thread owns,
  ADR-0019). A search that finds all four slots taken uses a bounded
  per-thread table of 16 bundles keyed by a never-reused engine id (a
  stale entry of a dropped engine is never hit again). Storage is at most
  four bundles per engine, freed with the pattern, plus 16 per thread.
- The capture scratch is part of that bundle, so a `search`, a
  `finditer` step, a scanner step, a step of `sub`'s general path or a
  grouped `findall` match fills scratch instead of allocating a `Captures` (see
  [adr/0017-thread-local-capture-locations.md](adr/0017-thread-local-capture-locations.md),
  whose scratch location ADR-0030 changed). The `fullmatch` and
  start-anchored engines are built on first use and own their own
  slots.
- A `Match` holds its group spans inline for up to four groups (group 0
  plus three capture groups) and spills to a heap vector above that, so
  the usual `finditer` step allocates nothing for spans. The shared
  capture-name table exists only for patterns that actually name a
  group, so an unnamed pattern's match pays no refcount bump either.
  Group text is produced with `PyUnicode_Substring` (character indices)
  or `PyBytes_FromStringAndSize` (byte indices) rather than a
  Python-level slice, and is clamped to the haystack first, because a
  bytes-like haystack can be resized between the match and a later
  `group()` read. A bytes-like haystack (bytearray, memoryview, array)
  is read through `bytes_like_slice`, which copies only the piece, so a
  group read costs the piece, not the haystack. The default build takes
  a `PyBUF_SIMPLE` `Py_buffer` export, one `PyBytes_FromStringAndSize`
  over the range and a release, which costs about what a `bytes` read
  does; the buffer is not held between reads, so a bytearray stays
  resizable. The abi3 build (no `Py_buffer` before 3.11) and any object
  that refuses the flat export use a memoryview slice instead. Only a
  strided memoryview, which has no byte layout to slice, is flattened
  whole. See
  [adr/0016-per-match-object-cost.md](adr/0016-per-match-object-cost.md).
- `count` is the counting shape of the same whole-scan path: one Rust
  pass with `find_at` (group 0 only), no `Match`, no capture group and
  no result value, one integer at the end — the only entry point whose
  cost does not grow with the number of matches (ADR-0020).
- `findall` is a dedicated whole-scan path: every match's spans are
  collected in one flat buffer in a single Rust pass (no `Captures`
  object and no per-match `Vec`; patterns without groups use
  `find_at`), then only the returned values (strings, or one string
  per group) are built. No `Match` objects are constructed.
- The zero-width must-advance retry engine is built on the first empty
  match, so a pattern that cannot match empty never produces one and
  never pays for it.
- Work proportional to the whole haystack must not run per call or
  per match: `Match.endpos` is fixed at construction to the clamped
  `endpos` or the haystack length, read off the object (O(1); no UTF-8
  view, so no cache fill, and a lone surrogate counts as one
  character), capture
  names are shared `Arc` data, and `pos`/`endpos` window conversion
  walks nothing for ASCII `str` or `bytes`, and at most once, only as
  far as the indices given, for other `str`.
- Byte-to-character span conversion runs per returned `Match`, so it
  is in place: the group spans the engine filled are rewritten with a
  single sorted-offset walk into a stack buffer (heap only above 16
  groups), with no hash map and no second vector. For a compact ASCII
  `str` the PEP 393 `state.ascii` bit already tells the result path
  that byte offsets equal character offsets, and conversion is
  skipped outright (`utf8::is_ascii_obj`). Per-match loops pass the
  previous match's (byte, char) position as the walk's starting
  point, so each step counts only the characters it advanced over
  instead of re-walking the haystack from its start.

## Error handling

All fallible paths return `PyResult`. Rust panics must not cross into
Python: panicking code paths are bugs to fix, not to map. `regex::Error`
is the only expected failure at the boundary and always maps to
`rurex.error`.

## Memory and safety

`unsafe` is confined to the `str` haystack fast path (`src/utf8.rs`,
`src/utf8/simd.rs`, and the UCS scan in `src/prefilter.rs`), authorized
by [adr/0012-simd-transcoder-and-detected-layout.md](adr/0012-simd-transcoder-and-detected-layout.md),
[adr/0013-cold-str-required-prefix-prefilter.md](adr/0013-cold-str-required-prefix-prefilter.md),
and [adr/0014-gil-released-transcode.md](adr/0014-gil-released-transcode.md);
to the cache handoff in `src/engine_cache.rs` (one `Box::from_raw` in
`Handoff::drop`, the dereference of a held slot pointer, one
`ManuallyDrop::take`), authorized by
[adr/0030-engine-cache-handoff.md](adr/0030-engine-cache-handoff.md),
and to the `Py_buffer` export of a bytes-like object, `Export` in
`src/regex.rs` (`PyObject_GetBuffer`, `PyBuffer_Release`, one
`slice::from_raw_parts`) and the `bytes` allocation in `buffer_piece`,
authorized by [adr/0031-borrow-bytes-like-one-shot.md](adr/0031-borrow-bytes-like-one-shot.md).
A pyclass must not need more than 16-byte alignment, so over-aligned
state (an `Engine`) sits behind a `Box` (ADR-0030).
Everything else relies on PyO3 and the regex crates handling their own
internals. Wrapper types own their data; nothing borrowed from Python
outlives a call except through PyO3's checked lifetimes.

The `str` fast path reads PEP 393 fields through raw pointers, so it
depends on an object layout that differs between interpreters (GIL vs
free-threaded object headers, `wstr_length` before 3.12, the widened
`state.interned` on free-threaded builds). That layout is **detected
and validated once per process** when the module is imported; if
validation fails, the module falls back to `PyUnicode_AsUTF8AndSize`
and behaves exactly as if the fast path did not exist. Never hard-code
those offsets. The validation also builds `str` subclass instances to
prove the non-compact `data` pointer. The cell is a `PyOnceLock`, so a
thread waiting on it is detached and cannot deadlock a free-threaded
stop-the-world collection; detection runs at import, so a finalizer
that calls rurex cannot re-enter it during a first call (ADR-0032,
decisions 6 and 7).

## Text transcoding

`re` never converts: it matches UCS directly. rurex's engine matches
UTF-8, so a `str` haystack must be viewed as UTF-8, in three ways
(`src/utf8.rs`):

1. ASCII — the UCS-1 data is already valid UTF-8, borrowed zero-copy;
2. non-ASCII whose CPython UTF-8 cache is warm — borrowed zero-copy
   (rurex's transcode path never writes that cache: it is
   `PyMem_Malloc`-owned; the entry points that do fill it are below);
3. non-ASCII with a cold cache — first checked against the pattern's
   required first byte (below); only if that byte occurs is it
   transcoded into an owned buffer, by the AVX2 kernel where available
   (x86_64 with AVX2+BMI2, 1.4–3.8 GB/s) and by a scalar loop
   everywhere else (~0.48 GB/s). For a source of at least 32 KB the
   GIL is released around the transcode, so other Python threads can
   run during the encode; shorter sources stay GIL-held because the
   handoff would cost more than the encode (ADR-0014).

   A lone surrogate is mapped to the private-use stand-in block while
   the engine reads the text (ADR-0023). A real block character would be
   indistinguishable from a mapped one, so a haystack holding both
   raises; that is proven by one scan of the UCS-4 buffer, run when the
   first surrogate is about to be mapped, so a haystack without a
   surrogate pays nothing for the check (ADR-0033).

Five paths do make CPython fill that cache, because they take the
haystack through `extract::<&str>`, which calls `PyUnicode_AsUTF8`: the
per-step fetch of `FindIter` and of `SreScanner`, the legacy
`Scanner.scan`, the first `Match.endpos` read when `endpos` is `None`,
and the `PyUnicode_AsUTF8AndSize` fallback that every operation takes
when layout detection fails. Every other operation (`search`, `match`,
`fullmatch`, `findall`, `split`, `sub`, `count`) only reads the cache
through the detected layout. The consequence is per call, not per
string: a program that only calls `sub` on a cold non-ASCII document
re-encodes it on every call, while one `finditer` step — or one
`endpos` read — leaves every later call on that string borrowing the
cached bytes. The benchmark's warm encoding regime is built from
exactly that step (`docs/benchmarks.md`, ADR-0025).

A `str` subclass instance is not compact: its UCS data sits behind
the `data` pointer that `PyUnicodeObject` appends to the compact
fields. The validated layout covers that pointer too, so a subclass
takes the same three routes as an exact `str` (lone surrogates and the
prefilter included), and no overridden method is called, as in `re`;
see [adr/0032-str-subclass-same-path.md](adr/0032-str-subclass-same-path.md).
One difference: after the prefilter, a cold non-ASCII subclass instance
fills its own UTF-8 cache with `PyUnicode_AsUTF8AndSize` and borrows it,
so a reused instance is encoded once; an instance that holds a lone
surrogate skips the fill and takes the Rust transcode. rurex never
fills an exact `str`. The fill holds the GIL, so a large subclass
instance does not get ADR-0014's GIL release. An iterator step or a
`Pattern.scanner` step, and the legacy `Scanner.scan`, take CPython's
`str` extraction before the layout (a step reaches the layout only for
a lone surrogate).
Otherwise only an object whose layout cannot be validated, or a
pre-3.12 legacy string that was never readied, takes
`PyUnicode_AsUTF8AndSize` without trying the layout first.

The prefilter is derived from `regex-syntax`'s prefix-literal
extractor on the first cold transcode, not at compile time, and cached
on the pattern: a pattern that is only ever matched against ASCII or
warm-cache strings never pays for the parse it would need (ADR-0015).
When every possible match starts with one of at most three distinct
ASCII bytes, that byte is searched in the raw UCS storage (with
unit-alignment checks for UCS-2/UCS-4). Its absence means no match can
exist, so the query returns its no-match answer without transcoding;
for `split`, `sub` and `subn` that answer is `re`'s own: the haystack
itself (a plain `str` copy for a subclass instance) as the lone `split`
element or the `sub` result, with a count of 0. The prefilter is only
consulted on the cold path; see
[adr/0013-cold-str-required-prefix-prefilter.md](adr/0013-cold-str-required-prefix-prefilter.md).

The detach is safe because `utf8_of_filtered` holds the
`Bound<PyString>` for the whole call and `str` is immutable: the UCS
buffer cannot move or be freed while another Python thread runs. The
raw pointer crosses the detach as a `usize` because raw pointers are
not `Ungil`; the scratch still comes from the calling thread's pool.

A bytes-like haystack (bytearray, memoryview, array, mmap, ...) of a one-shot
call is borrowed the same way. `extract_hay` exports its `Py_buffer` (`Export`,
a `PyBUF_SIMPLE` request) and keeps it in `HayKeep::Buffer` until the call
returns, so an exporter that honors exports (`ctypes.resize` does not) cannot be
resized or freed while a scan runs: CPython raises `BufferError` on a resize
meanwhile, as in `re`. A C-contiguous export is read where it lies; anything
else (a strided memoryview, which `re` rejects) takes the old `bytes(obj)` copy,
which also raises `re`'s `TypeError` for non-buffers.

The export stops a resize, not a write, so the GIL rule differs from
`str` and `bytes`: `HayKeep::detachable` is true for `str`, `bytes`,
copies, and a memoryview whose `.obj` is a `bytes` instance. That is an
allowlist, not a read-only check: a read-only export can sit over
writable memory (an `ACCESS_READ` mmap, a read-only NumPy view of a
writable array, `memoryview(bytearray).toreadonly()`, a PEP 688 exporter
returning a read-only view of a bytearray). Every
`maybe_detach` site and `RegexSet`'s scans take it, and a scan over a
writable buffer keeps the thread attached. On a GIL build no other Python
thread can then write the buffer during the scan; a callable `repl` can
still write it between steps, which is formally a data race and benign.
On a free-threaded build no attach state excludes writers, and the scan
can read bytes another thread writes: results can be wrong or
inconsistent. That is formally undefined behavior; in practice the read
stays inside the allocation, because the export blocks the resize. `re`
has the same exposure there. `finditer` and the scanners ask
`extract_snapshot_hay` instead, which always copies, because the
iterator outlives the call. The abi3 build copies everywhere:
`Py_buffer` is stable-ABI only from 3.11 and the wheel targets 3.10
(ADR-0005). See
[adr/0031-borrow-bytes-like-one-shot.md](adr/0031-borrow-bytes-like-one-shot.md).

The transcoded buffer lives for the duration of the call (`HayKeep`),
so re-scans of a string only rurex touched re-transcode each time —
cheap at those rates, and traded deliberately against a side cache
that would have to stay correct across `str` identity and lifetime.
