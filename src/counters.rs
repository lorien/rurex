//! Work counters for the test suite.
//!
//! With the `counters` feature, rurex counts its own work on the calling
//! thread and `rurex._counters()` reads and resets the counts, so tests
//! assert how much work a call did instead of timing it. Without the
//! feature `add` is an empty inline function, `_counters` does not
//! exist, and release wheels carry none of this.

/// What is counted. The regex crate does not report the bytes an engine
/// call reads, so the counters describe rurex's own structure: which
/// engine ran and how many characters rurex walked or transcoded.
#[derive(Clone, Copy)]
pub(crate) enum Counter {
    /// Characters walked to map `pos`/`endpos` or spans to byte offsets,
    /// including units counted over a warm string's UCS data.
    Walked,
    /// Characters (UCS code units) transcoded to UTF-8.
    Transcoded,
    /// Calls into the start-anchored engine (`match`, scanner `match`).
    Anchored,
    /// Calls into the single-step capture helpers: `search`, `fullmatch`,
    /// `finditer` and scanner steps, and the per-match steps of `split`
    /// and a callable `sub`.
    Searched,
    /// Bytes copied out of a bytes-like haystack (bytearray, memoryview,
    /// array, ...): by `Match` reads, and whole when a call or an iterator
    /// takes a snapshot instead of reading in place.
    Copied,
    /// Search-state bundles built (a cold lazy DFA and capture scratch).
    Caches,
    /// Scans that ran with the GIL released.
    Detached,
    /// Stand-in-block scans of a UCS-4 haystack: zero for a
    /// haystack without a lone surrogate, one when one is present.
    Scanned,
    /// Times a pull of a `finditer` iterator or a scanner found it in use
    /// by another thread and waited for it.
    Waited,
}

#[cfg(feature = "counters")]
mod on {
    use std::cell::Cell;

    use pyo3::prelude::*;
    use pyo3::types::PyDict;

    use super::Counter;

    thread_local! {
        static COUNTS: Cell<[u64; 9]> = const { Cell::new([0; 9]) };
    }

    #[inline]
    pub(crate) fn add(counter: Counter, n: usize) {
        COUNTS.with(|counts| {
            let mut all = counts.get();
            all[counter as usize] += n as u64;
            counts.set(all);
        });
    }

    /// The calling thread's counts since the last call, then reset.
    #[pyfunction]
    #[pyo3(name = "_counters")]
    pub(crate) fn counters<'py>(py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let all = COUNTS.with(Cell::take);
        let out = PyDict::new(py);
        out.set_item("walked", all[Counter::Walked as usize])?;
        out.set_item("transcoded", all[Counter::Transcoded as usize])?;
        out.set_item("anchored", all[Counter::Anchored as usize])?;
        out.set_item("searched", all[Counter::Searched as usize])?;
        out.set_item("copied", all[Counter::Copied as usize])?;
        out.set_item("caches", all[Counter::Caches as usize])?;
        out.set_item("detached", all[Counter::Detached as usize])?;
        out.set_item("scanned", all[Counter::Scanned as usize])?;
        out.set_item("waited", all[Counter::Waited as usize])?;
        Ok(out)
    }
}

#[cfg(feature = "counters")]
pub(crate) use on::{add, counters};

#[cfg(not(feature = "counters"))]
#[inline(always)]
pub(crate) fn add(_counter: Counter, _n: usize) {}
