//! The `Match` type returned by the matching methods.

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
    re: Py<Regex>,
    string: Py<PyAny>,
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
            re,
            string,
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
            // surrogate-pass bytes (ADR-0023); `to_str()` alone would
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

// A pyclass must not need more than 16-byte alignment (ADR-0030).
const _: () = assert!(std::mem::align_of::<Match>() <= 16);
