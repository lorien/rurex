//! The `Regex` type: a compile-once wrapper over the engine, plus the
//! lazy `FindIter` returned by `finditer`.

use std::borrow::Cow;
use std::sync::{Arc, Mutex, OnceLock, PoisonError};

use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyTypeError, PyValueError};
use pyo3::marker::Ungil;
use pyo3::prelude::*;
use pyo3::types::PyGenericAlias;
use pyo3::types::{
    PyAny, PyBytes, PyDict, PyList, PyMemoryView, PySlice, PyString, PyTuple, PyType,
};

use crate::counters::{self, Counter};
use crate::engine_cache::{BuildError, Engine, Found, Locs, Search};
use crate::error;
use crate::flags::{self, FlagsArg};
use crate::match_::{Match, Spans};
use crate::prefilter::{self, Prefilter};
use crate::retry::RetryEngine;
use crate::template;
use crate::utf8::WarmText;

enum Inner {
    Text(Box<Engine>),
    Bytes(Box<Engine>),
}

enum Pattern {
    Text(String),
    Bytes(Vec<u8>),
}

impl Pattern {
    /// The pattern as text. `build_unwarned` rejects a `bytes` pattern
    /// that is not UTF-8 before anything calls this.
    fn text(&self) -> &str {
        match self {
            Pattern::Text(s) => s,
            Pattern::Bytes(b) => std::str::from_utf8(b).expect("checked at compile"),
        }
    }
}

/// A compiled regular expression; construct via `rurex.compile` (or
/// `rurex.Pattern(...)` directly). Mirrors `re.Pattern`:
/// value equality on pattern text + flags, weakref-able, typing-
/// subscriptable, with a `scanner` for successive match/search.
#[pyclass(name = "Pattern", module = "rurex", frozen, weakref)]
pub struct Regex {
    inner: Inner,
    /// The pattern as the user gave it (`.pattern`, equality, repr).
    pattern: Pattern,
    /// The object passed to `compile`/`Pattern(...)`, returned as is by
    /// `.pattern` (a str/bytes subclass instance stays itself).
    pattern_obj: Py<PyAny>,
    /// The engine source after inline-flag adjustment (leading global
    /// groups stripped, scoped `(?a:` rewritten to `(?-u:`).
    src: Pattern,
    flags: i32,
    /// Number of capture groups (excluding the implicit group 0).
    groups: usize,
    /// Capture names by group index (index 0 unnamed), shared with
    /// every `Match` this regex produces. `None` when no group is
    /// named: the table is then never built, and a `Match` never pays
    /// a refcount bump for it.
    names: Option<Arc<Vec<Option<String>>>>,
    /// Lazily built engine for the whole of the haystack window
    /// (`\A`, the parsed pattern, `\z`), used by `fullmatch`; see
    /// `Engine::new_whole`. Cached like `start_anchored`, a failed build
    /// included, and for the same reason: `fullmatch` reports the failure
    /// instead of answering from another engine.
    whole: OnceLock<Result<Box<Engine>, String>>,
    /// Lazily built second engine for matches starting exactly at a
    /// position (`match`/`prefixmatch` and the scanner's `match`), with
    /// the text before that position still visible to `^`, `\b` and the
    /// other look-around assertions. Built from the same source and
    /// configuration, with its own caches (`engine_cache`). Boxed because an
    /// `Engine` is over-aligned (see the alignment guard at the end of the file).
    /// A failed build is cached too, with its message, so racing or
    /// repeated first matches neither compile twice nor reword the error.
    start_anchored: OnceLock<Result<Box<Engine>, String>>,
    /// Lazily built must-advance engine for CPython >=3.7 zero-width
    /// iteration (see `cpython_step`); built on the first empty
    /// match ever encountered. `None` = not yet built or failed to
    /// build (callers then fall back to advancing one unit).
    retry: OnceLock<Option<Arc<RetryEngine>>>,
    /// Lazily derived first-byte prefilter, consulted only on the
    /// cold-transcode path (see `prefilter.rs` and `cold()`).
    first: OnceLock<Option<Prefilter>>,
    /// Lazily derived: whether the pattern can match the empty string
    /// (see `can_match_empty`).
    empty: OnceLock<bool>,
    /// Replacement templates this pattern has parsed, for `sub`, `subn`
    /// and `Match.expand` (a template parses against the group count and
    /// names).
    templates: Mutex<template::Cache>,
    /// Whether a lone surrogate in a `str` haystack may be mapped into
    /// the private-use stand-in block instead of raising. False when
    /// the pattern could tell the stand-in from a surrogate (see
    /// `utf8::pattern_allows_stand_in`); bytes patterns never use it.
    stand_in: bool,
    /// The engine configuration the pattern was compiled with, kept for
    /// the lazily built variants (`whole`, the retry engine, the
    /// prefilter) so they never re-run flag translation.
    cfg: flags::Config,
}

/// Build a Python `str` from a UTF-8 slice, restoring lone surrogates.
///
/// The engine matches UTF-8, so a lone surrogate in a `str` haystack is
/// matched through a private-use stand-in (see `utf8::SURROGATE_BASE`).
/// Results must be the text the user gave us, not the stand-in, so any
/// slice that contains the stand-in's UTF-8 prefix is rebuilt with the
/// surrogates restored (see `utf8::push_restored`). Slices without a
/// stand-in take the plain `PyString::new` path; the scan is a `memmem`
/// over the slice, which is short for a match.
fn text_result<'py>(py: Python<'py>, s: &str, mapped: bool) -> PyResult<Bound<'py, PyString>> {
    if !mapped || memchr::memmem::find(s.as_bytes(), b"\xF3\xB0").is_none() {
        return Ok(PyString::new(py, s));
    }
    let mut buf = Vec::with_capacity(s.len());
    crate::utf8::push_restored(&mut buf, s.as_bytes());
    decode_surrogatepass(py, &buf)
}

/// Decode "surrogate-pass" UTF-8 (a lone surrogate written as its own
/// three-byte sequence) into a `str`, one code point at a time: unlike a
/// UTF-16 round trip, an adjacent high and low surrogate stay two code
/// points. On valid UTF-8 this costs the same as `PyString::new`.
pub(crate) fn decode_surrogatepass<'py>(
    py: Python<'py>,
    bytes: &[u8],
) -> PyResult<Bound<'py, PyString>> {
    let ptr = unsafe {
        pyo3::ffi::PyUnicode_DecodeUTF8(
            bytes.as_ptr() as *const std::os::raw::c_char,
            bytes.len() as pyo3::ffi::Py_ssize_t,
            c"surrogatepass".as_ptr(),
        )
    };
    if ptr.is_null() {
        return Err(PyErr::fetch(py));
    }
    unsafe { Bound::<PyAny>::from_owned_ptr(py, ptr) }
        .cast_into::<PyString>()
        .map_err(PyErr::from)
}

/// Template bytes as valid UTF-8 for mapping a byte offset to a
/// character position: a surrogate is three bytes (ED A0..BF xx) but one
/// character in `re`'s positions, so a same-length U+FFFD stand-in
/// replaces each one (`String::from_utf8_lossy` would make three
/// characters of it and shift every later position).
pub(crate) fn template_text_for_positions(template_bytes: &[u8]) -> String {
    let mut bytes = template_bytes.to_vec();
    let mut i = 0;
    while i + 2 < bytes.len() {
        if bytes[i] == 0xED && bytes[i + 1] >= 0xA0 {
            bytes[i..i + 3].copy_from_slice(&[0xEF, 0xBF, 0xBD]);
            i += 3;
        } else {
            i += 1;
        }
    }
    String::from_utf8(bytes).expect("a str's surrogate-pass UTF-8 is valid")
}

/// The "surrogate-pass" UTF-8 of a `str`: its plain UTF-8 when that
/// exists (borrowed), else, for a string with lone surrogates, a copy
/// with each surrogate as its own three-byte sequence.
pub(crate) fn str_surrogatepass<'a>(s: &'a Bound<'_, PyString>) -> PyResult<Cow<'a, [u8]>> {
    match s.to_str() {
        Ok(v) => Ok(Cow::Borrowed(v.as_bytes())),
        Err(_) => {
            // The C API, not `s.encode`: a `str` subclass may override
            // the method.
            let ptr = unsafe {
                pyo3::ffi::PyUnicode_AsEncodedString(
                    s.as_ptr(),
                    c"utf-8".as_ptr(),
                    c"surrogatepass".as_ptr(),
                )
            };
            if ptr.is_null() {
                return Err(PyErr::fetch(s.py()));
            }
            let encoded =
                unsafe { Bound::<PyAny>::from_owned_ptr(s.py(), ptr) }.cast_into::<PyBytes>()?;
            Ok(Cow::Owned(encoded.as_bytes().to_vec()))
        }
    }
}

/// The number of characters in `s`, counted as rurex's own walk.
fn count_chars(s: &str) -> usize {
    let n = s.chars().count();
    counters::add(Counter::Walked, n);
    n
}

/// Rewrite engine byte spans to Python character offsets in place.
///
/// `ascii` means the haystack's UTF-8 is all-ASCII, so byte offsets
/// already are character offsets; then this returns untouched. This
/// predates every returned `Match`, and the sorted-offset walk it
/// replaces (which also built a hash map per call) was a third of the
/// cost of `search` on a short string. The distinct offsets fit a
/// stack buffer for any pattern with up to 16 groups; only larger
/// group counts take a heap buffer.
///
/// `start` is the (byte, char) position the walk begins at, so the
/// per-match loops (`finditer`, the scanners, a callable `sub`) count
/// only the characters between the previous match and this one instead
/// of walking the whole haystack again on every step. Every span
/// offset must be at or after `start.0`.
fn to_py_spans(s: &str, ascii: bool, start: (usize, usize), spans: &mut [Option<(usize, usize)>]) {
    if ascii {
        return;
    }
    // A pattern without groups has one span, already ordered: two counts
    // replace the sort, the dedup and the two searches.
    if let [Some((a, b))] = *spans {
        let first = start.1 + count_chars(&s[start.0..a]);
        spans[0] = Some((first, first + count_chars(&s[a..b])));
        return;
    }
    const INLINE: usize = 32;
    let n = spans.iter().flatten().count() * 2;
    if n == 0 {
        return;
    }
    let mut stack_bytes = [0usize; INLINE];
    let mut stack_chars = [0usize; INLINE];
    let mut heap_bytes;
    let mut heap_chars;
    let (bytes, chars): (&mut [usize], &mut [usize]) = if n <= INLINE {
        (&mut stack_bytes[..n], &mut stack_chars[..n])
    } else {
        heap_bytes = vec![0usize; n];
        heap_chars = vec![0usize; n];
        (heap_bytes.as_mut_slice(), heap_chars.as_mut_slice())
    };
    let mut k = 0;
    for span in spans.iter().flatten() {
        bytes[k] = span.0;
        bytes[k + 1] = span.1;
        k += 2;
    }
    bytes.sort_unstable();
    let mut unique = 0;
    for i in 0..n {
        if unique == 0 || bytes[i] != bytes[unique - 1] {
            bytes[unique] = bytes[i];
            unique += 1;
        }
    }
    let mut count = start.1;
    let mut prev = start.0;
    for i in 0..unique {
        count += count_chars(&s[prev..bytes[i]]);
        prev = bytes[i];
        chars[i] = count;
    }
    for span in spans.iter_mut() {
        if let Some((a, b)) = *span {
            let start = bytes[..unique].binary_search(&a).expect("span start");
            let end = bytes[..unique].binary_search(&b).expect("span end");
            *span = Some((chars[start], chars[end]));
        }
    }
}

/// Byte bounds `(start, end)` of the `[pos, endpos)` window in `s`, and
/// the character index of `start` (the count `to_py_spans` and the
/// per-match loops begin from), for a haystack whose UTF-8 view `s` is
/// the text. `ascii` means one character is one byte, so the bounds are
/// the clamped indices themselves and nothing is walked. When `units` is
/// given, `s` is the string's filled UTF-8 cache and the offsets are
/// counted over its UCS units from the cursor or the text start
/// (`WarmText`). Otherwise a single left-to-right walk stops at
/// the farther of the two indices; `endpos=None` and `pos=0` walk nothing.
/// Unreached indices clamp to the text end, and `endpos < pos` yields
/// `None`, exactly like `window`.
///
/// `s` starts at character `base` of the string (`Hay::Text`'s third
/// field; `0` unless a cold string was transcoded for the window only).
/// `pos` and `endpos` stay indices into the whole string: the walk runs
/// on `s` with them shifted by `base`, and the returned character index
/// is shifted back. `base` is at most `pos`, and an ASCII view has none.
fn text_window(
    s: &str,
    ascii: bool,
    base: usize,
    units: Option<&WarmText<'_>>,
    pos: usize,
    endpos: Option<usize>,
) -> Option<(usize, usize, usize)> {
    if ascii {
        return window(pos, endpos, s.len()).map(|(pb, eb)| (pb, eb, pb));
    }
    if let Some(units) = units {
        // `s` is the string's filled UTF-8 cache, so `base` is 0 and the
        // units give both byte offsets without decoding `s`.
        let n = units.len();
        let (p, e) = (pos.min(n), endpos.map_or(n, |e| e.min(n)));
        if e < p {
            return None;
        }
        let pb = units.bytes_before(p);
        let eb = if e == n {
            s.len()
        } else {
            pb + units.utf8_len(p, e)
        };
        return Some((pb, eb, p));
    }
    let (rel_pos, rel_end) = (
        pos - base,
        match endpos {
            Some(e) => Some(e.checked_sub(base)?),
            None => None,
        },
    );
    let far = rel_end.map_or(rel_pos, |e| rel_pos.max(e));
    let mut pb = if rel_pos == 0 { Some(0) } else { None };
    // `endpos = 0` is the one bound the walk below cannot discover,
    // because the walk is skipped when nothing is farther than 0.
    let mut eb = if rel_end == Some(0) { 0 } else { s.len() };
    let mut seen = 0;
    if far > 0 {
        for (i, (b, _)) in s.char_indices().enumerate() {
            seen = i + 1;
            if i == rel_pos {
                pb = Some(b);
            }
            if rel_end == Some(i) {
                eb = b;
            }
            if i >= far {
                break;
            }
        }
    }
    counters::add(Counter::Walked, seen);
    // A `pos` past the last character clamps to the text end, whose
    // character index is the whole walk's count.
    let pc = base + if pb.is_some() { rel_pos } else { seen };
    window(pb.unwrap_or(s.len()), Some(eb), s.len()).map(|(pb, eb)| (pb, eb, pc))
}

/// The window of a call on a `str`, with what the result needs besides it.
struct TextView {
    /// One character is one byte, so byte offsets are character offsets.
    ascii: bool,
    /// Byte bounds of the window in the view, and the character index of
    /// its start (`text_window`).
    pb: usize,
    eb: usize,
    pc: usize,
    /// The `endpos` a `Match` reports: `endpos` clamped to the length of
    /// the string in characters, read from the object in O(1) (no UTF-8
    /// view, so no cache fill, and a lone surrogate counts as one
    /// character).
    endpos: usize,
    /// The `pos` cursor follows this string (`WarmText::has_cursor`), so
    /// the call records a position in it with `utf8::remember`.
    cursor: bool,
}

/// `locate_window`, with the window start recorded as the thread's `pos`
/// cursor.
fn text_view(
    string: &Bound<'_, PyAny>,
    s: &str,
    base: usize,
    pos: usize,
    endpos: Option<usize>,
) -> PyResult<Option<TextView>> {
    let view = locate_window(string, s, base, pos, endpos)?;
    if let Some(TextView {
        pb,
        pc,
        cursor: true,
        ..
    }) = view
    {
        crate::utf8::remember(string, pc, pb);
    }
    Ok(view)
}

/// `text_window` for the call sites, which also read the `str`'s header
/// once for everything they need from it (`utf8::probe`): whether it is
/// ASCII, its length, and, when `s` is its filled UTF-8 cache, its UCS
/// units, whose count is a vectorized pass rather than a decode. `None`
/// when the window is empty or inverted. The `pos` cursor is read and not
/// moved: `text_view` moves it to the window start, `match_from` to the
/// end of the match.
fn locate_window(
    string: &Bound<'_, PyAny>,
    s: &str,
    base: usize,
    pos: usize,
    endpos: Option<usize>,
) -> PyResult<Option<TextView>> {
    let probe = crate::utf8::probe(string);
    let ascii = probe.as_ref().is_some_and(|p| p.ascii);
    let units = if ascii || base > 0 || (pos == 0 && endpos.is_none()) {
        None
    } else {
        probe.as_ref().and_then(|p| p.warm_units(string, s))
    };
    let Some((pb, eb, pc)) = text_window(s, ascii, base, units.as_ref(), pos, endpos) else {
        return Ok(None);
    };
    let cursor = units.is_some_and(|units| units.has_cursor());
    let endpos = match probe.as_ref().and_then(|p| p.len()) {
        Some(len) => clamp_endpos(endpos, len),
        None => text_endpos(string, endpos)?,
    };
    Ok(Some(TextView {
        ascii,
        pb,
        eb,
        pc,
        endpos,
        cursor,
    }))
}

// Inlined into `ScanCursor::step_one`, see there.
#[inline(always)]
fn next_boundary(s: &str, at: usize) -> usize {
    if at >= s.len() {
        s.len() + 1
    } else {
        at + s[at..].chars().next().map_or(1, char::len_utf8)
    }
}

/// Release the GIL around a scan only when the haystack is large
/// enough that the parallel window pays for the GIL handoff
/// (~1-4 µs under contention, measured on the Telegram benchmark:
/// 1.65 s single-threaded vs 5.38 s across four when every tiny
/// scan detached). Below the threshold, detaching costs more than
/// the scan itself and convoys the lock across threads. 4 KB is
/// ~0.4 µs of scanning at the engine's ~11 GB/s; even a 100x-slower
/// pattern stays well under a millisecond GIL-held (and `re` never
/// releases the GIL during matching at any size).
const GIL_RELEASE_MIN_HAY: usize = 4 * 1024;

/// Whether [`maybe_detach`] releases the GIL: the haystack cannot change under
/// the scan and the scan window reaches the gate.
fn detaches(can_detach: bool, hay_len: usize) -> bool {
    can_detach && hay_len >= GIL_RELEASE_MIN_HAY
}

/// `py.detach(f)` when the haystack cannot change under the scan and the
/// scan window is large enough to be worth releasing the GIL for; `f()`
/// GIL-held otherwise. `can_detach` is `HayKeep::detachable`: a writable
/// borrowed buffer keeps the thread attached, because another Python
/// thread could write it while the scan reads it.
///
/// `hay_len` is the size of the text the scan reads: `eb - pb` for a
/// `[pos, endpos)` window, the whole length for a scan of the whole
/// haystack. Never pass the length of the text up to `endpos`: a small
/// window near the end of a large string then pays a GIL release and
/// re-acquire on every call. A new call site needs a case in
/// `test_a_scan_releases_the_gil_for_the_window_it_scans`, one for each
/// branch (fallbacks included).
pub(crate) fn maybe_detach<F, T>(py: Python<'_>, can_detach: bool, hay_len: usize, f: F) -> T
where
    F: Ungil + FnOnce() -> T,
    T: Ungil,
{
    if detaches(can_detach, hay_len) {
        counters::add(Counter::Detached, 1);
        py.detach(f)
    } else {
        f()
    }
}

/// Run one step of a per-match loop with the GIL held, however large
/// the haystack is.
///
/// `split`, `sub` and the anchored `match` (also the scanner's) ask the
/// engine for one match at a time, and so does a pull of `finditer` and of
/// the scanner's `search` that holds the GIL (`ScanCursor::step_one`). A
/// step's scan normally ends a few bytes past the previous match (for
/// `match`, where the pattern stops matching at the start position), so the
/// handoff cannot be paid back: an uncontended detach/attach costs tens of
/// nanoseconds per step on a 160 KB document (measured), and under GIL
/// contention a handoff convoys the lock for microseconds, which is why
/// per-scan detaching is catastrophic there. Once the scan has covered the 4 KB gate, `finditer`
/// and the scanner's `search` scan a batch ahead and detach once for it.
/// Whole-window scans (`search`, `fullmatch`, `findall`) pass through
/// `maybe_detach` once, where the scan really does cover the window and the
/// GIL can be released for its duration.
///
/// Inlined into `ScanCursor::step_one`, see there.
#[inline(always)]
fn per_step<T>(f: impl FnOnce() -> T) -> T {
    f()
}

/// One step of CPython's (>=3.7) zero-width iteration, shared by
/// every match-iteration site (`finditer`, `findall`, `split`, `sub`
/// and the scanners).
///
/// After an empty match at `p`, `re` retries at `p` requiring a
/// non-empty match, and yields that before moving on. The public
/// engine API cannot express that preference-order query, so the
/// retry runs on the lazily built must-advance engine (`retry.rs`);
/// when that is unavailable the old advance-one-unit rule applies.
///
/// `hay` is the windowed haystack (retry bound = its end), `scan`
/// the current unanchored search position, `pending` the must-advance
/// retry position carried across steps, `search` the ordinary
/// unanchored leftmost-first search, `advance` the one-unit step
/// (char boundary in text mode, `+1` in bytes mode).
enum StepSource {
    Retry(Spans),
    Search(usize),
}

/// The zero-width state machine shared by every iteration site: either
/// the pending must-advance retry produced spans, or the next search
/// starts at a given byte offset.
///
/// Inlined into `ScanCursor::step_one`, see there.
#[inline(always)]
fn step_source<A>(
    hay: &[u8],
    scan: usize,
    pending: &mut Option<usize>,
    retry: Option<&RetryEngine>,
    advance: A,
) -> StepSource
where
    A: FnOnce(usize) -> usize,
{
    if let Some(p) = *pending {
        *pending = None;
        if let Some(spans) = retry.and_then(|r| r.retry(hay, p, hay.len())) {
            return StepSource::Retry(spans);
        }
        return StepSource::Search(advance(p));
    }
    StepSource::Search(scan)
}

// Inlined into `ScanCursor::step_one`, see there.
#[inline(always)]
fn cpython_step<S, A>(
    hay: &[u8],
    scan: usize,
    pending: &mut Option<usize>,
    search: S,
    retry: Option<&RetryEngine>,
    advance: A,
) -> Option<Spans>
where
    S: FnOnce(usize) -> Option<Spans>,
    A: FnOnce(usize) -> usize,
{
    match step_source(hay, scan, pending, retry, advance) {
        StepSource::Retry(spans) => Some(spans),
        StepSource::Search(at) => search(at),
    }
}

/// One step of the scanner's anchored `match`, which asks for a match
/// starting exactly at the cursor. After an empty match the cursor stays
/// put and the next call must produce a non-empty match there (CPython's
/// must-advance rule), which is the retry engine's anchored query.
/// `None` ends the scanner, like `SRE_Scanner.match`: any miss leaves it
/// with no cursor.
///
/// Inlined into `ScanCursor::step_one`, see there.
#[inline(always)]
fn anchored_step<M>(
    hay: &[u8],
    scan: usize,
    pending: &mut Option<usize>,
    retry: Option<&RetryEngine>,
    match_at: M,
) -> Option<Spans>
where
    M: FnOnce(usize) -> Option<Spans>,
{
    match pending.take() {
        Some(p) => retry.and_then(|r| r.retry(hay, p, hay.len())),
        None => match_at(scan),
    }
}

/// Like `cpython_step`, but appends the match's group spans to a flat
/// buffer instead of returning a fresh `Vec` per match. This is the
/// `findall` path: one allocation for the whole scan, not one per
/// match.
fn cpython_step_flat<S, A>(
    hay: &[u8],
    scan: usize,
    pending: &mut Option<usize>,
    out: &mut Vec<Option<(usize, usize)>>,
    search: S,
    retry: Option<&RetryEngine>,
    advance: A,
) -> bool
where
    S: FnOnce(usize, &mut Vec<Option<(usize, usize)>>) -> bool,
    A: FnOnce(usize) -> usize,
{
    match step_source(hay, scan, pending, retry, advance) {
        StepSource::Retry(spans) => {
            out.extend(spans.iter().copied());
            true
        }
        StepSource::Search(at) => search(at, out),
    }
}

/// Apply the CPython (>=3.7) advance rule to a just-yielded match:
/// an empty match arms the must-advance retry at its start instead
/// of moving the scan position.
#[inline]
fn advance_after(spans: &[Option<(usize, usize)>], scan: &mut usize) -> Option<usize> {
    let (sb, se) = spans[0].expect("group 0 always matches");
    if sb == se {
        Some(sb)
    } else {
        *scan = se;
        None
    }
}

/// A `pos`/`endpos` argument: a C `Py_ssize_t`, converted exactly as
/// `re` converts it (`PyNumber_Index`, then `PyLong_AsSsize_t`).
///
/// PyO3's `isize` extraction goes through `long`, so an int beyond
/// `Py_ssize_t` would say "C long"; CPython's own conversion says
/// `Python int too large to convert to C ssize_t`, and an object whose
/// `__index__` raises keeps its own error.
pub(crate) struct WindowIdx(pub isize);

impl<'a, 'py> FromPyObject<'a, 'py> for WindowIdx {
    type Error = PyErr;

    fn extract(obj: pyo3::Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        let py = obj.py();
        // SAFETY: `PyNumber_Index` returns a new reference or null; a
        // null comes with a Python exception set.
        let index =
            unsafe { Bound::from_owned_ptr_or_err(py, pyo3::ffi::PyNumber_Index(obj.as_ptr()))? };
        // SAFETY: `index` is a Python int; a failure is signalled by -1
        // with an exception set, which `PyErr::occurred` reports.
        let value = unsafe { pyo3::ffi::PyLong_AsSsize_t(index.as_ptr()) };
        if value == -1 && PyErr::occurred(py) {
            return Err(PyErr::fetch(py));
        }
        Ok(WindowIdx(value))
    }
}

/// A `pos` argument as a window start: `re` treats a negative one as 0.
fn window_start(pos: isize) -> usize {
    pos.max(0) as usize
}

/// An `endpos` argument as a window end: `re` treats a negative one as 0.
fn window_end(endpos: Option<isize>) -> Option<usize> {
    endpos.map(|e| e.max(0) as usize)
}

/// The `endpos` a `Match` reports, fixed when it is built as `re` does:
/// the text length when none was given, else clamped to it.
fn clamp_endpos(endpos: Option<usize>, len: usize) -> usize {
    endpos.map_or(len, |e| e.min(len))
}

/// `clamp_endpos` for a `str` haystack, whose length in characters is read
/// from the object in O(1) (no UTF-8 view, so no cache fill, and a lone
/// surrogate counts as the one character it is).
fn text_endpos(string: &Bound<'_, PyAny>, endpos: Option<usize>) -> PyResult<usize> {
    Ok(clamp_endpos(
        endpos,
        string.cast::<PyString>()?.code_point_len()?,
    ))
}

/// Clamp a scan window like CPython: pos and endpos are both clamped
/// into the text first, and endpos < pos then means no match at all.
fn window(pos: usize, end: Option<usize>, len: usize) -> Option<(usize, usize)> {
    let p = pos.min(len);
    let e = end.map_or(len, |e| e.min(len));
    (e >= p).then_some((p, e))
}

pub(crate) enum Hay<'a> {
    /// The UTF-8 view, whether a lone surrogate was mapped to a stand-in
    /// (in which case text results are rebuilt from the original
    /// object), and the character index of the view's first character:
    /// `0` unless the view is a windowed transcode of a cold string.
    Text(&'a str, bool, usize),
    Bytes(&'a [u8]),
}

/// Explain a rejected pattern: re-parse it with `regex-syntax` (the
/// engine's own parser) under `cfg`, so syntax errors carry structured
/// positions for full `re.error` attribute parity. Only the failure
/// path calls this — the engine parses the pattern itself when it
/// succeeds, so an accepted pattern is parsed once.
/// `pattern` becomes the error's `pattern` attribute. `text` is the
/// (UTF-8 validated) text to parse, `original` is the pattern as written,
/// and `shifts` maps an offset in `text` to one in `original` (empty when
/// the two are the same).
///
/// The engine is built from the rewritten text (`flags::engine_text`),
/// which for a `str` pattern removes the constructs that could match
/// invalid UTF-8, so the first parse does not enforce UTF-8: an error
/// from the other constructs must not be hidden behind one that the
/// rewrite removed. If that parse accepts the pattern, a `str` pattern is
/// parsed again with the UTF-8 check on, which explains what the engine
/// still refuses in the text as written (a class that the rewrite leaves
/// alone). If both accept it, the engine hit a limit.
///
/// The parse reads the text that `flags::spell_as_re` spells, as the
/// engine does, so that a verbose class member or a literal `{` does not
/// take the blame for an error elsewhere. An error's offset is mapped back
/// into `text`, the message is built from `text`, and the offset is then
/// mapped through `shifts`: the two rewrites are undone in the reverse of
/// their order.
pub(crate) fn validate_pattern(
    py: Python<'_>,
    pattern: &Bound<'_, PyAny>,
    (text, original): (&str, &str),
    shifts: &flags::Shifts,
    cfg: &flags::Config,
    bytes_mode: bool,
) -> PyResult<()> {
    let checks: &[bool] = if bytes_mode { &[false] } else { &[false, true] };
    let spelled = flags::spell_as_re(text, cfg, bytes_mode);
    let parsed = spelled.as_ref().map_or(text, |(s, _)| s.as_str());
    // An offset in `parsed` as one in `text`.
    let unspelled = |at: usize| {
        spelled
            .as_ref()
            .map_or(at, |(_, moves)| flags::original_offset(moves, at))
    };
    for &utf8 in checks {
        let mut parser = regex_syntax::ParserBuilder::new();
        parser
            .case_insensitive(cfg.case_insensitive)
            .multi_line(cfg.multi_line)
            .dot_matches_new_line(cfg.dot_matches_new_line)
            .ignore_whitespace(cfg.ignore_whitespace)
            .unicode(cfg.unicode)
            .utf8(utf8);
        let Err(err) = parser.build().parse(parsed) else {
            continue;
        };
        // kind()/span() exist on the Parse/Translate variants; the
        // enum is non_exhaustive, so anything else falls back to a
        // position-less error.
        let (msg, offset) = match &err {
            regex_syntax::Error::Parse(e) => {
                let at = unspelled(e.span().start.offset);
                match error::cppythonize_ast(e.kind(), at, text, cfg, bytes_mode) {
                    Some((msg, at)) => (msg, Some(at)),
                    None => (e.kind().to_string(), Some(at)),
                }
            }
            regex_syntax::Error::Translate(e) => {
                let at = unspelled(e.span().start.offset);
                match error::cppythonize_hir(e.kind(), at) {
                    Some((msg, at)) => (msg, Some(at)),
                    None => (e.kind().to_string(), Some(at)),
                }
            }
            _ => (err.to_string(), None),
        };
        // The offset is in `text`; the position is in the pattern as written.
        return Err(match offset {
            Some(at) => scan_error(py, &msg, pattern, (original, bytes_mode), shifts, at)?,
            None => error::make_error(py, &msg, pattern, None, None, None)?,
        });
    }
    Ok(())
}

/// The `TypeError` `re` raises for an object that is not a buffer (or
/// whose buffer is gone, like a released memoryview). `re` names the
/// object's type in the message from Python 3.11; 3.10 stops after
/// "object".
fn not_bytes_like(obj: &Bound<'_, PyAny>) -> PyErr {
    let message = "expected string or bytes-like object";
    if obj.py().version_info() < (3, 11) {
        return PyTypeError::new_err(message);
    }
    let type_name = obj
        .get_type()
        .name()
        .map_or_else(|_| "?".to_string(), |n| n.to_string());
    PyTypeError::new_err(format!("{message}, got '{type_name}'"))
}

/// The error a haystack call reports when exporting the object fails.
///
/// A structural failure (no buffer protocol, a strided view, a released
/// memoryview, a closed `mmap`) is already classified as `Ok(None)` by
/// `Export::get`; this maps an exception raised by the object's own
/// `__buffer__` to the same `TypeError` `re` raises. A `MemoryError` and
/// a `BaseException` (an interrupt, `SystemExit`) propagate.
fn haystack_export_error(obj: &Bound<'_, PyAny>, err: PyErr) -> PyErr {
    let py = obj.py();
    let propagates = !err.is_instance_of::<pyo3::exceptions::PyException>(py)
        || err.is_instance_of::<pyo3::exceptions::PyMemoryError>(py);
    if propagates { err } else { not_bytes_like(obj) }
}

/// Copy a bytes-like object (bytearray, memoryview, array, a `bytes`
/// subclass, ...) to fresh `bytes` through its buffer export.
///
/// A ctypes array, or a memoryview over one, ignores the export
/// (`ctypes.resize` can move or free the buffer during the copy on a
/// free-threaded build) and is unsupported.
///
/// `builtins.bytes` cannot do this job: for an instance of a `bytes`
/// subclass it returns the object's internal storage and ignores an
/// overridden `__buffer__` (PEP 688), the one input where the export and
/// the storage differ. `memoryview(obj).tobytes()` reads the export and
/// keeps CPython's contiguity and type errors. Exact `bytes` never reach
/// this helper; the caller borrows them zero-copy instead.
pub(crate) fn bytes_like<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyBytes>> {
    // Reject non-buffers up front: `bytes(int)` would silently make
    // NUL bytes. `memoryview(obj)` succeeding is the authoritative
    // "supports the buffer protocol" check (and, unlike a raw buffer
    // export, it is available under the abi3 build).
    let mv = py.import("builtins")?.getattr("memoryview")?;
    // An exception that carries a Python traceback came from the object's
    // `__buffer__`; it propagates so the caller can decide (a `repl`
    // keeps it, a haystack turns it into `re`'s `TypeError`). Anything
    // else is CPython refusing the object and keeps `re`'s message.
    let classify = |err: PyErr| {
        if err.traceback(py).is_some() {
            err
        } else {
            not_bytes_like(obj)
        }
    };
    let view = mv.call1((obj,)).map_err(classify)?;
    let owned = view.call_method0("tobytes").map_err(classify)?;
    owned
        .cast_into::<PyBytes>()
        .map_err(|_| PyTypeError::new_err("expected string or bytes-like object"))
}

/// Copy bytes `start..end` of a bytes-like object (bytearray, memoryview,
/// array, ...) to fresh `bytes`, reading only that range instead of
/// converting the whole object first.
///
/// The object is a live buffer, so the range is clamped to its length at
/// the time of the call, as Python slicing does (an empty piece when it
/// shrank below `start`). Offsets count bytes whatever the item format.
/// The buffer is held only during the read. A haystack whose backing
/// memory owner honors exports can be resized between reads; a ctypes
/// array, or a memoryview over one, ignores exports (`ctypes.resize` can
/// move or free the buffer during the read on a free-threaded build) and
/// is unsupported.
///
/// An exporter with a flat byte layout is read through `Py_buffer`
/// (`buffer_piece`), one export and one `bytes` allocation per call.
/// That API is not in the stable ABI before 3.11, so the abi3 build, and
/// any object the flat export refuses, take the memoryview route
/// (`PyMemoryView_FromObject`, `cast("B")`, a slice, `tobytes()`). A view
/// that also refuses `cast("B")` (a strided memoryview) is flattened
/// whole, because a byte offset cannot be mapped into it; that is the
/// only case that still costs the object's size.
pub(crate) fn bytes_like_slice<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
    start: usize,
    end: usize,
) -> PyResult<Bound<'py, PyBytes>> {
    #[cfg(not(feature = "abi3"))]
    if let Some(piece) = buffer_piece(py, obj, start, end)? {
        return Ok(piece);
    }
    let view = PyMemoryView::from(obj).map_err(|_| not_bytes_like(obj))?;
    // `cast("B")` is the byte-wise view; it refuses what has no flat byte
    // layout (a strided view, or an N-D view with a zero-length axis).
    let Ok(flat) = view.call_method1("cast", ("B",)) else {
        // `tobytes` flattens any layout in C order, like `bytes(view)`.
        let whole = view.call_method0("tobytes")?.cast_into::<PyBytes>()?;
        let data = whole.as_bytes();
        counters::add(Counter::Copied, data.len());
        let end = end.min(data.len());
        return Ok(PyBytes::new(py, &data[start.min(end)..end]));
    };
    let range = PySlice::new(py, start as isize, end as isize, 1);
    let piece = flat
        .get_item(range)?
        .call_method0("tobytes")?
        .cast_into::<PyBytes>()?;
    // `cfg!` keeps the length query (an FFI call) out of the plain build.
    if cfg!(feature = "counters") {
        counters::add(Counter::Copied, piece.as_bytes().len());
    }
    Ok(piece)
}

/// Copy bytes `start..end` out of `obj`'s buffer, clamped to its current
/// length. An object that is not a buffer, or whose layout is strided or
/// released, is refused by `Export::get`: `Ok(None)`, and the caller
/// takes the memoryview route, which also raises `re`'s errors. An
/// allocation failure is a real error and propagates; the export is
/// released on every path, because `buf` drops with the function.
#[cfg(not(feature = "abi3"))]
fn buffer_piece<'py>(
    py: Python<'py>,
    obj: &Bound<'py, PyAny>,
    start: usize,
    end: usize,
) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let Some(buf) = Export::get(obj).map_err(|err| haystack_export_error(obj, err))? else {
        return Ok(None);
    };
    let data = buf.bytes();
    let end = end.min(data.len());
    let piece = &data[start.min(end)..end];
    // SAFETY: `piece` is `piece.len()` readable bytes (an empty slice is
    // never dereferenced). The call runs no Python code, so on a GIL build
    // no thread writes the buffer during the copy. When the backing memory
    // owner honors exports, a free-threaded build can race a writer on the
    // bytes (not their allocation), as `bytes(bytearray)` does. A ctypes
    // array, or a memoryview over one, ignores exports (`ctypes.resize` can
    // move or free the buffer while the export is held) and is unsupported
    // on a free-threaded read too. It returns null on allocation failure.
    let ptr = unsafe {
        pyo3::ffi::PyBytes_FromStringAndSize(piece.as_ptr().cast(), piece.len() as isize)
    };
    if ptr.is_null() {
        return Err(PyErr::fetch(py));
    }
    if cfg!(feature = "counters") {
        counters::add(Counter::Copied, piece.len());
    }
    // SAFETY: `ptr` is a new reference to a `bytes` object.
    Ok(Some(unsafe {
        Bound::from_owned_ptr(py, ptr).cast_into_unchecked()
    }))
}

/// Owns the haystack source for one call: the original `str`/`bytes`
/// object (borrowed zero-copy, subclasses included), a bytes-like input
/// (bytearray, memoryview, array, ...) read in place through an exported
/// buffer, or a `bytes` copy of a bytes-like input that cannot be read in
/// place. `hay()` derives the borrowed view, so call sites bind the
/// `HayKeep` first.
pub(crate) enum HayKeep<'py> {
    Text(Bound<'py, PyString>, Option<crate::utf8::Utf8Scratch>),
    /// `copied` is true when `bound` is a snapshot of a bytes-like
    /// object rather than the input itself (iterators keep it).
    Bytes {
        bound: Bound<'py, PyBytes>,
        copied: bool,
    },
    /// A C-contiguous bytes-like object, read in place. The export is
    /// held until this value drops, so a haystack whose backing memory
    /// owner honors exports is not resized or freed while a scan runs.
    ///
    /// `immutable` is true only for a memoryview of a `bytes` object
    /// (`borrow_buffer` decides), which is when a scan may release the GIL.
    #[cfg(not(feature = "abi3"))]
    Buffer {
        buf: Export,
        immutable: bool,
    },
}

impl<'py> HayKeep<'py> {
    /// The haystack view. str inputs go through the three-way UTF-8
    /// borrow (`crate::utf8`): ASCII strings and strings whose
    /// CPython UTF-8 cache is warm are borrowed zero-copy; cold
    /// non-ASCII strings are transcoded in Rust (several times
    /// faster than CPython's encoder) into `owned`. The cache of a compact
    /// `str` is only populated on a repeated whole-string read
    /// (`utf8::fill_on_reuse`); a non-compact one (a `str`
    /// subclass instance) is filled on its first read through the end.
    pub(crate) fn hay(&mut self, stand_in: bool) -> PyResult<Hay<'_>> {
        Ok(self
            .hay_impl(None, stand_in, None)?
            .expect("without a prefilter a haystack always exists"))
    }

    /// Like `hay`, but consult the pattern's first-byte prefilter on the
    /// cold-transcode path. `cold` is resolved lazily, so the pattern is
    /// only parsed for it when a cold string actually reaches the test.
    /// `None` means the prefilter proved that no match can exist in this
    /// haystack, so the caller returns its no-match answer without
    /// transcoding or scanning. With a `window`, a cold string is
    /// transcoded and prefiltered for that window only (`Hay::Text`'s
    /// third field says where the view starts).
    pub(crate) fn hay_with(
        &mut self,
        cold: Option<&prefilter::Cold<'_>>,
        stand_in: bool,
        window: Option<crate::utf8::Window>,
    ) -> PyResult<Option<Hay<'_>>> {
        self.hay_impl(cold, stand_in, window)
    }

    fn hay_impl(
        &mut self,
        cold: Option<&prefilter::Cold<'_>>,
        stand_in: bool,
        window: Option<crate::utf8::Window>,
    ) -> PyResult<Option<Hay<'_>>> {
        match self {
            HayKeep::Text(bound, owned) => {
                match crate::utf8::utf8_of_filtered(bound, cold, stand_in, window)? {
                    crate::utf8::Utf8Buf::Borrowed(s, mapped) => Ok(Some(Hay::Text(s, mapped, 0))),
                    crate::utf8::Utf8Buf::Owned(s) => {
                        let (mapped, base) = (s.mapped(), s.base());
                        *owned = Some(s);
                        Ok(Some(Hay::Text(
                            owned.as_ref().expect("just stored").as_str(),
                            mapped,
                            base,
                        )))
                    }
                    crate::utf8::Utf8Buf::NoMatch => Ok(None),
                }
            }
            HayKeep::Bytes { bound, .. } => Ok(Some(Hay::Bytes(bound.as_bytes()))),
            #[cfg(not(feature = "abi3"))]
            HayKeep::Buffer { buf, .. } => Ok(Some(Hay::Bytes(buf.bytes()))),
        }
    }

    /// Whether a scan over this haystack may release the GIL. `str`,
    /// `bytes` and copies own immutable data. A borrowed buffer qualifies
    /// only when its root is `bytes`; any other (a bytearray, an array, an
    /// mmap, a read-only view of writable memory) could be written by
    /// another Python thread during a GIL-free scan.
    pub(crate) fn detachable(&self) -> bool {
        match self {
            #[cfg(not(feature = "abi3"))]
            HayKeep::Buffer { immutable, .. } => *immutable,
            _ => true,
        }
    }
}

/// A held `PyBUF_SIMPLE` export of a bytes-like object: `len` contiguous
/// bytes, released when the value drops (so on every path, including an
/// allocation failure while copying out of it). `PyBUF_SIMPLE` is what
/// makes a strided, released or non-buffer object fail the request. It
/// also makes moving the struct safe: a simple request leaves `shape`,
/// `strides` and `suboffsets` null, so nothing in it points back into
/// itself (`PyBuffer_FillInfo` aims `shape` at the struct's own `len` only
/// when the consumer asks for a shape).
///
/// A haystack whose backing memory owner honors exports (bytearray,
/// array, mmap) does not resize or free the memory while the export is
/// held; a ctypes array, or a memoryview over one, ignores exports
/// (`ctypes.resize`), so this is not universal. Such a haystack is
/// unsupported during a scan.
#[cfg(not(feature = "abi3"))]
pub(crate) struct Export(pyo3::ffi::Py_buffer);

#[cfg(not(feature = "abi3"))]
impl Export {
    /// `Ok(None)` when the object cannot be exported this way: it is not a
    /// buffer (`TypeError`), not C-contiguous (`BufferError`, a strided
    /// memoryview) or a released memoryview (`ValueError`). The caller
    /// then goes through `bytes_like` or the memoryview route, which also
    /// raise `re`'s errors. Any other exception, such as one raised by a
    /// PEP 688 `__buffer__`, an interrupt or a memory error, propagates.
    fn get(obj: &Bound<'_, PyAny>) -> PyResult<Option<Self>> {
        let mut view = std::mem::MaybeUninit::<pyo3::ffi::Py_buffer>::uninit();
        // SAFETY: on success `PyObject_GetBuffer` initializes `view`, which
        // `Drop` releases.
        let status = unsafe {
            pyo3::ffi::PyObject_GetBuffer(obj.as_ptr(), view.as_mut_ptr(), pyo3::ffi::PyBUF_SIMPLE)
        };
        if status != 0 {
            let py = obj.py();
            let err = PyErr::fetch(py);
            // CPython's own refusals (no buffer protocol, a strided view,
            // a released memoryview, a closed mmap) are raised from C and
            // carry no Python traceback. The same exception types from a
            // PEP 688 `__buffer__` do carry one, and belong to the
            // caller: `re` reports a haystack export failure as its
            // `TypeError`, and lets a `repl` failure propagate.
            let refused = err.traceback(py).is_none()
                && (err.is_instance_of::<PyTypeError>(py)
                    || err.is_instance_of::<pyo3::exceptions::PyBufferError>(py)
                    || err.is_instance_of::<PyValueError>(py));
            return if refused { Ok(None) } else { Err(err) };
        }
        // SAFETY: the call above succeeded.
        Ok(Some(Export(unsafe { view.assume_init() })))
    }

    /// The exported bytes.
    ///
    /// The bytes themselves can still change under a read, which is a data
    /// race in Rust terms (undefined behavior). A scan with the GIL held
    /// is exposed to a callable `repl` writing the buffer between steps
    /// and, on a free-threaded build, to another thread; in practice the
    /// data race changes what is read, and when the backing memory owner
    /// honors exports the blocked resize keeps the read inside the
    /// allocation. A ctypes array, or a memoryview over one, ignores
    /// exports (`ctypes.resize`) and can still move or free the buffer;
    /// such a haystack is unsupported during a scan. A scan with the GIL
    /// released runs only over `bytes` data (`HayKeep::detachable`), so
    /// on a GIL build no thread writes the buffer during a scan.
    fn bytes(&self) -> &[u8] {
        let len = self.0.len as usize;
        if len == 0 {
            // An empty export may carry a null or dangling pointer.
            return &[];
        }
        // SAFETY: for a haystack whose backing memory owner honors exports,
        // a simple export is `len` readable bytes at `buf` until the release
        // in `Drop`. A ctypes array, or a memoryview over one, ignores exports
        // (`ctypes.resize` can move or free the buffer while the export is
        // held) and is unsupported during a scan.
        unsafe { std::slice::from_raw_parts(self.0.buf.cast::<u8>(), len) }
    }
}

#[cfg(not(feature = "abi3"))]
impl Drop for Export {
    fn drop(&mut self) {
        // SAFETY: `self.0` is a live export, released once; the interpreter
        // is attached for the release.
        Python::attach(|_| unsafe { pyo3::ffi::PyBuffer_Release(&mut self.0) });
    }
}

/// `Export::get` for a whole-call scan, with whether that memory is
/// immutable.
///
/// Only a memoryview of a `bytes` object counts as immutable (a `bytes`
/// haystack itself never gets here). A read-only export proves nothing
/// about the memory behind it: an `ACCESS_READ` mmap, a read-only NumPy
/// view of a writable array, `memoryview(bytearray).toreadonly()` and a
/// PEP 688 exporter returning a read-only view of a bytearray are all
/// read-only over memory another thread can write.
#[cfg(not(feature = "abi3"))]
fn borrow_buffer(obj: &Bound<'_, PyAny>) -> PyResult<Option<(Export, bool)>> {
    let Some(buf) = Export::get(obj)? else {
        return Ok(None);
    };
    let immutable = obj
        .cast::<PyMemoryView>()
        .ok()
        .and_then(|view| view.getattr("obj").ok())
        .is_some_and(|root| root.cast::<PyBytes>().is_ok());
    Ok(Some((buf, immutable)))
}

/// The text `re` returns when the prefilter proves that nothing matched:
/// an exact `str` itself, a plain copy of a subclass instance (it is
/// copied, not converted, so no overridden method runs).
///
/// `PyUnicode_FromObject` raises `TypeError` on bytes. The callers pass
/// only a `str`: the prefilter never fires for a bytes haystack. `hay_impl`
/// returns `None` only from its `Text` arm (`NoMatch`, which needs a cold
/// `str` and a `cold()` resolver), and its bytes and buffer arms always
/// return a haystack.
fn unmatched_text<'py>(py: Python<'py>, string: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    debug_assert!(string.is_instance_of::<PyString>());
    let ptr = unsafe { pyo3::ffi::PyUnicode_FromObject(string.as_ptr()) };
    if ptr.is_null() {
        return Err(PyErr::fetch(py));
    }
    Ok(unsafe { Bound::from_owned_ptr(py, ptr) })
}

/// The haystack of a one-shot call. A bytes-like input is read in place
/// for the duration of the call, as `re` does, except under the abi3
/// build, whose 3.10 floor has no `Py_buffer`: it copies.
pub(crate) fn extract_hay<'py>(
    bytes_mode: bool,
    obj: &'py Bound<'py, PyAny>,
) -> PyResult<HayKeep<'py>> {
    extract_hay_impl(bytes_mode, obj, true)
}

/// The haystack of an iterator (`finditer`, the scanners): a bytes-like
/// input is copied once, so the iterator outlives the call. The copy goes
/// through `bytes_like`; a ctypes-backed haystack has the same
/// free-threaded exposure as `Match` reads.
pub(crate) fn extract_snapshot_hay<'py>(
    bytes_mode: bool,
    obj: &'py Bound<'py, PyAny>,
) -> PyResult<HayKeep<'py>> {
    extract_hay_impl(bytes_mode, obj, false)
}

fn extract_hay_impl<'py>(
    bytes_mode: bool,
    obj: &'py Bound<'py, PyAny>,
    #[cfg_attr(feature = "abi3", expect(unused_variables))] borrow: bool,
) -> PyResult<HayKeep<'py>> {
    if bytes_mode {
        // Exact `bytes` only: a subclass instance may override
        // `__buffer__` (PEP 688), and its storage is then not the buffer
        // `re` reads, so it takes the export below.
        if let Ok(bound) = obj.cast_exact::<PyBytes>() {
            return Ok(HayKeep::Bytes {
                bound: bound.clone(),
                copied: false,
            });
        }
        // CPython distinguishes a str haystack (specific message) from
        // any other wrong type (generic message).
        if obj.cast::<PyString>().is_ok() {
            return Err(PyTypeError::new_err(
                "cannot use a bytes pattern on a string-like object",
            ));
        }
        #[cfg(not(feature = "abi3"))]
        if borrow {
            match borrow_buffer(obj) {
                Ok(Some((buf, immutable))) => return Ok(HayKeep::Buffer { buf, immutable }),
                Ok(None) => {}
                Err(err) => return Err(haystack_export_error(obj, err)),
            }
        }
        let owned = bytes_like(obj.py(), obj).map_err(|err| haystack_export_error(obj, err))?;
        if cfg!(feature = "counters") {
            counters::add(Counter::Copied, owned.as_bytes().len());
        }
        Ok(HayKeep::Bytes {
            bound: owned,
            copied: true,
        })
    } else {
        let s = obj.cast::<PyString>().map_err(|_| {
            if obj.cast::<PyBytes>().is_ok() {
                PyTypeError::new_err("cannot use a string pattern on a bytes-like object")
            } else {
                not_bytes_like(obj)
            }
        })?;
        Ok(HayKeep::Text(s.clone(), None))
    }
}

/// Capture names by group index (index 0 unnamed), or `None` when no
/// group is named.
fn names_of<'a, I: Iterator<Item = Option<&'a str>>>(it: I) -> Option<Arc<Vec<Option<String>>>> {
    let names: Vec<Option<String>> = it.map(|n| n.map(str::to_string)).collect();
    names.iter().any(Option::is_some).then(|| Arc::new(names))
}

/// Possessive quantifiers of a pattern as (position, operator): a
/// character index for `str`, a byte offset for `bytes`.
pub(crate) type Possessives = Vec<(usize, String)>;

/// The pattern error for `msg` at byte offset `at` of `inline_adjust`'s
/// output. `pos`, `lineno` and `colno` are counted in `original`, the
/// pattern as written, which `shifts` maps `at` to: in bytes for a `bytes`
/// pattern, in characters for a `str` pattern. The textual scans, the
/// global-flags check and `validate_pattern` report through here.
fn scan_error(
    py: Python<'_>,
    msg: &str,
    pattern: &Bound<'_, PyAny>,
    (original, bytes_mode): (&str, bool),
    shifts: &flags::Shifts,
    at: usize,
) -> PyResult<PyErr> {
    let at = flags::original_offset(shifts, at);
    let (pos, lineno, colno) = error::position(original, at, bytes_mode);
    error::make_error(py, msg, pattern, Some(pos), Some(lineno), Some(colno))
}

/// Run the stacked-quantifier scan over `adjusted`, the text the scan
/// reads, and return its possessive modifiers. `shifts` maps their offsets
/// back to `original`, the pattern as written. A stacked quantifier is
/// `multiple repeat`, at its position in `original`.
pub(crate) fn scan_repeats(
    py: Python<'_>,
    pattern: &Bound<'_, PyAny>,
    (adjusted, original): (&str, &str),
    (verbose, bytes_mode): (bool, bool),
    shifts: &flags::Shifts,
) -> PyResult<Possessives> {
    match flags::check_repeats(adjusted, verbose) {
        Ok(found) => Ok(found
            .into_iter()
            .map(|p| {
                // Like `re.error.pos`: bytes are byte offsets.
                let at = flags::original_offset(shifts, p.at);
                let pos = if bytes_mode {
                    at
                } else {
                    error::byte_offset_to_char(original, at)
                };
                (pos, p.operator)
            })
            .collect()),
        Err(at) => Err(scan_error(
            py,
            "multiple repeat",
            pattern,
            (original, bytes_mode),
            shifts,
            at,
        )?),
    }
}

/// Emit one `PossessiveQuantifierWarning` per modifier. `in_set` is the
/// index of the pattern in the list given to `compile_set`, or of the entry
/// in a `Scanner` lexicon, which the message names. Level 1 is the Python frame that called into rurex,
/// since a built-in has no frame.
pub(crate) fn warn_possessive(
    py: Python<'_>,
    possessive: &Possessives,
    in_set: Option<usize>,
) -> PyResult<()> {
    for (pos, operator) in possessive {
        let place = match in_set {
            Some(index) => format!("position {pos} of the pattern at index {index}"),
            None => format!("position {pos}"),
        };
        let message = format!(
            "possessive quantifier '{operator}' at {place} is read as the nested \
             repetition '(?:X{})+'; rurex has no possessive semantics, so it can \
             match differently from re",
            &operator[..operator.len() - 1],
        );
        PyErr::warn(
            py,
            py.get_type::<error::PossessiveQuantifierWarning>().as_any(),
            &std::ffi::CString::new(message).expect("an operator has no NUL"),
            1,
        )?;
    }
    Ok(())
}

/// A lazily built engine variant of a pattern (`start_anchored`, `whole`),
/// built at most once.
///
/// `get_or_init` owns the build, so concurrent first calls on one pattern
/// compile once and all read the same answer: an engine, or the message a
/// failed build produced (kept, so every later call reports the same text
/// instead of compiling again). Building first and initialising with the
/// result instead lets every thread that reads the empty cell compile its
/// own engine, and the losers are then dropped with their engine ids
/// consumed.
fn variant_cache(
    cell: &OnceLock<Result<Box<Engine>, String>>,
    make: impl FnOnce() -> Result<Box<Engine>, String>,
) -> Result<&Engine, &str> {
    cell.get_or_init(make).as_deref().map_err(String::as_str)
}

impl Regex {
    /// Shared compile path for the constructor and `rurex.compile`.
    pub(crate) fn build(pattern: &Bound<'_, PyAny>, flags: FlagsArg) -> PyResult<Self> {
        let (regex, possessive) = Self::build_unwarned(pattern, flags)?;
        // Warn only for a pattern that compiled.
        warn_possessive(pattern.py(), &possessive, None)?;
        Ok(regex)
    }

    /// `build` without the warnings: the possessive modifiers, at their
    /// positions in `pattern`, go to the caller, which names them.
    pub(crate) fn build_unwarned(
        pattern: &Bound<'_, PyAny>,
        mut flags: FlagsArg,
    ) -> PyResult<(Self, Possessives)> {
        let py = pattern.py();
        let (pat, bytes_mode) = if let Ok(s) = pattern.cast::<PyString>() {
            // A str that is not valid UTF-8 (a lone surrogate) is rejected
            // by design; say that, not that it is not a str.
            let text = s
                .to_str()
                .map_err(|_| PyTypeError::new_err("invalid str pattern"))?;
            (Pattern::Text(text.to_owned()), false)
        } else if let Ok(b) = pattern.extract::<&[u8]>() {
            (Pattern::Bytes(b.to_vec()), true)
        } else {
            return Err(PyTypeError::new_err(format!(
                "pattern must be str or bytes, not {}",
                pattern.get_type()
            )));
        };
        // Fold leading global inline flags into the flag bits,
        // rewrite scoped `(?a:` groups, and reject the two constructs
        // CPython rejects but the engine would accept (mid-pattern
        // global flags, stacked quantifiers). The user-visible
        // pattern text is unchanged (see `src`).
        let adjusted = |text: &str| -> PyResult<(String, i32, flags::Shifts, Possessives)> {
            let (rewritten, extra, shifts) =
                flags::inline_adjust(text, flags.bits & flags::VERBOSE != 0).map_err(|at| {
                    // `at` is already an offset in `text`: nothing to map.
                    scan_error(
                        py,
                        "global flags not at the start of the expression",
                        pattern,
                        (text, bytes_mode),
                        &flags::Shifts::default(),
                        at,
                    )
                    .unwrap_or_else(|err| err)
                })?;
            if let Some((msg, at)) = flags::group_name_check(py, &rewritten, bytes_mode) {
                let original = (text, bytes_mode);
                return Err(scan_error(py, &msg, pattern, original, &shifts, at)?);
            }
            let possessive = scan_repeats(
                py,
                pattern,
                (&rewritten, text),
                ((flags.bits | extra) & flags::VERBOSE != 0, bytes_mode),
                &shifts,
            )?;
            // Conditionals are unsupported, so a valid one still fails —
            // but an *invalid* one must fail with CPython's message and
            // position rather than the engine's "unknown extension ?(".
            if let Some((msg, at)) = flags::conditional_check(&rewritten) {
                let original = (text, bytes_mode);
                return Err(scan_error(py, &msg, pattern, original, &shifts, at)?);
            }
            Ok((rewritten, extra, shifts, possessive))
        };
        let (src, extra, shifts, possessive) = match &pat {
            Pattern::Text(s) => {
                let (rewritten, extra, shifts, possessive) = adjusted(s)?;
                (Pattern::Text(rewritten), extra, shifts, possessive)
            }
            Pattern::Bytes(b) => {
                // Byte patterns must be valid UTF-8 (raw byte
                // literals are not supported; use \xNN escapes) —
                // checked before any rewriting.
                match std::str::from_utf8(b) {
                    Ok(s) => {
                        let (rewritten, extra, shifts, possessive) = adjusted(s)?;
                        let rewritten = Pattern::Bytes(rewritten.into_bytes());
                        (rewritten, extra, shifts, possessive)
                    }
                    Err(_) => {
                        return Err(error::make_error(
                            py,
                            "pattern is not valid UTF-8",
                            pattern,
                            None,
                            None,
                            None,
                        )?);
                    }
                }
            }
        };
        flags.bits |= extra;
        let cfg = flags::translate_arg(flags, bytes_mode)?;

        // The error-path validator parses the adjusted source (`src`) and
        // maps its offsets back to the pattern as written (`shifts`). The
        // engine gets the rewrite of that source (`flags::engine_text`: the
        // verbose class members and the braces of a `str` or a `bytes`
        // pattern, and the rest for a `str` pattern). The validator keeps
        // the text before it (it runs `spell_as_re` itself and maps its
        // offsets back), and every later reader of the pattern (prefilter,
        // retry engine) sees the engine's text.
        let text = src.text();
        let rewritten = flags::engine_text(text, &cfg, bytes_mode);
        let engine_text: &str = rewritten.as_deref().unwrap_or(text);

        // Build the engine program first. It parses the pattern itself,
        // so parsing beforehand (as the validator does) made every
        // accepted pattern be parsed twice; instead the `regex-syntax`
        // pass runs only for a pattern the engine rejected, and only to
        // explain the rejection: it never decides what compiles. A
        // rejection is either a syntax error, which the validator turns
        // into an `re`-shaped error with positions, or an engine limit
        // (compiled program too large), which has no pattern position.
        let built: Result<Inner, BuildError> = if bytes_mode {
            Engine::new(engine_text, &cfg, true).map(|re| Inner::Bytes(Box::new(re)))
        } else {
            Engine::new(engine_text, &cfg, false).map(|re| Inner::Text(Box::new(re)))
        };
        let inner = match built {
            Ok(inner) => inner,
            // Propagates the validator's positional error; a size limit
            // is no syntax error, so it has none to explain.
            Err(e) => {
                if !e.size_limit {
                    let texts = (text, pat.text());
                    validate_pattern(py, pattern, texts, &shifts, &cfg, bytes_mode)?;
                }
                return Err(error::make_error(
                    py, &e.message, pattern, None, None, None,
                )?);
            }
        };
        let (groups, names) = match &inner {
            Inner::Text(re) | Inner::Bytes(re) => {
                (re.captures_len() - 1, names_of(re.capture_names()))
            }
        };
        let stand_in = !bytes_mode && crate::utf8::pattern_allows_stand_in(text);
        let src = match rewritten {
            Some(engine_text) if bytes_mode => Pattern::Bytes(engine_text.into_bytes()),
            Some(engine_text) => Pattern::Text(engine_text),
            None => src,
        };
        let regex = Regex {
            inner,
            pattern: pat,
            pattern_obj: pattern.clone().unbind(),
            src,
            flags: cfg.stored_flags,
            groups,
            names,
            whole: OnceLock::new(),
            start_anchored: OnceLock::new(),
            retry: OnceLock::new(),
            first: OnceLock::new(),
            empty: OnceLock::new(),
            templates: Mutex::new(template::Cache::new()),
            stand_in,
            cfg,
        };
        Ok((regex, possessive))
    }

    /// The parsed form of a replacement template for this pattern, from
    /// the pattern's template cache when the same template was used
    /// before. `bytes` is the template as UTF-8 (text mode) or raw bytes.
    pub(crate) fn template(
        &self,
        bytes: &[u8],
    ) -> Result<Arc<template::Parsed>, template::TplError> {
        let text_mode = matches!(self.inner, Inner::Text(_));
        self.templates
            .lock()
            // A panic cannot leave the cache half-written (an insert is one
            // push), so a poisoned lock is safe to reuse.
            .unwrap_or_else(PoisonError::into_inner)
            .get_or_parse(bytes, text_mode, || {
                let empty: &[Option<String>] = &[];
                let names =
                    template::names_map(self.names.as_deref().map_or(empty, |v| v.as_slice()));
                template::parse(bytes, self.groups, &names, !text_mode)
            })
    }

    /// The lazy resolver for the first-byte prefilter, consulted only on
    /// the cold-transcode path. `None` for bytes patterns: the engine's
    /// own prefilter already scans those.
    fn cold(&self) -> Option<prefilter::Cold<'_>> {
        if matches!(self.inner, Inner::Bytes(_)) {
            return None;
        }
        let text = match &self.src {
            Pattern::Text(s) => s.as_str(),
            Pattern::Bytes(b) => std::str::from_utf8(b).ok()?,
        };
        Some(prefilter::Cold::new(&self.first, text, &self.cfg))
    }

    /// Whether the pattern can match the empty string, from the minimum
    /// match length of its parse under the engine's own configuration.
    /// Derived on first use, not at compile time, so that compiling a
    /// pattern still parses it once. A pattern that cannot
    /// match empty never needs CPython's zero-width iteration rules.
    ///
    /// The minimum length, not `is_match("")`: an assertion such as `\b`
    /// has length zero in any text, while a pattern like `a|\b` does not
    /// match `""` yet has an empty match after an `a`.
    ///
    /// The engine accepted this pattern under this configuration, so the
    /// parse cannot fail unless the two configurations have drifted
    /// apart; that is reported as an error rather than answered.
    fn can_match_empty(&self) -> PyResult<bool> {
        if let Some(&known) = self.empty.get() {
            return Ok(known);
        }
        let bytes_mode = matches!(self.inner, Inner::Bytes(_));
        let text: &str = match &self.src {
            Pattern::Text(s) => s,
            Pattern::Bytes(b) => std::str::from_utf8(b).map_err(|_| {
                PyRuntimeError::new_err("a bytes pattern the engine accepted is not UTF-8")
            })?,
        };
        let hir = regex_syntax::ParserBuilder::new()
            .case_insensitive(self.cfg.case_insensitive)
            .multi_line(self.cfg.multi_line)
            .dot_matches_new_line(self.cfg.dot_matches_new_line)
            .ignore_whitespace(self.cfg.ignore_whitespace)
            .unicode(self.cfg.unicode)
            .utf8(!bytes_mode)
            .build()
            .parse(text)
            .map_err(|e| {
                PyRuntimeError::new_err(format!(
                    "the pattern parsed by the engine does not parse under its own configuration: {e}"
                ))
            })?;
        let known = hir.properties().minimum_len() == Some(0);
        Ok(*self.empty.get_or_init(|| known))
    }

    /// The lazily built must-advance engine (`retry.rs`), shared by
    /// every iteration site via `cpython_step`. Built on the first empty
    /// match ever seen: a pattern that cannot match empty never produces
    /// one, so it never pays for this engine.
    fn retry_engine(&self) -> Option<&Arc<RetryEngine>> {
        self.retry
            .get_or_init(|| {
                let bytes_mode = matches!(self.inner, Inner::Bytes(_));
                let text: &str = match &self.src {
                    Pattern::Text(s) => s,
                    Pattern::Bytes(b) => std::str::from_utf8(b).ok()?,
                };
                RetryEngine::build(text, &self.cfg, bytes_mode).map(Arc::new)
            })
            .as_ref()
    }

    /// The lazily built engine for `fullmatch` (see the `whole` field).
    fn whole(&self) -> PyResult<&Engine> {
        self.variant(&self.whole, "whole-haystack", Engine::new_whole)
    }

    /// The lazily built start-anchored engine (see the `start_anchored`
    /// field). Configured like the `regex` crate configures its own
    /// engine for a `str` or `bytes` pattern, so both agree on every
    /// match.
    fn start_anchored(&self) -> PyResult<&Engine> {
        self.variant(&self.start_anchored, "start-anchored", Engine::new)
    }

    /// The engine `build` makes from this pattern's source and its own
    /// configuration, cached in `cell`.
    ///
    /// The main engine accepted this pattern under this configuration, so
    /// the build cannot fail unless it is not the same pattern text, or
    /// the variant is over the engine's size limit when the pattern is
    /// just under it; that is reported as an error rather than answered,
    /// and the message is cached like the engine.
    fn variant<'a>(
        &'a self,
        cell: &'a OnceLock<Result<Box<Engine>, String>>,
        kind: &str,
        build: fn(&str, &flags::Config, bool) -> Result<Engine, BuildError>,
    ) -> PyResult<&'a Engine> {
        variant_cache(cell, || {
            let bytes_mode = matches!(self.inner, Inner::Bytes(_));
            let text: &str = match &self.src {
                Pattern::Text(s) => s,
                Pattern::Bytes(b) => std::str::from_utf8(b).map_err(|_| {
                    "a bytes pattern the engine accepted is not UTF-8".to_string()
                })?,
            };
            build(text, &self.cfg, bytes_mode).map(Box::new).map_err(|e| {
                format!(
                    "the pattern parsed by the engine does not build as a {kind} engine under its own configuration: {}",
                    e.message
                )
            })
        })
        .map_err(|message| PyRuntimeError::new_err(message.to_string()))
    }

    /// Shared `match`/`prefixmatch` implementation (kept out of
    /// `#[pymethods]` so it is not exposed as a Python method).
    ///
    /// Asks the start-anchored engine for the match at the window start
    /// instead of searching: a pattern that fails there stops at once
    /// rather than scanning on to the next match or the end of the text.
    /// Leftmost-first preference means the anchored answer is the match
    /// an unanchored search would report at that position.
    pub(crate) fn match_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<Option<Match>> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let re = this.clone_ref(py);
        let mut keep = extract_hay(bytes_mode, string)?;
        let Some(hay) = keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )?
        else {
            return Ok(None);
        };
        let engine = slf.start_anchored()?;
        match hay {
            Hay::Text(s, _mapped, base) => {
                let Some(TextView {
                    ascii,
                    pb,
                    eb,
                    pc,
                    endpos: ep,
                    cursor,
                }) = locate_window(string, s, base, pos, endpos)?
                else {
                    return Ok(None);
                };
                let hay = &s[..eb];
                let Some(mut sp) = per_step(|| anchored_spans(engine, hay.as_bytes(), pb)) else {
                    if cursor {
                        crate::utf8::remember(string, pc, pb);
                    }
                    return Ok(None);
                };
                let (_, end_byte) = sp[0].expect("group 0 always matches");
                to_py_spans(s, ascii, (pb, pc), &mut sp);
                if cursor {
                    // The cursor moves to the match end, where a loop of
                    // `match(s, m.end())` calls starts next: that call
                    // finds its `pos` there and counts nothing.
                    let (_, end) = sp[0].expect("group 0 always matches");
                    crate::utf8::remember(string, end, end_byte);
                }
                Ok(Some(Match::new(
                    re,
                    string.clone().unbind(),
                    pc,
                    ep,
                    sp,
                    slf.names.clone(),
                    false,
                )))
            }
            Hay::Bytes(b) => {
                let Some((pb, eb)) = window(pos, endpos, b.len()) else {
                    return Ok(None);
                };
                let hay = &b[..eb];
                let spans = per_step(|| anchored_spans(engine, hay, pb));
                Ok(spans.map(|sp| {
                    Match::new(
                        re,
                        string.clone().unbind(),
                        pb,
                        clamp_endpos(endpos, b.len()),
                        sp,
                        slf.names.clone(),
                        true,
                    )
                }))
            }
        }
    }

    pub(crate) fn fullmatch_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<Option<Match>> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let re = this.clone_ref(py);
        let mut keep = extract_hay(bytes_mode, string)?;
        let detach = keep.detachable();
        let Some(hay) = keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )?
        else {
            return Ok(None);
        };
        match hay {
            Hay::Text(s, _mapped, base) => {
                let Some(TextView {
                    ascii,
                    pb,
                    eb,
                    pc,
                    endpos: ep,
                    ..
                }) = text_view(string, s, base, pos, endpos)?
                else {
                    return Ok(None);
                };
                let hay = &s[pb..eb];
                let engine = slf.whole()?;
                let spans = maybe_detach(py, detach, hay.len(), || {
                    captures_spans_text(engine, hay, 0)
                });
                Ok(spans.map(|mut sp| {
                    for span in sp.iter_mut() {
                        *span = span.map(|(a, b)| (a + pb, b + pb));
                    }
                    to_py_spans(s, ascii, (pb, pc), &mut sp);
                    Match::new(
                        re,
                        string.clone().unbind(),
                        pc,
                        ep,
                        sp,
                        slf.names.clone(),
                        false,
                    )
                }))
            }
            Hay::Bytes(b) => {
                let Some((pb, eb)) = window(pos, endpos, b.len()) else {
                    return Ok(None);
                };
                let hay = &b[pb..eb];
                let engine = slf.whole()?;
                let spans = maybe_detach(py, detach, hay.len(), || {
                    captures_spans_bytes(engine, hay, 0)
                });
                Ok(spans.map(|sp| {
                    let sp = offset_spans(sp, pb);
                    Match::new(
                        re,
                        string.clone().unbind(),
                        pb,
                        clamp_endpos(endpos, b.len()),
                        sp,
                        slf.names.clone(),
                        true,
                    )
                }))
            }
        }
    }
    pub(crate) fn finditer_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<FindIter> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let mut keep = extract_snapshot_hay(bytes_mode, string)?;
        // A bytes-like input (bytearray, memoryview, ...) is copied
        // once here: the iterator sees a snapshot, like `re` sees a
        // locked buffer (resize during iteration is invisible instead
        // of raising `BufferError`). The snapshot is taken before the
        // mutable hay() borrow.
        let snapshot = match &keep {
            HayKeep::Bytes {
                bound,
                copied: true,
            } => Some(bound.clone().unbind()),
            _ => None,
        };
        // `None` from the prefilter means no match can exist, which is
        // the same state as an invalid window: an exhausted iterator.
        let (window_ok, effective_endpos) = match keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )? {
            Some(Hay::Text(s, _, base)) => match text_view(string, s, base, pos, endpos)? {
                Some(v) => (Some((v.pb, v.eb, v.pc)), v.endpos),
                None => (None, text_endpos(string, endpos)?),
            },
            Some(Hay::Bytes(b)) => (
                window(pos, endpos, b.len()).map(|(pb, eb)| (pb, eb, 0)),
                clamp_endpos(endpos, b.len()),
            ),
            // No match can exist, so no `Match` reads this value.
            None => (None, 0),
        };
        // A cold string was transcoded for the window only, so the
        // iterator keeps that view: the byte bounds below are relative to
        // it, and re-reading the string per step would also fill
        // CPython's UTF-8 cache with the whole text.
        let utf8 = match &mut keep {
            HayKeep::Text(_, owned) => owned.take(),
            _ => None,
        };
        let names = slf.names.clone();
        // An invalid window (endpos < pos after clamping) yields an
        // exhausted iterator immediately. Offset conversion counts from
        // the window start, so `bytes_seen`/`chars_seen` begin there.
        let (scan, end_b, chars_seen, done) = match window_ok {
            Some((pb, eb, pc)) => (pb, eb, pc, false),
            None => (1, 0, 0, true),
        };
        // `Match.pos` is the clamped window start in Python units.
        let match_pos = if bytes_mode { scan } else { chars_seen };
        Ok(FindIter {
            cur: ScanCursor {
                re: this.clone_ref(py),
                string: string.clone().unbind(),
                snapshot,
                pos: match_pos,
                endpos: effective_endpos,
                scan,
                pending: None,
                end_b,
                chars_seen,
                bytes_seen: scan,
                utf8,
                names,
                bytes_mode,
                done,
                ahead: Ahead::new(),
            },
        })
    }
    pub(crate) fn split_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        maxsplit: isize,
    ) -> PyResult<Bound<'py, PyList>> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let mut items: Vec<Bound<'_, PyAny>> = Vec::new();
        let mut keep = extract_hay(bytes_mode, string)?;
        let Some(hay) = keep.hay_with(slf.cold().as_ref(), slf.stand_in, None)? else {
            // Nothing matched: `re` returns the haystack itself. Only a
            // `str` gets here, since only a cold `str` is prefiltered.
            return PyList::new(py, [unmatched_text(py, string)?]);
        };
        if maxsplit < 0 {
            // `re` treats a negative maxsplit as "split nothing": one
            // whole piece, the original `str` or a `bytes` copy.
            return match &hay {
                Hay::Text(..) => PyList::new(py, [unmatched_text(py, string)?]),
                Hay::Bytes(b) => PyList::new(py, [PyBytes::new(py, b)]),
            };
        }
        let maxsplit = maxsplit as usize;
        match (hay, &slf.inner) {
            (Hay::Text(s, mapped, _), Inner::Text(engine)) => {
                let retry = slf.retry_engine().map(Arc::as_ref);
                // One cache bundle for the whole split: `spans_at_*` reads
                // into the bundle this scope holds, instead of taking one
                // per piece. The pieces are Python values built
                // while the bundle is held, so a finalizer that calls back
                // into this pattern can run inside that scope; it takes
                // another slot (or the busy path), never this bundle.
                engine.with(|search, locs| -> PyResult<()> {
                    let mut prev = 0usize;
                    let mut scan = 0usize;
                    let mut n = 0usize;
                    let mut pending: Option<usize> = None;
                    loop {
                        if maxsplit != 0 && n == maxsplit {
                            break;
                        }
                        let Some(spans) = per_step(|| {
                            cpython_step(
                                s.as_bytes(),
                                scan,
                                &mut pending,
                                |at| spans_at_text(search, &mut *locs, s, at),
                                retry,
                                |p| next_boundary(s, p),
                            )
                        }) else {
                            break;
                        };
                        let (sb, se) = spans[0].expect("group 0 always matches");
                        items.push(text_result(py, &s[prev..sb], mapped)?.into_any());
                        for span in spans.iter().skip(1) {
                            items.push(match span {
                                Some((a, b)) => text_result(py, &s[*a..*b], mapped)?.into_any(),
                                None => py.None().into_bound(py),
                            });
                        }
                        prev = se;
                        pending = advance_after(&spans, &mut scan).or(pending);
                        n += 1;
                    }
                    items.push(text_result(py, &s[prev..], mapped)?.into_any());
                    Ok(())
                })?;
            }
            (Hay::Bytes(b), Inner::Bytes(engine)) => {
                let retry = slf.retry_engine().map(Arc::as_ref);
                // Byte-mode counterpart of the text arm above.
                engine.with(|search, locs| -> PyResult<()> {
                    let mut prev = 0usize;
                    let mut scan = 0usize;
                    let mut n = 0usize;
                    let mut pending: Option<usize> = None;
                    loop {
                        if maxsplit != 0 && n == maxsplit {
                            break;
                        }
                        let Some(spans) = per_step(|| {
                            cpython_step(
                                b,
                                scan,
                                &mut pending,
                                |at| spans_at_bytes(search, &mut *locs, b, at),
                                retry,
                                |p| p + 1,
                            )
                        }) else {
                            break;
                        };
                        let (sb, se) = spans[0].expect("group 0 always matches");
                        items.push(PyBytes::new(py, &b[prev..sb]).into_any());
                        for span in spans.iter().skip(1) {
                            items.push(match span {
                                Some((a, e)) => PyBytes::new(py, &b[*a..*e]).into_any(),
                                None => py.None().into_bound(py),
                            });
                        }
                        prev = se;
                        pending = advance_after(&spans, &mut scan).or(pending);
                        n += 1;
                    }
                    items.push(PyBytes::new(py, &b[prev..]).into_any());
                    Ok(())
                })?;
            }
            _ => unreachable!(),
        }
        PyList::new(py, items)
    }
}

impl Regex {
    pub(crate) fn search_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<Option<Match>> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let re = this.clone_ref(py);
        let mut keep = extract_hay(bytes_mode, string)?;
        let detach = keep.detachable();
        let Some(hay) = keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )?
        else {
            return Ok(None);
        };
        match hay {
            Hay::Text(s, _mapped, base) => {
                let Some(TextView {
                    ascii,
                    pb,
                    eb,
                    pc,
                    endpos: ep,
                    ..
                }) = text_view(string, s, base, pos, endpos)?
                else {
                    return Ok(None);
                };
                let engine = match &slf.inner {
                    Inner::Text(re) => re,
                    Inner::Bytes(_) => unreachable!(),
                };
                let hay = &s[..eb];
                let Some(mut sp) =
                    maybe_detach(py, detach, eb - pb, || captures_spans_text(engine, hay, pb))
                else {
                    return Ok(None);
                };
                to_py_spans(s, ascii, (pb, pc), &mut sp);
                Ok(Some(Match::new(
                    re,
                    string.clone().unbind(),
                    pc,
                    ep,
                    sp,
                    slf.names.clone(),
                    false,
                )))
            }
            Hay::Bytes(b) => {
                let Some((pb, eb)) = window(pos, endpos, b.len()) else {
                    return Ok(None);
                };
                let engine = match &slf.inner {
                    Inner::Bytes(re) => re,
                    Inner::Text(_) => unreachable!(),
                };
                let hay = &b[..eb];
                let spans = maybe_detach(py, detach, eb - pb, || {
                    captures_spans_bytes(engine, hay, pb)
                });
                Ok(spans.map(|sp| {
                    Match::new(
                        re,
                        string.clone().unbind(),
                        pb,
                        clamp_endpos(endpos, b.len()),
                        sp,
                        slf.names.clone(),
                        true,
                    )
                }))
            }
        }
    }

    /// Count non-overlapping matches in the `[pos, endpos)` window.
    /// No Python object is created per match; the whole scan runs in one
    /// Rust pass, GIL released for a large window like `findall`'s.
    pub(crate) fn count_from<'py>(
        slf: &Regex,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<usize> {
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let mut keep = extract_hay(bytes_mode, string)?;
        let detach = keep.detachable();
        let Some(hay) = keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )?
        else {
            return Ok(0);
        };
        match hay {
            Hay::Text(s, _mapped, base) => {
                let Some(TextView { pb, eb, .. }) = text_view(string, s, base, pos, endpos)? else {
                    return Ok(0);
                };
                let engine = match &slf.inner {
                    Inner::Text(re) => re,
                    Inner::Bytes(_) => unreachable!(),
                };
                let retry = slf.retry_engine().map(Arc::as_ref);
                Ok(maybe_detach(py, detach, eb - pb, || {
                    count_text(engine, retry, s, pb, eb)
                }))
            }
            Hay::Bytes(b) => {
                let Some((pb, eb)) = window(pos, endpos, b.len()) else {
                    return Ok(0);
                };
                let engine = match &slf.inner {
                    Inner::Bytes(re) => re,
                    Inner::Text(_) => unreachable!(),
                };
                let retry = slf.retry_engine().map(Arc::as_ref);
                Ok(maybe_detach(py, detach, eb - pb, || {
                    count_bytes(engine, retry, b, pb, eb)
                }))
            }
        }
    }

    pub(crate) fn findall_from<'py>(
        this: &Py<Regex>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: usize,
        endpos: Option<usize>,
    ) -> PyResult<Bound<'py, PyList>> {
        let slf = this.bind(py).get();
        let bytes_mode = matches!(slf.inner, Inner::Bytes(_));
        let mut keep = extract_hay(bytes_mode, string)?;
        let detach = keep.detachable();
        let Some(hay) = keep.hay_with(
            slf.cold().as_ref(),
            slf.stand_in,
            Some(crate::utf8::Window { pos, endpos }),
        )?
        else {
            return Ok(PyList::empty(py));
        };
        match (hay, &slf.inner) {
            (Hay::Text(s, mapped, base), Inner::Text(engine)) => {
                let Some(TextView { pb, eb, .. }) = text_view(string, s, base, pos, endpos)? else {
                    return Ok(PyList::empty(py));
                };
                let retry = slf.retry_engine().map(Arc::as_ref);
                let groups = slf.groups;
                let spans = maybe_detach(py, detach, eb - pb, || {
                    scan_all_flat_text(engine, retry, s, pb, eb, groups)
                });
                findall_list_text(py, s, groups, &spans, mapped)
            }
            (Hay::Bytes(b), Inner::Bytes(engine)) => {
                let Some((pb, eb)) = window(pos, endpos, b.len()) else {
                    return Ok(PyList::empty(py));
                };
                let retry = slf.retry_engine().map(Arc::as_ref);
                let groups = slf.groups;
                let spans = maybe_detach(py, detach, eb - pb, || {
                    scan_all_flat_bytes(engine, retry, b, pb, eb, groups)
                });
                findall_list_bytes(py, b, groups, &spans)
            }
            _ => unreachable!(),
        }
    }
}

#[pymethods]
impl Regex {
    #[new]
    #[pyo3(signature = (pattern, flags = FlagsArg::ZERO), text_signature = "(pattern, flags=0)")]
    fn new(pattern: &Bound<'_, PyAny>, flags: FlagsArg) -> PyResult<Self> {
        Self::build(pattern, flags)
    }

    /// The pattern text this regex was compiled from.
    #[getter]
    fn pattern<'py>(&self, py: Python<'py>) -> Bound<'py, PyAny> {
        self.pattern_obj.clone_ref(py).into_bound(py)
    }

    /// The flags value this regex was compiled with. Like `re`,
    /// `UNICODE` is reported for str patterns (it is forced on unless
    /// `ASCII` is given).
    #[getter]
    fn flags(&self) -> i32 {
        self.flags
    }

    /// The number of capture groups.
    #[getter]
    fn groups(&self) -> usize {
        self.groups
    }

    /// A mapping of group name to group number, read-only like
    /// `re.Pattern.groupindex` (a `types.MappingProxyType` view).
    #[getter]
    fn groupindex<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let dict = PyDict::new(py);
        match &self.inner {
            Inner::Text(re) => {
                for (i, name) in re.capture_names().enumerate() {
                    if let Some(name) = name {
                        let _ = dict.set_item(name, i);
                    }
                }
            }
            Inner::Bytes(re) => {
                for (i, name) in re.capture_names().enumerate() {
                    if let Some(name) = name {
                        let _ = dict.set_item(name, i);
                    }
                }
            }
        }
        let proxy = py.import("types")?.getattr("MappingProxyType")?;
        Ok(proxy.call1((dict,))?.into_any())
    }

    /// True if the pattern matches anywhere in `text`.
    fn is_match<'py>(&self, py: Python<'py>, string: &Bound<'py, PyAny>) -> PyResult<bool> {
        let mut keep = extract_hay(matches!(self.inner, Inner::Bytes(_)), string)?;
        let detach = keep.detachable();
        let Some(hay) = keep.hay_with(self.cold().as_ref(), self.stand_in, None)? else {
            return Ok(false);
        };
        match hay {
            Hay::Text(s, _mapped, _) => {
                let re = match &self.inner {
                    Inner::Text(re) => re,
                    Inner::Bytes(_) => unreachable!(),
                };
                Ok(maybe_detach(py, detach, s.len(), || {
                    re.with(|engine, _| engine.is_match(s))
                }))
            }
            Hay::Bytes(b) => {
                let re = match &self.inner {
                    Inner::Bytes(re) => re,
                    Inner::Text(_) => unreachable!(),
                };
                Ok(maybe_detach(py, detach, b.len(), || {
                    re.with(|engine, _| engine.is_match(b))
                }))
            }
        }
    }

    /// First match anywhere in the `[pos, endpos)` window. Unlike
    /// slicing, `^`/`\A` still anchor at the real text start, exactly
    /// like `re.search`.
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn search<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<Option<Match>> {
        Self::search_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// Match anchored at the start of the `[pos, endpos)` window.
    /// The Python 3.15 preferred name; `re.match` under its
    /// historic name — both expose the same behavior, like CPython.
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn prefixmatch<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<Option<Match>> {
        Self::match_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// The historic name for `prefixmatch`, soft deprecated in
    /// CPython 3.15 but kept for compatibility — exactly like `re`.
    #[pyo3(
        name = "match",
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn match_<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<Option<Match>> {
        Self::match_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// A scanner for successive `match`/`search` calls over one text,
    /// like `re.Pattern.scanner` (`_sre.SRE_Scanner`).
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn scanner<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<SreScanner> {
        // Same window computation as finditer; the scanner owns its
        // advancing cursor from there.
        let this = slf.as_unbound();
        let it = Self::finditer_from(
            this,
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )?;
        Ok(SreScanner {
            re: this.clone_ref(py),
            cur: it.cur,
        })
    }

    /// The whole `[pos, endpos)` window must match.
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn fullmatch<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<Option<Match>> {
        Self::fullmatch_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// A lazy iterator of matches over the `[pos, endpos)` window.
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn finditer<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<FindIter> {
        Self::finditer_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// All matches as values: whole-match strings without groups, the
    /// single group with one, tuples otherwise. Unmatched groups yield
    /// the empty string, like `re.findall`.
    ///
    /// Dedicated path: all matches are scanned and their spans
    /// collected in one GIL-released Rust loop, then only the returned
    /// values are constructed — no `Match` objects, no per-match
    /// span-to-character conversion (byte-unit slices produce the same
    /// strings).
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn findall<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<Bound<'py, PyList>> {
        Self::findall_from(
            slf.as_unbound(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// Number of non-overlapping matches in the `[pos, endpos)` window.
    ///
    /// A rurex extension: `re` has no equivalent, and
    /// `len(findall(string))` materialises one value per match for a
    /// number the caller usually throws away. The value is
    /// exactly `len(finditer(string, pos, endpos))` — same window, same
    /// left-to-right advancement, including CPython's zero-width rule.
    #[pyo3(
        signature = (string, pos = WindowIdx(0), endpos = None),
        text_signature = "($self, string, pos=0, endpos=None)"
    )]
    fn count<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        pos: WindowIdx,
        endpos: Option<WindowIdx>,
    ) -> PyResult<usize> {
        Self::count_from(
            slf.get(),
            py,
            string,
            window_start(pos.0),
            window_end(endpos.map(|e| e.0)),
        )
    }

    /// Split `text` on matches, including capture groups in the result
    /// (None when a group did not participate).
    #[pyo3(signature = (string, maxsplit = 0))]
    fn split<'py>(
        slf: &Bound<'_, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
        maxsplit: isize,
    ) -> PyResult<Bound<'py, PyList>> {
        Self::split_from(slf.as_unbound(), py, string, maxsplit)
    }

    /// Substitute matches: `repl` is an `re`-style template string or a
    /// callable receiving each `Match`.
    #[pyo3(signature = (repl, string, count = 0))]
    fn sub(
        slf: &Bound<'_, Self>,
        py: Python<'_>,
        repl: &Bound<'_, PyAny>,
        string: &Bound<'_, PyAny>,
        count: isize,
    ) -> PyResult<Py<PyAny>> {
        let (result, _) = substitute(slf.as_unbound(), py, repl, string, count)?;
        Ok(result)
    }

    /// Like `sub`, but returns `(result, number_of_substitutions)`.
    #[pyo3(signature = (repl, string, count = 0))]
    fn subn(
        slf: &Bound<'_, Self>,
        py: Python<'_>,
        repl: &Bound<'_, PyAny>,
        string: &Bound<'_, PyAny>,
        count: isize,
    ) -> PyResult<(Py<PyAny>, usize)> {
        substitute(slf.as_unbound(), py, repl, string, count)
    }

    /// Value equality like `re.Pattern`: same pattern text (str vs
    /// bytes distinguished) and same flags.
    fn __eq__<'py>(slf: PyRef<'_, Self>, other: &Bound<'py, PyAny>) -> PyResult<Py<PyAny>> {
        let py = other.py();
        if let Ok(other) = other.extract::<PyRef<'_, Self>>() {
            let same_text = match (&slf.pattern, &other.pattern) {
                (Pattern::Text(a), Pattern::Text(b)) => a == b,
                (Pattern::Bytes(a), Pattern::Bytes(b)) => a == b,
                _ => false,
            };
            let eq = same_text && slf.flags == other.flags;
            Ok(eq
                .into_pyobject(py)
                .expect("infallible")
                .to_owned()
                .unbind()
                .into_any())
        } else {
            Ok(py.NotImplemented())
        }
    }

    /// Consistent with `__eq__`: hash of (mode, pattern text, flags).
    fn __hash__(&self) -> isize {
        use std::hash::{Hash, Hasher};
        let mut h = std::collections::hash_map::DefaultHasher::new();
        match &self.pattern {
            Pattern::Text(s) => {
                0u8.hash(&mut h);
                s.hash(&mut h);
            }
            Pattern::Bytes(b) => {
                1u8.hash(&mut h);
                b.hash(&mut h);
            }
        }
        self.flags.hash(&mut h);
        h.finish() as isize
    }

    /// Typing subscription (`rurex.Pattern[str]`), like `re.Pattern`.
    #[classmethod]
    fn __class_getitem__<'py>(
        cls: &Bound<'py, PyType>,
        item: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyGenericAlias>> {
        PyGenericAlias::new(cls.py(), cls.as_any(), item)
    }

    fn __repr__(&self, py: Python<'_>) -> PyResult<String> {
        let pattern_obj = self.pattern(py);
        let mut out = format!("rurex.compile({}", pattern_obj.repr()?);
        let default = if matches!(self.inner, Inner::Bytes(_)) {
            0
        } else {
            flags::UNICODE
        };
        if self.flags != default {
            let mut names = Vec::new();
            let mut remaining = self.flags & !default;
            for (bit, name) in [
                (flags::IGNORECASE, "IGNORECASE"),
                (flags::MULTILINE, "MULTILINE"),
                (flags::DOTALL, "DOTALL"),
                (flags::VERBOSE, "VERBOSE"),
                (flags::ASCII, "ASCII"),
                (128, "DEBUG"),
            ] {
                if remaining & bit != 0 {
                    names.push(format!("rurex.{name}"));
                    remaining &= !bit;
                }
            }
            out.push_str(", ");
            if remaining < 0 {
                // IntFlag.__or__ can normalize a negative result to a
                // positive member. Combine the signed remainder as ints.
                if !names.is_empty() {
                    out.push_str(&format!("int({})|", names.join("|")));
                }
                out.push_str(&format!("-{:#x}", remaining.unsigned_abs()));
            } else {
                out.push_str(&names.join("|"));
            }
        }
        out.push(')');
        Ok(out)
    }

    /// Pickling support: recompile from pattern and flags.
    fn __reduce__<'py>(&self, py: Python<'py>) -> PyResult<(Py<PyAny>, Bound<'py, PyAny>)> {
        let compile = py.import("rurex")?.getattr("compile")?.unbind();
        let args = PyTuple::new(
            py,
            [
                self.pattern(py),
                self.flags.into_pyobject(py).expect("infallible").into_any(),
            ],
        )?;
        Ok((compile, args.into_any()))
    }

    fn __copy__(slf: PyRef<'_, Self>) -> PyRef<'_, Self> {
        slf
    }

    fn __deepcopy__<'a>(slf: PyRef<'a, Self>, _memo: &Bound<'_, PyAny>) -> PyRef<'a, Self> {
        slf
    }
}

/// The leftmost-first match at or after `at`, bounded to `hay`.
///
/// The zero-width advance can hand over a start past the window end when
/// the window ends in the middle of the text (the advance steps to the
/// next character of the *whole* string), and both `find_at` and
/// `captures_read_at` panic on a start past the haystack. Such a start
/// has no match inside the window.
#[inline]
fn find_at_bounded<H: AsRef<[u8]> + ?Sized>(re: &Search<'_>, hay: &H, at: usize) -> Option<Found> {
    if at > hay.as_ref().len() {
        return None;
    }
    re.find_at(hay, at)
}

/// Group spans of the match of `re` that starts exactly at byte offset
/// `at` of `hay`, or `None` when the pattern does not match there. A
/// miss costs what the pattern needs to fail at `at`, not the length of
/// the haystack. `at` must not exceed `hay.len()`.
///
/// Never inlined, so that `ScanCursor::step_one` makes one fixed call here;
/// see there.
#[inline(never)]
fn anchored_spans(re: &Engine, hay: &[u8], at: usize) -> Option<Spans> {
    counters::add(Counter::Anchored, 1);
    re.with(|engine, locs| {
        if engine.groupless() {
            return engine.find_anchored_at(hay, at).map(single_span);
        }
        engine.captures_anchored_at(locs, hay, at)?;
        Some(text_spans_of(locs))
    })
}

/// The spans of a match of a pattern without capture groups: the match
/// itself, read from the match and not from the capture scratch.
fn single_span(found: Found) -> Spans {
    let mut spans = Spans::new();
    spans.push(Some((found.start(), found.end())));
    spans
}

/// Group spans of the leftmost-first match at or after `start`, read into
/// a bundle the caller already holds.
///
/// A scan loop calls this once per match, so it must not enter
/// [`Engine::with`] again: that is an atomic take and put of a cache
/// bundle per match, and on a short match it is the bulk of the step.
/// `substitute` holds one bundle around its whole loop, and a `finditer` or
/// scanner refill around its batch.
fn spans_at_text(search: &Search<'_>, locs: &mut Locs, hay: &str, start: usize) -> Option<Spans> {
    if start > hay.len() {
        return None;
    }
    counters::add(Counter::Searched, 1);
    if search.groupless() {
        return search.find_at(hay, start).map(single_span);
    }
    search.captures_read_at(locs, hay, start)?;
    Some(text_spans_of(locs))
}

/// Group spans of the leftmost-first match at or after `start`, taken with
/// a bundle of its own.
///
/// Never inlined, like `anchored_spans`.
#[inline(never)]
fn captures_spans_text(re: &Engine, hay: &str, start: usize) -> Option<Spans> {
    re.with(|search, locs| spans_at_text(search, locs, hay, start))
}

fn text_spans_of(locs: &Locs) -> Spans {
    let mut spans = Spans::with_capacity(locs.len());
    for i in 0..locs.len() {
        spans.push(locs.get(i));
    }
    spans
}

/// Every match in the `[pb, eb)` byte window, as byte-unit group spans
/// in one flat buffer. With no capture groups the loop uses `find_at`
/// (no `Captures` allocation at all); with groups it uses
/// `captures_at` but still writes all matches into the same buffer.
/// Pure Rust, safe under a released GIL. Follows CPython's (>=3.7)
/// zero-width iteration rule via `cpython_step_flat`.
fn scan_all_flat_text(
    re: &Engine,
    retry: Option<&RetryEngine>,
    s: &str,
    pb: usize,
    eb: usize,
    groups: usize,
) -> Vec<Option<(usize, usize)>> {
    let hay = &s[..eb];
    let mut out = Vec::new();
    re.with(|re, locs| {
        let mut scan = pb;
        let mut pending: Option<usize> = None;
        while scan <= eb {
            let start = out.len();
            let found = cpython_step_flat(
                hay.as_bytes(),
                scan,
                &mut pending,
                &mut out,
                |at, out| {
                    if groups == 0 {
                        match find_at_bounded(re, hay, at) {
                            Some(m) => {
                                out.push(Some((m.start(), m.end())));
                                true
                            }
                            None => false,
                        }
                    } else {
                        match re.captures_read_at(locs, hay, at) {
                            Some(_) => {
                                for i in 0..=groups {
                                    out.push(locs.get(i));
                                }
                                true
                            }
                            None => false,
                        }
                    }
                },
                retry,
                |p| next_boundary(s, p),
            );
            if !found {
                break;
            }
            pending = advance_after(&out[start..], &mut scan).or(pending);
        }
        out
    })
}

fn scan_all_flat_bytes(
    re: &Engine,
    retry: Option<&RetryEngine>,
    b: &[u8],
    pb: usize,
    eb: usize,
    groups: usize,
) -> Vec<Option<(usize, usize)>> {
    let hay = &b[..eb];
    let mut out = Vec::new();
    re.with(|re, locs| {
        let mut scan = pb;
        let mut pending: Option<usize> = None;
        while scan <= eb {
            let start = out.len();
            let found = cpython_step_flat(
                hay,
                scan,
                &mut pending,
                &mut out,
                |at, out| {
                    if groups == 0 {
                        match find_at_bounded(re, hay, at) {
                            Some(m) => {
                                out.push(Some((m.start(), m.end())));
                                true
                            }
                            None => false,
                        }
                    } else {
                        match re.captures_read_at(locs, hay, at) {
                            Some(_) => {
                                for i in 0..=groups {
                                    out.push(locs.get(i));
                                }
                                true
                            }
                            None => false,
                        }
                    }
                },
                retry,
                |p| p + 1,
            );
            if !found {
                break;
            }
            pending = advance_after(&out[start..], &mut scan).or(pending);
        }
        out
    })
}

/// Count matches in a `str` window with the same advancement rule as
/// `finditer` (the zero-width retry included) and no per-match work
/// beyond the engine's own `find_at`: one group-0 span on the stack, no
/// `Captures`, no `Match`.
fn count_text(re: &Engine, retry: Option<&RetryEngine>, s: &str, pb: usize, eb: usize) -> usize {
    re.with(|re, _locs| {
        let hay = &s[..eb];
        let mut n = 0usize;
        let mut scan = pb;
        let mut pending: Option<usize> = None;
        while scan <= eb {
            let Some(spans) = cpython_step(
                hay.as_bytes(),
                scan,
                &mut pending,
                |at| {
                    find_at_bounded(re, hay, at).map(|m| {
                        let mut sp = Spans::new();
                        sp.push(Some((m.start(), m.end())));
                        sp
                    })
                },
                retry,
                |p| next_boundary(s, p),
            ) else {
                break;
            };
            n += 1;
            pending = advance_after(&spans, &mut scan).or(pending);
        }
        n
    })
}

/// Byte-mode counterpart of `count_text`.
fn count_bytes(re: &Engine, retry: Option<&RetryEngine>, b: &[u8], pb: usize, eb: usize) -> usize {
    re.with(|re, _locs| {
        let hay = &b[..eb];
        let mut n = 0usize;
        let mut scan = pb;
        let mut pending: Option<usize> = None;
        while scan <= eb {
            let Some(spans) = cpython_step(
                hay,
                scan,
                &mut pending,
                |at| {
                    find_at_bounded(re, hay, at).map(|m| {
                        let mut sp = Spans::new();
                        sp.push(Some((m.start(), m.end())));
                        sp
                    })
                },
                retry,
                |p| p + 1,
            ) else {
                break;
            };
            n += 1;
            pending = advance_after(&spans, &mut scan).or(pending);
        }
        n
    })
}

fn findall_list_text<'py>(
    py: Python<'py>,
    s: &str,
    groups: usize,
    spans: &[Option<(usize, usize)>],
    mapped: bool,
) -> PyResult<Bound<'py, PyList>> {
    if spans.is_empty() {
        return Ok(PyList::empty(py));
    }
    let stride = groups + 1;
    let mut items = Vec::with_capacity(spans.len() / stride);
    for chunk in spans.chunks_exact(stride) {
        items.push(findall_item_text(py, s, groups, chunk, mapped)?);
    }
    PyList::new(py, items)
}

fn findall_list_bytes<'py>(
    py: Python<'py>,
    b: &[u8],
    groups: usize,
    spans: &[Option<(usize, usize)>],
) -> PyResult<Bound<'py, PyList>> {
    if spans.is_empty() {
        return Ok(PyList::empty(py));
    }
    let stride = groups + 1;
    let mut items = Vec::with_capacity(spans.len() / stride);
    for chunk in spans.chunks_exact(stride) {
        items.push(findall_item_bytes(py, b, groups, chunk)?);
    }
    PyList::new(py, items)
}

/// One `findall` result value from byte-unit spans: the whole-match
/// string without groups, the single group's string with one, a tuple
/// of group strings otherwise (empty string for non-participating
/// groups, like `re.findall`).
fn findall_item_text<'py>(
    py: Python<'py>,
    s: &str,
    groups: usize,
    spans: &[Option<(usize, usize)>],
    mapped: bool,
) -> PyResult<Bound<'py, PyAny>> {
    Ok(match groups {
        0 => {
            let (a, b) = spans[0].expect("group 0 always matches");
            text_result(py, &s[a..b], mapped)?.into_any()
        }
        1 => match spans[1] {
            Some((a, b)) => text_result(py, &s[a..b], mapped)?.into_any(),
            None => PyString::new(py, "").into_any(),
        },
        _ => {
            let parts: PyResult<Vec<Bound<'py, PyAny>>> = spans[1..=groups]
                .iter()
                .map(|sp| match sp {
                    Some((a, b)) => Ok(text_result(py, &s[*a..*b], mapped)?.into_any()),
                    None => Ok(PyString::new(py, "").into_any()),
                })
                .collect();
            PyTuple::new(py, parts?)?.into_any()
        }
    })
}

fn findall_item_bytes<'py>(
    py: Python<'py>,
    b: &[u8],
    groups: usize,
    spans: &[Option<(usize, usize)>],
) -> PyResult<Bound<'py, PyAny>> {
    Ok(match groups {
        0 => {
            let (a, e) = spans[0].expect("group 0 always matches");
            PyBytes::new(py, &b[a..e]).into_any()
        }
        1 => match spans[1] {
            Some((a, e)) => PyBytes::new(py, &b[a..e]).into_any(),
            None => PyBytes::new(py, b"").into_any(),
        },
        _ => {
            let parts: Vec<Bound<'py, PyAny>> = spans[1..=groups]
                .iter()
                .map(|sp| match sp {
                    Some((a, e)) => PyBytes::new(py, &b[*a..*e]).into_any(),
                    None => PyBytes::new(py, b"").into_any(),
                })
                .collect();
            PyTuple::new(py, parts)?.into_any()
        }
    })
}

/// Byte-mode counterpart of `spans_at_text`.
fn spans_at_bytes(search: &Search<'_>, locs: &mut Locs, hay: &[u8], start: usize) -> Option<Spans> {
    if start > hay.len() {
        return None;
    }
    counters::add(Counter::Searched, 1);
    if search.groupless() {
        return search.find_at(hay, start).map(single_span);
    }
    search.captures_read_at(locs, hay, start)?;
    Some(text_spans_of(locs))
}

/// Byte-mode counterpart of `captures_spans_text`, never inlined likewise.
#[inline(never)]
fn captures_spans_bytes(re: &Engine, hay: &[u8], start: usize) -> Option<Spans> {
    re.with(|search, locs| spans_at_bytes(search, locs, hay, start))
}

fn offset_spans(spans: Spans, off: usize) -> Spans {
    spans.shifted(off)
}

/// Shared implementation of `sub` and `subn`.
pub(crate) fn substitute(
    this: &Py<Regex>,
    py: Python<'_>,
    repl: &Bound<'_, PyAny>,
    string: &Bound<'_, PyAny>,
    count: isize,
) -> PyResult<(Py<PyAny>, usize)> {
    let reg: &Regex = this.bind(py).get();
    let bytes_mode = matches!(reg.inner, Inner::Bytes(_));
    // Validate the replacement eagerly (CPython parses templates even
    // when nothing matches).
    enum Repl {
        Template(Arc<template::Parsed>),
        Callable(Py<PyAny>),
    }
    let parsed = if repl.is_callable() {
        Repl::Callable(repl.clone().unbind())
    } else if bytes_mode {
        // Bytes-like `repl` (bytearray, memoryview, ...) is accepted
        // like `re` — copied to plain bytes for template parsing. A
        // `bytes` subclass takes the copy for the same reason as a
        // haystack: it may export a different buffer.
        let repl_keep: Bound<'_, PyBytes> = if let Ok(b) = repl.cast_exact::<PyBytes>() {
            b.clone()
        } else if repl.cast::<PyString>().is_ok() {
            return Err(PyTypeError::new_err(
                "repl must be bytes or callable, not str",
            ));
        } else {
            // An exception raised by the object's own `__buffer__` keeps
            // its type and message, as `re.sub` does; a structural refusal
            // (not a buffer) keeps the `repl` message.
            bytes_like(py, repl).map_err(|err| {
                if err.traceback(py).is_some() {
                    err
                } else {
                    PyTypeError::new_err("repl must be bytes or callable, not str")
                }
            })?
        };
        let bytes = repl_keep.as_bytes();
        Repl::Template(
            reg.template(bytes)
                .map_err(|e| template_error(py, e, repl, bytes, true))?,
        )
    } else {
        let s = repl
            .cast::<PyString>()
            .map_err(|_| PyTypeError::new_err("repl must be str or callable, not bytes"))?;
        let bytes = str_surrogatepass(s)?;
        Repl::Template(
            reg.template(&bytes)
                .map_err(|e| template_error(py, e, repl, &bytes, false))?,
        )
    };

    let mut keep = extract_hay(bytes_mode, string)?;

    let detach = keep.detachable();
    let ascii = crate::utf8::is_ascii_obj(string);
    let Some(hay) = keep.hay_with(reg.cold().as_ref(), reg.stand_in, None)? else {
        // Nothing matched: the haystack itself, as in `split_from`.
        return Ok((unmatched_text(py, string)?.unbind(), 0));
    };
    if count < 0 {
        // `re` treats a negative count as "replace nothing" (0 is
        // unlimited): the original `str`, or a `bytes` copy.
        return Ok(match &hay {
            Hay::Text(..) => (unmatched_text(py, string)?.unbind(), 0),
            Hay::Bytes(b) => (PyBytes::new(py, b).into_any().unbind(), 0),
        });
    }
    let count = count as usize;
    // Every match becomes the same text, and no match is empty, so the
    // matches are just the engine's non-overlapping spans: no captures,
    // no zero-width retry.
    let literal = match &parsed {
        Repl::Template(t) => match t.literal.as_deref() {
            Some(lit) if !reg.can_match_empty()? => Some(lit),
            _ => None,
        },
        Repl::Callable(_) => None,
    };
    match (hay, &reg.inner) {
        (Hay::Text(s, mapped, _), Inner::Text(engine)) => {
            if let Some(lit) = literal {
                let (out, n) = maybe_detach(py, detach, s.len(), || {
                    engine.with(|engine, _| {
                        replace_literal(
                            s.as_bytes(),
                            engine.find_iter(s).map(|m| (m.start(), m.end())),
                            lit,
                            count,
                            mapped,
                        )
                    })
                });
                return Ok((decode_surrogatepass(py, &out)?.into_any().unbind(), n));
            }
            let names = reg.names.clone();
            let retry = reg.retry_engine().map(Arc::as_ref);
            let endpos = text_endpos(string, None)?;
            // One cache bundle for the whole scan: `spans_at_*` reads into the
            // bundle this scope holds, instead of taking one per match.
            // The loop never detaches (`per_step`), so a callable
            // `repl` runs while this scope holds the bundle; what makes that
            // safe is the handoff's exclusive ownership, not the GIL (there is
            // none on a free-threaded build), and a rurex call from `repl`
            // takes another slot, or the busy path when all four are held.
            // The literal template path above, which is the one that scans
            // without calling back, still detaches.
            let (out, n) = engine.with(|search, locs| {
                let mut out: Vec<u8> = Vec::new();
                let mut prev = 0usize;
                let mut chars_prev = 0usize;
                let mut scan = 0usize;
                let mut n = 0usize;
                let mut pending: Option<usize> = None;
                loop {
                    if count != 0 && n == count {
                        break;
                    }
                    let Some(spans) = per_step(|| {
                        cpython_step(
                            s.as_bytes(),
                            scan,
                            &mut pending,
                            |at| spans_at_text(search, &mut *locs, s, at),
                            retry,
                            |p| next_boundary(s, p),
                        )
                    }) else {
                        break;
                    };
                    let (sb, se) = spans[0].expect("group 0 always matches");
                    push_gap(&mut out, &s.as_bytes()[prev..sb], mapped);
                    match &parsed {
                        Repl::Template(t) => {
                            template::expand(
                                &t.template,
                                &t.bytes,
                                &spans,
                                s.as_bytes(),
                                true,
                                mapped,
                                &mut out,
                            );
                        }
                        Repl::Callable(func) => {
                            let mut py_spans = spans.clone();
                            to_py_spans(s, ascii, (prev, chars_prev), &mut py_spans);
                            let m = Match::new(
                                this.clone_ref(py),
                                string.clone().unbind(),
                                0,
                                endpos,
                                py_spans,
                                names.clone(),
                                false,
                            );
                            let result = func.bind(py).call1((m,))?;
                            // `re` joins the pieces, so a `None` return
                            // contributes nothing.
                            if !result.is_none() {
                                let piece = result.cast::<PyString>().map_err(|_| {
                                    PyTypeError::new_err(format!(
                                        "expected str instance, {} found",
                                        result.get_type()
                                    ))
                                })?;
                                out.extend_from_slice(&str_surrogatepass(piece)?);
                            }
                            if !ascii {
                                chars_prev += count_chars(&s[prev..se]);
                            }
                        }
                    }
                    prev = se;
                    pending = advance_after(&spans, &mut scan).or(pending);
                    n += 1;
                }
                push_gap(&mut out, &s.as_bytes()[prev..], mapped);
                Ok::<_, PyErr>((out, n))
            })?;
            Ok((decode_surrogatepass(py, &out)?.into_any().unbind(), n))
        }
        (Hay::Bytes(b), Inner::Bytes(engine)) => {
            if let Some(lit) = literal {
                let (out, n) = maybe_detach(py, detach, b.len(), || {
                    engine.with(|engine, _| {
                        replace_literal(
                            b,
                            engine.find_iter(b).map(|m| (m.start(), m.end())),
                            lit,
                            count,
                            false,
                        )
                    })
                });
                return Ok((PyBytes::new(py, &out).into_any().unbind(), n));
            }
            let names = reg.names.clone();
            let retry = reg.retry_engine().map(Arc::as_ref);
            let endpos = b.len();
            // One cache bundle for the whole scan: `spans_at_*` reads into the
            // bundle this scope holds, instead of taking one per match.
            // The loop never detaches (`per_step`), so a callable
            // `repl` runs while this scope holds the bundle; what makes that
            // safe is the handoff's exclusive ownership, not the GIL (there is
            // none on a free-threaded build), and a rurex call from `repl`
            // takes another slot, or the busy path when all four are held.
            // The literal template path above, which is the one that scans
            // without calling back, still detaches.
            let (out, n) = engine.with(|search, locs| {
                let mut out = Vec::new();
                let mut prev = 0usize;
                let mut scan = 0usize;
                let mut n = 0usize;
                let mut pending: Option<usize> = None;
                loop {
                    if count != 0 && n == count {
                        break;
                    }
                    let Some(spans) = per_step(|| {
                        cpython_step(
                            b,
                            scan,
                            &mut pending,
                            |at| spans_at_bytes(search, &mut *locs, b, at),
                            retry,
                            |p| p + 1,
                        )
                    }) else {
                        break;
                    };
                    let (sb, se) = spans[0].expect("group 0 always matches");
                    out.extend_from_slice(&b[prev..sb]);
                    match &parsed {
                        Repl::Template(t) => {
                            template::expand(
                                &t.template,
                                &t.bytes,
                                &spans,
                                b,
                                false,
                                false,
                                &mut out,
                            );
                        }
                        Repl::Callable(func) => {
                            let m = Match::new(
                                this.clone_ref(py),
                                string.clone().unbind(),
                                0,
                                endpos,
                                spans.clone(),
                                names.clone(),
                                true,
                            );
                            let result = func.bind(py).call1((m,))?;
                            // `re` joins the pieces, so a `None` return
                            // contributes nothing. A bytes-like return
                            // (bytearray, ...) is accepted and copied,
                            // like `re`; a `bytes` subclass is copied
                            // through its export.
                            if !result.is_none() {
                                let piece_bound =
                                    result.cast_exact::<PyBytes>().cloned().or_else(|_| {
                                        bytes_like(py, &result).map_err(|_| {
                                            PyTypeError::new_err(format!(
                                                "expected bytes instance, {} found",
                                                result.get_type()
                                            ))
                                        })
                                    })?;
                                let piece: Vec<u8> = piece_bound.as_bytes().to_vec();
                                out.extend_from_slice(&piece);
                            }
                        }
                    }
                    prev = se;
                    pending = advance_after(&spans, &mut scan).or(pending);
                    n += 1;
                }
                out.extend_from_slice(&b[prev..]);
                Ok::<_, PyErr>((out, n))
            })?;
            Ok((PyBytes::new(py, &out).into_any().unbind(), n))
        }
        _ => unreachable!(),
    }
}

/// Append a haystack piece to `out`, restoring surrogate stand-ins when
/// the haystack was mapped. Replacement text never goes through this.
#[inline]
fn push_gap(out: &mut Vec<u8>, gap: &[u8], mapped: bool) {
    if mapped {
        crate::utf8::push_restored(out, gap);
    } else {
        out.extend_from_slice(gap);
    }
}

/// `hay` with up to `count` (0 = all) of the non-overlapping, non-empty
/// match `spans` replaced by `lit`, and the number replaced. `mapped`
/// marks a text haystack holding surrogate stand-ins, restored in the
/// gaps (the result is then surrogate-pass UTF-8, see `push_restored`).
fn replace_literal(
    hay: &[u8],
    spans: impl Iterator<Item = (usize, usize)>,
    lit: &[u8],
    count: usize,
    mapped: bool,
) -> (Vec<u8>, usize) {
    let mut out = Vec::with_capacity(hay.len());
    let mut prev = 0;
    let mut n = 0;
    for (start, end) in spans.take(if count == 0 { usize::MAX } else { count }) {
        push_gap(&mut out, &hay[prev..start], mapped);
        out.extend_from_slice(lit);
        prev = end;
        n += 1;
    }
    push_gap(&mut out, &hay[prev..], mapped);
    (out, n)
}

fn template_error(
    py: Python<'_>,
    e: template::TplError,
    template_obj: &Bound<'_, PyAny>,
    template_bytes: &[u8],
    bytes_mode: bool,
) -> PyErr {
    if e.index_error {
        return pyo3::exceptions::PyIndexError::new_err(e.msg);
    }
    let (pos, lineno, colno) = if bytes_mode {
        let (l, c) = error::line_col_bytes(template_bytes, e.pos);
        (Some(e.pos), Some(l), Some(c))
    } else {
        let text = template_text_for_positions(template_bytes);
        let p = error::byte_offset_to_char(&text, e.pos);
        let (l, c) = error::line_col_text(&text, p);
        (Some(p), Some(l), Some(c))
    };
    error::make_error(py, &e.msg, template_obj, pos, lineno, colno)
        .unwrap_or_else(|_| error::PatternError::new_err(e.msg))
}

/// Matches found ahead of the caller by one scan: the buffer and the state
/// that sizes the next refill.
///
/// A refill that releases the GIL keeps going after its first match and
/// keeps the next ones, so a long scan releases the GIL once for a whole
/// batch. A pull that holds the GIL finds the one match asked for and
/// nothing more, with no buffer: a look-ahead search that finds no match
/// scans to the end of the window, and the caller never asked for it. The
/// buffer holds matches after the cursor and the cursor's own state does not
/// move until a match is taken, so dropping the buffer puts the scan back
/// where the caller is.
struct Ahead {
    /// The buffered matches, already in Python units (the refill converts
    /// them, inside the released-GIL section when it has one), each with
    /// the byte offset where its group 0 ends, which the cursor moves to
    /// when the match is taken. A taken slot is left holding an empty
    /// `Spans` until the next refill clears the buffer, which keeps its
    /// capacity.
    buf: Vec<Taken>,
    /// Matches taken from `buf` so far.
    read: usize,
    /// A refill is under way or panicked: the first match it found is held
    /// by the refill alone, so the buffer is not the matches after the
    /// cursor. The next pull drops it (there is no lock to be poisoned).
    refilling: bool,
    /// The scan found its end, so no refill can find more.
    exhausted: bool,
    /// Matches found so far, by refills and by pulls that held the GIL. A
    /// refill that releases the GIL takes this many (at most
    /// [`AHEAD_MAX_MATCHES`]), so a caller that stops after some matches has
    /// paid for at most twice as many.
    fetched: usize,
    /// Haystack bytes the scan has covered since the last refill that
    /// released the GIL, or that refill's own bytes when it was the last. A
    /// refill releases the GIL only when this reaches
    /// [`GIL_RELEASE_MIN_HAY`], so a scan of many pulls that hold the GIL
    /// opens the gate when their total does.
    covered: usize,
}

/// The most matches a refill takes.
const AHEAD_MAX_MATCHES: usize = 1024;

/// A refill stops asking for more matches once its scan has progressed this
/// many bytes past the end of the first match it found, and no search after
/// the first starts a match past that mark (see `scan_ahead`'s probe). For a
/// pattern that needs no look-ahead past the end of a match, a caller that
/// stops early therefore pays for at most the mark's worth of text it did
/// not ask for. A pattern that reads on after a match (`a.*z|a`) or a retry
/// that fails after a long read (`|[^z]*z`) is not bounded by bytes, only by
/// matches. The first search is the caller's own and is not bounded; only a
/// refill that released the GIL looks ahead.
const AHEAD_MAX_BYTES: usize = 64 * 1024;

/// The first span `scan_ahead` probes before the mark; it doubles on a miss.
const AHEAD_FAR_BYTES: usize = 4 * 1024;

/// A match found ahead: where group 0 ends in the engine's bytes, and the
/// groups in Python units.
type Taken = (usize, Spans);

impl Ahead {
    fn new() -> Self {
        Ahead {
            buf: Vec::new(),
            read: 0,
            refilling: false,
            exhausted: false,
            fetched: 0,
            covered: 0,
        }
    }

    /// Forget what was scanned ahead and start again with pulls that hold the
    /// GIL, each searching for the match asked for and no more. The buffer
    /// keeps its capacity.
    fn discard(&mut self) {
        self.empty();
        self.refilling = false;
        self.exhausted = false;
        self.fetched = 0;
        self.covered = 0;
    }

    /// Drop the buffered matches.
    fn empty(&mut self) {
        self.buf.clear();
        self.read = 0;
    }

    /// The next buffered match.
    fn pop(&mut self) -> Option<Taken> {
        let slot = self.buf.get_mut(self.read)?;
        self.read += 1;
        Some(std::mem::replace(slot, (0, Spans::new())))
    }
}

/// Search from `scan` until `batch` matches are found, the scan has
/// progressed [`AHEAD_MAX_BYTES`] past the first match's end (checked before
/// each search), a probe finds no match before that mark, or no match is
/// left. Each match goes to `emit` as the engine found it, in byte offsets.
/// Returns whether the end was reached and how far the scan progressed: the
/// end of the last match, or the mark when a probe found no match before it
/// (the next search reads at least that far, and the refill that follows it
/// must release the GIL like any capped one), or the start `x` of the far
/// span that held a match when a search starts past it (an empty match or a
/// multi-byte step carried it there): `x` is at least half the span past the
/// first match, so the gate stays open. An empty match leaves `scan` where it
/// was (the retry stands in for the move), so the cap reads this position
/// instead. The caller's position is not touched.
///
/// The first search is the one the caller asked for and runs to its match or
/// to the end of the window. A later one must not run on past the mark
/// `limit`, [`AHEAD_MAX_BYTES`] past the first match's end (a window that ends
/// before it needs no check), so it starts only when a match is known to
/// start before `limit`, from `probe(at, limit)`: whether a match lies
/// inside `hay[at..limit]`. Then its match starts before `limit`, and for a
/// pattern that needs no look-ahead past the end of a match it reads at most
/// that far plus the match's own length. A pattern that reads on after a
/// match is found (`a.*z|a`, whose DFA lives until the end of the line or the
/// window) is not bounded by bytes, and neither is the pending retry, which
/// runs before the probe (`|[^z]*z` with no `z`); there the bound is per
/// match: a refill takes at most as many matches as the refills before it
/// found. Only the answer is used, never a match from the cut span:
/// truncating the input changes what `$`, `\b` and alternations such as
/// `abc|a` match. A "no" ends the batch without ending the scan, since
/// stopping only defers the work to the next pull.
///
/// A match inside `hay[x..limit]` serves every search that starts at or
/// before `x`: its start is at least `x`, so the unbounded search finds a
/// match starting no later. So one probe of the far end of the span covers
/// nearly all of it. The first search after the first match probes the last
/// [`AHEAD_FAR_BYTES`] before `limit` and, on a miss, twice as many, up to
/// half the span. A hit at `x` covers every search up to `x`, and the batch
/// ends once the scan has progressed past `x`, so no search starts in the
/// uncovered tail and none is probed: up to four far probes a refill, where
/// a probe per search would scan every gap twice. When no far span holds a
/// match, each search is probed from where it starts, except one that starts
/// inside a span that missed, which cannot find a match before `limit` and
/// ends the batch without a probe. The pending retry runs before the
/// probe, as in `cpython_step`: it is anchored at the empty match, and the
/// probe starts where the unanchored search would.
#[allow(clippy::too_many_arguments)]
fn scan_ahead(
    hay: &[u8],
    mut scan: usize,
    mut pending: Option<usize>,
    batch: usize,
    retry: Option<&RetryEngine>,
    mut probe: impl FnMut(usize, usize) -> bool,
    mut search: impl FnMut(usize) -> Option<Spans>,
    mut advance: impl FnMut(usize) -> usize,
    mut emit: impl FnMut(Spans),
) -> (bool, usize) {
    let mut progress = pending.unwrap_or(scan);
    let mut first_end: Option<usize> = None;
    // The far probes ran, and the start of the span that held a match: every
    // search up to it is covered.
    let mut far_probed = false;
    let mut covered_to: Option<usize> = None;
    // The start of the largest far span that held no match.
    let mut empty_from: Option<usize> = None;
    for _ in 0..batch {
        let limit = first_end.map(|end| end.saturating_add(AHEAD_MAX_BYTES));
        if covered_to.or(limit).is_some_and(|stop| progress > stop) {
            break;
        }
        let spans = match step_source(hay, scan, &mut pending, retry, &mut advance) {
            StepSource::Retry(spans) => spans,
            StepSource::Search(at) => {
                if let Some(limit) = limit.filter(|&limit| limit < hay.len()) {
                    if !far_probed {
                        far_probed = true;
                        let mut far = AHEAD_FAR_BYTES;
                        while far <= AHEAD_MAX_BYTES / 2 && at <= limit - far {
                            if probe(limit - far, limit) {
                                covered_to = Some(limit - far);
                                break;
                            }
                            empty_from = Some(limit - far);
                            far *= 2;
                        }
                    }
                    match covered_to {
                        Some(x) if at <= x => {}
                        // Only a search that starts after an empty match or a
                        // multi-byte character gets here, past a scan that
                        // had not.
                        Some(x) => return (false, x),
                        // A match in `[at, limit)` would lie inside a span
                        // that held none.
                        None if empty_from.is_some_and(|x| at >= x) => return (false, limit),
                        None if at <= limit && probe(at, limit) => {}
                        None => return (false, limit),
                    }
                }
                let Some(spans) = search(at) else {
                    return (true, progress);
                };
                spans
            }
        };
        let (_, end) = spans[0].expect("group 0 always matches");
        pending = advance_after(&spans, &mut scan);
        progress = end;
        first_end.get_or_insert(end);
        emit(spans);
    }
    (false, progress)
}

/// Rewrite a match the engine found in `hay` to Python units, and return the
/// byte offset where group 0 ends. `walk` is the (byte, character) position
/// the conversion counts from, the end of the previous match, and moves to
/// this one's end. A `bytes` haystack, or an ASCII `str` one, needs no
/// conversion and no walk.
fn to_py_units(hay: Option<&str>, walk: &mut (usize, usize), spans: &mut Spans) -> usize {
    let (_, end) = spans[0].expect("group 0 always matches");
    if let Some(hay) = hay {
        to_py_spans(hay, false, *walk, spans);
        *walk = (end, spans[0].expect("group 0 always matches").1);
    }
    end
}

/// The scan state behind `finditer` and the scanners: a cursor over one
/// haystack, with the matches found ahead of it.
struct ScanCursor {
    re: Py<Regex>,
    string: Py<PyAny>,
    /// Snapshot of a bytes-like input (bytearray, ...); `string`
    /// stays the original object for `Match.string` parity.
    snapshot: Option<Py<PyBytes>>,
    pos: usize,
    endpos: usize,
    /// Byte scan position.
    scan: usize,
    /// Must-advance retry position (CPython >=3.7 zero-width rule;
    /// see `cpython_step`).
    pending: Option<usize>,
    /// Byte end bound.
    end_b: usize,
    /// Characters before `bytes_seen` in the text view: the offset
    /// conversion of a refill or of a scanner `match` counts from here
    /// instead of re-walking the haystack from its start (text mode only).
    chars_seen: usize,
    bytes_seen: usize,
    /// The view `utf8_of_filtered` transcoded at creation, kept for the
    /// iterator's lifetime: a cold string's window (`bytes_seen`, `scan`
    /// and `end_b` are byte offsets into it), or the window of the
    /// code-point read when the layout was not validated. Borrowed
    /// haystacks (ASCII, a warm cache, or one `fill_on_reuse` filled)
    /// leave this empty and are re-borrowed per refill, per pull that holds the
    /// GIL and per scanner `match`.
    utf8: Option<crate::utf8::Utf8Scratch>,
    names: Option<Arc<Vec<Option<String>>>>,
    bytes_mode: bool,
    done: bool,
    ahead: Ahead,
}

impl ScanCursor {
    /// The next match of the unanchored search, taken from the matches
    /// found ahead. An empty buffer is refilled when the scan looks ahead
    /// and otherwise one match is searched for with the GIL held.
    ///
    /// This function only recognizes the pull that holds the GIL (what
    /// `search_buffered` would end by handing to `search_held`: nothing
    /// buffered, the scan not done, and no look-ahead) and stays small, so
    /// that pull is not slowed by the size of the rest.
    fn search(&mut self, py: Python<'_>) -> PyResult<Option<Match>> {
        let a = &self.ahead;
        if !a.refilling
            && a.read >= a.buf.len()
            && !a.exhausted
            && !self.done
            && self.scan <= self.end_b
            && !self.looks_ahead()
        {
            return self.search_held(py);
        }
        self.search_buffered(py)
    }

    /// One engine call with the GIL held, as `split` and `sub` make, and no
    /// buffer; the bytes it covers count towards the gate.
    ///
    /// Never inlined, so that this is the only instance of
    /// `step_one::<false>`; see `step_one`.
    #[inline(never)]
    fn search_held(&mut self, py: Python<'_>) -> PyResult<Option<Match>> {
        self.step_one::<false>(py)
    }

    /// The pulls `search` does not hand to `search_held`: one served from the
    /// buffer, a refill, the end of the scan, and the pull after a refill
    /// that unwound (`refilling` is still set, so the buffer is dropped
    /// first). Never inlined, to keep `search` small; each arm returns the
    /// `Match` it builds directly, as in `step_one`.
    #[inline(never)]
    fn search_buffered(&mut self, py: Python<'_>) -> PyResult<Option<Match>> {
        if self.ahead.refilling {
            self.ahead.discard();
        }
        if let Some((byte_end, spans)) = self.ahead.pop() {
            return Ok(Some(self.take(py, byte_end, spans)));
        }
        if self.done || self.scan > self.end_b || self.ahead.exhausted {
            self.done = true;
            return Ok(None);
        }
        if !self.looks_ahead() {
            return self.search_held(py);
        }
        match self.refill(py)? {
            Some((byte_end, spans)) => Ok(Some(self.take(py, byte_end, spans))),
            None => {
                self.done = true;
                Ok(None)
            }
        }
    }

    /// Where the next search begins: after an empty match, `scan` is behind
    /// it.
    #[inline(always)]
    fn begin(&self) -> usize {
        self.pending.unwrap_or(self.scan)
    }

    /// Whether the next refill releases the GIL and looks ahead: the scan
    /// has covered the 4 KiB gate and as much text is left. `search` and
    /// `search_buffered` both decide by this, so the pull that holds the GIL
    /// is the negation of the pull that refills.
    #[inline(always)]
    fn looks_ahead(&self) -> bool {
        let window = self.end_b - self.begin().min(self.end_b);
        detaches(self.ahead.covered >= GIL_RELEASE_MIN_HAY, window)
    }

    /// Find the next matches from the cursor, with the GIL released: the
    /// first is returned, the rest are buffered. `search_buffered` calls this when
    /// the scan so far has covered at least the 4 KiB gate and as much text
    /// is left ([`Self::looks_ahead`]); the haystack cannot change under it
    /// (a bytes-like input is a snapshot, a `str` is immutable).
    fn refill(&mut self, py: Python<'_>) -> PyResult<Option<Taken>> {
        self.ahead.refilling = true;
        let found = self.fill(py);
        self.ahead.refilling = false;
        found
    }

    fn fill(&mut self, py: Python<'_>) -> PyResult<Option<Taken>> {
        let (start, pending, end_b) = (self.scan, self.pending, self.end_b);
        let begin = self.begin();
        let window = end_b - begin.min(end_b);
        let batch = self.ahead.fetched.clamp(1, AHEAD_MAX_MATCHES);
        let re_ref = self.re.bind(py).get();
        let retry = re_ref.retry_engine().map(Arc::as_ref);
        // The buffer is empty here, so the last match taken is the one the
        // conversion walks on from.
        let mut walk = (self.bytes_seen, self.chars_seen);
        let mut first: Option<Taken> = None;
        let ahead = &mut self.ahead;
        ahead.empty();
        ahead.buf.reserve(batch.saturating_sub(1));
        let (exhausted, stopped) = match (&re_ref.inner, self.bytes_mode) {
            (Inner::Text(engine), false) => {
                let bound = self.string.bind(py);
                let s: &str = match &self.utf8 {
                    Some(scratch) => scratch.as_str(),
                    None => bound.extract::<&str>()?,
                };
                let hay = &s[..end_b];
                let convert = (!crate::utf8::is_ascii_obj(bound)).then_some(hay);
                let run = || {
                    engine.with(|search, locs| {
                        scan_ahead(
                            hay.as_bytes(),
                            start,
                            pending,
                            batch,
                            retry,
                            |at, limit| search.is_match_within(hay, at, limit),
                            |at| spans_at_text(search, locs, hay, at),
                            |p| next_boundary(s, p),
                            |mut spans| {
                                let end = to_py_units(convert, &mut walk, &mut spans);
                                match first {
                                    None => first = Some((end, spans)),
                                    Some(_) => ahead.buf.push((end, spans)),
                                }
                            },
                        )
                    })
                };
                maybe_detach(py, true, window, run)
            }
            (Inner::Bytes(engine), true) => {
                let snapshot_bound;
                let string_bound;
                let b: &[u8] = match &self.snapshot {
                    Some(snap) => {
                        snapshot_bound = snap.bind(py);
                        snapshot_bound.as_bytes()
                    }
                    None => {
                        string_bound = self.string.bind(py).cast::<PyBytes>()?;
                        string_bound.as_bytes()
                    }
                };
                let hay = &b[..end_b];
                let run = || {
                    engine.with(|search, locs| {
                        scan_ahead(
                            hay,
                            start,
                            pending,
                            batch,
                            retry,
                            |at, limit| search.is_match_within(hay, at, limit),
                            |at| spans_at_bytes(search, locs, hay, at),
                            |p| p + 1,
                            |mut spans| {
                                let end = to_py_units(None, &mut walk, &mut spans);
                                match first {
                                    None => first = Some((end, spans)),
                                    Some(_) => ahead.buf.push((end, spans)),
                                }
                            },
                        )
                    })
                };
                maybe_detach(py, true, window, run)
            }
            _ => (true, start),
        };
        self.ahead.exhausted = exhausted;
        self.ahead.covered = stopped.saturating_sub(begin);
        self.ahead.fetched += usize::from(first.is_some()) + self.ahead.buf.len();
        Ok(first)
    }

    /// The next match starting exactly at the cursor (`SRE_Scanner.match`).
    /// It breaks the search sequence, so the matches found ahead are
    /// dropped: they were searched for from this cursor, and the match
    /// that follows one is not a search's. A miss ends the scan.
    fn match_here(&mut self, py: Python<'_>) -> PyResult<Option<Match>> {
        self.ahead.discard();
        if self.done || self.scan > self.end_b {
            self.done = true;
            return Ok(None);
        }
        self.step_one::<true>(py)
    }

    /// One engine call with the GIL held, from the cursor: the next match
    /// of the unanchored search, or with `ANCHORED` the one starting exactly
    /// at the cursor. A miss ends the scan.
    ///
    /// Inlined with `take`: out of line, the 152-byte `Match` and its
    /// `Spans` are copied through each return. That costs a scanner pull
    /// served from the buffer about 17 ns (127 -> 110 ns, dense haystack),
    /// a finditer one about 2 ns. Each arm returns its `Match` directly,
    /// not through a tail the two arms share.
    ///
    /// The pull that holds the GIL must not depend on the inliner. `search`
    /// calls `search_held`, the one instance of `step_one::<false>`, which
    /// is never inlined, so its callers' size does not matter. An
    /// `#[inline(always)]` on `step_one` does not reach its closures, so
    /// these are marked too: `per_step`, `cpython_step`, `anchored_step`,
    /// `step_source`, `next_boundary` and the closures passed to them. Left
    /// to the inliner, the closures went out of line with a second call
    /// site or a bigger caller (`nm` shows them; see `dev.md`).
    /// `captures_spans_*` and `anchored_spans` are never inlined, so the
    /// engine call is one fixed call.
    #[inline(always)]
    fn step_one<const ANCHORED: bool>(&mut self, py: Python<'_>) -> PyResult<Option<Match>> {
        let re_ref = self.re.bind(py).get();
        let retry = re_ref.retry_engine().map(Arc::as_ref);
        let start_engine = if ANCHORED {
            Some(re_ref.start_anchored()?)
        } else {
            None
        };
        let (scan, mut pending) = (self.scan, self.pending);
        let begin = self.begin();
        let mut walk = (self.bytes_seen, self.chars_seen);
        match (&re_ref.inner, self.bytes_mode) {
            (Inner::Text(engine), false) => {
                let bound = self.string.bind(py);
                let s: &str = match &self.utf8 {
                    Some(scratch) => scratch.as_str(),
                    None => bound.extract::<&str>()?,
                };
                let hay = &s[..self.end_b];
                let convert = (!crate::utf8::is_ascii_obj(bound)).then_some(hay);
                let found = per_step(
                    #[inline(always)]
                    || match start_engine {
                        Some(start_engine) => anchored_step(
                            hay.as_bytes(),
                            scan,
                            &mut pending,
                            retry,
                            #[inline(always)]
                            |at| anchored_spans(start_engine, hay.as_bytes(), at),
                        ),
                        None => cpython_step(
                            hay.as_bytes(),
                            scan,
                            &mut pending,
                            #[inline(always)]
                            |at| captures_spans_text(engine, hay, at),
                            retry,
                            #[inline(always)]
                            |p| next_boundary(s, p),
                        ),
                    },
                );
                let Some(mut spans) = found else {
                    return Ok(self.end_scan(pending));
                };
                let byte_end = to_py_units(convert, &mut walk, &mut spans);
                if !ANCHORED {
                    self.count_found(byte_end, begin);
                }
                Ok(Some(self.take(py, byte_end, spans)))
            }
            (Inner::Bytes(engine), true) => {
                let snapshot_bound;
                let string_bound;
                let b: &[u8] = match &self.snapshot {
                    Some(snap) => {
                        snapshot_bound = snap.bind(py);
                        snapshot_bound.as_bytes()
                    }
                    None => {
                        string_bound = self.string.bind(py).cast::<PyBytes>()?;
                        string_bound.as_bytes()
                    }
                };
                let hay = &b[..self.end_b];
                let found = per_step(
                    #[inline(always)]
                    || match start_engine {
                        Some(start_engine) => anchored_step(
                            hay,
                            scan,
                            &mut pending,
                            retry,
                            #[inline(always)]
                            |at| anchored_spans(start_engine, hay, at),
                        ),
                        None => cpython_step(
                            hay,
                            scan,
                            &mut pending,
                            #[inline(always)]
                            |at| captures_spans_bytes(engine, hay, at),
                            retry,
                            #[inline(always)]
                            |p| p + 1,
                        ),
                    },
                );
                let Some(mut spans) = found else {
                    return Ok(self.end_scan(pending));
                };
                let byte_end = to_py_units(None, &mut walk, &mut spans);
                if !ANCHORED {
                    self.count_found(byte_end, begin);
                }
                Ok(Some(self.take(py, byte_end, spans)))
            }
            _ => Ok(self.end_scan(pending)),
        }
    }

    /// A step found no match: the scan is over.
    #[inline(always)]
    fn end_scan(&mut self, pending: Option<usize>) -> Option<Match> {
        self.pending = pending;
        self.done = true;
        None
    }

    /// Count a match found with the GIL held towards the gate.
    #[inline(always)]
    fn count_found(&mut self, byte_end: usize, begin: usize) {
        let covered = byte_end.saturating_sub(begin);
        self.ahead.covered = self.ahead.covered.saturating_add(covered);
        self.ahead.fetched += 1;
    }

    /// Move the cursor past a match and build it: the retry is armed after
    /// an empty match.
    ///
    /// Inlined with `step_one`, see there.
    #[inline(always)]
    fn take(&mut self, py: Python<'_>, byte_end: usize, spans: Spans) -> Match {
        let (start, end) = spans[0].expect("group 0 always matches");
        if start == end {
            self.pending = Some(byte_end);
        } else {
            self.scan = byte_end;
            self.pending = None;
        }
        self.bytes_seen = byte_end;
        self.chars_seen = end;
        Match::new(
            self.re.clone_ref(py),
            self.string.clone_ref(py),
            self.pos,
            self.endpos,
            spans,
            self.names.clone(),
            self.bytes_mode,
        )
    }
}

/// Borrow a scan object for one pull. A refill can release the GIL, so a
/// second thread can find the object borrowed. `re` marks its scanner as
/// executing and raises `ValueError: regular expression scanner already
/// executing` when a second caller arrives, but its scan holds the GIL, so
/// that happens between threads only when there is no GIL. Here the same:
/// without a GIL the second caller raises; with one it waits, detached, for
/// the first to finish, as it would wait for the GIL in `re`. A shared
/// borrow is not another scan but a thread reading `pattern`, which
/// is a plain attribute in `re`: that is waited for on every build.
///
/// Only the uncontended borrow is inlined into the pull; the wait loop is
/// out of line and cold, so it does not grow the caller.
#[inline(always)]
fn borrow_scan<'py, T>(slf: &Bound<'py, T>) -> PyResult<PyRefMut<'py, T>>
where
    T: pyo3::PyClass<Frozen = pyo3::pyclass::boolean_struct::False>,
{
    match slf.try_borrow_mut() {
        Ok(guard) => Ok(guard),
        Err(_) => borrow_scan_wait(slf),
    }
}

/// The contended case of [`borrow_scan`]: wait for the other thread's pull,
/// or raise.
#[cold]
#[inline(never)]
fn borrow_scan_wait<'py, T>(slf: &Bound<'py, T>) -> PyResult<PyRefMut<'py, T>>
where
    T: pyo3::PyClass<Frozen = pyo3::pyclass::boolean_struct::False>,
{
    loop {
        if let Ok(guard) = slf.try_borrow_mut() {
            return Ok(guard);
        }
        let py = slf.py();
        if slf.try_borrow().is_err() && !gil_enabled(py) {
            return Err(PyValueError::new_err(
                "regular expression scanner already executing",
            ));
        }
        counters::add(Counter::Waited, 1);
        py.detach(std::thread::yield_now);
    }
}

/// Whether this interpreter runs with the GIL: false only on a free-threaded
/// build that did not turn it back on (`PYTHON_GIL=1`). Asked of `sys` on
/// every contended spin, because importing an extension module can turn the
/// GIL back on at run time. Builds before 3.13 have no such function and
/// always have the GIL.
fn gil_enabled(py: Python<'_>) -> bool {
    py.import("sys")
        .and_then(|sys| sys.getattr("_is_gil_enabled"))
        .and_then(|f| f.call0())
        .and_then(|v| v.extract())
        .unwrap_or(true)
}

/// Lazy iterator over matches, returned by `Regex.finditer`.
///
/// Not frozen: a pull borrows the object mutably (`borrow_scan`), so threads
/// pulling from one iterator take turns or raise as `re` does.
#[pyclass(name = "FindIter", module = "rurex")]
pub struct FindIter {
    cur: ScanCursor,
}

#[pymethods]
impl FindIter {
    fn __iter__(slf: Bound<'_, Self>) -> Bound<'_, Self> {
        slf
    }

    fn __next__(slf: &Bound<'_, Self>) -> PyResult<Option<Match>> {
        borrow_scan(slf)?.cur.search(slf.py())
    }
}

/// Successive `match`/`search` over one text, like `re.Pattern`'s
/// `scanner` (`_sre.SRE_Scanner`). `search` is a `finditer` step;
/// `match` accepts only a match starting exactly at the cursor, and —
/// matching CPython — a failed `match` ends the scanner.
/// Borrowed for each call like `FindIter`.
#[pyclass(name = "SRE_Scanner", module = "rurex")]
pub struct SreScanner {
    re: Py<Regex>,
    cur: ScanCursor,
}

#[pymethods]
impl SreScanner {
    /// The pattern this scanner was created from. It waits for a scan in
    /// progress on another thread, which holds the borrow, and never raises:
    /// `re`'s scanner exposes it as a plain attribute.
    #[getter]
    fn pattern<'py>(slf: &Bound<'py, Self>) -> Bound<'py, PyAny> {
        let py = slf.py();
        loop {
            if let Ok(guard) = slf.try_borrow() {
                return guard.re.clone_ref(py).into_bound(py).into_any();
            }
            py.detach(std::thread::yield_now);
        }
    }

    /// Next match from the cursor (unanchored).
    fn search(slf: &Bound<'_, Self>) -> PyResult<Option<Match>> {
        borrow_scan(slf)?.cur.search(slf.py())
    }

    /// Next match anchored at the cursor. Like `SRE_Scanner.match`,
    /// a miss ends the scanner: every later call returns `None`.
    #[pyo3(name = "match")]
    fn match_(slf: &Bound<'_, Self>) -> PyResult<Option<Match>> {
        borrow_scan(slf)?.cur.match_here(slf.py())
    }
}

/// `re.Scanner`: tokenize a string with a lexicon of
/// `(pattern, action)` pairs. The phrases are combined into one
/// compound pattern `"(p1)|(p2)|..."`; `scan` walks anchored
/// `SRE_Scanner` matches and applies the action of the branch that
/// matched (`m.lastindex - 1`), exactly like `Lib/re/__init__.py` in
/// CPython 3.13: callable actions are invoked as
/// `action(scanner, token)` with the matched text, non-callable
/// actions are used as-is, `None` results are dropped, and a
/// zero-width match stops the scan.
#[pyclass(name = "Scanner", module = "rurex")]
pub struct Scanner {
    /// The compiled compound pattern (CPython exposes this as
    /// `Scanner.scanner`).
    scanner: Py<Regex>,
    /// One action per lexicon entry.
    actions: Vec<Py<PyAny>>,
    /// The lexicon as given (CPython exposes `Scanner.lexicon`).
    lexicon: Vec<Py<PyAny>>,
    /// The match of the most recent callable action (CPython sets
    /// `Scanner.match`); interior mutability so `scan` can take an
    /// immutable, reentrant `PyRef`.
    last_match: Arc<Mutex<Option<Py<Match>>>>,
}

#[pymethods]
impl Scanner {
    #[new]
    #[pyo3(signature = (lexicon, flags = FlagsArg::ZERO), text_signature = "(lexicon, flags=0)")]
    fn new<'py>(py: Python<'py>, lexicon: &Bound<'py, PyAny>, flags: FlagsArg) -> PyResult<Self> {
        // Any iterable, as `re.Scanner` takes it (a list, a tuple, ...).
        let entries = lexicon.try_iter()?.collect::<PyResult<Vec<_>>>()?;
        let mut phrases: Vec<String> = Vec::with_capacity(entries.len());
        let mut actions: Vec<Py<PyAny>> = Vec::with_capacity(entries.len());
        let mut lexicon_items: Vec<Py<PyAny>> = Vec::with_capacity(entries.len());
        // Where each entry's text starts in the compound pattern, in
        // characters: in `(a)|(b)` the second entry starts at 5.
        let mut entry_starts: Vec<usize> = Vec::with_capacity(entries.len());
        let mut start = 1;
        for entry in entries {
            // `re` does `phrase, action = item`, so any 2-item iterable
            // is a pair, not only a tuple.
            let pair_err =
                || PyTypeError::new_err("lexicon must be a sequence of (pattern, action) pairs");
            // Unpack like CPython: read at most three items, so an
            // unbounded iterator ends in `too many values` instead of
            // hanging, and an iterator's own exception propagates.
            let mut iter = entry.try_iter().map_err(|_| pair_err())?;
            let mut items: Vec<Bound<'py, PyAny>> = Vec::with_capacity(3);
            while items.len() < 3 {
                match iter.next() {
                    Some(item) => items.push(item?),
                    None => break,
                }
            }
            // Wrong arity reads like CPython's unpack error.
            match items.len() {
                2 => {}
                0 | 1 => {
                    return Err(pyo3::exceptions::PyValueError::new_err(format!(
                        "not enough values to unpack (expected 2, got {})",
                        items.len()
                    )));
                }
                _ => {
                    return Err(pyo3::exceptions::PyValueError::new_err(
                        "too many values to unpack (expected 2)",
                    ));
                }
            }
            let phrase = items[0].extract::<String>().map_err(|_| pair_err())?;
            entry_starts.push(start);
            start += phrase.chars().count() + 3;
            phrases.push(format!("({})", phrase));
            actions.push(items[1].clone().unbind());
            lexicon_items.push(entry.clone().unbind());
        }
        let combined = phrases.join("|");
        let pattern_obj = PyString::new(py, &combined);
        // The compound pattern reports positions in itself. Each warning
        // names the entry that holds the modifier and the position in
        // that entry as written, like `compile_set`.
        let (regex, possessive) = Regex::build_unwarned(&pattern_obj, flags)?;
        for (pos, operator) in possessive {
            let index = entry_starts.partition_point(|&at| at <= pos) - 1;
            let in_entry = vec![(pos - entry_starts[index], operator)];
            warn_possessive(py, &in_entry, Some(index))?;
        }
        Ok(Scanner {
            scanner: Py::new(py, regex)?,
            actions,
            lexicon: lexicon_items,
            last_match: Arc::new(Mutex::new(None)),
        })
    }

    /// The compiled compound pattern.
    #[getter]
    fn scanner<'py>(&self, py: Python<'py>) -> Bound<'py, PyAny> {
        self.scanner.clone_ref(py).into_bound(py).into_any()
    }

    /// The lexicon this scanner was built from.
    #[getter]
    fn lexicon<'py>(&self, py: Python<'py>) -> Bound<'py, PyAny> {
        PyList::new(py, self.lexicon.iter().map(|i| i.bind(py).clone()))
            .expect("rebuilding a list")
            .into_any()
    }

    /// The `Match` of the most recent callable action, if any.
    #[getter]
    fn get_match<'py>(&self, py: Python<'py>) -> Option<Bound<'py, Match>> {
        self.last_match
            .lock()
            .expect("scanner lock")
            .as_ref()
            .map(|m| m.bind(py).clone())
    }

    fn scan<'py>(
        slf: PyRef<'py, Self>,
        py: Python<'py>,
        string: &Bound<'py, PyAny>,
    ) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyAny>)> {
        let s = string.extract::<&str>().map_err(|_| {
            PyTypeError::new_err("cannot scan a bytes-like object with a str scanner")
        })?;
        // `s` is the object's own UTF-8 (extracted above, so a lone surrogate
        // already failed), so no result text needs a stand-in restored.
        // Everything needed after `slf` is consumed by into_pyobject.
        let actions: Vec<Py<PyAny>> = slf.actions.iter().map(|a| a.clone_ref(py)).collect();
        let last_match_cell = slf.last_match.clone();
        let re_handle = slf.scanner.clone_ref(py);
        let self_obj: Bound<'py, Scanner> = slf.into_pyobject(py)?;
        let mut state = ScanCursor {
            re: re_handle,
            snapshot: None,
            string: string.clone().unbind(),
            pos: 0,
            endpos: text_endpos(string, None)?,
            scan: 0,
            pending: None,
            end_b: s.len(),
            chars_seen: 0,
            bytes_seen: 0,
            utf8: None,
            names: None,
            bytes_mode: false,
            done: false,
            ahead: Ahead::new(),
        };
        let mut result: Vec<Bound<'py, PyAny>> = Vec::new();
        let mut i_char = 0usize;
        // Byte end of the last accepted match (CPython's `i`); the
        // unmatched rest starts here.
        let mut i_byte = 0usize;
        loop {
            let byte_start = state.bytes_seen;
            let m = state.match_here(py)?;
            let Some(m) = m else { break };
            let j_char = state.chars_seen;
            if i_char == j_char {
                break;
            }
            i_char = j_char;
            i_byte = state.bytes_seen;
            let token = text_result(py, &s[byte_start..state.bytes_seen], false)?;
            let Some(lastindex) = m.lastindex() else {
                break;
            };
            let action = actions
                .get(lastindex - 1)
                .ok_or_else(|| PyIndexError::new_err("no lexicon action for the match"))?
                .clone_ref(py)
                .into_bound(py);
            let value = if action.is_callable() {
                let m_obj: Py<Match> = m.into_pyobject(py).expect("infallible").unbind();
                *last_match_cell.lock().expect("scanner lock") = Some(m_obj);
                action.call1((self_obj.clone(), token))?.unbind()
            } else {
                action.into_any().unbind()
            };
            if !value.is(py.None()) {
                result.push(value.into_bound(py));
            }
        }
        let rest = text_result(py, &s[i_byte..], false)?;
        Ok((PyList::new(py, result)?, rest.into_any()))
    }
}

// A pyclass lives inside a `tp_alloc` object, which PyO3 places at 16-byte
// alignment at best; a more aligned field makes every `&Self` misaligned.
// Over-aligned state (an `Engine`) goes behind a `Box`.
const _: () = {
    assert!(std::mem::align_of::<Regex>() <= 16);
    assert!(std::mem::align_of::<FindIter>() <= 16);
    assert!(std::mem::align_of::<SreScanner>() <= 16);
    assert!(std::mem::align_of::<Scanner>() <= 16);
};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ascii_window_is_the_clamped_indices_without_a_walk() {
        assert_eq!(
            text_window("abcdef", true, 0, None, 2, Some(4)),
            Some((2, 4, 2))
        );
        assert_eq!(
            text_window("abcdef", true, 0, None, 9, None),
            Some((6, 6, 6))
        );
        assert_eq!(
            text_window("abcdef", true, 0, None, 0, Some(0)),
            Some((0, 0, 0))
        );
        assert_eq!(text_window("abcdef", true, 0, None, 3, Some(2)), None);
    }

    #[test]
    fn non_ascii_window_reports_the_character_index_of_its_start() {
        // "é" is 2 bytes, "\u{1f600}" is 4.
        let s = "é\u{1f600}aé";
        assert_eq!(text_window(s, false, 0, None, 0, None), Some((0, 9, 0)));
        assert_eq!(text_window(s, false, 0, None, 1, None), Some((2, 9, 1)));
        assert_eq!(text_window(s, false, 0, None, 2, Some(3)), Some((6, 7, 2)));
        assert_eq!(text_window(s, false, 0, None, 3, Some(0)), None);
        assert_eq!(text_window(s, false, 0, None, 0, Some(0)), Some((0, 0, 0)));
    }

    #[test]
    fn non_ascii_window_past_the_end_starts_at_the_whole_text() {
        let s = "é\u{1f600}a";
        // A `pos` at or past the end clamps to the text end, whose
        // character index is the character count, not `pos`.
        assert_eq!(text_window(s, false, 0, None, 3, None), Some((7, 7, 3)));
        assert_eq!(text_window(s, false, 0, None, 50, None), Some((7, 7, 3)));
        assert_eq!(
            text_window(s, false, 0, None, 50, Some(60)),
            Some((7, 7, 3))
        );
        assert_eq!(text_window(s, false, 0, None, 1, Some(50)), Some((2, 7, 1)));
    }
    /// A view that starts at character `base` of the string: the bounds
    /// are byte offsets into the view, the character index is the
    /// string's own.
    #[test]
    fn text_window_over_a_view_that_starts_mid_string() {
        // The string "ab😀éd"; the view holds its characters from 2 on.
        let view = "😀éd";
        assert_eq!(text_window(view, false, 2, None, 3, None), Some((4, 7, 3)));
        assert_eq!(
            text_window(view, false, 2, None, 3, Some(4)),
            Some((4, 6, 3))
        );
        assert_eq!(
            text_window(view, false, 2, None, 2, Some(3)),
            Some((0, 4, 2))
        );
        assert_eq!(text_window(view, false, 2, None, 5, None), Some((7, 7, 5)));
        assert_eq!(text_window(view, false, 2, None, 3, Some(1)), None);
    }

    /// The unit count gives the same bounds as walking the UTF-8 view,
    /// for every window over each width of storage and from every anchor
    /// (before, at and after `pos`).
    #[test]
    fn unit_counts_give_the_walk_s_bounds() {
        use crate::utf8::Units;
        let ucs1: Vec<u8> = "aé b\u{ff}z".chars().map(|c| c as u8).collect();
        let ucs2: Vec<u16> = "a日é\u{7ff}\u{800}b".chars().map(|c| c as u16).collect();
        let ucs4: Vec<u32> = "é😀a日\u{ffff}\u{10000}b"
            .chars()
            .map(|c| c as u32)
            .collect();
        let cases = [
            ("aé b\u{ff}z", Units::One(&ucs1)),
            ("a日é\u{7ff}\u{800}b", Units::Two(&ucs2)),
            ("é😀a日\u{ffff}\u{10000}b", Units::Four(&ucs4)),
        ];
        for (s, units) in cases {
            let n = units.len();
            let starts: Vec<usize> = s
                .char_indices()
                .map(|(b, _)| b)
                .chain(std::iter::once(s.len()))
                .collect();
            let mut text = WarmText::new(units);
            for (anchor, &byte) in starts.iter().enumerate() {
                text.anchor = (anchor, byte);
                for pos in 0..n + 3 {
                    for endpos in std::iter::once(None).chain((0..n + 3).map(Some)) {
                        assert_eq!(
                            text_window(s, false, 0, Some(&text), pos, endpos),
                            text_window(s, false, 0, None, pos, endpos),
                            "{s:?} anchor {anchor} {pos} {endpos:?}"
                        );
                    }
                }
            }
        }
    }

    /// Whether the closure ran with the GIL released. `PyGILState_Check` is
    /// not in the abi3 limited API, so the abi3 build leaves this check to
    /// the `detached` work counter in `tests/test_per_call_costs.py`.
    #[cfg(not(feature = "abi3"))]
    fn detached(can_detach: bool, hay_len: usize) -> bool {
        Python::attach(|py| {
            maybe_detach(py, can_detach, hay_len, || {
                // SAFETY: a plain query of the calling thread's state.
                unsafe { pyo3::ffi::PyGILState_Check() == 0 }
            })
        })
    }

    #[cfg(not(feature = "abi3"))]
    #[test]
    fn a_scan_releases_the_gil_only_from_the_threshold_up() {
        assert!(!detached(true, 0));
        assert!(!detached(true, GIL_RELEASE_MIN_HAY - 1));
        assert!(detached(true, GIL_RELEASE_MIN_HAY));
        assert!(detached(true, 10 * GIL_RELEASE_MIN_HAY));
    }

    /// `sub` and `Match.expand` both parse through `Regex::template`.
    #[test]
    fn a_pattern_parses_a_template_once_and_not_for_another_pattern() {
        Python::attach(|py| {
            let build =
                |p: &str| Regex::build(&PyString::new(py, p).into_any(), FlagsArg::ZERO).unwrap();
            let (a, b) = (build(r"(a)(b)"), build(r"(a)(b)"));
            let first = a.template(br"\2\1-x").unwrap();
            assert!(Arc::ptr_eq(&first, &a.template(br"\2\1-x").unwrap()));
            assert!(!Arc::ptr_eq(&first, &a.template(br"\1-x").unwrap()));
            assert!(!Arc::ptr_eq(&first, &b.template(br"\2\1-x").unwrap()));
            assert!(a.template(br"\3").is_err());
        });
    }

    #[cfg(not(feature = "abi3"))]
    #[test]
    fn a_scan_over_writable_memory_keeps_the_gil_at_any_size() {
        assert!(!detached(false, 10 * GIL_RELEASE_MIN_HAY));
    }

    /// Four threads released together all find a variant's cell
    /// empty. The build runs inside `get_or_init`, so exactly one compiles
    /// and the other three read its engine; building first and initialising
    /// with the result instead makes every thread compile, and the losers
    /// are dropped with their engine ids consumed.
    ///
    /// The wait inside the builder is what makes the reverted shape fail
    /// rather than pass by luck: it holds the first builder until the other
    /// threads arrive, which with the build outside the lock they do. With
    /// the build inside the lock only one thread can be in the builder, so
    /// the wait times out.
    #[test]
    fn a_racing_first_use_builds_a_variant_engine_once() {
        use std::sync::Barrier;
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::time::{Duration, Instant};

        const THREADS: usize = 4;
        let cell = Arc::new(OnceLock::new());
        let builds = Arc::new(AtomicUsize::new(0));
        let start = Arc::new(Barrier::new(THREADS));
        let handles: Vec<_> = (0..THREADS)
            .map(|_| {
                let (cell, builds, start) = (cell.clone(), builds.clone(), start.clone());
                std::thread::spawn(move || {
                    start.wait();
                    let engine = variant_cache(&cell, || {
                        builds.fetch_add(1, Ordering::SeqCst);
                        let deadline = Instant::now() + Duration::from_millis(250);
                        while builds.load(Ordering::SeqCst) < THREADS && Instant::now() < deadline {
                            std::thread::yield_now();
                        }
                        let cfg = crate::flags::Config::default();
                        Engine::new(r"\w+", &cfg, false)
                            .map(Box::new)
                            .map_err(|e| e.message)
                    })
                    .unwrap();
                    engine as *const Engine as usize
                })
            })
            .collect();
        let seen: Vec<usize> = handles.into_iter().map(|h| h.join().unwrap()).collect();
        assert_eq!(
            builds.load(Ordering::SeqCst),
            1,
            "the engine was built twice"
        );
        assert!(
            seen.iter().all(|&p| p == seen[0]),
            "threads saw different engines"
        );
    }

    /// A build that fails is cached too: the second call does not run the
    /// builder again and reports the first call's message, so two racing
    /// first matches cannot answer with two different errors.
    #[test]
    fn a_failed_variant_build_is_cached_with_its_message() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        let cell: OnceLock<Result<Box<Engine>, String>> = OnceLock::new();
        let builds = AtomicUsize::new(0);
        let make = || {
            builds.fetch_add(1, Ordering::SeqCst);
            Err("does not build as a variant engine".to_string())
        };
        for _ in 0..2 {
            let message = variant_cache(&cell, make).err().unwrap();
            assert_eq!(message, "does not build as a variant engine");
        }
        assert_eq!(builds.load(Ordering::SeqCst), 1, "the build was retried");
    }

    /// `scan_ahead` over a haystack of `len` bytes with fake engine calls:
    /// a match of `width` bytes at each of `starts` (a width of 0 makes an
    /// empty match), a probe that says whether one lies inside the span, and
    /// `step` bytes for the advance after an empty match. Returns the result,
    /// the ends of the emitted matches and the probes run.
    #[allow(clippy::type_complexity)]
    fn fake_scan(
        len: usize,
        starts: &[usize],
        width: usize,
        step: usize,
    ) -> ((bool, usize), Vec<usize>, Vec<(usize, usize)>) {
        let probes = std::cell::RefCell::new(Vec::new());
        let mut ends = Vec::new();
        let hay = vec![0u8; len];
        let result = scan_ahead(
            &hay,
            0,
            None,
            usize::MAX,
            None,
            |at, limit| {
                probes.borrow_mut().push((at, limit));
                starts.iter().any(|&s| s >= at && s + width <= limit)
            },
            |at| {
                let s = *starts.iter().find(|&&s| s >= at)?;
                let mut spans = Spans::new();
                spans.push(Some((s, s + width)));
                Some(spans)
            },
            |p| p + step,
            |spans| ends.push(spans[0].unwrap().1),
        );
        (result, ends, probes.into_inner())
    }

    // The first match ends at 1, so the mark is 1 + 64 KiB = 65,537 and the
    // far spans start at 61,441, 57,345, 49,153 and 32,769.
    const MARK: usize = 1 + AHEAD_MAX_BYTES;

    #[test]
    fn a_far_probe_that_hits_covers_the_searches_before_it_and_ends_the_batch() {
        let (result, ends, probes) = fake_scan(200_000, &[0, 5, 65_000], 1, 1);
        assert_eq!(probes, [(MARK - 4096, MARK)]);
        // The search for the third match started before the span and found a
        // match past its start; the scan has progressed past the span.
        assert_eq!(ends, [1, 6, 65_001]);
        assert_eq!(result, (false, 65_001));
    }

    #[test]
    fn a_far_probe_that_misses_doubles_until_a_span_holds_a_match() {
        let (result, ends, probes) = fake_scan(200_000, &[0, 5, 50_000], 1, 1);
        assert_eq!(
            probes,
            [
                (MARK - 4096, MARK),
                (MARK - 8192, MARK),
                (MARK - 16_384, MARK)
            ]
        );
        assert_eq!(ends, [1, 6, 50_001]);
        assert_eq!(result, (false, 50_001));
    }

    #[test]
    fn with_no_far_match_each_search_is_probed_and_a_miss_reports_the_mark() {
        let (result, ends, probes) = fake_scan(200_000, &[0, 5], 1, 1);
        assert_eq!(
            probes,
            [
                (MARK - 4096, MARK),
                (MARK - 8192, MARK),
                (MARK - 16_384, MARK),
                (MARK - 32_768, MARK),
                (1, MARK),
                (6, MARK),
            ]
        );
        assert_eq!(ends, [1, 6]);
        assert_eq!(result, (false, MARK));
    }

    #[test]
    fn a_window_that_ends_before_the_mark_is_not_probed() {
        let (result, ends, probes) = fake_scan(50_000, &[0, 5, 40_000], 1, 1);
        assert!(probes.is_empty());
        assert_eq!(ends, [1, 6, 40_001]);
        assert_eq!(result, (true, 40_001));
    }

    #[test]
    fn a_search_starting_past_the_far_probe_range_is_probed_from_where_it_starts() {
        // An empty match at 0 (the mark is 65,536) and an advance of 65,000:
        // the next search starts after the last far span could begin
        // (61,440), so none runs.
        let (result, ends, probes) = fake_scan(200_000, &[0, 65_100], 0, 65_000);
        assert_eq!(probes, [(65_000, 65_536)]);
        assert_eq!(ends, [0, 65_100]);
        // The next search starts past the mark: no probe, and the mark.
        assert_eq!(result, (false, 65_536));
    }

    #[test]
    fn a_search_starting_past_the_covered_span_reports_where_the_span_starts() {
        // Empty matches at 0 and 61,439 and one inside the far span at 65,000
        // (the span starts at 61,440). The advance after the second one
        // steps 4 bytes over the span's start, so the search that follows
        // starts uncovered; the refill reports the span's start, not the end
        // of the last match (61,439).
        let (result, ends, probes) = fake_scan(200_000, &[0, 61_439, 65_000], 0, 4);
        assert_eq!(probes, [(65_536 - 4096, 65_536)]);
        assert_eq!(ends, [0, 61_439]);
        assert_eq!(result, (false, 65_536 - 4096));
    }

    #[test]
    fn a_search_starting_inside_a_span_that_missed_ends_the_batch_without_a_probe() {
        // Empty matches at 0 and 30,000; every far span misses. The search
        // after the second starts at 33,000, inside the largest span that
        // held no match (it starts at 32,768), so it cannot find a match
        // before the mark and is not probed.
        let (result, ends, probes) = fake_scan(200_000, &[0, 30_000], 0, 3_000);
        assert_eq!(
            probes,
            [
                (65_536 - 4096, 65_536),
                (65_536 - 8192, 65_536),
                (65_536 - 16_384, 65_536),
                (65_536 - 32_768, 65_536),
                (3_000, 65_536),
            ]
        );
        assert_eq!(ends, [0, 30_000]);
        assert_eq!(result, (false, 65_536));
    }

    /// A pattern without capture groups reads its match from the match, not
    /// from the capture scratch, whatever that scratch last held: a bundle
    /// that was never used and one whose last search missed both report no
    /// groups (`Captures::group_len` is 0 without a match), and neither may
    /// send the call down the captures path. The scratch stays untouched
    /// when the path is the right one.
    #[test]
    fn a_pattern_without_groups_never_fills_the_capture_scratch() {
        let plain = Engine::new("a+", &flags::Config::default(), false).expect("compiles");
        plain.with(|search, locs| {
            assert_eq!(locs.len(), 0, "a fresh bundle holds no match");
            let spans = spans_at_text(search, locs, "xaa", 0).expect("matches");
            assert_eq!(&*spans, &[Some((1, 3))]);
            assert_eq!(locs.len(), 0, "a fresh bundle took the captures path");
            assert!(spans_at_text(search, locs, "xxx", 0).is_none());
            let spans = spans_at_text(search, locs, "xaa", 0).expect("matches");
            assert_eq!(&*spans, &[Some((1, 3))]);
            assert_eq!(
                locs.len(),
                0,
                "a bundle after a miss took the captures path"
            );
            let spans = spans_at_bytes(search, locs, b"xaa", 0).expect("matches");
            assert_eq!(&*spans, &[Some((1, 3))]);
            assert_eq!(locs.len(), 0, "the bytes spans took the captures path");
        });
        let anchored = Engine::new("a+", &flags::Config::default(), false).expect("compiles");
        let spans = anchored_spans(&anchored, b"aab", 0).expect("matches");
        assert_eq!(&*spans, &[Some((0, 2))]);
        anchored.with(|_, locs| {
            assert_eq!(locs.len(), 0, "the anchored match took the captures path");
        });

        // A pattern with a group still fills the scratch and reads it.
        let grouped = Engine::new("(a)+", &flags::Config::default(), false).expect("compiles");
        grouped.with(|search, locs| {
            let spans = spans_at_text(search, locs, "xaa", 0).expect("matches");
            assert_eq!(&*spans, &[Some((1, 3)), Some((2, 3))]);
            assert_eq!(locs.len(), 2);
        });
    }
}
