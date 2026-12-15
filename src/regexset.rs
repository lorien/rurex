//! The `RegexSet` type: single-pass multi-pattern membership matching.

use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyList, PyString};

use crate::engine_cache::Engine;
use crate::error;
use crate::flags;
use crate::regex::{
    Hay, extract_hay, maybe_detach, scan_repeats, validate_pattern, warn_possessive,
};

enum SetInner {
    Text(Box<regex::RegexSet>),
    Bytes(Box<regex::bytes::RegexSet>),
}

/// A set of patterns matched against text in a single pass; reports
/// membership only (no offsets or captures). Construct via
/// `rurex.compile_set`.
#[pyclass(name = "RegexSet", module = "rurex", frozen)]
pub struct RegexSet {
    inner: SetInner,
    bytes_mode: bool,
    /// See `Regex::stand_in`: true when every pattern permits mapping a
    /// lone surrogate instead of raising.
    stand_in: bool,
}

/// Shared build path for `rurex.compile_set`.
pub(crate) fn build(py: Python<'_>, patterns: &Bound<'_, PyAny>, flags: u32) -> PyResult<RegexSet> {
    // Collect patterns from any iterable, enforcing one mode (the
    // first item's type decides).
    let mut items: Vec<Bound<'_, PyAny>> = Vec::new();
    let mut texts: Vec<String> = Vec::new();
    let mut mode: Option<bool> = None;
    let iter = patterns
        .try_iter()
        .map_err(|_| PyTypeError::new_err("patterns must be an iterable of str or bytes"))?;
    for item in iter {
        let item = item?;
        let is_str = item.cast::<PyString>().is_ok();
        let is_bytes = !is_str && item.cast::<PyBytes>().is_ok();
        if !is_str && !is_bytes {
            return Err(PyTypeError::new_err(format!(
                "patterns must be str or bytes, not {}",
                item.get_type()
            )));
        }
        match (mode, is_bytes) {
            (Some(true), false) | (Some(false), true) => {
                return Err(PyTypeError::new_err(
                    "patterns must be all str or all bytes",
                ));
            }
            _ => mode = Some(is_bytes),
        }
        let text: String = if is_bytes {
            let bytes = item
                .cast::<PyBytes>()
                .expect("checked above")
                .as_bytes()
                .to_vec();
            match String::from_utf8(bytes) {
                Ok(s) => s,
                Err(_) => {
                    return Err(error::make_error(
                        py,
                        "pattern is not valid UTF-8",
                        &item,
                        None,
                        None,
                        None,
                    )?);
                }
            }
        } else {
            item.cast::<PyString>()
                .expect("checked above")
                .to_str()
                .map_err(|_| PyTypeError::new_err("invalid str pattern"))?
                .to_string()
        };
        texts.push(text);
        items.push(item);
    }
    let bytes_mode = mode.unwrap_or(false);

    // A dangling final backslash is CPython's first error, and the set's
    // patterns are checked as written (the engine never sees a trailing
    // backslash inside a VERBOSE comment).
    for (item, text) in items.iter().zip(&texts) {
        if let Some(at) = crate::regex::dangling_escape_pos(item, bytes_mode)? {
            let (l, c) = if bytes_mode {
                error::line_col_bytes(text.as_bytes(), at)
            } else {
                error::line_col_text(text, at)
            };
            return Err(error::make_error(
                py,
                "bad escape (end of pattern)",
                item,
                Some(at),
                Some(l),
                Some(c),
            )?);
        }
    }

    let cfg = flags::translate(flags, bytes_mode).map_err(PyValueError::new_err)?;

    // The same scan as `Regex::build` runs: a stacked quantifier is
    // `multiple repeat`, and each possessive modifier warns once the set
    // compiled. A set does not rewrite leading inline flags, so the scan
    // reads each pattern as written and its positions need no mapping. A
    // stacked quantifier is held back with its pattern's index, because an
    // earlier pattern that the engine rejects is the first invalid one
    // (`rejected`).
    let mut possessive = Vec::new();
    let mut stacked: Option<(usize, PyErr)> = None;
    for (n, (item, text)) in items.iter().zip(&texts).enumerate() {
        match scan_repeats(
            py,
            item,
            (text, text),
            (flags & flags::VERBOSE != 0, bytes_mode),
            &flags::Shifts::default(),
        ) {
            Ok(found) => possessive.push((n, found)),
            Err(e) => {
                stacked = Some((n, e));
                break;
            }
        }
    }

    // The engine sees the patterns as `str` patterns are rewritten for it
    // (ADR-0038, ADR-0039). A rejected set is explained from the text as
    // written, which keeps positions (`rejected`).
    let rewritten: Vec<Option<String>> = texts
        .iter()
        .map(|text| {
            if bytes_mode {
                None
            } else {
                flags::engine_text(text, &cfg)
            }
        })
        .collect();
    let refs: Vec<&str> = texts
        .iter()
        .zip(&rewritten)
        .map(|(text, engine)| engine.as_deref().unwrap_or(text))
        .collect();
    // The error for a set the engine rejected. The first pattern that is
    // invalid for a reason other than size gets the error `re` would give
    // it: a stacked quantifier its `multiple repeat`, and a pattern the
    // engine cannot compile on its own the positional error from its text
    // as written (`validate_pattern`). A pattern that is too big alone is
    // passed over, so a later syntax error is not hidden behind it.
    // Otherwise, when every failure is size, or each pattern compiles
    // alone, the error carries the engine's message and names no pattern:
    // none is at fault alone.
    let rejected = |why: &regex::Error| -> PyResult<PyErr> {
        for (n, ((item, text), engine_text)) in items.iter().zip(&texts).zip(&refs).enumerate() {
            if let Some((at, e)) = &stacked
                && *at == n
            {
                return Ok(e.clone_ref(py));
            }
            if let Err(e) = Engine::new(engine_text, &cfg, bytes_mode) {
                if !e.size_limit {
                    validate_pattern(py, item, text, &cfg, bytes_mode)?;
                    break;
                }
            }
        }
        let no_pattern = py.None().into_bound(py);
        error::make_error(py, &why.to_string(), &no_pattern, None, None, None)
    };
    let inner = if bytes_mode {
        let built = regex::bytes::RegexSetBuilder::new(&refs)
            .case_insensitive(cfg.case_insensitive)
            .multi_line(cfg.multi_line)
            .dot_matches_new_line(cfg.dot_matches_new_line)
            .ignore_whitespace(cfg.ignore_whitespace)
            .unicode(cfg.unicode)
            .build();
        let set = match built {
            Ok(set) => set,
            Err(e) => {
                return Err(rejected(&e)?);
            }
        };
        SetInner::Bytes(Box::new(set))
    } else {
        let built = regex::RegexSetBuilder::new(&refs)
            .case_insensitive(cfg.case_insensitive)
            .multi_line(cfg.multi_line)
            .dot_matches_new_line(cfg.dot_matches_new_line)
            .ignore_whitespace(cfg.ignore_whitespace)
            .unicode(cfg.unicode)
            .build();
        let set = match built {
            Ok(set) => set,
            Err(e) => {
                return Err(rejected(&e)?);
            }
        };
        SetInner::Text(Box::new(set))
    };
    // The engine accepted every pattern, so the stacked quantifier, which
    // it reads as nested repetition, is the first invalid one.
    if let Some((_, e)) = stacked {
        return Err(e);
    }
    let stand_in = !bytes_mode
        && texts
            .iter()
            .all(|text| crate::utf8::pattern_allows_stand_in(text));
    for (index, found) in &possessive {
        warn_possessive(py, found, Some(*index))?;
    }
    Ok(RegexSet {
        inner,
        bytes_mode,
        stand_in,
    })
}

#[pymethods]
impl RegexSet {
    /// True if any pattern in the set matches `text`.
    fn is_match(&self, py: Python<'_>, text: &Bound<'_, PyAny>) -> PyResult<bool> {
        // The haystack is validated first (type and mode errors are the
        // same as for a non-empty set), but an empty set matches
        // nothing, so it is answered before the haystack is read: a
        // stand-in collision would otherwise raise while transcoding for
        // a set with nothing to match.
        let mut keep = extract_hay(self.bytes_mode, text)?;
        if self.is_empty() {
            return Ok(false);
        }
        let detach = keep.detachable();
        match keep.hay(self.stand_in)? {
            Hay::Text(s, _, _) => match &self.inner {
                SetInner::Text(set) => Ok(maybe_detach(py, detach, s.len(), || set.is_match(s))),
                SetInner::Bytes(_) => unreachable!(),
            },
            Hay::Bytes(b) => match &self.inner {
                SetInner::Bytes(set) => Ok(maybe_detach(py, detach, b.len(), || set.is_match(b))),
                SetInner::Text(_) => unreachable!(),
            },
        }
    }

    /// One boolean per pattern, in pattern order.
    fn matches<'py>(
        &self,
        py: Python<'py>,
        text: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyList>> {
        let mut keep = extract_hay(self.bytes_mode, text)?;
        if self.is_empty() {
            return Ok(PyList::empty(py));
        }
        let detach = keep.detachable();
        let flags_vec: Vec<bool> = match keep.hay(self.stand_in)? {
            Hay::Text(s, _, _) => match &self.inner {
                SetInner::Text(set) => {
                    let found = maybe_detach(py, detach, s.len(), || set.matches(s));
                    (0..found.len()).map(|i| found.matched(i)).collect()
                }
                SetInner::Bytes(_) => unreachable!(),
            },
            Hay::Bytes(b) => match &self.inner {
                SetInner::Bytes(set) => {
                    let found = maybe_detach(py, detach, b.len(), || set.matches(b));
                    (0..found.len()).map(|i| found.matched(i)).collect()
                }
                SetInner::Text(_) => unreachable!(),
            },
        };
        PyList::new(py, flags_vec)
    }
}

impl RegexSet {
    /// True when the set holds no pattern: it can never match.
    fn is_empty(&self) -> bool {
        match &self.inner {
            SetInner::Text(set) => set.is_empty(),
            SetInner::Bytes(set) => set.is_empty(),
        }
    }
}

// A pyclass must not need more than 16-byte alignment (ADR-0030).
const _: () = assert!(std::mem::align_of::<RegexSet>() <= 16);
