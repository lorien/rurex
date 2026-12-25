//! The `Match` type returned by the matching methods.

use std::mem::ManuallyDrop;
use std::sync::Arc;

use pyo3::exceptions::{PyIndexError, PyTypeError};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBytes, PyDict, PyString, PyTuple};

use crate::error;
use crate::regex::Regex;
use crate::template;

/// Group spans of one match, inline for the group counts real
/// patterns have.
///
/// A `Match` costs one Python object per match, so its storage must not
/// add a heap allocation for the usual 0–3 capture groups: with groups
/// a `Vec` per match was the largest remaining cost of `finditer`-heavy
/// workloads (63 ns per match against `re`'s 40). Four slots (group 0
/// plus three capture groups) cover that case in the object itself;
/// larger group counts spill to a `Vec`, which is what every pattern
/// used before. The inline buffer is read through `Deref`, so the
/// consumers of spans do not care which representation is in use.
#[derive(Clone)]
pub(crate) enum Spans {
    Inline {
        buf: [Option<(usize, usize)>; SPANS_INLINE],
        len: u8,
    },
    Heap(Vec<Option<(usize, usize)>>),
}

/// Slots held in the `Match` object itself: group 0 plus three
/// capture groups.
pub(crate) const SPANS_INLINE: usize = 4;

impl Spans {
    pub(crate) fn new() -> Self {
        Spans::Inline {
            buf: [None; SPANS_INLINE],
            len: 0,
        }
    }

    /// A span buffer that will not spill for `n` groups.
    pub(crate) fn with_capacity(n: usize) -> Self {
        if n <= SPANS_INLINE {
            Self::new()
        } else {
            Spans::Heap(Vec::with_capacity(n))
        }
    }

    pub(crate) fn push(&mut self, span: Option<(usize, usize)>) {
        if let Spans::Inline { buf, len } = self
            && (*len as usize) < SPANS_INLINE
        {
            buf[*len as usize] = span;
            *len += 1;
            return;
        }
        let spilled = match self {
            Spans::Heap(v) => {
                v.push(span);
                return;
            }
            Spans::Inline { buf, len } => {
                let mut v: Vec<_> = buf[..*len as usize].to_vec();
                v.push(span);
                v
            }
        };
        *self = Spans::Heap(spilled);
    }

    /// Shift every span by `off` Python units (used when the engine
    /// scanned a window starting at `off`).
    pub(crate) fn shifted(mut self, off: usize) -> Self {
        if off != 0 {
            for span in self.iter_mut() {
                *span = span.map(|(a, b)| (a + off, b + off));
            }
        }
        self
    }

    pub(crate) fn len(&self) -> usize {
        match self {
            Spans::Inline { len, .. } => *len as usize,
            Spans::Heap(v) => v.len(),
        }
    }
}

impl std::ops::Deref for Spans {
    type Target = [Option<(usize, usize)>];

    fn deref(&self) -> &Self::Target {
        match self {
            Spans::Inline { buf, len } => &buf[..*len as usize],
            Spans::Heap(v) => v,
        }
    }
}

impl std::ops::DerefMut for Spans {
    fn deref_mut(&mut self) -> &mut Self::Target {
        match self {
            Spans::Inline { buf, len } => &mut buf[..*len as usize],
            Spans::Heap(v) => v,
        }
    }
}

/// Clamp a span into a haystack of `len` units, the way Python slicing
/// does. A `bytes`-like haystack (bytearray, memoryview, array, ...) is
/// a live buffer: it can be resized between the match and a later
/// `group()` read, and `re` then returns the clamped current contents
/// (CPython's `test_re.test_bug_29444`). For `str` and `bytes` the
/// haystack is immutable, so this is the identity.
fn clamp_span(start: usize, end: usize, len: usize) -> (usize, usize) {
    let end = end.min(len);
    (start.min(end), end)
}

/// The `group` argument of `Match.start`/`end`/`span`.
///
/// `re`'s signature is `start(group=0)`: an omitted argument means group
/// 0, while an explicit `None` is an invalid group (`IndexError`). A
/// plain `Option` cannot tell those apart, so the omitted case is its own
/// value, injected by the `#[pyo3(signature = ...)]` default.
pub(crate) enum GroupArg {
    Omitted,
    Given(Py<PyAny>),
}

impl<'a, 'py> FromPyObject<'a, 'py> for GroupArg {
    type Error = PyErr;

    fn extract(obj: pyo3::Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        Ok(GroupArg::Given(obj.to_owned().unbind()))
    }
}

/// The result of a successful match: spans are pre-converted to Python
/// units (character offsets for `str`, byte offsets for `bytes`), so no
/// conversion work happens after construction.
#[pyclass(name = "Match", module = "rurex", frozen)]
pub struct Match {
    // `ManuallyDrop`: released in `Drop for Match`, without `Py::drop`'s
    // thread-local attach check.
    re: ManuallyDrop<Py<Regex>>,
    string: ManuallyDrop<Py<PyAny>>,
    pos: usize,
    /// The effective `endpos`, fixed when the match is built, as `re`
    /// does: clamped to the haystack length, which is the value when no
    /// `endpos` was given.
    endpos: usize,
    /// Group spans in Python units; index 0 is the whole match.
    spans_py: Spans,
    /// Capture names by group index (index 0 is unnamed), shared with
    /// the Regex and every other Match it produced: cloning is a
    /// refcount bump, not a deep copy. `None` when the pattern has no
    /// named group, which saves both the table and the bump.
    names: Option<Arc<Vec<Option<String>>>>,
    bytes_mode: bool,
}

impl Drop for Match {
    fn drop(&mut self) {
        // A detached thread has no current thread state. The stable
        // ABI has no such query, so the abi3 build skips the check.
        #[cfg(not(feature = "abi3"))]
        debug_assert!(
            !unsafe { pyo3::ffi::compat::PyThreadState_GetUnchecked() }.is_null(),
            "Match dropped while detached from the interpreter"
        );
        // SAFETY: every `Match` is dropped with the thread attached:
        // by `tp_dealloc`, or as an unconverted value in code holding
        // `Python<'_>`. A `Match` must never be built, moved into or
        // dropped inside a detached closure. Each field is taken
        // exactly once, here.
        unsafe {
            let py = Python::assume_attached();
            drop(ManuallyDrop::take(&mut self.re).into_bound(py));
            drop(ManuallyDrop::take(&mut self.string).into_bound(py));
        }
    }
}

impl Match {
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn new(
        re: Py<Regex>,
        string: Py<PyAny>,
        pos: usize,
        endpos: usize,
        spans_py: Spans,
        names: Option<Arc<Vec<Option<String>>>>,
        bytes_mode: bool,
    ) -> Self {
        Match {
            re: ManuallyDrop::new(re),
            string: ManuallyDrop::new(string),
            pos,
            endpos,
            spans_py,
            names,
            bytes_mode,
        }
    }

    /// Resolve a group argument (int or name) to a group index.
    fn resolve(&self, item: &Bound<'_, PyAny>) -> PyResult<usize> {
        if let Ok(n) = item.extract::<i64>() {
            if n < 0 || n as usize >= self.spans_py.len() {
                return Err(PyIndexError::new_err("no such group"));
            }
            Ok(n as usize)
        } else if let Ok(name) = item.extract::<&str>() {
            let Some(names) = self.names.as_deref() else {
                return Err(PyIndexError::new_err("no such group"));
            };
            for (i, n) in names.iter().enumerate() {
                if n.as_deref() == Some(name) {
                    return Ok(i);
                }
            }
            Err(PyIndexError::new_err("no such group"))
        } else {
            // `re` looks a non-int group up in `groupindex`, a dict,
            // but only when the pattern has named groups: then an
            // unhashable argument leaks the lookup's `TypeError`
            // before the missing key becomes `IndexError: no such
            // group`. Without names it is `IndexError` directly.
            let has_names = self
                .names
                .as_deref()
                .is_some_and(|names| names.iter().any(|n| n.is_some()));
            if has_names {
                // A throwaway dict lookup raises CPython's own error,
                // worded by the running interpreter exactly as `re`'s
                // `groupindex` lookup is (3.14 added a prefix).
                PyDict::new(item.py()).get_item(item)?;
            }
            Err(PyIndexError::new_err("no such group"))
        }
    }

    /// The matched text of one group, as a Python object.
    ///
    /// This is on the per-match path of every `finditer`/`count` workload
    /// (`m.group(0)` per match), so it avoids the `str`/`bytes`
    /// `[start:end]` round trip: a `PySlice` object plus `__getitem__`
    /// dispatch cost rurex about 17 ns per match more than the direct
    /// constructors, which was most of the gap to `re` on rebar's
    /// `count-spans` family in text mode. Spans are already in the
    /// text's native units (characters for `str`, bytes for `bytes`),
    /// which is what `PyUnicode_Substring` takes and what indexes a byte
    /// slice. A whole-string span of an exact `str`/`bytes` still returns
    /// the stored object itself, as CPython's own slicing does (and as
    /// `re` does); a subclass haystack gets a plain copy, again like `re`.
    fn group_value<'py>(
        &self,
        py: Python<'py>,
        index: usize,
    ) -> PyResult<Option<Bound<'py, PyAny>>> {
        let Some((start, end)) = self.spans_py[index] else {
            return Ok(None);
        };
        let s = self.string.bind(py);
        if self.bytes_mode {
            // An exact `bytes` haystack is borrowed; any other bytes-like
            // `string` (bytearray, memoryview, array, a `bytes` subclass
            // that may override `__buffer__`) is read through the buffer
            // protocol, copying only the piece. Either way the piece is
            // plain `bytes`, like `re.Match.group`.
            if let Ok(b) = s.cast_exact::<PyBytes>() {
                let data = b.as_bytes();
                let (start, end) = clamp_span(start, end, data.len());
                if start == 0 && end == data.len() {
                    return Ok(Some(b.clone().into_any()));
                }
                return Ok(Some(PyBytes::new(py, &data[start..end]).into_any()));
            }
            return crate::regex::bytes_like_slice(py, s, start, end)
                .map(|piece| Some(piece.into_any()));
        }
        let text = s
            .cast::<PyString>()
            .map_err(|_| PyTypeError::new_err("invalid piece"))?;
        let len = text.code_point_len()?;
        let (start, end) = clamp_span(start, end, len);
        if start == 0 && end == len && s.cast_exact::<PyString>().is_ok() {
            return Ok(Some(text.clone().into_any()));
        }
        // `PyUnicode_Substring` takes character indices, which is what a
        // text-mode span already is, and returns an exact `str` for a
        // subclass haystack. `clamp_span` keeps the indices inside the
        // object, which is what the C function requires.
        let ptr =
            unsafe { pyo3::ffi::PyUnicode_Substring(text.as_ptr(), start as isize, end as isize) };
        if ptr.is_null() {
            return Err(PyErr::fetch(py));
        }
        Ok(Some(unsafe { Bound::from_owned_ptr(py, ptr) }))
    }
}

#[pymethods]
impl Match {
    /// The Regex object that produced this match.
    #[getter]
    fn re(&self, py: Python<'_>) -> Py<Regex> {
        self.re.clone_ref(py)
    }

    /// The text that was scanned (the original Python object).
    #[getter]
    fn string(&self, py: Python<'_>) -> Py<PyAny> {
        self.string.clone_ref(py)
    }

    /// The `pos` value passed to the matching method.
    #[getter]
    fn pos(&self) -> usize {
        self.pos
    }

    /// The `endpos` of the search: the one passed to the matching method
    /// clamped to the text length, or the text length when none was given.
    #[getter]
    fn endpos(&self) -> usize {
        self.endpos
    }

    /// The index of the last group to close, or None.
    #[getter]
    pub(crate) fn lastindex(&self) -> Option<usize> {
        let mut best: Option<usize> = None;
        for (i, span) in self.spans_py.iter().enumerate().skip(1) {
            let Some((_, end)) = span else { continue };
            best = match best {
                None => Some(i),
                Some(b) => {
                    let (_, bend) = self.spans_py[b].unwrap();
                    // Last to close: greatest end; ties to the lower
                    // group number (inner groups close first).
                    if end > &bend || (end == &bend && i < b) {
                        Some(i)
                    } else {
                        Some(b)
                    }
                }
            };
        }
        best
    }

    /// The name of the last group to close, or None.
    #[getter]
    fn lastgroup(&self) -> Option<String> {
        let names = self.names.as_deref()?;
        self.lastindex().and_then(|i| names[i].clone())
    }

    /// Legacy span table: a tuple of `(start, end)` per group, group
    /// 0 first; `(-1, -1)` for groups that did not participate. Kept
    /// for `re` compatibility (`SRE_Match.regs`).
    #[getter]
    fn regs<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyTuple>> {
        PyTuple::new(
            py,
            self.spans_py
                .iter()
                .map(|sp| sp.map_or((-1, -1), |(s, e)| (s as isize, e as isize))),
        )
    }

    /// Return one or more subgroups of the match.
    #[pyo3(signature = (*args))]
    fn group<'py>(
        &self,
        py: Python<'py>,
        args: &Bound<'py, PyTuple>,
    ) -> PyResult<Bound<'py, PyAny>> {
        // `group(0)` per match is the hot shape (`finditer`-heavy
        // workloads), so the single-argument case avoids building a
        // value vector and iterating it.
        match args.len() {
            0 => Ok(self.group_value(py, 0)?.expect("group 0 always matches")),
            1 => {
                let index = self.resolve(&args.get_item(0)?)?;
                Ok(self
                    .group_value(py, index)?
                    .unwrap_or_else(|| py.None().into_bound(py)))
            }
            n => {
                let mut values = Vec::with_capacity(n);
                for arg in args.iter() {
                    let index = self.resolve(&arg)?;
                    values.push(
                        self.group_value(py, index)?
                            .unwrap_or_else(|| py.None().into_bound(py)),
                    );
                }
                Ok(PyTuple::new(py, values)?.into_any())
            }
        }
    }

    fn __getitem__<'py>(
        &self,
        py: Python<'py>,
        item: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let index = self.resolve(item)?;
        Ok(self
            .group_value(py, index)?
            .unwrap_or_else(|| py.None().into_bound(py)))
    }

    /// All capturing groups; unmatched groups default to None.
    #[pyo3(signature = (default = None))]
    fn groups<'py>(
        &self,
        py: Python<'py>,
        default: Option<Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyTuple>> {
        let mut values = Vec::with_capacity(self.spans_py.len() - 1);
        for i in 1..self.spans_py.len() {
            values.push(match self.group_value(py, i)? {
                Some(v) => v,
                None => default.clone().unwrap_or_else(|| py.None().into_bound(py)),
            });
        }
        PyTuple::new(py, values)
    }

    /// A dict of named groups; unmatched groups default to None.
    #[pyo3(signature = (default = None))]
    fn groupdict<'py>(
        &self,
        py: Python<'py>,
        default: Option<Bound<'py, PyAny>>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let dict = PyDict::new(py);
        if let Some(names) = self.names.as_deref() {
            for (i, name) in names.iter().enumerate() {
                if let Some(name) = name {
                    let value = match self.group_value(py, i)? {
                        Some(v) => v,
                        None => default.clone().unwrap_or_else(|| py.None().into_bound(py)),
                    };
                    dict.set_item(name, value)?;
                }
            }
        }
        Ok(dict)
    }

    /// Start offset of a group (-1 if it did not participate).
    #[pyo3(signature = (group = GroupArg::Omitted, /), text_signature = "(group=0, /)")]
    fn start(&self, py: Python<'_>, group: GroupArg) -> PyResult<isize> {
        let index = self.group_arg(py, group)?;
        Ok(self.spans_py[index].map_or(-1, |(s, _)| s as isize))
    }

    /// End offset of a group (-1 if it did not participate).
    #[pyo3(signature = (group = GroupArg::Omitted, /), text_signature = "(group=0, /)")]
    fn end(&self, py: Python<'_>, group: GroupArg) -> PyResult<isize> {
        let index = self.group_arg(py, group)?;
        Ok(self.spans_py[index].map_or(-1, |(_, e)| e as isize))
    }

    /// (start, end) offsets of a group ((-1, -1) if it did not
    /// participate).
    #[pyo3(signature = (group = GroupArg::Omitted, /), text_signature = "(group=0, /)")]
    fn span(&self, py: Python<'_>, group: GroupArg) -> PyResult<(isize, isize)> {
        let index = self.group_arg(py, group)?;
        Ok(self.spans_py[index].map_or((-1, -1), |(s, e)| (s as isize, e as isize)))
    }

    /// Expand an `re`-style template against this match.
    fn expand<'py>(
        &self,
        py: Python<'py>,
        template: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let template_bytes: std::borrow::Cow<'_, [u8]> = if self.bytes_mode {
            if let Ok(b) = template.cast::<PyBytes>() {
                std::borrow::Cow::Borrowed(b.as_bytes())
            } else if template.cast::<PyString>().is_ok() {
                return Err(PyTypeError::new_err(
                    "cannot use a str template on a bytes match",
                ));
            } else {
                // A bytes-like template (bytearray, memoryview, ...) is
                // accepted, as `re` and `sub` do, by copying its buffer.
                std::borrow::Cow::Owned(crate::regex::bytes_like(py, template)?.as_bytes().to_vec())
            }
        } else {
            // A template holding a lone surrogate is read through its
            // surrogate-pass bytes; `to_str` alone would
            // reject it as "invalid template".
            let text = template
                .cast::<PyString>()
                .map_err(|_| PyTypeError::new_err("cannot use a bytes template on a str match"))?;
            crate::regex::str_surrogatepass(text)?
        };
        let template_bytes = template_bytes.as_ref();
        let parsed = self
            .re
            .get()
            .template(template_bytes)
            .map_err(|e| self.template_error(py, e, template, template_bytes))?;
        let mut out = Vec::new();
        for piece in &parsed.template.pieces {
            match piece {
                template::Piece::Lit(range) => out.extend_from_slice(&parsed.bytes[range.clone()]),
                template::Piece::Byte(b) => out.push(*b),
                template::Piece::Char(v) => {
                    if self.bytes_mode {
                        out.push(*v as u8);
                    } else {
                        let mut buf = [0u8; 4];
                        if let Some(ch) = char::from_u32(*v) {
                            out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
                        }
                    }
                }
                template::Piece::Group(index) => {
                    if let Some(value) = self.group_value(py, *index)? {
                        if self.bytes_mode {
                            out.extend_from_slice(
                                value.cast::<PyBytes>().expect("bytes piece").as_bytes(),
                            );
                        } else {
                            let s = value.cast::<PyString>().expect("str piece").clone();
                            // A captured group may hold a lone surrogate;
                            // keep it as its surrogate-pass bytes rather
                            // than failing with "invalid piece".
                            out.extend_from_slice(&crate::regex::str_surrogatepass(&s)?);
                        }
                    }
                }
            }
        }
        Ok(if self.bytes_mode {
            PyBytes::new(py, &out).into_any()
        } else {
            // `decode_surrogatepass`, not `PyString::new`: the result can
            // hold lone surrogates (a captured one, or from the template).
            crate::regex::decode_surrogatepass(py, &out)?.into_any()
        })
    }

    /// Typing subscription (`rurex.Match[str]`), like `re.Match`.
    #[classmethod]
    fn __class_getitem__<'py>(
        cls: &Bound<'py, pyo3::types::PyType>,
        item: &Bound<'py, PyAny>,
    ) -> PyResult<Bound<'py, pyo3::types::PyGenericAlias>> {
        pyo3::types::PyGenericAlias::new(cls.py(), cls.as_any(), item)
    }

    fn __copy__<'a>(slf: PyRef<'a, Self>) -> PyRef<'a, Self> {
        slf
    }

    fn __deepcopy__<'a>(slf: PyRef<'a, Self>, _memo: &Bound<'_, PyAny>) -> PyRef<'a, Self> {
        slf
    }

    fn __repr__<'py>(&self, py: Python<'py>) -> PyResult<String> {
        let (start, end) = self.spans_py[0].unwrap_or((0, 0));
        let piece = self.group_value(py, 0)?;
        let piece_repr = match piece {
            Some(p) => p.repr()?.to_string(),
            None => "None".to_string(),
        };
        Ok(format!(
            "<rurex.Match object; span=({}, {}), match={}>",
            start, end, piece_repr
        ))
    }
}

impl Match {
    /// Resolve a group argument: an omitted one means group 0, while an
    /// explicit `None` is invalid (resolved like any other object).
    fn group_arg(&self, py: Python<'_>, group: GroupArg) -> PyResult<usize> {
        match group {
            GroupArg::Omitted => Ok(0),
            GroupArg::Given(g) => self.resolve(g.bind(py)),
        }
    }

    /// Raise a template error as `rurex.error` (or `IndexError` for the
    /// unknown-group-name case, mirroring CPython), with the template
    /// as `pattern` and char positions for text mode.
    fn template_error(
        &self,
        py: Python<'_>,
        e: template::TplError,
        template_obj: &Bound<'_, PyAny>,
        template_bytes: &[u8],
    ) -> PyErr {
        if e.index_error {
            return PyIndexError::new_err(e.msg);
        }
        let (pos, lineno, colno) = if self.bytes_mode {
            let (l, c) = error::line_col_bytes(template_bytes, e.pos);
            (Some(e.pos), Some(l), Some(c))
        } else {
            // Same mapping as `regex::template_error`: a lone surrogate
            // counts as one character, not three.
            let text = crate::regex::template_text_for_positions(template_bytes);
            let p = error::byte_offset_to_char(&text, e.pos);
            let (l, c) = error::line_col_text(&text, p);
            (Some(p), Some(l), Some(c))
        };
        error::make_error(py, &e.msg, template_obj, pos, lineno, colno)
            .unwrap_or_else(|_| error::PatternError::new_err(e.msg))
    }
}

/// `Match.start()` and `Match.end()` called with no argument, without
/// PyO3's argument handling.
///
/// A lexer loop calls `m.end()` once per token, and PyO3 0.30's generic
/// argument extraction and attach bookkeeping cost more than the rest of
/// that call. PyO3 has no option for a cheaper calling convention, so
/// `install` puts a method descriptor of ours in the place of PyO3's. Ours
/// answers the call without arguments and passes every other call on, as
/// received, to the function PyO3 generated from `#[pymethods]`, which
/// stays the one definition of the arguments, the errors and the docs.
///
/// Not in the `abi3` build: the descriptor's layout is not part of the
/// limited API, so that build keeps PyO3's methods.
#[cfg(not(feature = "abi3"))]
pub(crate) mod offset_call {
    use std::ffi::CStr;
    use std::sync::OnceLock;

    #[cfg(test)]
    use std::sync::atomic::{AtomicBool, Ordering};

    use pyo3::ffi;
    use pyo3::prelude::*;
    use pyo3::types::PyType;

    use super::Match;

    type Function = ffi::PyCFunctionFastWithKeywords;

    /// The functions PyO3 generated, set before ours can be called.
    static PYO3_START: OnceLock<Function> = OnceLock::new();
    static PYO3_END: OnceLock<Function> = OnceLock::new();

    /// Test-only failure point after the descriptor definition is read.
    #[cfg(test)]
    static FAIL_NEXT_REPLACE: AtomicBool = AtomicBool::new(false);

    unsafe extern "C" fn start(
        slf: *mut ffi::PyObject,
        args: *const *mut ffi::PyObject,
        nargs: ffi::Py_ssize_t,
        kwnames: *mut ffi::PyObject,
    ) -> *mut ffi::PyObject {
        // SAFETY: called by the interpreter through the descriptor `install`
        // made, which is what `offset` requires.
        unsafe { offset(&PYO3_START, |(start, _)| start, slf, args, nargs, kwnames) }
    }

    unsafe extern "C" fn end(
        slf: *mut ffi::PyObject,
        args: *const *mut ffi::PyObject,
        nargs: ffi::Py_ssize_t,
        kwnames: *mut ffi::PyObject,
    ) -> *mut ffi::PyObject {
        // SAFETY: as in `start`.
        unsafe { offset(&PYO3_END, |(_, end)| end, slf, args, nargs, kwnames) }
    }

    /// One offset of group 0 when the call has no argument, `pyo3`'s answer
    /// otherwise.
    ///
    /// Nothing here can panic with a `Match` that a matching method built (a
    /// panic would abort, as in any `extern "C"` function), or drop a Python
    /// reference: PyO3 does not know that this thread is attached. The only
    /// error raised here is the `MemoryError` of the result's allocation.
    ///
    /// # Safety
    ///
    /// The arguments are those of a `METH_FASTCALL | METH_KEYWORDS` method
    /// that the interpreter calls on an attached thread, through a method
    /// descriptor of the `Match` type.
    #[inline(always)]
    unsafe fn offset(
        pyo3: &OnceLock<Function>,
        pick: impl FnOnce((usize, usize)) -> usize,
        slf: *mut ffi::PyObject,
        args: *const *mut ffi::PyObject,
        nargs: ffi::Py_ssize_t,
        kwnames: *mut ffi::PyObject,
    ) -> *mut ffi::PyObject {
        if nargs == 0 && kwnames.is_null() {
            // SAFETY: the interpreter calls a method on an attached thread
            // and keeps `slf` alive for the call. The descriptor has checked
            // that `slf` is an instance of its type, `Match`.
            let this = unsafe {
                Borrowed::from_ptr(Python::assume_attached(), slf).cast_unchecked::<Match>()
            };
            debug_assert!(this.is_instance_of::<Match>());
            // `Match` is frozen: no borrow flag, and no lock on a
            // free-threaded build.
            if let Some(&Some(span)) = this.get().spans_py.first() {
                // SAFETY: the thread is attached. A null result carries the
                // `MemoryError` that is this function's own error result.
                return unsafe { ffi::PyLong_FromSsize_t(pick(span) as ffi::Py_ssize_t) };
            }
        }
        let pyo3 = pyo3.get().expect("set by `install`");
        // SAFETY: PyO3's function for the same method and calling convention,
        // given the call unchanged.
        unsafe { pyo3(slf, args, nargs, kwnames) }
    }

    /// Replace the `start` and `end` descriptors of `match_type`, which is
    /// the `Match` type. Only the first call in the process does so, before any
    /// code can use the type.
    pub(crate) fn install(match_type: &Bound<'_, PyType>) -> PyResult<()> {
        replace(match_type, c"start", &PYO3_START, start)?;
        replace(match_type, c"end", &PYO3_END, end)
    }

    fn replace(
        match_type: &Bound<'_, PyType>,
        name: &'static CStr,
        pyo3: &OnceLock<Function>,
        function: Function,
    ) -> PyResult<()> {
        // The type outlives the module. A new import, an import in a
        // sub-interpreter that shares the GIL, or an import after a failed
        // one runs this again on the same type, whose attribute is then ours
        // or what a caller made of it. It stays as it is.
        if pyo3.get().is_some() {
            return Ok(());
        }
        let method = match_type.getattr(name)?;
        assert_eq!(method.get_type_ptr(), &raw mut ffi::PyMethodDescr_Type);
        // SAFETY: the type check above makes this a `PyMethodDescrObject`.
        // Its `d_method` points to the definition the type was built from,
        // which lives as long as the type, and nothing writes to it.
        let def = unsafe { *(*method.as_ptr().cast::<ffi::PyMethodDescrObject>()).d_method };
        assert_eq!(def.ml_flags, ffi::METH_FASTCALL | ffi::METH_KEYWORDS);
        // SAFETY: the flags say which member of the union is set.
        let generated = unsafe { def.ml_meth.PyCFunctionFastWithKeywords };
        #[cfg(test)]
        if FAIL_NEXT_REPLACE.swap(false, Ordering::Relaxed) {
            return Err(pyo3::exceptions::PyMemoryError::new_err(
                "injected descriptor replacement failure",
            ));
        }
        // The descriptor points into the definition, so it is never freed.
        // The name and the doc, with its signature, are PyO3's statics.
        let def = Box::leak(Box::new(ffi::PyMethodDef {
            ml_meth: ffi::PyMethodDefPointer {
                PyCFunctionFastWithKeywords: function,
            },
            ..def
        }));
        // SAFETY: the thread is attached, both pointers are valid, `def`
        // for the life of the process, and `function` has the convention
        // that `ml_flags` states. The result is a new reference or null
        // with an exception set.
        let ours = unsafe {
            Bound::from_owned_ptr_or_err(
                match_type.py(),
                ffi::PyDescr_NewMethod(match_type.as_type_ptr(), def),
            )?
        };
        match_type.setattr(name, ours)?;
        // Record the replacement only after the descriptor is installed:
        // a failure above must leave a retry import able to install it.
        // Import holds the type unexposed until this function finishes, so
        // no call can enter the replacement before the lock is set. If a
        // concurrent import won, the stored pointer is the same function.
        let _ = pyo3.set(generated);
        Ok(())
    }

    #[cfg(test)]
    mod tests {
        use super::*;

        #[pyclass]
        struct TestType;

        #[pymethods]
        impl TestType {
            #[pyo3(signature = (group = 0, /))]
            fn start(&self, group: isize) -> isize {
                group
            }
        }

        #[test]
        fn a_failed_replace_is_retried_on_the_next_import() {
            Python::attach(|py| {
                let ty = py.get_type::<TestType>();
                let before = ty.getattr("start").expect("method");
                let before_ptr = before.as_ptr();
                let pyo3 = OnceLock::new();

                FAIL_NEXT_REPLACE.store(true, Ordering::Relaxed);
                assert!(replace(&ty, c"start", &pyo3, start).is_err());
                assert!(pyo3.get().is_none(), "failed install was recorded");
                let unchanged = ty.getattr("start").expect("method");
                assert_eq!(unchanged.as_ptr(), before_ptr);

                replace(&ty, c"start", &pyo3, start).expect("retry");
                assert!(pyo3.get().is_some());
                let replaced = ty.getattr("start").expect("method");
                assert_ne!(replaced.as_ptr(), before_ptr);
                assert_eq!(replaced.get_type_ptr(), &raw mut ffi::PyMethodDescr_Type);
            });
        }
    }
}

// A pyclass must not need more than 16-byte alignment.
const _: () = assert!(std::mem::align_of::<Match>() <= 16);
