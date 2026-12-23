//! Three-way UTF-8 haystack borrow for str inputs.
//!
//! The engine matches UTF-8, but CPython stores `str` as UCS-1/2/4.
//! `PyUnicode_AsUTF8AndSize` (via PyO3's `to_str`) encodes-and-caches
//! a UTF-8 copy inside the string object on first use — GIL-held, at
//! CPython's scalar speed (~0.45 GB/s effective). For one-shot scans
//! of many short non-ASCII strings that encode dominates the call
//! (measured on 1M Telegram posts: ~1.0 s of a 1.58 s pile).
//!
//! This module avoids it when possible:
//!
//! 1. **Compact ASCII** — the UCS-1 data *is* valid UTF-8; borrow the
//!    internal buffer zero-copy (exactly what CPython itself does).
//! 2. **Non-ASCII, CPython's utf8 cache present** (some earlier
//!    C-API consumer — rurex's own previous scan, orjson, msgspec,
//!    sqlite, ...) — borrow the cached buffer, zero cost.
//! 3. **Non-ASCII, cache cold** — transcode UCS→UTF-8 in Rust
//!    into an owned buffer. On x86_64 with AVX2+BMI2 this uses the
//!    SIMD kernel in `utf8/simd.rs` (measured 2-4x the scalar
//!    encoder); everything else runs the scalar loop below. Only the
//!    call's `[pos - 1, endpos)` window is transcoded (`Window`), so a
//!    small window on a big string is cheap. rurex never writes the
//!    cache of a compact `str` itself: its buffer is PyMem_Malloc-owned
//!    and only `PyUnicode_AsUTF8AndSize` may write it under its own
//!    allocator rules. A second read of the same compact string through
//!    its end asks CPython to fill it (`fill_on_reuse`); until
//!    then a re-scan re-transcodes at Rust speed -- cheap. A non-compact
//!    `str` (a subclass instance) is filled through
//!    `PyUnicode_AsUTF8AndSize` on its first read through the end that
//!    passes the prefilter (see below).
//!
//! ## Object layout is detected, not assumed
//!
//! Paths 1 and 2 read PEP 393 fields through raw pointers, so the
//! field offsets must be right for the *running* interpreter. They
//! are not universal: the `PyObject` header is 16 bytes on a
//! GIL build but 32 on a free-threaded one (3.13t/3.14t), and
//! `PyCompactUnicodeObject` carried an extra `wstr_length` field
//! before 3.12. Hard-coding one layout silently mis-reads the others
//! — on a free-threaded build the old constants pointed at the
//! refcount, so the "compact ASCII" bit was read from a refcount
//! word and the peek either fell back (slow) or, on some layouts,
//! could have returned a bogus slice.
//!
//! So the layout is discovered once per process (`layout`):
//!
//! - the `length` field is located by matching the known length of
//!   two long ASCII probe strings against pointer-aligned offsets
//!   inside the object (long probes keep every read inside the
//!   allocation);
//! - everything else follows from it, since the PEP 393 field order
//!   is fixed: `length`, `hash`, `state`, then the compact fields
//!   `utf8_length` + `utf8`, then the UCS data (plus `wstr_length`
//!   before 3.12);
//! - the resulting layout is then **validated against CPython's own
//!   behaviour**: the `state` bits and ASCII data must match, a
//!   warm UTF-8 cache must equal `PyUnicode_AsUTF8AndSize`'s bytes,
//!   and a UCS-2 string's units must match its code points.
//!
//! A `str` subclass instance is not compact: its UCS data lives in a
//! separate allocation behind the `data` pointer that `PyUnicodeObject`
//! appends to `PyCompactUnicodeObject`, and its `utf8` cache is the same
//! field as a compact string's. The validation also builds subclass
//! instances of every width and checks the `data` pointer and the cache
//! against their text, so a subclass is read exactly like a compact
//! string. Unlike an exact `str`, a cold subclass instance is also
//! filled through `PyUnicode_AsUTF8AndSize`.
//!
//! If detection or validation fails, `layout` yields `None` and every
//! str haystack is read one code point at a time through the C API
//! (`utf8_by_code_point`) and transcoded like a UCS-4 string,
//! so a lone surrogate maps exactly as on the fast path. The fast path is
//! never entered on an unverified layout, so a future CPython change
//! degrades to "slow", never to "wrong".
//!
//! state bits: `kind:3` << 2 (1/2/4 = UCS-1/2/4), `compact:1` << 5,
//! `ascii:1` << 6. The `utf8` field is written once (cache fill) and
//! never mutated; on free-threaded builds it is loaded atomically,
//! so we always load it atomically (a plain `Relaxed` load on GIL
//! builds compiles to the same instruction).

use pyo3::exceptions::PyUnicodeEncodeError;
use pyo3::ffi;
use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyAny, PyDict, PyString, PyType};

use crate::prefilter::Cold;
use std::slice;

#[cfg(target_arch = "x86_64")]
mod simd;

// The `state` bitfield positions. On a GIL build `interned` is a
// 2-bit field, so `kind` starts at bit 2; on a free-threaded build
// CPython makes `interned` a whole `unsigned char` (it must be
// accessed atomically), which widens it to 8 bits and pushes `kind`,
// `compact` and `ascii` up by 6 (Include/cpython/unicodeobject.h,
// `Py_GIL_DISABLED`). The shift is therefore part of the detected
// layout, not a constant.
mod state_bits {
    pub const KIND_SHIFT_BASE: u32 = 2;
    pub const KIND_MASK: u32 = 0b111;
    pub const COMPACT_BASE: u32 = 5;
    pub const ASCII_BASE: u32 = 6;
}

/// The UCS storage kind (`PyUnicode_1BYTE_KIND` etc.).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Kind {
    Ucs1,
    Ucs2,
    Ucs4,
}

impl Kind {
    /// Bytes per character in UCS storage.
    pub(crate) fn width(self) -> usize {
        match self {
            Kind::Ucs1 => 1,
            Kind::Ucs2 => 2,
            Kind::Ucs4 => 4,
        }
    }
}

/// PEP 393 field offsets for the running interpreter, in bytes from
/// the object pointer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Layout {
    /// `Py_ssize_t length` of the ASCII/compact base object.
    pub length: usize,
    /// `unsigned int state` (bitfield).
    pub state: usize,
    /// `Py_ssize_t utf8_length` (compact strings only).
    pub utf8_length: usize,
    /// `char *utf8` — the lazily filled CPython UTF-8 cache.
    pub utf8: usize,
    /// UCS data start for compact ASCII strings.
    pub data_ascii: usize,
    /// UCS data start for compact non-ASCII strings. It is also where
    /// a non-compact string (a `str` subclass instance) keeps its
    /// `void *data`: `PyUnicodeObject` appends that field to
    /// `PyCompactUnicodeObject`.
    pub data_nonascii: usize,
    /// Extra bits before the `state` bitfields: 0 on a GIL build, 6
    /// on a free-threaded one (see `state_bits`).
    pub state_shift: u32,
}

impl Layout {
    /// `kind` field of a `state` word (1/2/4 = UCS-1/2/4).
    pub fn kind(&self, state: u32) -> u32 {
        (state >> (state_bits::KIND_SHIFT_BASE + self.state_shift)) & state_bits::KIND_MASK
    }

    /// Is the object compact (single allocation)?
    pub fn compact(&self, state: u32) -> bool {
        state & (1 << (state_bits::COMPACT_BASE + self.state_shift)) != 0
    }

    /// Is the string pure ASCII (and hence already valid UTF-8)?
    pub fn ascii(&self, state: u32) -> bool {
        state & (1 << (state_bits::ASCII_BASE + self.state_shift)) != 0
    }
}

impl Layout {
    /// Derive the remaining fields from the `length` offset. The field
    /// order is fixed by PEP 393: length, hash, state (4 bytes padded
    /// to 8), then the compact pair utf8_length/utf8, then the data.
    ///
    /// Before CPython 3.12 the object also carries an eight-byte
    /// `wstr_length` field, and the base object itself is eight bytes
    /// longer, so everything after `state` sits 8 bytes further out —
    /// including the ASCII data — and the non-ASCII data sits 16 bytes
    /// further out (8 for the longer base, 8 for `wstr_length`). Both
    /// shapes are measured on 3.10, 3.11, 3.12 and 3.13; `extra` is 0
    /// or 8 and `validate` decides which.
    const fn from_length(length: usize, extra: usize, state_shift: u32) -> Layout {
        Layout {
            length,
            state: length + 16,
            utf8_length: length + 24 + extra,
            utf8: length + 32 + extra,
            data_ascii: length + 24 + extra,
            data_nonascii: length + 40 + 2 * extra,
            state_shift,
        }
    }
}

fn read_u32(p: *const u8, off: usize) -> u32 {
    unsafe { (p.add(off) as *const u32).read_unaligned() }
}

fn read_usize(p: *const u8, off: usize) -> usize {
    unsafe { (p.add(off) as *const usize).read_unaligned() }
}

fn read_ptr(p: *const u8, off: usize) -> *const u8 {
    unsafe { (p.add(off) as *const *const u8).read_unaligned() }
}

/// Locate `length`, then validate the whole layout against CPython.
fn detect(py: Python<'_>) -> Option<Layout> {
    // Long ASCII probes: their allocations are larger than any
    // offset we scan, so every read stays inside the object.
    let short = PyString::new(py, &"x".repeat(300));
    let long = PyString::new(py, &"y".repeat(700));
    let a = short.as_ptr() as *const u8;
    let b = long.as_ptr() as *const u8;

    let mut found = None;
    // The header is 16 bytes on GIL builds and 32 on free-threaded
    // ones (3.13t/3.14t), so `length` sits at 16, 24 or 32.
    for off in [16usize, 24, 32, 40] {
        if read_usize(a, off) == 300 && read_usize(b, off) == 700 {
            found = Some(off);
            break;
        }
    }
    let length = found?;

    // `wstr_length` existed before 3.12 only; the `state` bitfields
    // shift by 8 on free-threaded builds. Decide both by validation
    // rather than by version sniffing.
    for state_shift in [0u32, 6] {
        for extra in [0usize, 8] {
            let l = Layout::from_length(length, extra, state_shift);
            if validate(py, &l) {
                return Some(l);
            }
        }
    }
    None
}

/// Prove the layout on this interpreter: state bits, ASCII data, a
/// warmed UTF-8 cache, and UCS-2 units must all match CPython.
fn validate(py: Python<'_>, l: &Layout) -> bool {
    // 1. Compact ASCII: state says compact|ascii, data is the text.
    let ascii = PyString::new(py, "abcde");
    let p = ascii.as_ptr() as *const u8;
    let state = read_u32(p, l.state);
    if !l.compact(state) || !l.ascii(state) {
        return false;
    }
    if read_usize(p, l.length) != 5 {
        return false;
    }
    if unsafe { slice::from_raw_parts(p.add(l.data_ascii), 5) } != b"abcde" {
        return false;
    }

    // 2. UCS-1 non-ASCII with the UTF-8 cache warmed by CPython:
    // the peeked bytes must be exactly the UTF-8 encoding.
    let text = "héllo wörld";
    let s = PyString::new(py, text);
    let p = s.as_ptr() as *const u8;
    let state = read_u32(p, l.state);
    if !l.compact(state) || l.ascii(state) || l.kind(state) != 1 {
        return false;
    }
    if read_usize(p, l.length) != text.chars().count() {
        return false;
    }
    if s.to_str().is_err() {
        return false;
    }
    let want = text.as_bytes();
    let cached_len = read_usize(p, l.utf8_length);
    let cached_ptr = read_ptr(p, l.utf8);
    if cached_len != want.len() || cached_ptr.is_null() {
        return false;
    }
    if unsafe { slice::from_raw_parts(cached_ptr, cached_len) } != want {
        return false;
    }

    // 3. UCS-2 data offset: the units must be the string's code
    // points, which is what distinguishes the pre-3.12 extra field.
    let arabic = "مرحبا";
    let s = PyString::new(py, arabic);
    let p = s.as_ptr() as *const u8;
    let state = read_u32(p, l.state);
    if l.kind(state) != 2 {
        return false;
    }
    let units: Vec<u32> = arabic.chars().map(|c| c as u32).collect();
    if read_usize(p, l.length) != units.len() {
        return false;
    }
    let got = unsafe { slice::from_raw_parts(p.add(l.data_nonascii) as *const u16, units.len()) };
    if got.iter().map(|&u| u as u32).ne(units.iter().copied()) {
        return false;
    }

    validate_non_compact(py, l)
}

/// A new `str` subclass, built by calling the metaclass on the C-level
/// type objects. No builtin name is looked up and no source runs, so a program
/// that rebinds `builtins.str` or `builtins.type` before the import
/// cannot change which classes the validation uses.
fn str_subclass<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
    py.get_type::<PyType>()
        .call1(("_Sub", (py.get_type::<PyString>(),), PyDict::new(py)))
}

/// Prove the non-compact reads: a `str` subclass instance of every
/// width keeps its units behind the `data` pointer at `data_nonascii`
/// and fills the same `utf8` cache as a compact string.
fn validate_non_compact(py: Python<'_>, l: &Layout) -> bool {
    let Ok(cls) = str_subclass(py) else {
        return false;
    };
    // (text, kind): ASCII, UCS-1, UCS-2 and UCS-4 storage.
    for (text, kind) in [("abcde", 1), ("héllo", 1), ("مرحبا", 2), ("😀a😁", 4)] {
        let Ok(obj) = cls.call1((text,)) else {
            return false;
        };
        let p = obj.as_ptr() as *const u8;
        let state = read_u32(p, l.state);
        let units: Vec<u32> = text.chars().map(|c| c as u32).collect();
        if l.compact(state)
            || l.kind(state) != kind
            || l.ascii(state) != text.is_ascii()
            || read_usize(p, l.length) != units.len()
        {
            return false;
        }
        let data = read_ptr(p, l.data_nonascii);
        if data.is_null() {
            return false;
        }
        let same = unsafe {
            match kind {
                1 => slice::from_raw_parts(data, units.len())
                    .iter()
                    .map(|&u| u as u32)
                    .eq(units.iter().copied()),
                2 => slice::from_raw_parts(data as *const u16, units.len())
                    .iter()
                    .map(|&u| u as u32)
                    .eq(units.iter().copied()),
                _ => slice::from_raw_parts(data as *const u32, units.len()) == units,
            }
        };
        if !same {
            return false;
        }
        // The cache of a non-ASCII subclass instance: same fields, same
        // contract as a compact string's.
        if !text.is_ascii() {
            let Ok(bound) = obj.cast::<PyString>() else {
                return false;
            };
            if bound.to_str().is_err() {
                return false;
            }
            let cached_len = read_usize(p, l.utf8_length);
            let cached_ptr = read_ptr(p, l.utf8);
            if cached_len != text.len()
                || cached_ptr.is_null()
                || unsafe { slice::from_raw_parts(cached_ptr, cached_len) } != text.as_bytes()
            {
                return false;
            }
        }
    }
    true
}

/// The validated layout for this process, or `None` (fast paths off).
pub(crate) fn layout(py: Python<'_>) -> Option<&'static Layout> {
    #[cfg(feature = "counters")]
    if test_hook::LAYOUT_OFF.load(std::sync::atomic::Ordering::Relaxed) {
        return None;
    }
    // `detect` builds a class, which allocates GC-tracked objects. On a
    // free-threaded build that can trigger a stop-the-world collection,
    // which waits for every attached thread, so a thread blocked in a
    // plain `OnceLock` while attached would deadlock it. `PyOnceLock`
    // detaches while it waits.
    static LAYOUT: PyOnceLock<Option<Layout>> = PyOnceLock::new();
    LAYOUT.get_or_init(py, || detect(py)).as_ref()
}

/// The test hook that makes `layout` answer `None`, so the paths that
/// run without the PEP 393 layout can be tested on an interpreter where
/// detection succeeds. Compiled in only with the `counters`
/// feature; a release build has neither the flag nor the check.
#[cfg(feature = "counters")]
pub(crate) mod test_hook {
    use std::sync::atomic::{AtomicBool, Ordering};

    use pyo3::prelude::*;

    pub(super) static LAYOUT_OFF: AtomicBool = AtomicBool::new(false);

    /// Turn the layout off (`True`) or back on (`False`) for the process.
    #[pyfunction]
    #[pyo3(name = "_layout_off")]
    pub(crate) fn layout_off(off: bool) {
        LAYOUT_OFF.store(off, Ordering::Relaxed);
    }
}

/// A reusable output buffer. The transcoder writes into it and the
/// caller reads it back as UTF-8 for the duration of one call.
///
/// Buffers come from a per-thread free list instead of the allocator:
/// a fresh `Vec` per call is not just a malloc, it is *cold cache* —
/// the kernel's stores then pay write-allocate misses on every line
/// (measured: most of the per-call overhead on short strings). Reusing
/// the same buffer keeps it resident in L1/L2 across calls.
pub(crate) struct Utf8Scratch {
    buf: Vec<u8>,
    len: usize,
    /// Character index of the first transcoded character: `0` for a
    /// whole string, the window's start for a windowed transcode.
    base: usize,
    /// True when a lone surrogate was mapped to the stand-in block, so
    /// text results must be rebuilt with the surrogates restored.
    mapped: bool,
}

/// Retained buffers per thread, and the largest capacity kept (a
/// haystack-sized buffer is freed rather than pinned forever).
const POOL_MAX: usize = 4;
const POOL_CAP_MAX: usize = 1 << 20;

fn pool() -> &'static std::thread::LocalKey<std::cell::RefCell<Vec<Vec<u8>>>> {
    thread_local! {
        static POOL: std::cell::RefCell<Vec<Vec<u8>>> = const { std::cell::RefCell::new(Vec::new()) };
    }
    &POOL
}

impl Utf8Scratch {
    /// Take a buffer with room for at least `cap` bytes.
    fn take(cap: usize) -> Utf8Scratch {
        let mut buf = pool().with(|p| p.borrow_mut().pop()).unwrap_or_default();
        buf.clear();
        buf.reserve(cap);
        Utf8Scratch {
            buf,
            len: 0,
            base: 0,
            mapped: false,
        }
    }

    /// Character index in the original string of the first character
    /// held (`0` unless the transcode was windowed).
    pub(crate) fn base(&self) -> usize {
        self.base
    }

    /// Whether the transcode replaced any lone surrogate.
    pub(crate) fn mapped(&self) -> bool {
        self.mapped
    }

    /// The UTF-8 written by the transcoder.
    pub(crate) fn as_str(&self) -> &str {
        // SAFETY: the transcoder writes valid UTF-8 (validated against
        // CPython's encoder by the differential tests).
        unsafe { std::str::from_utf8_unchecked(&self.buf[..self.len]) }
    }
}

impl Drop for Utf8Scratch {
    fn drop(&mut self) {
        let buf = std::mem::take(&mut self.buf);
        if buf.capacity() <= POOL_CAP_MAX {
            pool().with(|p| {
                let mut p = p.borrow_mut();
                if p.len() < POOL_MAX {
                    p.push(buf);
                }
            });
        }
    }
}

/// A borrowed-or-owned UTF-8 haystack for one call. The borrowed
/// form is valid while the caller keeps the `Bound<PyString>` alive
/// (the string object, and with it the internal/cache buffer, cannot
/// be freed).
pub(crate) enum Utf8Buf<'py> {
    Borrowed(&'py str, bool),
    /// Transcoded in Rust (cache was cold) or copied by CPython
    /// (layout undetected).
    Owned(Utf8Scratch),
    /// A cold transcode was avoided because the pattern's required
    /// first byte is absent from the UCS storage; no match is
    /// possible in this haystack.
    NoMatch,
}

impl Utf8Buf<'_> {
    /// The UTF-8 view, whichever variant this is (tests only; the
    /// call sites read the scratch directly).
    #[cfg(test)]
    fn as_str(&self) -> &str {
        match self {
            Utf8Buf::Borrowed(s, _) => s,
            Utf8Buf::Owned(s) => s.as_str(),
            Utf8Buf::NoMatch => unreachable!("tests only pass haystacks"),
        }
    }
}

/// Which UCS kind / cache state the string is in, per the layout.
enum Stored {
    /// Borrowable UTF-8 right now.
    Utf8(&'static str),
    /// UCS data ready to transcode.
    Transcode(Kind, usize, *const u8),
    /// An object whose storage cannot be read from the validated layout
    /// (an unready pre-3.12 legacy string, or a kind CPython never writes).
    Unknown,
}

/// Where the string's UCS data starts, or `None` for a non-compact
/// string that never had any.
///
/// A compact string holds its UCS data inline. A non-compact one (a `str`
/// subclass instance, or a pre-3.12 legacy string) holds it behind a
/// pointer (the field at `data_nonascii`), which a legacy string
/// that was never readied leaves null.
fn ucs_data(p: *const u8, l: &Layout, state: u32) -> Option<*const u8> {
    if !l.compact(state) {
        let data = read_ptr(p, l.data_nonascii);
        (!data.is_null()).then_some(data)
    } else if l.ascii(state) {
        Some(unsafe { p.add(l.data_ascii) })
    } else {
        Some(unsafe { p.add(l.data_nonascii) })
    }
}

/// Load the pointer of CPython's UTF-8 cache (null while it is cold).
fn utf8_cache(p: *const u8, l: &Layout) -> *const u8 {
    unsafe {
        (p.add(l.utf8) as *const std::sync::atomic::AtomicPtr<u8>)
            .as_ref()
            .expect("non-null address")
            .load(std::sync::atomic::Ordering::Acquire)
    }
}

/// Inspect the string object: borrow UTF-8 when it is already there,
/// otherwise report the UCS buffer to transcode.
fn inspect<'py>(bound: &Bound<'py, PyString>, l: &Layout) -> Stored {
    let p = bound.as_ptr() as *const u8;
    let state = read_u32(p, l.state);
    let len = read_usize(p, l.length);
    let ascii = l.ascii(state);
    let Some(data) = ucs_data(p, l, state) else {
        return Stored::Unknown;
    };
    if ascii {
        // ASCII: one byte per char, valid UTF-8 by construction.
        let bytes = unsafe { slice::from_raw_parts(data, len) };
        return Stored::Utf8(unsafe { std::str::from_utf8_unchecked(bytes) });
    }
    // Non-ASCII: is CPython's UTF-8 cache warm?
    let cached = utf8_cache(p, l);
    if !cached.is_null() {
        let cached_len = read_usize(p, l.utf8_length);
        let bytes = unsafe { slice::from_raw_parts(cached, cached_len) };
        // CPython guarantees the cache is valid UTF-8.
        return Stored::Utf8(unsafe { std::str::from_utf8_unchecked(bytes) });
    }
    let kind = match l.kind(state) {
        1 => Kind::Ucs1,
        2 => Kind::Ucs2,
        4 => Kind::Ucs4,
        // Not a kind CPython produces: take the slow, safe route.
        _ => return Stored::Unknown,
    };
    Stored::Transcode(kind, len, data)
}

/// The UCS units of a non-ASCII `str` whose CPython UTF-8 cache is
/// filled, borrowed for the call.
///
/// A character index is a unit index, and the UTF-8 length of the units
/// before it depends on those units alone, so the byte offset of any
/// character comes from counting units: a vectorized pass with no decoding
/// and no state kept between calls.
pub(crate) enum Units<'a> {
    One(&'a [u8]),
    Two(&'a [u16]),
    Four(&'a [u32]),
}

/// UTF-8 bytes of a run of units: one each, plus one for every unit that
/// needs two or more, and so on up the threshold list. The sum runs in
/// chunks of `$chunk` units into an `$acc` counter, small enough that the
/// counter cannot overflow and wide enough to stay a vector compare-and-add.
macro_rules! utf8_len {
    ($units:expr, $acc:ty, $chunk:expr, $($threshold:expr),+) => {{
        let units = $units;
        let mut total = units.len();
        for chunk in units.chunks($chunk) {
            let mut extra: $acc = 0;
            for &u in chunk {
                $(extra += (u >= $threshold) as $acc;)+
            }
            total += extra as usize;
        }
        total
    }};
}

impl Units<'_> {
    /// Characters in the string.
    pub(crate) fn len(&self) -> usize {
        match self {
            Units::One(u) => u.len(),
            Units::Two(u) => u.len(),
            Units::Four(u) => u.len(),
        }
    }

    /// UTF-8 bytes of the characters `[from, to)`. A warm string holds no
    /// lone surrogate (strict encoding would have failed), so a UCS-2 unit
    /// takes one to three bytes and a UCS-4 unit one to four.
    pub(crate) fn utf8_len(&self, from: usize, to: usize) -> usize {
        crate::counters::add(crate::counters::Counter::Walked, to - from);
        match self {
            Units::One(u) => utf8_len!(&u[from..to], u32, 1 << 16, 0x80u8),
            Units::Two(u) => utf8_len!(&u[from..to], u16, 1 << 14, 0x80u16, 0x800u16),
            Units::Four(u) => utf8_len!(&u[from..to], u32, 1 << 16, 0x80u32, 0x800u32, 0x1_0000u32),
        }
    }
}

/// Strings with fewer units than this never use the cursor: counting
/// their units costs less than the cursor lookup and the reference it
/// would hold.
const CURSOR_MIN_UNITS: usize = 1 << 14;

/// The last large warm string this thread located a `pos` in, and a known
/// position in it. The last call with `pos > 0` or an `endpos` left it: its
/// window start, or the end of the match if it was a `match` that matched.
/// Any other call does not move the cursor.
///
/// The cursor is two thread-locals. `CURSOR_AT` is plain data, so reading
/// it on every call costs no destructor check: the address of the string
/// and the character index and byte offset of that position.
/// `CURSOR_HOLD` owns the strong reference that keeps the string, and so
/// its address, from being freed and reused by a different string while
/// `CURSOR_AT` names it: a hit on the address is a hit on the same string,
/// whose text never changes. It is touched only when the cursor moves to
/// another string. The price is that the string outlives its last user
/// reference until the thread's next qualifying call replaces the entry, or
/// the thread exits.
///
/// Invariant: `CURSOR_AT` names a string only while `CURSOR_HOLD` holds
/// it. The hold's destructor, which runs when the thread exits, clears
/// `CURSOR_AT` first.
struct Hold(Option<Py<PyString>>);

impl Drop for Hold {
    fn drop(&mut self) {
        let _ = CURSOR_AT.try_with(|at| at.set((0, 0, 0)));
    }
}

thread_local! {
    static CURSOR_AT: std::cell::Cell<(usize, usize, usize)> = const { std::cell::Cell::new((0, 0, 0)) };
    static CURSOR_HOLD: std::cell::RefCell<Hold> = const { std::cell::RefCell::new(Hold(None)) };
}

/// A warm string's units plus a known `(character, byte)` pair in its
/// UTF-8 cache, from which any other offset is a count over the
/// characters between the two.
pub(crate) struct WarmText<'a> {
    units: Units<'a>,
    pub(crate) anchor: (usize, usize),
}

impl<'a> WarmText<'a> {
    pub(crate) fn new(units: Units<'a>) -> Self {
        WarmText {
            units,
            anchor: (0, 0),
        }
    }

    pub(crate) fn len(&self) -> usize {
        self.units.len()
    }

    /// The known `(character, byte)` pair nearest to character `to`: the
    /// text start when `to` is closer to it than to the anchor, the anchor
    /// otherwise.
    fn origin(&self, to: usize) -> (usize, usize) {
        let (chars, _) = self.anchor;
        if to < chars && to < chars - to {
            (0, 0)
        } else {
            self.anchor
        }
    }

    /// UTF-8 bytes before character `to`: counted from the nearer of the
    /// text start and the anchor, forwards or backwards.
    pub(crate) fn bytes_before(&self, to: usize) -> usize {
        let (chars, bytes) = self.origin(to);
        if to >= chars {
            bytes + self.units.utf8_len(chars, to)
        } else {
            bytes - self.units.utf8_len(to, chars)
        }
    }

    /// UTF-8 bytes of the characters `[from, to)`.
    pub(crate) fn utf8_len(&self, from: usize, to: usize) -> usize {
        self.units.utf8_len(from, to)
    }

    /// Whether the string is large enough for the cursor to follow it: a
    /// call on it then records a position with `remember`.
    pub(crate) fn has_cursor(&self) -> bool {
        self.len() >= CURSOR_MIN_UNITS
    }
}

/// Move this thread's cursor: character `chars` of `string` starts at byte
/// `bytes` of its UTF-8 cache. Only for a string whose
/// `WarmText::has_cursor` is true.
pub(crate) fn remember(string: &Bound<'_, PyAny>, chars: usize, bytes: usize) {
    let at = string.as_ptr() as usize;
    if CURSOR_AT.get().0 == at {
        CURSOR_AT.set((at, chars, bytes));
    } else {
        remember_another(string, chars, bytes);
    }
}

/// `remember` when the cursor stands in another string (or in none). That
/// string is released after both cells hold the new entry: the release can
/// run a `str` subclass's `__del__`, which may call back in.
#[cold]
fn remember_another(string: &Bound<'_, PyAny>, chars: usize, bytes: usize) {
    let held = string.cast::<PyString>().expect("a str").clone().unbind();
    let _released = CURSOR_HOLD
        .try_with(|hold| {
            // The cell is not borrowed while the old string is
            // released, which is after this closure returns.
            let old = hold.borrow_mut().0.replace(held);
            CURSOR_AT.set((string.as_ptr() as usize, chars, bytes));
            old
        })
        .ok()
        .flatten();
}

/// What one read of a `str`'s PEP 393 header says about it, for the
/// callers that need the answer to several questions at once: is it
/// ASCII, how many characters, and (when its UTF-8 cache is the view
/// being read) its units. Each of those used to read the layout again.
pub(crate) struct StrProbe<'py> {
    /// The `state.ascii` bit: one byte per character, offsets coincide.
    pub(crate) ascii: bool,
    /// `None` for a string whose storage the layout cannot describe (a
    /// legacy string that was never readied).
    storage: Option<Storage>,
    _py: std::marker::PhantomData<&'py ()>,
}

struct Storage {
    len: usize,
    data: *const u8,
    cache: *const u8,
    kind: u32,
}

/// Read `obj`'s header once; `None` when it is not a `str` or the layout
/// is not validated (every fast path off).
pub(crate) fn probe<'py>(obj: &Bound<'py, PyAny>) -> Option<StrProbe<'py>> {
    let s = obj.cast::<PyString>().ok()?;
    let l = layout(obj.py())?;
    let p = s.as_ptr() as *const u8;
    let state = read_u32(p, l.state);
    let storage = ucs_data(p, l, state).map(|data| Storage {
        len: read_usize(p, l.length),
        data,
        cache: utf8_cache(p, l),
        kind: l.kind(state),
    });
    Some(StrProbe {
        ascii: l.ascii(state),
        storage,
        _py: std::marker::PhantomData,
    })
}

impl<'py> StrProbe<'py> {
    /// The length in characters, when the storage is readable.
    pub(crate) fn len(&self) -> Option<usize> {
        self.storage.as_ref().map(|s| s.len)
    }

    /// The units of a non-ASCII `str` whose CPython UTF-8 cache is filled
    /// and is `view`, borrowed for the call, anchored at this
    /// thread's cursor when it points into the string. Comparing the
    /// view's address with the cache's is exact: a view that is a
    /// transcode, a window or another string's text never shares it.
    pub(crate) fn warm_units(&self, obj: &Bound<'py, PyAny>, view: &str) -> Option<WarmText<'py>> {
        let storage = self.storage.as_ref()?;
        if self.ascii || storage.cache != view.as_ptr() {
            return None;
        }
        let len = storage.len;
        // SAFETY: `data`, `len` and the kind come from the validated layout,
        // so the storage holds `len` units of that width, aligned as CPython
        // reads them; the string outlives `'py`.
        let units = unsafe {
            match storage.kind {
                1 => Units::One(slice::from_raw_parts(storage.data, len)),
                2 => Units::Two(slice::from_raw_parts(storage.data as *const u16, len)),
                4 => Units::Four(slice::from_raw_parts(storage.data as *const u32, len)),
                _ => return None,
            }
        };
        let mut text = WarmText::new(units);
        if text.has_cursor() {
            let (at, chars, bytes) = CURSOR_AT.get();
            if at == obj.as_ptr() as usize {
                text.anchor = (chars, bytes);
            }
        }
        Some(text)
    }
}

/// True when `obj` is a `str` (compact or a subclass instance) whose
/// PEP 393 storage is ASCII.
///
/// That means its UTF-8 view has exactly one byte per character, so
/// engine byte offsets already are Python character offsets and the
/// result path can skip offset conversion entirely. O(1): two field
/// reads and no scanning. Anything else (a non-ASCII `str`, a
/// non-`str`, or an object whose layout was not validated) answers
/// `false`; callers then convert offsets the slow way, which is
/// always correct.
pub(crate) fn is_ascii_obj(obj: &Bound<'_, PyAny>) -> bool {
    let Ok(s) = obj.cast::<PyString>() else {
        return false;
    };
    let Some(l) = layout(obj.py()) else {
        return false;
    };
    let state = read_u32(s.as_ptr() as *const u8, l.state);
    l.ascii(state)
}

/// Three-way borrow: ASCII/cache zero-copy, cold non-ASCII transcoded
/// in Rust. When the object layout could not be validated (or the
/// object is a legacy string that was never readied) this reads the
/// code points through the C API (`utf8_by_code_point`). The call sites
/// pass a window and a prefilter through `utf8_of_filtered`; this is the
/// plain form the unit tests use.
#[cfg(test)]
fn utf8_of<'py>(bound: &Bound<'py, PyString>, stand_in: bool) -> PyResult<Utf8Buf<'py>> {
    utf8_of_filtered(bound, None, stand_in, None)
}

/// The `[pos, endpos)` window of a call, as the caller received it
/// (character indices, not yet clamped).
#[derive(Clone, Copy)]
pub(crate) struct Window {
    pub(crate) pos: usize,
    pub(crate) endpos: Option<usize>,
}

impl Window {
    /// The units `[lo, hi)` of a `len`-character string a call must see.
    ///
    /// `lo` is one character before `pos`, so `^`, `\b` and CRLF line
    /// anchors at `pos` see the character `re` shows them. `hi` is
    /// `endpos`: `re` treats it as the end of the text, so nothing after
    /// it is ever read. An `endpos` before `pos` is lifted to `pos`, which
    /// keeps `text_window` able to see that the window is empty. In UCS
    /// storage a character index is a unit index, so the bounds cost
    /// nothing.
    fn units(self, len: usize) -> (usize, usize) {
        let pos = self.pos.min(len);
        let hi = self.endpos.map_or(len, |e| e.min(len)).max(pos);
        (pos.saturating_sub(1), hi)
    }
}

/// Like `utf8_of`, but on the cold-transcode path read only the window
/// and consult the pattern's first-byte prefilter first.
///
/// A cold non-ASCII string is transcoded for the units `window` needs
/// (see `Window::units`; the whole string without one), and the result
/// records where it starts (`Utf8Scratch::base`). The prefilter looks at
/// the same units: a match starts inside `[pos, endpos)`, which the
/// window contains, so a required first byte missing from the window
/// means no match. When it is, return `NoMatch` instead of transcoding.
/// `cold` is the lazily derived prefilter slot, so a pattern is only
/// parsed for it once a cold string actually needs the test.
/// The prefilter is never applied to ASCII strings, warm CPython
/// caches, or objects whose layout could not be validated.
///
/// A read that would transcode through the end of the string, on a
/// string this thread read the same way just before, fills CPython's
/// UTF-8 cache instead (`fill_on_reuse`).
pub(crate) fn utf8_of_filtered<'py>(
    bound: &Bound<'py, PyString>,
    cold: Option<&Cold<'_>>,
    stand_in: bool,
    window: Option<Window>,
) -> PyResult<Utf8Buf<'py>> {
    if let Some(l) = layout(bound.py()) {
        match inspect(bound, l) {
            Stored::Utf8(s) => return Ok(Utf8Buf::Borrowed(s, false)),
            Stored::Transcode(kind, len, data) => {
                let (lo, hi) = window.map_or((0, len), |w| w.units(len));
                // SAFETY: `lo <= hi <= len`, and `data`/`len`/`kind` come
                // from `inspect` under the validated layout, so the offset
                // stays inside the string's UCS storage.
                let part = unsafe { data.add(lo * kind.width()) };
                if let Some(p) = cold.and_then(Cold::first) {
                    // SAFETY: as above; `part` spans `hi - lo` units.
                    if !unsafe { p.may_match_ucs(kind, hi - lo, part) } {
                        return Ok(Utf8Buf::NoMatch);
                    }
                }
                // A read through the end of the string may fill CPython's
                // UTF-8 cache; a call with an earlier `endpos` never does,
                // because a fill buys a windowed call nothing and, for a
                // subclass, the probe below would cost O(len) on every
                // call.
                //
                // A non-compact string (a `str` subclass instance) is
                // filled on its first such read, as `to_cow` did before,
                // so a reused instance is encoded once. A lone
                // surrogate cannot be encoded, so the fill is skipped when
                // the data holds one (it would fail after encoding up to it
                // on every call) and the windowed transcode below maps it
                // when `stand_in` is set and raises `UnicodeEncodeError`
                // otherwise. A compact `str` takes `fill_on_reuse` instead:
                // it is filled on its second such read.
                if hi == len {
                    if !l.compact(read_u32(bound.as_ptr() as *const u8, l.state)) {
                        // With no surrogate, the encode can fail only on
                        // allocation, and that error is returned: a Rust
                        // transcode after it would abort.
                        // SAFETY: as above, `data`/`len`/`kind` come from
                        // `inspect`.
                        if !unsafe { has_surrogate(kind, len, data) } {
                            bound.to_str()?;
                            if let Stored::Utf8(s) = inspect(bound, l) {
                                return Ok(Utf8Buf::Borrowed(s, false));
                            }
                        }
                    } else if let Some(s) = fill_on_reuse(bound, len, kind)? {
                        return Ok(Utf8Buf::Borrowed(s, false));
                    }
                }
                let mut scratch =
                    transcode_maybe_detached(bound.py(), kind, hi - lo, part, stand_in)?;
                scratch.base = lo;
                return Ok(Utf8Buf::Owned(scratch));
            }
            Stored::Unknown => {}
        }
    }
    utf8_by_code_point(bound, stand_in, window)
}

/// Read the window's code points through the C API and transcode them
/// like a UCS-4 string: the path for a `str` whose storage the
/// validated layout cannot describe, because detection failed or the
/// string is an unready pre-3.12 legacy object.
///
/// `PyUnicode_ReadChar` is in the limited API, reads any `str` without
/// calling an overridden method, and answers one code point per index
/// whatever the storage, so the transcode that follows gives the output
/// and the first error of the layout path, a lone surrogate mapped or
/// rejected alike. It costs one call per character and a four-byte copy,
/// and neither the prefilter nor the UTF-8 cache applies. The GIL rule is
/// `transcode_maybe_detached`'s.
fn utf8_by_code_point<'py>(
    bound: &Bound<'py, PyString>,
    stand_in: bool,
    window: Option<Window>,
) -> PyResult<Utf8Buf<'py>> {
    // SAFETY: `bound` is a held `str`. `PyUnicode_GetLength` readies a
    // legacy string, which can fail (MemoryError, or ValueError for a
    // wchar above U+10FFFF); it then returns -1 with the error set.
    let len = unsafe { ffi::PyUnicode_GetLength(bound.as_ptr()) };
    if len < 0 {
        return Err(PyErr::fetch(bound.py()));
    }
    let len = len as usize;
    let (lo, hi) = window.map_or((0, len), |w| w.units(len));
    let code_points = (lo..hi)
        .map(|i| {
            // SAFETY: `i < len`, and the string is ready after
            // `PyUnicode_GetLength` succeeded, so the read cannot fail.
            // The check only honours the C contract: `(Py_UCS4)-1` with
            // an error set, and no code point is `u32::MAX`.
            match unsafe { ffi::PyUnicode_ReadChar(bound.as_ptr(), i as ffi::Py_ssize_t) } {
                u32::MAX => Err(PyErr::fetch(bound.py())),
                code_point => Ok(code_point),
            }
        })
        .collect::<PyResult<Vec<u32>>>()?;
    let mut scratch = transcode_maybe_detached(
        bound.py(),
        Kind::Ucs4,
        code_points.len(),
        code_points.as_ptr() as *const u8,
        stand_in,
    )?;
    scratch.base = lo;
    Ok(Utf8Buf::Owned(scratch))
}

/// The string this thread last read cold through its end, and whether a
/// fill was already tried on it and failed. Holds an address, not a
/// reference: it keeps nothing alive and nothing reads through it.
///
/// A successful fill clears the record: the string is warm from then on
/// and its reads never come back here, so a record left behind would
/// match a new string allocated at the same address and keep it from ever
/// being filled.
///
/// A wrong match -- a different string allocated at the same address
/// with the same length and kind -- only asks `fill_on_reuse` to fill
/// that string's cache, which costs memory and one CPython encode and
/// cannot change an answer.
type Seen = Option<((usize, usize, usize), bool)>;

thread_local! {
    static LAST_COLD_READ: std::cell::Cell<Seen> = const { std::cell::Cell::new(None) };
}

/// Fill CPython's UTF-8 cache when this thread reads the same cold
/// string through its end a second time in a row, and borrow the result.
///
/// A loop that calls `match(s, pos)` on one string would otherwise
/// transcode the tail on every call. The first read of a string only
/// records it, so a one-off call on a short string neither pays for
/// the fill nor leaves a UTF-8 copy behind. `None` means "transcode":
/// first read, a different string in between, or a fill that already
/// failed on this string (a lone surrogate cannot be encoded strictly,
/// and is not retried on every call). A successful fill clears the record.
fn fill_on_reuse<'py>(
    bound: &Bound<'py, PyString>,
    len: usize,
    kind: Kind,
) -> PyResult<Option<&'py str>> {
    let key = (bound.as_ptr() as usize, len, kind.width());
    let try_fill = LAST_COLD_READ.with(|last| match last.get() {
        Some((seen, tried)) if seen == key => {
            last.set(Some((key, true)));
            !tried
        }
        _ => {
            last.set(Some((key, false)));
            false
        }
    });
    if !try_fill {
        return Ok(None);
    }
    let mut size: ffi::Py_ssize_t = 0;
    // SAFETY: `bound` is a held `str`; the call is made with the GIL
    // attached. On success the buffer is owned by the string and valid
    // while the caller holds `bound` (the lifetime `'py`), exactly like
    // the warm-cache borrow in `inspect`. CPython publishes it with a
    // release store that `inspect` pairs with an acquire load.
    let ptr = unsafe { ffi::PyUnicode_AsUTF8AndSize(bound.as_ptr(), &mut size) };
    if ptr.is_null() {
        let err = PyErr::fetch(bound.py());
        // A lone surrogate: leave the string cold. The error is not ours
        // to raise, the transcode below stands the surrogate in. Any other
        // error is an allocation failure, and it is returned: a Rust
        // transcode after it would abort.
        if err.is_instance_of::<PyUnicodeEncodeError>(bound.py()) {
            return Ok(None);
        }
        return Err(err);
    }
    LAST_COLD_READ.with(|last| last.set(None));
    // SAFETY: CPython guarantees the cache is valid UTF-8 of `size` bytes.
    Ok(Some(unsafe {
        std::str::from_utf8_unchecked(slice::from_raw_parts(ptr as *const u8, size as usize))
    }))
}

/// Base of the private-use block standing in for lone surrogates.
///
/// `re` treats a lone surrogate as an ordinary code point. Private-use
/// characters are indistinguishable from surrogates across `re`'s whole
/// class vocabulary -- not `\w`, `\d` or `\s`, matched by `.` and by
/// negated classes, no case mapping -- and the block is 2048 wide,
/// exactly the surrogate range, so the mapping is one code point per
/// code point and every offset stays valid. Plane 15 PUA-A is used
/// because ordinary text does not contain it; a string or pattern that
/// does is refused (see `utf8_of_filtered`'s callers), which is the one
/// remaining corner where a surrogate still raises.
pub(crate) const SURROGATE_BASE: u32 = 0xF0000;

/// Map a lone surrogate (U+D800..U+DFFF) into the stand-in block.
#[inline]
pub(crate) fn surrogate_stand_in(u: u32) -> u32 {
    SURROGATE_BASE + (u - 0xD800)
}

/// Is `cp` inside the stand-in block?
#[inline]
pub(crate) fn in_stand_in_block(cp: u32) -> bool {
    (SURROGATE_BASE..SURROGATE_BASE + 0x800).contains(&cp)
}

#[cfg(test)]
thread_local! {
    // Scans run on this thread, for the test that pins the deferral.
    // Thread local so the other tests' transcodes cannot be counted.
    // `Counter::Scanned` carries the same fact to Python under the
    // `counters` feature; this one works without that feature.
    pub(crate) static SCANS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}

/// Whether the UCS data holds a surrogate code unit (U+D800..U+DFFF).
///
/// UCS-1 storage cannot, so it answers without reading anything. The
/// loop tests a block of units at a time and ORs the results, so the
/// compiler can vectorise it where the target has SIMD.
/// # Safety
///
/// `data` must point to `len` readable code units of `kind`, inside a
/// `str` whose storage the validated layout describes.
unsafe fn has_surrogate(kind: Kind, len: usize, data: *const u8) -> bool {
    fn any<T: Copy + Into<u32>>(units: &[T]) -> bool {
        units.chunks(64).any(|block| {
            block
                .iter()
                .fold(false, |hit, &u| hit | (u.into() & 0xFFFF_F800 == 0xD800))
        })
    }
    match kind {
        Kind::Ucs1 => false,
        // SAFETY: the caller passes `len` readable units of `kind`.
        Kind::Ucs2 => any(unsafe { slice::from_raw_parts(data as *const u16, len) }),
        Kind::Ucs4 => any(unsafe { slice::from_raw_parts(data as *const u32, len) }),
    }
}

/// Whether the haystack holds a real character from the stand-in block.
///
/// A block character is only ambiguous once a lone surrogate has been
/// mapped to its stand-in, so the transcode asks this once, at the first
/// surrogate, instead of testing every chunk. `Ucs1` and
/// `Ucs2` storage cannot hold a plane-15 code point, so they answer
/// without reading anything.
/// # Safety
///
/// `data` must point to `len` readable code units of `kind`, inside a
/// `str` whose storage the validated layout describes.
pub(crate) unsafe fn has_stand_in(kind: Kind, len: usize, data: *const u8) -> bool {
    if !matches!(kind, Kind::Ucs4) {
        return false;
    }
    crate::counters::add(crate::counters::Counter::Scanned, 1);
    #[cfg(test)]
    SCANS.with(|scans| scans.set(scans.get() + 1));
    #[cfg(target_arch = "x86_64")]
    if simd::supported() {
        // SAFETY: the caller passes `len` readable `u32` units of a
        // validated UCS-4 string, and `supported()` checked AVX2.
        return unsafe { simd::has_stand_in(len, data) };
    }
    // SAFETY: the caller passes `len` readable `u32` units.
    let units = unsafe { slice::from_raw_parts(data as *const u32, len) };
    units.iter().any(|&u| in_stand_in_block(u))
}

/// Append `slice` (UTF-8 cut at character boundaries) to `out`, turning
/// each stand-in character back into the lone surrogate it stands for.
///
/// `out` is "surrogate-pass" UTF-8: a surrogate is written as its own
/// three-byte sequence, which `PyUnicode_DecodeUTF8(.., "surrogatepass")`
/// reads back one code point at a time (adjacent surrogates are never
/// merged into an astral character). Only the stand-in block is
/// rewritten; U+F0800.. shares its two-byte prefix and is copied as is.
///
/// `slice` must be valid UTF-8 cut at character boundaries: the
/// four-byte read after each `F3 B0` prefix stays in bounds only
/// because a character that starts with `F3` is complete in `slice`.
pub(crate) fn push_restored(out: &mut Vec<u8>, slice: &[u8]) {
    const PREFIX: &[u8] = b"\xF3\xB0";
    let mut rest = slice;
    while let Some(i) = memchr::memmem::find(rest, PREFIX) {
        // 0xF3 only ever leads a four-byte character.
        debug_assert!(
            i + 4 <= rest.len(),
            "slice ends inside a four-byte character"
        );
        let ch = &rest[i..i + 4];
        let cp = (u32::from(ch[0] & 0x07) << 18)
            | (u32::from(ch[1] & 0x3F) << 12)
            | (u32::from(ch[2] & 0x3F) << 6)
            | u32::from(ch[3] & 0x3F);
        if in_stand_in_block(cp) {
            out.extend_from_slice(&rest[..i]);
            let u = 0xD800 + (cp - SURROGATE_BASE);
            out.extend_from_slice(&[
                0xE0 | (u >> 12) as u8,
                0x80 | ((u >> 6) & 0x3F) as u8,
                0x80 | (u & 0x3F) as u8,
            ]);
        } else {
            out.extend_from_slice(&rest[..i + 4]);
        }
        rest = &rest[i + 4..];
    }
    out.extend_from_slice(rest);
}

/// Does the pattern permit the surrogate stand-in mapping?
///
/// False when the pattern can tell a stand-in character from a
/// surrogate or from a real character: it names a code point in the
/// block (literally or through a `\x{...}` escape), or it asks for a
/// property that separates private use (Co) from surrogates (Cs). Such
/// a pattern keeps the old behaviour -- a lone surrogate in the
/// haystack raises -- which is the only residual corner.
pub(crate) fn pattern_allows_stand_in(pattern: &str) -> bool {
    let mut chars = pattern.chars().peekable();
    while let Some(c) = chars.next() {
        if in_stand_in_block(c as u32) {
            return false;
        }
        if c != '\\' {
            continue;
        }
        match chars.next() {
            Some('x') if chars.peek() == Some(&'{') => {
                chars.next();
                let mut value = 0u32;
                let mut digits = 0;
                for d in chars.by_ref() {
                    if d == '}' {
                        break;
                    }
                    let v = match d.to_digit(16) {
                        Some(v) => v,
                        None => return true,
                    };
                    value = value.saturating_mul(16).saturating_add(v);
                    digits += 1;
                }
                if digits > 0 && in_stand_in_block(value) {
                    return false;
                }
            }
            Some('p') | Some('P') if chars.peek() == Some(&'{') => {
                chars.next();
                let mut name = String::new();
                for d in chars.by_ref() {
                    if d == '}' {
                        break;
                    }
                    name.push(d);
                }
                let tail = name.rsplit('=').next().unwrap_or("").trim();
                if tail == "Co" || tail == "Cs" {
                    return false;
                }
            }
            _ => {}
        }
    }
    true
}

fn surrogate_error() -> PyErr {
    PyUnicodeEncodeError::new_err((
        "utf-8",
        "'surrogates not allowed'",
        0,
        0,
        "surrogates not allowed",
    ))
}

/// Source size at which the GIL is released around the transcode.
/// Short strings (the Telegram corpus) stay GIL-held: the handoff costs
/// more than the encode. Long documents (the homepage corpus) cross
/// this and let other Python threads run during the encode.
const TRANSCODE_DETACH_MIN_BYTES: usize = 32 * 1024;

/// Transcode, releasing the GIL first when the source is large enough
/// to pay for the handoff.
///
/// The pointer has one of two sources. Under the validated layout it is
/// the UCS buffer from `inspect`: `utf8_of_filtered` holds the `Bound`
/// string across the detach, and `str` is immutable, so the buffer cannot
/// move or be freed while another Python thread runs. From
/// `utf8_by_code_point` it is that function's own `code_points` vector,
/// which the caller's frame owns for the whole call.
fn transcode_maybe_detached(
    py: Python<'_>,
    kind: Kind,
    len: usize,
    data: *const u8,
    stand_in: bool,
) -> PyResult<Utf8Scratch> {
    let source_bytes = len * kind.width();
    if source_bytes < TRANSCODE_DETACH_MIN_BYTES {
        return unsafe { transcode(kind, len, data, stand_in) };
    }
    let addr = data as usize;
    py.detach(move || unsafe { transcode(kind, len, addr as *const u8, stand_in) })
}

/// Transcode UCS-1/2/4 to UTF-8 in Rust (cache was cold), into a
/// reused scratch buffer.
///
/// On x86_64 CPUs with AVX2+BMI2 the SIMD kernel in `simd` handles
/// the bulk; the scalar loop is the portable fallback, the error
/// path, and the reference the kernel is differentially tested
/// against.
unsafe fn transcode(
    kind: Kind,
    len: usize,
    data: *const u8,
    stand_in: bool,
) -> PyResult<Utf8Scratch> {
    crate::counters::add(crate::counters::Counter::Transcoded, len);
    let cap = (match kind {
        Kind::Ucs1 => len * 2,
        Kind::Ucs2 => len * 3,
        Kind::Ucs4 => len * 4,
    }) + 32;
    let mut scratch = Utf8Scratch::take(cap);
    let mut mapped = false;
    let n = unsafe {
        #[cfg(target_arch = "x86_64")]
        if simd::supported() {
            simd::transcode(kind, len, data, stand_in, &mut mapped, &mut scratch.buf)?
        } else {
            transcode_scalar(kind, len, data, stand_in, &mut mapped, &mut scratch.buf)?
        }
        #[cfg(not(target_arch = "x86_64"))]
        transcode_scalar(kind, len, data, stand_in, &mut mapped, &mut scratch.buf)?
    };
    scratch.len = n;
    scratch.mapped = mapped;
    Ok(scratch)
}

/// Scalar UCS→UTF-8 encoder: one unit at a time, appended to `out`.
/// Returns the number of bytes written. Surrogates (UCS-2/UCS-4) and
/// values above U+10FFFF (UCS-4) raise `UnicodeEncodeError`, like
/// `PyUnicode_AsUTF8AndSize`.
unsafe fn transcode_scalar(
    kind: Kind,
    len: usize,
    data: *const u8,
    stand_in: bool,
    mapped: &mut bool,
    out: &mut Vec<u8>,
) -> PyResult<usize> {
    let start = out.len();
    let s = unsafe {
        match kind {
            Kind::Ucs1 => {
                // Latin-1: each byte is a code point < 256.
                let data = slice::from_raw_parts(data, len);
                data.iter().map(|&b| b as char).collect::<String>()
            }
            Kind::Ucs2 => {
                // NOT `String::from_utf16`: it would merge adjacent
                // lone surrogates into an astral code point, but in
                // UCS-2 storage (CPython picks the kind by max code
                // point) every surrogate unit is a lone surrogate
                // *code point* and must raise, exactly like
                // `PyUnicode_AsUTF8AndSize`.
                // UCS-2 storage cannot contain a stand-in block code
                // point (the block is astral), so mapping a lone
                // surrogate can never alias a real character here.
                let units = slice::from_raw_parts(data as *const u16, len);
                let mut out = String::with_capacity(len * 3);
                for &u in units {
                    let cp = u as u32;
                    let c = match char::from_u32(cp) {
                        Some(c) => c,
                        None if stand_in && cp <= 0xDFFF => {
                            *mapped = true;
                            char::from_u32(surrogate_stand_in(cp)).expect("stand-in is valid")
                        }
                        None => return Err(surrogate_error()),
                    };
                    out.push(c);
                }
                out
            }
            Kind::Ucs4 => {
                // UCS-4 storage can hold a real character from the
                // stand-in block, which a mapped surrogate cannot be told
                // from. A haystack holding both raises, in either order;
                // rather than test every unit for the block character,
                // the whole buffer is scanned once, when the first
                // surrogate is about to be mapped. A
                // surrogate-free haystack therefore pays nothing.
                let units = slice::from_raw_parts(data as *const u32, len);
                let mut out = String::with_capacity(len);
                let substituting = stand_in;
                let mut scanned = false;
                for &u in units {
                    let c = match char::from_u32(u) {
                        Some(c) => c,
                        None if substituting && (0xD800..0xE000).contains(&u) => {
                            if !scanned {
                                scanned = true;
                                // SAFETY: `data`/`len` are the caller's
                                // validated UCS-4 units.
                                if has_stand_in(Kind::Ucs4, len, data) {
                                    return Err(surrogate_error());
                                }
                            }
                            *mapped = true;
                            char::from_u32(surrogate_stand_in(u)).expect("stand-in is valid")
                        }
                        None => return Err(surrogate_error()),
                    };
                    out.push(c);
                }
                out
            }
        }
    };
    out.extend_from_slice(s.as_bytes());
    Ok(out.len() - start)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn utf8_of_str(py: Python<'_>, s: &str) -> String {
        let obj = PyString::new(py, s);
        utf8_of(&obj, false).unwrap().as_str().to_string()
    }

    fn py_of(s: &str) -> String {
        Python::attach(|py| utf8_of_str(py, s))
    }

    /// Build a Python str from raw code points — the only way to
    /// create lone surrogates, since a Rust `str` cannot hold them.
    fn py_str_from_cps<'py>(py: Python<'py>, cps: &[u32]) -> Bound<'py, PyString> {
        let list = cps
            .iter()
            .map(|c| c.to_string())
            .collect::<Vec<_>>()
            .join(",");
        let code =
            std::ffi::CString::new(format!("\"\".join(map(chr, [{list}]))")).expect("no NUL");
        let obj = py
            .eval(&code, None, None)
            .expect("chr() of valid code points");
        obj.cast_into::<PyString>().expect("join of chr is str")
    }

    /// The stand-in-block scan runs at most once per transcode, and never
    /// on a haystack without a lone surrogate: that is the whole point of
    /// deferring it to the first surrogate.
    /// The deferred scan covers the whole buffer, not the prefix walked so
    /// far: a block character in the first chunk and a surrogate many
    /// chunks later must still raise, in either order.
    #[test]
    fn stand_in_collision_is_found_across_many_chunks() {
        let len = 4096;
        for (first, later) in [(0xF0000, 0xD800), (0xD800, 0xF0000)] {
            let mut cps = vec![b'a' as u32; len];
            cps[0] = first;
            cps[len - 1] = later;
            assert_eq!(
                stand_in_verdicts(&cps, true),
                [None, None],
                "a collision must raise ({first:#x} then {later:#x})"
            );
        }
        // A block character alone turns nothing off and maps nothing.
        let mut cps = vec![b'a' as u32; len];
        cps[len - 1] = 0xF0000;
        assert_eq!(stand_in_verdicts(&cps, true), [Some(false), Some(false)]);
        // A surrogate alone on the same long haystack still maps.
        cps[len - 1] = 0xD800;
        assert_eq!(stand_in_verdicts(&cps, true), [Some(true), Some(true)]);
    }

    #[test]
    fn the_block_scan_runs_once_and_only_with_a_surrogate() {
        let scans = || SCANS.with(|n| n.get());
        let scanned = |cps: &[u32]| -> (usize, bool) {
            let before = scans();
            let mut out = Vec::new();
            let mut mapped = false;
            let p = cps.as_ptr() as *const u8;
            let ok =
                unsafe { transcode_scalar(Kind::Ucs4, cps.len(), p, true, &mut mapped, &mut out) }
                    .is_ok();
            (scans() - before, ok)
        };
        // No surrogate: nothing to prove, nothing scanned.
        assert_eq!(scanned(&[0x61, 0xF0000, 0x62]), (0, true));
        assert_eq!(scanned(&[0x61, 0x62, 0x63]), (0, true));
        assert_eq!(scanned(&[0xF0000, 0xF07FF]), (0, true));
        // A surrogate: one scan, then every later surrogate is free.
        assert_eq!(scanned(&[0x61, 0xD800, 0x62, 0xD800, 0x63]), (1, true));
        assert_eq!(scanned(&[0xD800]), (1, true));
        // A scan that finds the block character raises, still once.
        assert_eq!(scanned(&[0xD800, 0xF0000]), (1, false));
        assert_eq!(scanned(&[0xF0000, 0xD800]), (1, false));
    }

    /// The same facts through the real entry point, so the AVX2 chunk loop
    /// is the code under test where the host has it. The scalar-only test
    /// above cannot see a chunk loop that started scanning per chunk.
    #[cfg(target_arch = "x86_64")]
    #[test]
    fn the_avx2_kernel_scans_once_and_only_with_a_surrogate() {
        // `transcode` falls back to the scalar encoder without AVX2, so
        // this would silently test the path above instead.
        if !simd::supported() {
            return;
        }
        let scans = || SCANS.with(|n| n.get());
        let scanned = |cps: &[u32]| -> (usize, bool) {
            let before = scans();
            let p = cps.as_ptr() as *const u8;
            let ok = unsafe { transcode(Kind::Ucs4, cps.len(), p, true) }.is_ok();
            (scans() - before, ok)
        };
        // Longer than one 8-unit chunk, so the kernel loop runs.
        let mut cps = vec![0x1F600u32; 64];
        assert_eq!(scanned(&cps), (0, true));
        cps[63] = 0xD800;
        assert_eq!(scanned(&cps), (1, true));
        cps[0] = 0xF0000;
        assert_eq!(scanned(&cps), (1, false));
        cps[0] = 0x61;
        cps[63] = 0x61;
        assert_eq!(scanned(&cps), (0, true));
    }

    #[test]
    fn push_restored_rewrites_only_the_stand_in_block() {
        let restored = |s: &str| {
            let mut out = b"<".to_vec();
            push_restored(&mut out, s.as_bytes());
            out
        };
        let chr = |u: u32| char::from_u32(u).unwrap();
        // No stand-in: a plain copy.
        assert_eq!(restored("a\u{e9}\u{1F600}"), "<a\u{e9}\u{1F600}".as_bytes());
        // First and last of the block become 3-byte surrogates.
        assert_eq!(restored(&chr(0xF0000).to_string()), b"<\xED\xA0\x80");
        assert_eq!(restored(&chr(0xF07FF).to_string()), b"<\xED\xBF\xBF");
        // One past the block shares the prefix and is untouched.
        let past = chr(0xF0800).to_string();
        assert_eq!(restored(&past), [b"<", past.as_bytes()].concat());
        // Neighbours, adjacent stand-ins, and text around them.
        let s = format!("x{}{}{}y", chr(0xF0000), chr(0xF07FF), chr(0xF0800));
        let want = [
            &b"<x"[..],
            b"\xED\xA0\x80\xED\xBF\xBF",
            chr(0xF0800).to_string().as_bytes(),
            b"y",
        ]
        .concat();
        assert_eq!(restored(&s), want);
        // The prefix is found right after another 4-byte character.
        let s = format!("{}{}", chr(0x1F600), chr(0xF0001));
        assert_eq!(
            restored(&s),
            [b"<\xF0\x9F\x98\x80".as_slice(), b"\xED\xA0\x81"].concat()
        );
    }

    /// Layout detection must succeed on every interpreter we ship
    /// for — this is the guard that keeps the field peeking honest
    /// (a GIL build, a free-threaded build, and pre-3.12 all differ).
    #[test]
    fn layout_detected_and_validated() {
        Python::attach(|py| {
            let l = layout(py).expect("PEP 393 layout not detected/validated");
            // The derived offsets must be self-consistent: hash and
            // state are fixed, and the pre-3.12 shapes add 8 or 16
            // bytes after `state`.
            assert_eq!(l.state, l.length + 16);
            let extra = l.utf8_length - (l.length + 24);
            assert!(matches!(extra, 0 | 8), "extra = {extra}");
            assert_eq!(l.utf8, l.length + 32 + extra);
            assert_eq!(l.data_ascii, l.length + 24 + extra);
            assert_eq!(l.data_nonascii, l.length + 40 + 2 * extra);
            assert!(l.data_nonascii > l.utf8);
            assert!(matches!(l.state_shift, 0 | 6));
        });
    }

    /// Byte-equality with CPython's own encoder over a torture
    /// corpus: Arabic (UCS-2), emoji/astral (UCS-4), European
    /// latin-1, pure ASCII, embedded NUL, mixed scripts, long runs.
    #[test]
    fn transcode_matches_cpython_encoder() {
        let cases: Vec<String> = vec![
            "hello world".to_string(),
            "café naïve résumé".to_string(),         // latin-1 → Ucs1
            "مرحبا بالعالم خط عريض جدا".to_string(), // Arabic BMP
            "emoji: 🎉🚀😀👍🏽 family 👨‍👩‍👧‍👦".to_string(), // astral + ZWJ
            "mixed مرحبا café 🎉 ascii".to_string(),
            "with\0embedded\0nul".to_string(),
            "русский текст".to_string(),
            "日本語のテキスト、漢字とかな".to_string(),
            String::new(),
            "x".repeat(10_000),
            "مرحبا".repeat(5_000),
        ];
        for s in cases {
            let via_rust = py_of(&s);
            let via_py = Python::attach(|py| {
                let obj = PyString::new(py, &s);
                // The authoritative check: Python's own utf-8 encode.
                obj.to_str().unwrap().as_bytes().to_vec()
            });
            assert_eq!(
                via_rust.as_bytes(),
                via_py.as_slice(),
                "case {:?}",
                s.chars().take(20).collect::<String>()
            );
            assert_eq!(via_rust, s);
        }
    }

    /// Randomized differential fuzz vs CPython's own encoder over
    /// raw code points (surrogates included): both must agree on
    /// the verdict, and on success byte for byte (cold path, so the
    /// transcoder runs).
    #[test]
    fn fuzz_transcode_matches_cpython_encoder() {
        struct Rng(u64);
        impl Rng {
            fn next(&mut self) -> u64 {
                self.0 = self
                    .0
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                self.0 >> 11
            }
        }
        let alphabet: &[u32] = &[
            0x61, 0x5A, 0x30, 0x20, 0x0A, 0x00, // ASCII + space + NUL
            0xE9, 0xEF, 0x100, // Latin-1 supplement
            0x645, 0x644, 0x639, // Arabic
            0x65E5, 0x672C, 0x8A9E, // CJK
            0x1F389, 0x1F680, 0x1F3FD, // astral emoji
            0xD800, 0xDFFF, 0xD82A, 0xDEE0, // lone surrogates
        ];
        let mut rng = Rng(0x5EED_1234);
        for _ in 0..4000 {
            let len = (rng.next() % 80) as usize;
            let cps: Vec<u32> = (0..len)
                .map(|_| alphabet[(rng.next() as usize) % alphabet.len()])
                .collect();
            Python::attach(|py| {
                let obj = py_str_from_cps(py, &cps);
                let via_rust = utf8_of(&obj, false);
                let via_cpython = obj.to_str();
                match (via_rust, via_cpython) {
                    (Ok(a), Ok(b)) => assert_eq!(a.as_str(), b, "cps {cps:?}"),
                    (Err(_), Err(_)) => {}
                    (a, b) => panic!(
                        "verdict mismatch cps {cps:?}: ok={} cpython_ok={}",
                        a.is_ok(),
                        b.is_ok()
                    ),
                }
            });
        }
    }

    /// The code-point path answers like the layout path: the
    /// same text, the same `mapped` and `base`, and the same verdict, for
    /// lone surrogates, stand-in block characters, windows and both
    /// settings of `stand_in`.
    #[test]
    fn the_code_point_path_matches_the_layout_path() {
        let mut state = 0x00C0_DE23_u64;
        let mut next = move || {
            state = state
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            (state >> 33) as usize
        };
        let alphabet: &[u32] = &[
            0x61, 0x20, 0xE9, 0x645, 0x65E5, 0x1F389, // widths 1 to 4
            0xD800, 0xDFFF, 0xDC80, // lone surrogates
            0xF0000, 0xF07FF, 0xF0800, // the stand-in block and its edges
        ];
        Python::attach(|py| {
            // Kept alive so no string is allocated at a freed one's address,
            // which would make `fill_on_reuse` borrow instead of transcode.
            let mut held = Vec::new();
            for _ in 0..4000 {
                let len = next() % 40;
                let mut cps: Vec<u32> = (0..len)
                    .map(|_| alphabet[next() % alphabet.len()])
                    .collect();
                // Two non-ASCII characters keep the layout path off its
                // ASCII borrow and off the shared one-character strings
                // (their UTF-8 is usually cached), which have no window.
                cps.extend([0xE9, 0xE9]);
                let window = (next() % 3 != 0).then(|| Window {
                    pos: next() % (len + 3),
                    endpos: (next() % 2 == 0).then(|| next() % (len + 3)),
                });
                let stand_in = next() % 4 != 0;
                let obj = py_str_from_cps(py, &cps);
                let via_layout = utf8_of_filtered(&obj, None, stand_in, window);
                let via_code_points = utf8_by_code_point(&obj, stand_in, window);
                let what = format!("cps {cps:?} stand_in {stand_in}");
                match (via_layout, via_code_points) {
                    (Ok(Utf8Buf::Owned(a)), Ok(Utf8Buf::Owned(b))) => {
                        assert_eq!(a.as_str(), b.as_str(), "{what}");
                        assert_eq!((a.mapped(), a.base()), (b.mapped(), b.base()), "{what}");
                    }
                    (Err(a), Err(b)) => assert_eq!(a.to_string(), b.to_string(), "{what}"),
                    (a, b) => panic!(
                        "{what}: layout ok={} code points ok={}",
                        a.is_ok(),
                        b.is_ok()
                    ),
                }
                held.push(obj);
            }
        });
    }

    /// Every kernel-chunk boundary shape (the 8-unit SIMD loop and
    /// the scalar tail) over mixed-width content.
    #[test]
    fn chunk_boundaries_match_cpython_encoder() {
        let alphabet: Vec<char> = "aéل文🎉\0".chars().collect();
        for len in 0usize..=40 {
            for pattern in 0..7usize {
                let s: String = (0..len)
                    .map(|i| alphabet[(i + pattern) % alphabet.len()])
                    .collect();
                let via_rust = py_of(&s);
                let via_cpython = Python::attach(|py| {
                    let obj = PyString::new(py, &s);
                    obj.to_str().unwrap().as_bytes().to_vec()
                });
                assert_eq!(via_rust.as_bytes(), via_cpython.as_slice(), "len {len}");
            }
        }
    }

    /// A lone surrogate at every position of a mixed string must
    /// raise UnicodeEncodeError (cold, via utf8_of), matching
    /// `PyUnicode_AsUTF8AndSize`. Includes the adjacent-lone-
    /// surrogate pair (0xD82A, 0xDEE0) — two code points, NOT a
    /// UTF-16 pair (regression: the scalar path used to merge them
    /// via `String::from_utf16`).
    #[test]
    fn lone_surrogates_raise_at_every_position() {
        Python::attach(|py| {
            let base: Vec<u32> = "مرحبا abc 🎉 نص ".chars().map(|c| c as u32).collect();
            for pos in [0usize, 1, 3, 7, 8, 9, 15, 16, 17, 31] {
                for bad in [0xD800u32, 0xDFFF, 0xD82A] {
                    let mut cps = base.clone();
                    cps.insert(pos.min(cps.len()), bad);
                    let obj = py_str_from_cps(py, &cps);
                    let e = match utf8_of(&obj, false) {
                        Err(e) => e,
                        Ok(_) => panic!("surrogates must raise"),
                    };
                    let t = e.value(py).get_type().to_string();
                    assert!(t.contains("UnicodeEncodeError"), "got {t}");
                    // Warm-cache variant raises too (CPython's own
                    // encoder rejects it as well).
                    assert!(obj.to_str().is_err());
                }
            }
            // Adjacent lone surrogates (a UTF-16 pair by bytes).
            let obj = py_str_from_cps(py, &[0xD82A, 0xDEE0]);
            assert!(utf8_of(&obj, false).is_err());
            assert!(obj.to_str().is_err());
        });
    }

    /// UCS-4 `cps` through `transcode_scalar` and through `transcode`
    /// (the SIMD kernel on x86_64 with AVX2). `Some(mapped)` on success,
    /// `None` when the transcode raises.
    fn stand_in_verdicts(cps: &[u32], stand_in: bool) -> [Option<bool>; 2] {
        Python::attach(|_py| {
            let run = |scalar: bool| {
                let mut out = Vec::with_capacity(cps.len() * 4 + 32);
                let mut mapped = false;
                let p = cps.as_ptr() as *const u8;
                let r = unsafe {
                    if scalar {
                        transcode_scalar(Kind::Ucs4, cps.len(), p, stand_in, &mut mapped, &mut out)
                    } else {
                        transcode(Kind::Ucs4, cps.len(), p, stand_in).map(|s| {
                            mapped = s.mapped();
                            s.as_str().len()
                        })
                    }
                };
                r.ok().map(|_| mapped)
            };
            [run(true), run(false)]
        })
    }

    /// A lone surrogate and a real stand-in block character in one
    /// UCS-4 haystack cannot be told apart once mapped, so the
    /// transcode must raise in either order and at any distance (the
    /// 8-unit SIMD chunk, the scalar tail, and runs of whole chunks in
    /// between). Either alone is fine.
    #[test]
    fn stand_in_collision_raises_in_both_kernels() {
        for gap in 0usize..=40 {
            for lead in [0usize, 3] {
                for block in [0xF0000u32, 0xF07FF] {
                    for sur in [0xD800u32, 0xDFFF] {
                        let around = |a: u32, b: u32| {
                            let mut v = vec![b'a' as u32; lead];
                            v.push(a);
                            v.extend(std::iter::repeat_n(b'a' as u32, gap));
                            v.push(b);
                            v
                        };
                        let what = format!("gap {gap} lead {lead} block {block:X} sur {sur:X}");
                        assert_eq!(
                            stand_in_verdicts(&around(sur, block), true),
                            [None, None],
                            "surrogate then block, {what}"
                        );
                        assert_eq!(
                            stand_in_verdicts(&around(block, sur), true),
                            [None, None],
                            "block then surrogate, {what}"
                        );
                        // The same haystack with substitution off raises
                        // for the surrogate alone.
                        assert_eq!(
                            stand_in_verdicts(&around(sur, block), false),
                            [None, None],
                            "stand_in off, {what}"
                        );
                        // A block character alone is ordinary text, and
                        // a surrogate alone is mapped.
                        for stand_in in [true, false] {
                            assert_eq!(
                                stand_in_verdicts(&around(block, 0xF0001), stand_in),
                                [Some(false), Some(false)],
                                "block only, {what}"
                            );
                        }
                        assert_eq!(
                            stand_in_verdicts(&around(sur, b'z' as u32), true),
                            [Some(true), Some(true)],
                            "surrogate only, {what}"
                        );
                    }
                }
            }
        }
    }

    /// Mapped chunks followed by whole surrogate-free chunks and then a
    /// block character, and the reverse.
    #[test]
    fn stand_in_collision_across_many_chunks() {
        let mut after = vec![0xD800u32; 20];
        after.extend(vec![b'a' as u32; 64]);
        after.push(0xF0000);
        assert_eq!(stand_in_verdicts(&after, true), [None, None]);
        let mut before = vec![0xF0000u32];
        before.extend(vec![b'a' as u32; 64]);
        before.extend(vec![0xD800u32; 20]);
        assert_eq!(stand_in_verdicts(&before, true), [None, None]);
    }

    /// The surrogate probe sees one unit anywhere in a block, at the
    /// range edges, and in the tail after the last whole block.
    #[test]
    fn has_surrogate_finds_one_unit_anywhere() {
        let probe = |kind: Kind, units: &[u32]| {
            let wide: Vec<u16>;
            let data = match kind {
                Kind::Ucs2 => {
                    wide = units.iter().map(|&u| u as u16).collect();
                    wide.as_ptr() as *const u8
                }
                _ => units.as_ptr() as *const u8,
            };
            unsafe { has_surrogate(kind, units.len(), data) }
        };
        for len in [1usize, 63, 64, 65, 200] {
            for kind in [Kind::Ucs2, Kind::Ucs4] {
                assert!(!probe(kind, &vec![b'a' as u32; len]));
                for at in [0, len / 2, len - 1] {
                    for unit in [0xD800u32, 0xDBFF, 0xDC00, 0xDFFF] {
                        let mut units = vec![b'a' as u32; len];
                        units[at] = unit;
                        assert!(probe(kind, &units), "{kind:?} {len} {at} {unit:x}");
                    }
                    for unit in [0xD7FFu32, 0xE000] {
                        let mut units = vec![b'a' as u32; len];
                        units[at] = unit;
                        assert!(!probe(kind, &units), "{kind:?} {len} {at} {unit:x}");
                    }
                }
            }
        }
        assert!(!probe(Kind::Ucs4, &[0x1F600, 0xF0000, 0x10FFFF]));
        assert!(!probe(Kind::Ucs1, &[0xFF; 70]));
    }

    /// The cache peek must hit after any C-API consumer touched the
    /// string — validates the detected offsets at the running
    /// interpreter.
    #[test]
    fn peek_hits_cache_after_to_str() {
        Python::attach(|py| {
            let s = "مرحبا بالعالم"; // non-ASCII, cache starts cold
            let obj = PyString::new(py, s);
            let l = layout(py).expect("layout");
            assert!(matches!(inspect(&obj, l), Stored::Transcode(..)));
            let _ = obj.to_str(); // CPython populates the cache
            match inspect(&obj, l) {
                Stored::Utf8(got) => assert_eq!(got, s),
                _ => panic!("cache must be warm now"),
            }
            match utf8_of(&obj, false).unwrap() {
                Utf8Buf::Borrowed(got, _) => assert_eq!(got, s),
                Utf8Buf::Owned(_) => panic!("warm non-ASCII must borrow"),
                Utf8Buf::NoMatch => panic!("no prefilter was passed"),
            }
        });
    }

    /// ASCII strings must borrow the internal buffer (never
    /// transcode, never touch the cache field).
    #[test]
    fn ascii_borrows_internal_buffer() {
        Python::attach(|py| {
            let obj = PyString::new(py, "hello world 123");
            match utf8_of(&obj, false).unwrap() {
                Utf8Buf::Borrowed(s, _) => assert_eq!(s, "hello world 123"),
                Utf8Buf::Owned(_) => panic!("ASCII must borrow, not own"),
                Utf8Buf::NoMatch => panic!("no prefilter was passed"),
            }
        });
    }

    /// Cold non-ASCII must take the owned (Rust transcode) path.
    #[test]
    fn cold_non_ascii_transcodes() {
        Python::attach(|py| {
            let obj = PyString::new(py, "مرحبا");
            match utf8_of(&obj, false).unwrap() {
                Utf8Buf::Owned(s) => assert_eq!(s.as_str(), "مرحبا"),
                Utf8Buf::Borrowed(..) => panic!("cold non-ASCII must own"),
                Utf8Buf::NoMatch => panic!("no prefilter was passed"),
            }
        });
    }

    /// A `str` subclass instance takes the same three routes as a compact
    /// string: ASCII borrows, a cold non-ASCII one reports its UCS data
    /// to transcode, a warm one borrows the cache. A lone surrogate
    /// transcodes to the stand-in.
    #[test]
    fn str_subclass_is_read_like_a_compact_string() {
        Python::attach(|py| {
            let l = layout(py).expect("layout");
            let cls = str_subclass(py).expect("subclass");
            let sub = |text: &str| {
                cls.call1((text,))
                    .expect("instance")
                    .cast_into::<PyString>()
                    .expect("str subclass")
            };

            let obj = sub("hello world");
            assert!(is_ascii_obj(&obj));
            assert!(matches!(inspect(&obj, l), Stored::Utf8("hello world")));

            let text = "héllo مرحبا 😀";
            let obj = sub(text);
            assert!(!is_ascii_obj(&obj));
            assert!(matches!(inspect(&obj, l), Stored::Transcode(..)));
            // The first use fills CPython's cache and borrows it.
            match utf8_of(&obj, false).unwrap() {
                Utf8Buf::Borrowed(got, _) => assert_eq!(got, text),
                _ => panic!("a cold non-ASCII subclass must fill and borrow"),
            }
            assert!(matches!(inspect(&obj, l), Stored::Utf8(got) if got == text));

            let locals = PyDict::new(py);
            locals.set_item("Sub", &cls).unwrap();
            let lone = py
                .eval(c"Sub('a\\ud800b')", None, Some(&locals))
                .expect("lone surrogate subclass")
                .cast_into::<PyString>()
                .expect("str subclass");
            match utf8_of(&lone, true).unwrap() {
                Utf8Buf::Owned(s) => {
                    assert!(s.mapped());
                    assert_eq!(s.as_str(), "a\u{F0000}b");
                }
                _ => panic!("a lone surrogate subclass must transcode"),
            }
            // The fill is skipped for a surrogate: the cache stays cold
            // and no error is set.
            assert!(matches!(inspect(&lone, l), Stored::Transcode(..)));
            assert!(PyErr::take(py).is_none());
        });
    }

    /// A position nearer the text start than the anchor counts from the
    /// start; any other counts from the anchor, in either direction.
    #[test]
    fn bytes_before_counts_from_the_nearer_known_point() {
        let units = vec![0xe9u8; 1000];
        let mut text = WarmText::new(Units::One(&units));
        text.anchor = (900, 1800);
        assert_eq!(text.origin(5), (0, 0));
        assert_eq!(text.origin(449), (0, 0));
        assert_eq!(text.origin(450), (900, 1800));
        assert_eq!(text.origin(899), (900, 1800));
        assert_eq!(text.origin(900), (900, 1800));
        assert_eq!(text.origin(1000), (900, 1800));
        for to in [0, 5, 449, 450, 899, 900, 950, 1000] {
            assert_eq!(text.bytes_before(to), 2 * to);
        }
    }

    /// A run longer than a counting chunk, of the widest character each
    /// storage width holds, so a counter that overflows would show.
    #[test]
    fn unit_counts_over_long_runs_do_not_overflow() {
        let n = 200_000;
        let ucs1 = vec![0xe9u8; n];
        let ucs2 = vec![0x65e5u16; n];
        let ucs4 = vec![0x1f600u32; n];
        assert_eq!(Units::One(&ucs1).utf8_len(0, n), 2 * n);
        assert_eq!(Units::Two(&ucs2).utf8_len(0, n), 3 * n);
        assert_eq!(Units::Four(&ucs4).utf8_len(0, n), 4 * n);
        assert_eq!(Units::Two(&ucs2).utf8_len(7, n - 3), 3 * (n - 10));
    }

    #[test]
    fn window_units_clamp_and_keep_one_character_of_context() {
        let units = |pos, endpos| Window { pos, endpos }.units(10);
        assert_eq!(units(0, None), (0, 10));
        assert_eq!(units(3, None), (2, 10));
        assert_eq!(units(3, Some(5)), (2, 5));
        assert_eq!(units(50, None), (9, 10));
        assert_eq!(units(50, Some(60)), (9, 10));
        assert_eq!(units(0, Some(0)), (0, 0));
        assert_eq!(units(3, Some(1)), (2, 3));
    }

    /// A windowed transcode holds exactly the window's characters plus
    /// one before `pos`, and says where it starts, for every storage width.
    #[test]
    fn windowed_transcode_holds_the_window_and_one_character_before() {
        Python::attach(|py| {
            for text in ["héllo wörld", "مرحبا بك مرحبا", "😀a😀b😀c😀"] {
                let chars: Vec<char> = text.chars().collect();
                for (pos, endpos) in [(0, Some(3)), (1, Some(4)), (3, None), (2, Some(2))] {
                    let obj = PyString::new(py, text);
                    let window = Window { pos, endpos };
                    let Utf8Buf::Owned(s) =
                        utf8_of_filtered(&obj, None, false, Some(window)).unwrap()
                    else {
                        panic!("a cold non-ASCII string must transcode");
                    };
                    let (lo, hi) = window.units(chars.len());
                    assert_eq!(s.base(), lo);
                    assert_eq!(s.as_str(), chars[lo..hi].iter().collect::<String>());
                }
            }
        });
    }

    /// The first whole-tail read of a cold string transcodes and leaves
    /// CPython's cache alone; the second fills it. A read with an
    /// `endpos`, or of another string in between, does not count.
    #[test]
    fn a_repeated_whole_tail_read_fills_the_cache() {
        Python::attach(|py| {
            let l = layout(py).expect("layout");
            let read = |obj: &Bound<'_, PyString>, endpos| {
                let window = Window { pos: 1, endpos };
                matches!(
                    utf8_of_filtered(obj, None, false, Some(window)).unwrap(),
                    Utf8Buf::Borrowed(..)
                )
            };
            let warm = |obj: &Bound<'_, PyString>| matches!(inspect(obj, l), Stored::Utf8(_));
            let (a, b) = (PyString::new(py, "héllo wörld"), PyString::new(py, "héllo"));

            assert!(!read(&a, Some(4)) && !read(&a, Some(4)));
            assert!(!read(&a, None) && !warm(&a));
            assert!(!read(&b, None) && !read(&a, None) && !warm(&a));
            assert!(read(&a, None) && warm(&a));
            assert!(read(&a, Some(4)), "a warm string is borrowed");
        });
    }

    /// A lone surrogate cannot be encoded strictly, so the fill fails: the
    /// string stays cold, no exception is left pending, and the record is
    /// marked tried. The flag is what stops `fill_on_reuse` from calling
    /// `PyUnicode_AsUTF8AndSize` again; a retry itself is not observable,
    /// so this test checks the flag only.
    #[test]
    fn a_failed_fill_leaves_no_error_and_marks_the_string_tried() {
        Python::attach(|py| {
            let l = layout(py).expect("layout");
            let lone = py_str_from_cps(py, &[0x61, 0xD800, 0xE9]);
            let key = (lone.as_ptr() as usize, 3, 2);
            let tried = || LAST_COLD_READ.with(|last| last.get());
            for (read, expected) in [(0, false), (1, true), (2, true), (3, true)] {
                match utf8_of_filtered(&lone, None, true, None).unwrap() {
                    Utf8Buf::Owned(s) => assert_eq!(s.as_str(), "a\u{F0000}\u{E9}"),
                    _ => panic!("a lone surrogate must transcode"),
                }
                // Read 0 only records the string; read 1 is the failed
                // attempt; later reads leave the record as it is.
                assert_eq!(tried(), Some((key, expected)), "read {read}");
                assert!(PyErr::take(py).is_none());
                assert!(matches!(inspect(&lone, l), Stored::Transcode(..)));
            }
        });
    }
}
