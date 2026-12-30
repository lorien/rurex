//! rurex: Python bindings to the Rust `regex` crate.

use std::cell::RefCell;
use std::collections::{HashMap, VecDeque};
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyString};

mod counters;
mod engine_cache;
mod error;
mod flags;
mod match_;
mod prefilter;
mod regex;
mod regexset;
mod retry;
mod template;
mod utf8;
mod vendor;

use flags::FlagsArg;
use match_::Match;
use regex::{FindIter, Regex, Scanner, substitute};
use regexset::RegexSet;

/// Maximum entries in the module pattern cache, like `re._MAXCACHE`.
const MAX_CACHE: usize = 512;

/// Cache key: the pattern's exact type (its address, see
/// `pattern_type_ptr`), its text bytes and the flags. `re` keys on the
/// exact type, so an exact `str` and a subclass instance are separate
/// entries (and `.pattern` stays the object that was passed).
type CacheKey = (usize, Vec<u8>, i32);

/// The address of the pattern's type, the first cache-key component.
///
/// A raw address is enough: every entry in the shared cache is a `Regex`
/// that holds its pattern object, so the pattern's type is alive exactly
/// as long as any entry keyed by it, and the per-thread slot holds the
/// same `Regex` (or has generation 0, where the key is never compared for
/// a hit). The address is only compared, never dereferenced.
fn pattern_type_ptr(pattern: &Bound<'_, PyAny>) -> usize {
    pattern.get_type().as_ptr() as usize
}

#[derive(Default)]
struct CacheState {
    map: HashMap<CacheKey, Py<Regex>>,
    order: VecDeque<CacheKey>,
}

impl CacheState {
    fn clear(&mut self) {
        self.map.clear();
        self.order.clear();
    }
}

static CACHE: std::sync::LazyLock<Mutex<CacheState>> = std::sync::LazyLock::new(|| {
    Mutex::new(CacheState {
        map: HashMap::new(),
        order: VecDeque::new(),
    })
});

/// Bumped by `purge`, so every thread can drop its own last hit
/// without the cache reaching into another thread's storage.
static CACHE_GENERATION: AtomicU64 = AtomicU64::new(1);

/// One-entry per-thread front for the module cache.
///
/// Module functions (`rurex.findall(pattern, ...)` and friends) are
/// call-dense: the same pattern text is used on every call, and the
/// shared cache charges a lock and a hash each time. Comparing the
/// pattern bytes against the previous hit by slice avoids both. A miss
/// falls through to the shared cache and is then recorded here; `purge`
/// invalidates the entry through the generation counter.
///
/// The slot owns the key buffer for good. A call that misses the slot
/// writes its pattern into that buffer and looks the shared cache up with
/// it, so alternating between two patterns allocates nothing on a hit.
struct LastHit {
    /// 0 while `rx` does not belong to `key`; real generations start at 1.
    generation: u64,
    key: CacheKey,
    rx: Option<Py<Regex>>,
}

impl LastHit {
    /// Write the pattern into the slot's key buffer, reusing its
    /// capacity, and mark `rx` as not belonging to it.
    fn stage(&mut self, type_ptr: usize, flags: i32, text: &[u8]) {
        self.generation = 0;
        self.key.0 = type_ptr;
        self.key.2 = flags;
        self.key.1.clear();
        self.key.1.extend_from_slice(text);
    }
}

fn last_hit() -> &'static std::thread::LocalKey<RefCell<LastHit>> {
    thread_local! {
        static LAST: RefCell<LastHit> = const {
            RefCell::new(LastHit {
                generation: 0,
                key: (0, Vec::new(), 0),
                rx: None,
            })
        };
    }
    &LAST
}

/// Compile (or fetch from the module cache) a pattern for a
/// module-level convenience function. Mirrors CPython's `re._compile`:
/// FIFO eviction at 512 entries, keyed by pattern type, text, and
/// flags.
fn cached_compile(
    py: Python<'_>,
    pattern: &Bound<'_, PyAny>,
    flags: FlagsArg,
) -> PyResult<Py<Regex>> {
    // Like re: an already-compiled pattern is returned as-is (flags
    // are rejected — they cannot be combined with a compiled pattern).
    if let Ok(rx) = pattern.extract::<PyRef<'_, Regex>>() {
        if flags.is_set() {
            return Err(PyValueError::new_err(
                "cannot process flags argument with a compiled pattern",
            ));
        }
        return Ok(rx.into_pyobject(py).expect("infallible").unbind());
    }
    // Borrow the pattern text (zero-copy) before any cache work: the
    // fast path compares it against the thread's last hit by slice, and
    // only a miss pays for a key.
    let text: &[u8] = if let Ok(s) = pattern.cast::<PyString>() {
        s.to_str()
            .map_err(|_| PyTypeError::new_err("invalid str pattern"))?
            .as_bytes()
    } else if let Ok(b) = pattern.cast::<PyBytes>() {
        b.as_bytes()
    } else {
        return Err(PyTypeError::new_err(format!(
            "pattern must be str or bytes, not {}",
            pattern.get_type()
        )));
    };
    // An int outside the C int range never compiles, and its low bits
    // must not find another value's entry: `build` reports it after the
    // checks `re` makes first.
    if !flags.fits {
        return Py::new(py, Regex::build(pattern, flags)?);
    }
    let bits = flags.bits;

    let type_ptr = pattern_type_ptr(pattern);
    let generation = CACHE_GENERATION.load(Ordering::Relaxed);
    let hit = last_hit().with(|slot| {
        let mut slot = slot.borrow_mut();
        if let Some(rx) = &slot.rx
            && slot.generation == generation
            && slot.key.0 == type_ptr
            && slot.key.2 == bits
            && slot.key.1.as_slice() == text
        {
            return Some(rx.clone_ref(py));
        }
        // Stage this pattern in the slot's own key buffer and ask the
        // shared cache with it.
        slot.stage(type_ptr, bits, text);
        let rx = CACHE
            .lock()
            .expect("pattern cache lock")
            .map
            .get(&slot.key)
            .map(|rx| rx.clone_ref(py))?;
        slot.rx = Some(rx.clone_ref(py));
        slot.generation = generation;
        Some(rx)
    });
    if let Some(rx) = hit {
        return Ok(rx);
    }

    let rx = Py::new(py, Regex::build(pattern, flags)?)?;
    let key: CacheKey = (type_ptr, text.to_vec(), bits);
    {
        let mut cache = CACHE.lock().expect("pattern cache lock");
        if cache.map.len() >= MAX_CACHE {
            if let Some(oldest) = cache.order.pop_front() {
                cache.map.remove(&oldest);
            }
        }
        cache.map.insert(key.clone(), rx.clone_ref(py));
        cache.order.push_back(key);
    }
    last_hit().with(|slot| {
        let mut slot = slot.borrow_mut();
        slot.stage(type_ptr, bits, text);
        slot.rx = Some(rx.clone_ref(py));
        slot.generation = generation;
    });
    Ok(rx)
}

/// Escape all regex metacharacters in `pattern` (str or bytes, like
/// `re.escape`).
#[pyfunction]
fn escape<'py>(py: Python<'py>, pattern: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyAny>> {
    if let Ok(s) = pattern.cast::<PyString>() {
        // A `str` with a lone surrogate is escaped through its
        // surrogate-pass bytes and decoded back the same way, so the
        // surrogate survives (a per-character translate, as in `re`).
        let escaped = escape_bytes(&crate::regex::str_surrogatepass(s)?);
        return Ok(crate::regex::decode_surrogatepass(py, &escaped)?.into_any());
    }
    if let Ok(b) = pattern.cast_exact::<PyBytes>() {
        return Ok(PyBytes::new(py, &escape_bytes(b.as_bytes())).into_any());
    }
    // Any other bytes-like object is read as bytes, as `re.escape` does:
    // it runs `str(pattern, "latin1")`, which accepts a contiguous buffer
    // only and reports the same TypeError otherwise.
    let type_name = pattern
        .get_type()
        .name()
        .map_or_else(|_| "?".to_string(), |n| n.to_string());
    let bad = || {
        PyTypeError::new_err(format!(
            "decoding to str: need a bytes-like object, {type_name} found"
        ))
    };
    let view = py
        .import("builtins")?
        .getattr("memoryview")?
        .call1((pattern,))
        .map_err(|err| match err.traceback(py) {
            // An exception from the object's own `__buffer__` propagates.
            Some(_) => err,
            None => bad(),
        })?;
    if !view.getattr("c_contiguous")?.is_truthy()? {
        return Err(bad());
    }
    let bytes = view
        .call_method0("tobytes")
        .map_err(|_| bad())?
        .cast_into::<PyBytes>()
        .map_err(|_| bad())?;
    Ok(PyBytes::new(py, &escape_bytes(bytes.as_bytes())).into_any())
}

/// Prefix a backslash to every regex metacharacter, mirroring
/// CPython's `re.escape` byte-for-byte (the same special-character
/// set; non-metacharacters, including non-ASCII, pass through).
fn escape_bytes(bytes: &[u8]) -> Vec<u8> {
    const SPECIAL: &[u8] = b"()[]{}?*+-|^$\\.&~# \t\n\r\x0b\x0c";
    let mut out = Vec::with_capacity(bytes.len() + 8);
    for &b in bytes {
        if SPECIAL.contains(&b) {
            out.push(b'\\');
        }
        out.push(b);
    }
    out
}

/// Compile a regular expression into a `rurex.Pattern`. An already
/// compiled pattern is returned unchanged, like `re.compile`.
#[pyfunction]
#[pyo3(
    signature = (pattern, flags = FlagsArg::ZERO),
    text_signature = "(pattern, flags=0)"
)]
fn compile(py: Python<'_>, pattern: &Bound<'_, PyAny>, flags: FlagsArg) -> PyResult<Py<Regex>> {
    if let Ok(rx) = pattern.extract::<PyRef<'_, Regex>>() {
        if flags.is_set() {
            return Err(PyValueError::new_err(
                "cannot process flags argument with a compiled pattern",
            ));
        }
        return Ok(rx.into_pyobject(py).expect("infallible").unbind());
    }
    Py::new(py, Regex::build(pattern, flags)?)
}

/// Compile many patterns into a `rurex.RegexSet` that scans for all of
/// them in a single pass (membership only).
#[pyfunction]
#[pyo3(
    signature = (patterns, flags = FlagsArg::ZERO),
    text_signature = "(patterns, flags=0)"
)]
fn compile_set(patterns: &Bound<'_, PyAny>, flags: FlagsArg) -> PyResult<RegexSet> {
    regexset::build(patterns.py(), patterns, flags)
}

/// Clear the module pattern cache (like `re.purge`).
#[pyfunction]
fn purge() {
    CACHE_GENERATION.fetch_add(1, Ordering::Relaxed);
    CACHE.lock().expect("pattern cache lock").clear();
}

#[pyfunction]
#[pyo3(
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn search<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    flags: FlagsArg,
) -> PyResult<Option<Py<Match>>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(match Regex::search_from(&rx, py, string, 0, None)? {
        Some(m) => Some(Py::new(py, m)?),
        None => None,
    })
}

/// `re.prefixmatch` — the Python 3.15 preferred name for `match`.
#[pyfunction]
#[pyo3(
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn prefixmatch<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    flags: FlagsArg,
) -> PyResult<Option<Py<Match>>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(match Regex::match_from(&rx, py, string, 0, None)? {
        Some(m) => Some(Py::new(py, m)?),
        None => None,
    })
}

/// The historic name for `prefixmatch`, soft deprecated in CPython
/// 3.15 but kept for compatibility — exactly like `re`.
#[pyfunction]
#[pyo3(
    name = "match",
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn py_match<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    flags: FlagsArg,
) -> PyResult<Option<Py<Match>>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(match Regex::match_from(&rx, py, string, 0, None)? {
        Some(m) => Some(Py::new(py, m)?),
        None => None,
    })
}

#[pyfunction]
#[pyo3(
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn fullmatch<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    flags: FlagsArg,
) -> PyResult<Option<Py<Match>>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(match Regex::fullmatch_from(&rx, py, string, 0, None)? {
        Some(m) => Some(Py::new(py, m)?),
        None => None,
    })
}

#[pyfunction]
#[pyo3(
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn findall<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    flags: FlagsArg,
) -> PyResult<Bound<'py, PyAny>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(Regex::findall_from(&rx, py, string, 0, None)?.into_any())
}

#[pyfunction]
#[pyo3(
    signature = (pattern, string, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, flags=0)"
)]
fn finditer(
    py: Python<'_>,
    pattern: &Bound<'_, PyAny>,
    string: &Bound<'_, PyAny>,
    flags: FlagsArg,
) -> PyResult<Py<FindIter>> {
    let rx = cached_compile(py, pattern, flags)?;
    let it = Regex::finditer_from(&rx, py, string, 0, None)?;
    Py::new(py, it)
}

#[pyfunction]
#[pyo3(
    signature = (pattern, string, maxsplit = 0, flags = FlagsArg::ZERO),
    text_signature = "(pattern, string, maxsplit=0, flags=0)"
)]
fn split<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    maxsplit: isize,
    flags: FlagsArg,
) -> PyResult<Bound<'py, PyAny>> {
    let rx = cached_compile(py, pattern, flags)?;
    Ok(Regex::split_from(&rx, py, string, maxsplit)?.into_any())
}

#[pyfunction]
#[pyo3(
    signature = (pattern, repl, string, count = 0, flags = FlagsArg::ZERO),
    text_signature = "(pattern, repl, string, count=0, flags=0)"
)]
fn sub<'py>(
    py: Python<'py>,
    pattern: &Bound<'py, PyAny>,
    repl: &Bound<'py, PyAny>,
    string: &Bound<'py, PyAny>,
    count: isize,
    flags: FlagsArg,
) -> PyResult<Bound<'py, PyAny>> {
    let rx = cached_compile(py, pattern, flags)?;
    let (result, _) = substitute(&rx, py, repl, string, count)?;
    Ok(result.into_bound(py))
}

#[pyfunction]
#[pyo3(
    signature = (pattern, repl, string, count = 0, flags = FlagsArg::ZERO),
    text_signature = "(pattern, repl, string, count=0, flags=0)"
)]
fn subn(
    py: Python<'_>,
    pattern: &Bound<'_, PyAny>,
    repl: &Bound<'_, PyAny>,
    string: &Bound<'_, PyAny>,
    count: isize,
    flags: FlagsArg,
) -> PyResult<(Py<PyAny>, usize)> {
    let rx = cached_compile(py, pattern, flags)?;
    substitute(&rx, py, repl, string, count)
}

#[pymodule]
fn rurex(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // Detect the PEP 393 layout now. Detection allocates GC-tracked
    // objects, so a collection inside it can run a finalizer; done lazily
    // on a first call, a finalizer that calls rurex would re-enter it.
    // Later calls only read the cached result.
    utf8::layout(m.py());
    m.add("__version__", env!("CARGO_PKG_VERSION"))?;
    m.add_function(wrap_pyfunction!(escape, m)?)?;
    m.add_function(wrap_pyfunction!(compile, m)?)?;
    m.add_function(wrap_pyfunction!(compile_set, m)?)?;
    m.add_function(wrap_pyfunction!(purge, m)?)?;
    m.add_function(wrap_pyfunction!(search, m)?)?;
    m.add_function(wrap_pyfunction!(prefixmatch, m)?)?;
    m.add_function(wrap_pyfunction!(py_match, m)?)?;
    m.add_function(wrap_pyfunction!(fullmatch, m)?)?;
    m.add_function(wrap_pyfunction!(findall, m)?)?;
    m.add_function(wrap_pyfunction!(finditer, m)?)?;
    m.add_function(wrap_pyfunction!(split, m)?)?;
    m.add_function(wrap_pyfunction!(sub, m)?)?;
    m.add_function(wrap_pyfunction!(subn, m)?)?;
    #[cfg(feature = "counters")]
    m.add_function(wrap_pyfunction!(counters::counters, m)?)?;
    #[cfg(feature = "counters")]
    m.add_function(wrap_pyfunction!(utf8::test_hook::layout_off, m)?)?;
    m.add_class::<Regex>()?;
    m.add_class::<Scanner>()?;
    m.add_class::<RegexSet>()?;
    m.add_class::<Match>()?;
    #[cfg(not(feature = "abi3"))]
    match_::offset_call::install(&m.py().get_type::<Match>())?;
    m.add_class::<FindIter>()?;
    // One class under both names, as in `re` 3.13+; its `__name__` follows
    // the running interpreter's `re` (see `error::pattern_error_type`).
    let pattern_error = error::pattern_error_type(m.py())?;
    m.add("error", &pattern_error)?;
    m.add("PatternError", &pattern_error)?;
    m.add(
        "PossessiveQuantifierWarning",
        m.py().get_type::<error::PossessiveQuantifierWarning>(),
    )?;

    // Flags as a `RegexFlag` IntFlag, mirroring `re` (Python 3.11+):
    // same members, same values, short names as aliases, and the same
    // module-prefixed repr (`str(rurex.I)` is `'rurex.IGNORECASE'`).
    // LOCALE is unsupported. DEBUG is retained only in negative masks.
    let py = m.py();
    let flag_globals = pyo3::types::PyDict::new(py);
    flag_globals.set_item("__name__", "rurex")?;
    flag_globals.set_item("IntFlag", py.import("enum")?.getattr("IntFlag")?)?;
    py.run(
        cr#"class RegexFlag(IntFlag):
    ASCII = 256
    IGNORECASE = 2
    LOCALE = 4
    UNICODE = 32
    MULTILINE = 8
    DOTALL = 16
    VERBOSE = 64
    DEBUG = 128
    NOFLAG = 0

    A = ASCII
    I = IGNORECASE
    L = LOCALE
    M = MULTILINE
    S = DOTALL
    U = UNICODE
    X = VERBOSE

    def __repr__(self):
        module = 'rurex'
        if self._name_ is not None:
            # A composite name ends with its unnamed bits as a decimal
            # integer ('IGNORECASE|1'); re renders those as hex.
            return '|'.join(
                f'{module}.{n}' if not n.isdigit() else hex(int(n))
                for n in self.name.split('|')
            )
        # Pre-3.11 enum machinery: composite values carry no computed
        # name -- decompose into canonical members instead.
        cls = type(self)
        value = self._value_
        names = [
            n for n, m in cls.__members__.items()
            if m._name_ == n and m._value_ and value & m._value_ == m._value_
        ]
        if not names:
            return f'{module}.RegexFlag({value!r})'
        return '|'.join(f'{module}.{n}' for n in names)

    __str__ = __repr__
    "#,
        Some(&flag_globals),
        None,
    )?;
    let flag_cls = flag_globals
        .get_item("RegexFlag")?
        .expect("RegexFlag defined above");
    m.add("RegexFlag", flag_cls.clone())?;
    for name in [
        "A",
        "ASCII",
        "I",
        "IGNORECASE",
        "L",
        "LOCALE",
        "M",
        "MULTILINE",
        "S",
        "DOTALL",
        "U",
        "UNICODE",
        "X",
        "VERBOSE",
        "DEBUG",
        "NOFLAG",
    ] {
        m.add(name, flag_cls.getattr(name)?)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::{FlagsArg, cached_compile, escape_bytes};
    use pyo3::prelude::*;
    use pyo3::types::PyString;
    use std::alloc::{GlobalAlloc, Layout, System};
    use std::cell::Cell;

    /// Counts the allocations the calling thread makes, so a test can
    /// assert that a path allocates nothing. Other test threads run
    /// concurrently and keep their own counts.
    struct CountingAlloc;

    thread_local! {
        static ALLOCS: Cell<usize> = const { Cell::new(0) };
    }

    // SAFETY: every call is forwarded to `System`; the counter is a
    // const-initialised `Cell` with no destructor, so touching it from
    // inside the allocator cannot allocate or recurse.
    unsafe impl GlobalAlloc for CountingAlloc {
        unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
            let _ = ALLOCS.try_with(|n| n.set(n.get() + 1));
            unsafe { System.alloc(layout) }
        }

        unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
            unsafe { System.dealloc(ptr, layout) }
        }

        unsafe fn realloc(&self, ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
            let _ = ALLOCS.try_with(|n| n.set(n.get() + 1));
            unsafe { System.realloc(ptr, layout, new_size) }
        }
    }

    #[global_allocator]
    static COUNTING: CountingAlloc = CountingAlloc;

    fn allocations_in(f: impl FnOnce()) -> usize {
        let before = ALLOCS.with(Cell::get);
        f();
        ALLOCS.with(Cell::get) - before
    }

    #[test]
    fn alternating_module_patterns_do_not_allocate_on_a_cache_hit() {
        Python::attach(|py| {
            let a = PyString::new(py, r"cache_hit_a(\d+)");
            let b = PyString::new(py, r"cache_hit_b(\w+)");
            // The first call compiles and fills the shared cache.
            let zero = FlagsArg::ZERO;
            let first_a = cached_compile(py, a.as_any(), zero).expect("compile a");
            let first_b = cached_compile(py, b.as_any(), zero).expect("compile b");
            let mut hits = Vec::with_capacity(8);
            let allocations = allocations_in(|| {
                for _ in 0..4 {
                    hits.push(cached_compile(py, a.as_any(), zero).expect("hit a"));
                    hits.push(cached_compile(py, b.as_any(), zero).expect("hit b"));
                }
            });
            assert_eq!(allocations, 0);
            assert!(hits.iter().step_by(2).all(|rx| rx.is(&first_a)));
            assert!(hits.iter().skip(1).step_by(2).all(|rx| rx.is(&first_b)));
        });
    }

    #[test]
    fn escapes_metacharacters() {
        assert_eq!(escape_bytes(b"a.b*c"), br"a\.b\*c");
        assert_eq!(escape_bytes(b"plain"), b"plain");
        assert_eq!(escape_bytes(b"(a)"), br"\(a\)");
        // High bytes and non-metacharacters pass through untouched.
        assert_eq!(escape_bytes(b"\xff\xc3\xa9~"), b"\xff\xc3\xa9\\~");
        assert_eq!(escape_bytes(b"a b"), br"a\ b");
    }
}
