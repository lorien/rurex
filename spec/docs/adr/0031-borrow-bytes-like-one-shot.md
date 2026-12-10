# One-shot calls read a bytes-like haystack in place through a held buffer export

Date: 2026-11-27
Status: accepted (decisions 1, 3, 4 and 5 revised 2026-12-10 for
bytes subclasses, issue 13; decision 2 corrected 2026-12-10 for
exporter failures, issue 14)

## Context

A `bytearray`, `memoryview`, `array.array` or `mmap` haystack was converted
to `bytes` on every call, so `p.match(buf, pos)` in a loop copied the whole
buffer per step: quadratic where `re` is linear (1,500 steps over a 30 MB
bytearray took 845 ms against 0.2 ms in `re`; development-machine figures
from the first measurement, not the published `docs/benchmarks.md` ones; on
Python 3.14.7 with the GIL the same loop takes 807 ms before this change,
0.331 ms after, `re` 0.281 ms). Ticket 04 fixed the same
copy for `Match` group reads by slicing through a memoryview, which has no
pointer to give a scan. A scan needs a pointer that stays valid for the
whole call, and rurex scans of 4 KB and more (`search`, `fullmatch`,
`findall`, `count`, `sub`) release the GIL, which `re` never does, so
other threads run while the scan reads.

## Decision

1. **Export the buffer for the call.** `extract_hay` (every one-shot
   method, module-level form, and `RegexSet.is_match`/`matches`) takes
   `Export::get` (a `PyObject_GetBuffer` request with `PyBUF_SIMPLE`, which
   refuses strided and non-buffer objects) and keeps it in
   `HayKeep::Buffer`, dropped when the call returns. While it lives, an
   exporter that honors exports (bytearray, memoryview, array, mmap)
   refuses to resize or free (`BufferError`), so the `&[u8]` the scan
   reads does not dangle. `ctypes.resize` does not honor exports. This is
   the one new `unsafe` (`Export`: the request, the release on drop and
   `slice::from_raw_parts`). `Match` group reads (`buffer_piece`) use the
   same `Export`, released as soon as the piece is copied. An exact
   `bytes` skips the export and is borrowed in place (there is nothing to
   export that differs from its storage). An instance of a `bytes`
   subclass does not: a subclass may override `__buffer__` (PEP 688,
   Python 3.12+), and then its storage is not the buffer `re` reads, so
   it is exported like any other bytes-like object (issue 13).
2. **Copy what cannot be read in place.** A buffer that is not
   C-contiguous (a strided memoryview) takes the previous `bytes(obj)`
   copy, so the logical bytes are read exactly as before; `re` rejects
   such a view, rurex has always accepted it. A failed export whose
   exception carries no Python traceback is a structural refusal from
   CPython: `TypeError` (not a buffer), `BufferError` (a strided view) or
   `ValueError` (a released memoryview, a closed `mmap`). It takes the
   copy, whose conversion raises `re`'s `TypeError`, and a strided view is
   copied and scanned. An exception raised by the object's own
   `__buffer__` carries a traceback, and is reported the way `re` reports
   it: on a haystack, including a group read, as the same `TypeError`,
   with the exporter asked once; on a template `repl`, with its own type
   and message, because `re.sub` propagates it. A callable's returned
   exporter still takes rurex's `TypeError` message; `re` also raises
   `TypeError` there, with different wording. A `MemoryError` and a
   `BaseException` (an interrupt, `SystemExit`) propagate.
3. **Iterators keep their snapshot.** `finditer` and the scanners use
   `extract_snapshot_hay`, which always copies: the iterator outlives the
   call, and holding the export for its lifetime would change the
   documented behavior (mutation invisible, no `BufferError`). The copy
   comes from the export (`memoryview(obj).tobytes()`), not from
   `builtins.bytes`: for a `bytes` subclass the latter returns the
   internal storage and ignores an overridden `__buffer__`.
4. **The abi3 build copies.** `Py_buffer` is stable-ABI only from 3.11 and
   the fallback wheel targets 3.10 (ADR-0005), so under the `abi3` feature
   `HayKeep::Buffer` does not exist and every bytes-like input is copied,
   as before, through its buffer export for the same PEP 688 reason.
5. **Release the GIL only over immutable data.** The export stops a
   resize, not a write. Before this ADR a bytes-like input was copied, so
   a GIL-free scan read private data, and `re` never releases the GIL
   during a scan. A GIL-free scan over a borrowed writable buffer would
   let another Python thread write it mid-scan: a data race (undefined
   behavior in Rust terms) new to GIL builds. `HayKeep::detachable` is
   therefore true for `str`, `bytes` and copies, and for a borrowed buffer
   only when it is a memoryview whose `.obj` is a `bytes` instance (an
   allowlist). Every other borrowed buffer, read-only or not, is scanned
   with the thread attached, and that includes a `bytes` subclass
   instance, whose export this ADR uses instead of its storage.
   `maybe_detach` and `RegexSet` take it. A GIL build thus has no
   concurrent writer during a scan.
6. **Free-threaded builds accept the remaining race.** There is no GIL to
   keep, so a thread writing a bytearray during a scan can make results
   wrong or inconsistent (a data race, formally undefined behavior in
   Rust terms). In practice it does not read out of bounds, because the
   export blocks the resize for exporters that honor exports. `re` has the
   same exposure on free-threaded builds. A callable `repl` writing the buffer
   between `sub` steps is the same kind of race, in one thread, and is
   benign.

## Alternatives rejected

- **A memoryview held for the call** (`PyMemoryView_FromObject`, stable
  ABI, as ticket 04): it pins the exporter the same way but yields no
  pointer to read, so the scan would still need a copy.
- **Raising the abi3 floor to 3.11** to get the buffer API there: narrows
  compatibility for a fallback wheel (ADR-0005 rejected this).
- **Copying only when the GIL is released**: the copy is the quadratic
  cost; small haystacks need the in-place read most (a match loop).
- **Rejecting strided memoryviews like `re`**: a visible behavior break
  that no ticket asked for; the copy path costs nothing for other inputs.
- **Copy writable buffers on free-threaded builds**: sound, but a
  `p.match(buf, pos)` loop over a bytearray goes back to quadratic there
  (AC1 lost on that build). The user accepted the race instead.
- **A per-object critical section** (`Py_BEGIN_CRITICAL_SECTION`) around
  the scan: it only excludes writers that take the same lock (bytearray's
  own methods), not mmap, array or foreign exporters, and would hold a
  lock for a whole scan.
- **Always detach, as the first version did**: a data race on GIL builds
  that was found in review.
- **Trust a read-only export as immutable** (`readonly()`, plus the
  base object of a memoryview): a read-only export says nothing about the
  memory behind it. An `ACCESS_READ` mmap, a read-only NumPy view of a
  writable array, `memoryview(bytearray).toreadonly()` and a PEP 688
  exporter returning a read-only view of a bytearray are all read-only over
  memory another thread can write. An earlier revision did this; the
  allowlist replaced it, at the cost of GIL release for read-only mmaps.
