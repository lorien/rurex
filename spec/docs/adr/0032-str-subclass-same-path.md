# A `str` subclass is read through the same path as an exact `str`

Date: 2026-11-27
Status: accepted (the cold-cache cost under Consequences changed by
ADR-0034: a window-bounded transcode. Decision 8 changed too: a subclass
instance is filled, and probed for a surrogate, only on a read through
the end; an exact `str` is filled on its second read through the end; an
iterator step no longer fills. See ADR-0034 decisions 5 and 9. Decisions
2 and 3 and the consequence that a failed validation sends every `str`
to CPython's encoder were revised by ADR-0043: such a `str` is read by
code point.)

## Context

An instance of a `str` subclass is not a compact PEP 393 object: its UCS
data sits in a separate allocation behind a `data` pointer, and the
layout detection of ADR-0012 only described compact strings. `inspect`
therefore reported `Stored::Unknown` and `utf8_of_filtered` fell back to
CPython's UTF-8 encoder (`to_cow`). That fallback ignored the surrogate
stand-in, so `rurex.compile("c").search(Sub("ab\ud800cd"))` raised
`UnicodeEncodeError` while the same text as an exact `str` matched, as it
does in `re`. It also skipped the cold-`str` prefilter (ADR-0013), so a
subclass always paid a CPython encode, and it left the exact-`str` and
subclass paths different ahead of a window-bounded transcode.

## Decision

1. **Read the non-compact storage with the validated layout.**
   `PyUnicodeObject` appends `void *data` to `PyCompactUnicodeObject`,
   which is where compact non-ASCII data begins, so the existing
   `Layout::data_nonascii` offset also locates the subclass `data`
   pointer, and the `utf8_length` and `utf8` cache fields are the same
   ones. `inspect` takes the UCS data through that pointer when
   `state.compact` is clear and then runs the compact logic unchanged:
   ASCII is borrowed, a warm cache is borrowed, a cold string yields
   `Stored::Transcode`. Stand-ins, the prefilter and the Rust transcode
   apply with no further change.
2. **Validate it like the compact fields.** `validate` ends with
   `validate_non_compact`, which builds a subclass instance of every
   storage width (ASCII, UCS-1, UCS-2, UCS-4) and checks the state bits,
   the length, the units behind the `data` pointer and, for non-ASCII
   text, the cache `PyUnicode_AsUTF8AndSize` fills. Failure makes
   `layout` return `None`, so every `str` takes `to_cow`, as before this
   ADR. The CI matrix runs the pytest suite on 3.10, 3.11, 3.12, 3.13,
   3.14 and 3.15 and on the free-threaded 3.14t and 3.15t, and it
   passed on all eight. The abi3 job runs `tests/test_str_subclass.py`
   on 3.10. The Rust unit tests run once, on the runner's `python3`.
3. **Refuse an unreadied string.** Before 3.12 a legacy string can be
   non-compact with a null `data`. `inspect` returns `Unknown` for it, so
   it keeps the `to_cow` fallback, which `to_cow` readies.
4. **`is_ascii_obj` follows the `ascii` bit alone.** An ASCII subclass
   instance has one byte per character like a compact one, so it skips
   offset conversion too.
5. **A prefiltered no-match answers like `re`.** `re` returns the
   haystack itself for an exact `str` and a plain `str` copy for a
   subclass. `split` and `sub`/`subn` now build that answer with
   `PyUnicode_FromObject`, which copies a subclass without calling any
   overridden method (as `Match.group` does with `PyUnicode_Substring`).
   The subclass previously reached these answers through the general
   path, which always built a new `str`.
6. **Initialise the layout with `PyOnceLock`.** The new validation builds
   a class, which allocates GC-tracked objects. On a free-threaded build
   that can start a stop-the-world collection, which waits for every
   attached thread, so a thread parked in a plain `OnceLock` while
   attached deadlocks it: the `utf8` unit tests hung when run in
   parallel on 3.14t. `PyOnceLock` detaches while it waits.
7. **Detect at import.** The same allocations can start a collection on
   any build, and a collection runs finalizers and weakref callbacks. If
   one calls rurex on a `str` during the first call, it re-enters the
   cell from inside its own initialiser. PyO3 leaves that behaviour
   unspecified. Without the import-time call, `tests/test_layout_init.py`
   hangs on 3.15 and passes on 3.11 and 3.14t, so it discriminates on
   3.15 only. The `#[pymodule]` init now calls `utf8::layout` first, so
   detection ends before user code can call rurex; the lazy call in
   `layout()` stays and reads the cached result. A finalizer that runs
   during that import sees a half-built module and cannot call rurex.
8. **A subclass fills its own UTF-8 cache.** For a non-compact string
   whose `inspect` result is `Stored::Transcode`, `utf8_of_filtered`
   first lets the prefilter prove a no-match, which never fills. Then it
   calls `PyUnicode_AsUTF8AndSize` (`to_str`) while attached, as
   `to_cow` did before this ADR, and borrows the cache through
   `inspect`. A reused instance is encoded once, not transcoded on
   every call. A lone surrogate cannot be encoded, so a UCS-2 or UCS-4
   instance is first probed for a surrogate unit (`has_surrogate`, one
   pass over the units; UCS-1 cannot hold one). With a surrogate the
   fill is skipped and the Rust transcode maps it when stand-ins apply,
   or raises `UnicodeEncodeError` otherwise, so Decision 1 and ADR-0033
   apply as before. rurex still never writes the cache of a
   compact `str` (ADR-0012). A readied legacy non-compact `str` before
   3.12 is filled like a subclass instance. Every entry reaches this
   code through `utf8_of_filtered` or `utf8_of`: the `Pattern` methods,
   the module functions and `RegexSet`. An iterator or `Pattern.scanner`
   step first reads the text with CPython's `str` extraction, which
   fills the cache of an exact `str` too, and reaches `utf8_of` only
   for a surrogate. The legacy `Scanner.scan` also reads with
   `extract::<&str>` and stays outside this path (as before this ADR).

## Alternatives rejected

- **`PyUnicode_KIND`/`PyUnicode_DATA` through the C API for a
  subclass.** The macros are not usable under the abi3 build, and the compact
  path already has a validated layout; a second route to the same fields would
  diverge from it.
- **Keep `to_cow` for a subclass and map surrogates around it.** CPython
  fails inside the encoder, before any mapping, and the prefilter would
  still be skipped.
- **Never fill a subclass's cache, as for an exact `str`.** A reused
  instance would be transcoded on every call: a match at the end was 10
  to 15 times slower than before this ADR (UCS-1: 35-48 us before, 390-422
  after).
- **Return `string.clone()` for a prefiltered subclass.** It hands back
  the subclass instance, where `re` returns a plain `str`.
- **Validate the non-compact fields apart from the compact ones.** The
  compact fast path would survive a future change that only moves the
  `data` field, but the two share every offset, so one validation keeps
  the "never wrong" guarantee simple.

## Consequences

- A `str` subclass holding a lone surrogate is searchable by every
  `Pattern` method (`Pattern.scanner` included), module function and
  `RegexSet` method. The legacy `Scanner.scan` still raises `TypeError`
  for a lone surrogate, for an exact `str` too (Decision 8). A cold
  non-ASCII subclass is prefiltered, and one with a lone surrogate is
  transcoded in Rust.
- No overridden method (`__len__`, `__str__`, `__getitem__`, ...) is
  called, as in `re`.
- A reused cold subclass instance is encoded once by CPython, which
  keeps the result in the instance, and later calls borrow it, as before
  this ADR. An exact `str` stays cold and is transcoded on every call.
  A prefiltered no-match call does not fill the cache.
- A subclass instance that holds a lone surrogate is never filled and
  takes the Rust transcode on every call, as an exact `str` does. The
  probe adds one pass over the units on each call that reaches the
  fill. For a 600K-character haystack with a surrogate at the end, a
  search took 735-765 us (UCS-2; an exact `str` 715-794) and 1265-1283 us
  (UCS-4; an exact `str` 1218-1248). A first version tried the fill
  first: it failed after encoding up to the surrogate on every call and
  took 1054-1100 us (UCS-2) and 1912-1950 us (UCS-4) with the surrogate
  at the end. Before this ADR such a call raised.
- The probe costs a new instance one pass over the units on its first
  call, about 25 us for 600K UCS-2 characters (838-863 -> 858-888 us) and
  35 us for UCS-4 (651-673 -> 686-707 us); UCS-1 pays nothing. A reused
  instance that fills pays it once. An instance that holds a lone
  surrogate never fills, so it pays the pass on every call (measured on
  x86_64: 46 us for UCS-2, 65 us for UCS-4).
- The fill runs CPython's encoder, which holds the GIL. ADR-0014
  releases the GIL around a Rust transcode of 32 KiB or more, so a
  large exact `str` lets other threads run during its encode, and a
  large subclass instance does not, as before this ADR. A
  detached transcode cannot fill the cache, so releasing the GIL above
  the threshold would make each reuse of a large instance pay the full
  transcode again (about 284 us against about 30 us from the cache).
- The subclass used by the validation is built from the C-level `type`
  and `str` objects, not through `builtins`, so a program that rebinds
  `builtins.str` or `builtins.type` before the import does not disable
  the fast path. If validation fails, every `str` (subclass or not) uses
  CPython's encoder, and a lone surrogate raises `UnicodeEncodeError`.
- Cost of a cold non-ASCII subclass instance, measured on Apple Silicon
  with 3.14.7 (GIL), plain release builds, 600K characters, `search`,
  three runs of five repeats of 40 calls (ranges in us, `upstream/main`
  before this ADR -> after it):

  | Instance | Match at end | No match |
  | --- | --- | --- |
  | UCS-1, new each call | 356-380 -> 349-360 | 340-357 -> 16-18 |
  | UCS-2, new each call | 768-803 -> 780-802 | 740-768 -> 31-37 |
  | UCS-1, reused | 35-44 -> 26-36 | 17-18 -> 8-9 |
  | UCS-2, reused | 54-75 -> 40-65 | 26-29 -> 12-14 |

  An exact `str` is unchanged: UCS-1 399-424 us for a match at the end
  and 6-8 for no match, UCS-2 877-913 and 14-16. A match that the
  prefilter cannot rule out costs what it cost before this ADR, because
  CPython's encoder runs again; a no-match call is about 20 times faster
  for a new instance, because the prefilter skips the encode and the
  cache fill. On arm64 the Rust transcode is scalar, so the fill costs
  about what a transcode costs. On x86_64 a one-shot subclass call runs
  CPython's encoder, not the AVX2 kernel, and is about 2.5 times an
  exact `str` (2.3-2.5 times before this ADR); reuse is 5-7 times faster
  than an exact `str`.
