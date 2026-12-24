//! `re`-style replacement templates (used by `sub`, `subn`, `expand`).
//!
//! Mirrors CPython's `re._parser.parse_template` semantics and messages,
//! operating on raw template bytes. Text-mode callers pass the template
//! as UTF-8 bytes; literal ranges only ever split at ASCII boundaries,
//! so converting them back with `from_utf8` is lossless.

use std::collections::{HashMap, VecDeque};
use std::ops::Range;
use std::sync::Arc;

use pyo3::types::{PyAnyMethods, PyString, PyStringMethods};

/// One parsed piece of a template.
#[derive(Debug)]
pub(crate) enum Piece {
    /// Literal bytes, as a range into the original template.
    Lit(Range<usize>),
    /// A literal byte computed from a simple escape (`\n`, `\\`, ...).
    Byte(u8),
    /// A code point from an octal escape: UTF-8 encoded for `str`
    /// templates (like `re`), a raw byte for `bytes` templates.
    Char(u32),
    /// A group reference.
    Group(usize),
}

/// A parsed template.
#[derive(Debug)]
pub(crate) struct Template {
    pub(crate) pieces: Vec<Piece>,
}

impl Template {
    /// The replacement bytes when the template has no group reference,
    /// so every match is replaced by the same text; `None` otherwise.
    pub(crate) fn literal(&self, template_bytes: &[u8], text_mode: bool) -> Option<Vec<u8>> {
        if self.pieces.iter().any(|p| matches!(p, Piece::Group(_))) {
            return None;
        }
        let mut out = Vec::new();
        expand(self, template_bytes, &[], &[], text_mode, false, &mut out);
        Some(out)
    }
}

/// A parsed template with the bytes its literal pieces point into, and
/// the replacement text when it has no group reference (see
/// `Template::literal`). What the cache holds.
#[derive(Debug)]
pub(crate) struct Parsed {
    pub(crate) bytes: Box<[u8]>,
    pub(crate) template: Template,
    pub(crate) literal: Option<Vec<u8>>,
}

/// Templates one pattern keeps parsed. `re` keeps 512 for all patterns
/// together; here every pattern has its own, and the module pattern cache
/// bounds how many patterns module-level calls keep alive.
pub(crate) const MAX_CACHED: usize = 16;

/// The templates one pattern has parsed, oldest first. A template parses
/// against the pattern's group count and names, so the cache belongs to
/// the pattern and is keyed by the template text alone.
#[derive(Default)]
pub(crate) struct Cache {
    entries: VecDeque<Arc<Parsed>>,
}

impl Cache {
    pub(crate) const fn new() -> Self {
        Cache {
            entries: VecDeque::new(),
        }
    }

    /// The parsed form of `bytes`, running `parse` only when it is not
    /// cached. A template that fails to parse is not cached: it fails
    /// again, the same way, on the next call.
    pub(crate) fn get_or_parse(
        &mut self,
        bytes: &[u8],
        text_mode: bool,
        parse: impl FnOnce() -> Result<Template, TplError>,
    ) -> Result<Arc<Parsed>, TplError> {
        if let Some(hit) = self.entries.iter().find(|e| *e.bytes == *bytes) {
            return Ok(Arc::clone(hit));
        }
        let template = parse()?;
        let literal = template.literal(bytes, text_mode);
        let parsed = Arc::new(Parsed {
            bytes: bytes.into(),
            template,
            literal,
        });
        if self.entries.len() == MAX_CACHED {
            self.entries.pop_front();
        }
        self.entries.push_back(Arc::clone(&parsed));
        Ok(parsed)
    }
}

/// A template error. `index_error` marks the `unknown group name` case,
/// which CPython raises as `IndexError` rather than `re.error`.
#[derive(Debug)]
pub(crate) struct TplError {
    pub msg: String,
    /// Byte position in the template (callers convert to char positions
    /// for text mode).
    pub pos: usize,
    pub index_error: bool,
}

impl TplError {
    fn error(msg: String, pos: usize) -> Self {
        TplError {
            msg,
            pos,
            index_error: false,
        }
    }
}

fn is_octal(b: u8) -> bool {
    b.is_ascii_digit() && b <= b'7'
}

/// `name.isidentifier()` as the running interpreter defines it for str
/// templates.
fn valid_text_name(name: &str) -> bool {
    pyo3::Python::attach(|py| crate::flags::is_identifier(py, name))
}

/// CPython's `repr()` of a str template's group name, decoded with
/// surrogate-pass UTF-8 so a lone surrogate shows as `\ud800` like `re`.
fn text_name_display(bytes: &[u8]) -> String {
    pyo3::Python::attach(|py| {
        let name = crate::regex::decode_surrogatepass(py, bytes)
            .unwrap_or_else(|_| PyString::new(py, &String::from_utf8_lossy(bytes)));
        name.repr()
            .map(|r| r.to_string_lossy().into_owned())
            .unwrap_or_else(|_| format!("'{name}'"))
    })
}

/// A bytes template's group name shown as escaped bytes, like `re`.
fn bytes_name_display(bytes: &[u8]) -> String {
    let mut body = String::with_capacity(bytes.len());
    for &b in bytes {
        match b {
            b'\\' => body.push_str("\\\\"),
            b'\t' => body.push_str("\\t"),
            b'\n' => body.push_str("\\n"),
            b'\r' => body.push_str("\\r"),
            0x20..=0x7e => body.push(b as char),
            _ => body.push_str(&format!("\\x{b:02x}")),
        }
    }
    if body.contains('\'') && !body.contains('"') {
        format!("\"{body}\"")
    } else {
        format!("'{}'", body.replace('\'', "\\'"))
    }
}

/// Parse a template against a pattern's group count and name map.
pub(crate) fn parse(
    template: &[u8],
    ngroups: usize,
    names: &HashMap<&str, usize>,
    bytes_mode: bool,
) -> Result<Template, TplError> {
    let mut pieces = Vec::new();
    let mut lit_start = 0usize;
    let flush = |pieces: &mut Vec<Piece>, upto: usize, lit_start: usize| {
        if upto > lit_start {
            pieces.push(Piece::Lit(lit_start..upto));
        }
    };
    // `pos` is the position CPython reports for the reference.
    let group = |pieces: &mut Vec<Piece>, index: usize, pos: usize| -> Result<(), TplError> {
        if index > ngroups {
            return Err(TplError::error(
                format!("invalid group reference {index}"),
                pos,
            ));
        }
        pieces.push(Piece::Group(index));
        Ok(())
    };

    let mut i = 0usize;
    while i < template.len() {
        if template[i] != b'\\' {
            i += 1;
            continue;
        }
        // A lone trailing backslash is a literal backslash.
        if i + 1 >= template.len() {
            flush(&mut pieces, i, lit_start);
            pieces.push(Piece::Byte(b'\\'));
            return Ok(Template { pieces });
        }
        let c = template[i + 1];
        let escape_pos = i;
        match c {
            b'g' => {
                if i + 2 >= template.len() || template[i + 2] != b'<' {
                    return Err(TplError::error("missing <".to_string(), escape_pos + 2));
                }
                if i + 3 >= template.len() {
                    return Err(TplError::error("missing group name".to_string(), i + 3));
                }
                let Some(rel) = template[i + 3..].iter().position(|&b| b == b'>') else {
                    return Err(TplError::error(
                        "missing >, unterminated name".to_string(),
                        i + 3,
                    ));
                };
                let content = &template[i + 3..i + 3 + rel];
                if content.is_empty() {
                    return Err(TplError::error("missing group name".to_string(), i + 3));
                }
                let after = i + 3 + rel + 1;
                if !content.is_empty() && content.iter().all(u8::is_ascii_digit) {
                    let index: usize = std::str::from_utf8(content)
                        .ok()
                        .and_then(|s| s.parse().ok())
                        .unwrap_or(usize::MAX);
                    if index >= 100 {
                        // CPython positions \g<...> reference errors
                        // at the first character inside '<'.
                        return Err(TplError::error(
                            format!("invalid group reference {index}"),
                            i + 3,
                        ));
                    }
                    flush(&mut pieces, i, lit_start);
                    group(&mut pieces, index, i + 3)?;
                } else {
                    let valid = if bytes_mode {
                        content.is_ascii()
                            && content
                                .first()
                                .is_some_and(|b| b.is_ascii_alphabetic() || *b == b'_')
                            && content
                                .iter()
                                .all(|b| b.is_ascii_alphanumeric() || *b == b'_')
                    } else {
                        std::str::from_utf8(content)
                            .ok()
                            .is_some_and(valid_text_name)
                    };
                    if !valid {
                        let shown = if bytes_mode {
                            bytes_name_display(content)
                        } else {
                            text_name_display(content)
                        };
                        return Err(TplError::error(
                            format!("bad character in group name {shown}"),
                            i + 3,
                        ));
                    }
                    let name = String::from_utf8_lossy(content).into_owned();
                    match names.get(name.as_str()) {
                        Some(&index) => {
                            flush(&mut pieces, i, lit_start);
                            group(&mut pieces, index, i + 3)?;
                        }
                        None => {
                            return Err(TplError {
                                msg: format!("unknown group name '{name}'"),
                                pos: i + 3,
                                index_error: true,
                            });
                        }
                    }
                }
                lit_start = after;
                i = after;
            }
            b'0' => {
                // Octal escape: \0 plus up to two more octal digits.
                let mut value: u32 = 0;
                let mut j = i + 1;
                while j < template.len() && is_octal(template[j]) && j < i + 4 {
                    value = value * 8 + (template[j] - b'0') as u32;
                    j += 1;
                }
                if value > 0o377 {
                    let lit = String::from_utf8_lossy(&template[i + 1..j]).into_owned();
                    return Err(TplError::error(
                        format!("octal escape value \\{lit} outside of range 0-0o377"),
                        escape_pos,
                    ));
                }
                flush(&mut pieces, i, lit_start);
                pieces.push(Piece::Char(value));
                lit_start = j;
                i = j;
            }
            b'1'..=b'9' => {
                let mut digits_end = i + 2;
                if digits_end < template.len() && template[digits_end].is_ascii_digit() {
                    digits_end += 1;
                    // Three-digit octal escape, e.g. \141 == 'a'.
                    if is_octal(c)
                        && is_octal(template[digits_end - 1])
                        && digits_end < template.len()
                        && is_octal(template[digits_end])
                    {
                        let value = u32::from(c - b'0') * 64
                            + u32::from(template[digits_end - 1] - b'0') * 8
                            + u32::from(template[digits_end] - b'0');
                        if value > 0o377 {
                            let lit =
                                String::from_utf8_lossy(&template[i + 1..=digits_end]).into_owned();
                            return Err(TplError::error(
                                format!("octal escape value \\{lit} outside of range 0-0o377"),
                                escape_pos,
                            ));
                        }
                        flush(&mut pieces, i, lit_start);
                        pieces.push(Piece::Char(value));
                        lit_start = digits_end + 1;
                        i = digits_end + 1;
                        continue;
                    }
                }
                let digits = std::str::from_utf8(&template[i + 1..digits_end]).unwrap_or("");
                let index: usize = digits.parse().unwrap_or(usize::MAX);
                flush(&mut pieces, i, lit_start);
                group(&mut pieces, index, escape_pos + 1)?;
                lit_start = digits_end;
                i = digits_end;
            }
            b'a' | b'b' | b'f' | b'n' | b'r' | b't' | b'v' | b'\\' => {
                let byte = match c {
                    b'a' => 0x07,
                    b'b' => 0x08,
                    b'f' => 0x0c,
                    b'n' => b'\n',
                    b'r' => b'\r',
                    b't' => b'\t',
                    b'v' => 0x0b,
                    _ => b'\\',
                };
                flush(&mut pieces, i, lit_start);
                pieces.push(Piece::Byte(byte));
                lit_start = i + 2;
                i += 2;
            }
            c if c.is_ascii_alphabetic() => {
                return Err(TplError::error(
                    format!("bad escape \\{}", c as char),
                    escape_pos,
                ));
            }
            _ => {
                // Unknown non-letter escape: literal backslash + char.
                i += 2;
            }
        }
    }
    flush(&mut pieces, template.len(), lit_start);
    Ok(Template { pieces })
}

/// Expand a parsed template against match spans (byte units) over
/// `haystack`, appending to `out`.
///
/// `restore` is set when `haystack` holds surrogate stand-ins: group
/// text copied from it is restored (see `utf8::push_restored`), the
/// template's own text never is.
pub(crate) fn expand(
    template: &Template,
    template_bytes: &[u8],
    spans: &[Option<(usize, usize)>],
    haystack: &[u8],
    text_mode: bool,
    restore: bool,
    out: &mut Vec<u8>,
) {
    for piece in &template.pieces {
        match piece {
            Piece::Lit(range) => out.extend_from_slice(&template_bytes[range.clone()]),
            Piece::Byte(b) => out.push(*b),
            Piece::Char(v) => {
                if text_mode {
                    let mut buf = [0u8; 4];
                    if let Some(ch) = char::from_u32(*v) {
                        out.extend_from_slice(ch.encode_utf8(&mut buf).as_bytes());
                    }
                } else {
                    out.push(*v as u8);
                }
            }
            Piece::Group(index) => {
                if let Some((start, end)) = spans.get(*index).copied().flatten() {
                    if restore {
                        crate::utf8::push_restored(out, &haystack[start..end]);
                    } else {
                        out.extend_from_slice(&haystack[start..end]);
                    }
                }
            }
        }
    }
}

/// Build a name-to-index map from an index-to-name vector.
pub(crate) fn names_map(names: &[Option<String>]) -> HashMap<&str, usize> {
    names
        .iter()
        .enumerate()
        .filter_map(|(i, n)| n.as_deref().map(|n| (n, i)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse_str(t: &str, ngroups: usize) -> Result<Template, TplError> {
        parse(t.as_bytes(), ngroups, &HashMap::new(), false)
    }

    fn cached(cache: &mut Cache, t: &str, parses: &mut usize) -> Result<Arc<Parsed>, TplError> {
        cache.get_or_parse(t.as_bytes(), true, || {
            *parses += 1;
            parse_str(t, 1)
        })
    }

    #[test]
    fn a_cached_template_is_not_parsed_again() {
        let mut cache = Cache::new();
        let mut parses = 0;
        let first = cached(&mut cache, r"\1-x", &mut parses).unwrap();
        let again = cached(&mut cache, r"\1-x", &mut parses).unwrap();
        assert_eq!(parses, 1);
        assert!(Arc::ptr_eq(&first, &again));
        let other = cached(&mut cache, r"\1-y", &mut parses).unwrap();
        assert_eq!(parses, 2);
        assert!(!Arc::ptr_eq(&first, &other));
    }

    #[test]
    fn the_cache_keeps_the_literal_replacement() {
        let mut cache = Cache::new();
        let mut parses = 0;
        let plain = cached(&mut cache, r"a\n", &mut parses).unwrap();
        assert_eq!(plain.literal.as_deref(), Some(b"a\n".as_slice()));
        let grouped = cached(&mut cache, r"\1", &mut parses).unwrap();
        assert!(grouped.literal.is_none());
    }

    #[test]
    fn the_cache_is_bounded_and_drops_the_oldest_first() {
        let mut cache = Cache::new();
        let mut parses = 0;
        for i in 0..MAX_CACHED + 5 {
            cached(&mut cache, &format!("t{i}"), &mut parses).unwrap();
        }
        assert_eq!(cache.entries.len(), MAX_CACHED);
        let before = parses;
        cached(&mut cache, &format!("t{}", MAX_CACHED + 4), &mut parses).unwrap();
        assert_eq!(parses, before, "the newest entry is still cached");
        cached(&mut cache, "t0", &mut parses).unwrap();
        assert_eq!(parses, before + 1, "the oldest entry was dropped");
    }

    #[test]
    fn a_template_that_fails_to_parse_is_not_cached() {
        let mut cache = Cache::new();
        let mut parses = 0;
        for _ in 0..2 {
            let err = cached(&mut cache, r"\2", &mut parses).unwrap_err();
            assert_eq!(err.msg, "invalid group reference 2");
        }
        assert_eq!(parses, 2);
        assert!(cache.entries.is_empty());
    }

    #[test]
    fn plain_literal() {
        let t = parse_str("hello", 0).unwrap();
        assert_eq!(t.pieces.len(), 1);
    }

    #[test]
    fn group_refs() {
        let t = parse_str(r"\1 and \g<2>", 2).unwrap();
        assert_eq!(t.pieces.len(), 3);
        assert!(matches!(t.pieces[0], Piece::Group(1)));
        assert!(matches!(t.pieces[2], Piece::Group(2)));
    }

    #[test]
    fn invalid_references() {
        assert_eq!(
            parse_str(r"\2", 1).unwrap_err().msg,
            "invalid group reference 2"
        );
        assert_eq!(
            parse_str(r"\10", 2).unwrap_err().msg,
            "invalid group reference 10"
        );
        assert_eq!(
            parse_str(r"\g<100>", 0).unwrap_err().msg,
            "invalid group reference 100"
        );
        // CPython positions a \g<...> reference at the first character
        // inside '<', and a plain \N one at the digit.
        assert_eq!(parse_str(r"\g<2>", 1).unwrap_err().pos, 3);
        assert_eq!(parse_str(r"x\g<2>", 1).unwrap_err().pos, 4);
        assert_eq!(parse_str(r"\2", 1).unwrap_err().pos, 1);
    }

    #[test]
    fn bad_escapes() {
        assert_eq!(parse_str(r"\q", 0).unwrap_err().msg, r"bad escape \q");
        assert!(!parse_str(r"\q", 0).unwrap_err().index_error);
        // Non-letter escapes stay literal.
        assert!(parse_str(r"\.", 0).is_ok());
    }

    #[test]
    fn known_escapes_and_octal() {
        let t = parse_str(r"\n\t\141\0", 0).unwrap();
        assert_eq!(t.pieces.len(), 4);
    }

    #[test]
    fn literal_only_without_group_refs() {
        let lit = |t: &str, ngroups, text_mode| {
            parse_str(t, ngroups)
                .unwrap()
                .literal(t.as_bytes(), text_mode)
        };
        assert_eq!(lit(r"a\n\\\141", 0, true), Some(b"a\n\\a".to_vec()));
        assert_eq!(lit(r"\377", 0, true), Some("\u{ff}".as_bytes().to_vec()));
        assert_eq!(lit(r"\377", 0, false), Some(vec![0xff]));
        assert_eq!(lit(r"a\1", 1, true), None);
    }

    #[test]
    fn unterminated_name() {
        assert_eq!(
            parse_str(r"\g<1", 1).unwrap_err().msg,
            "missing >, unterminated name"
        );
        assert_eq!(parse_str(r"\g", 1).unwrap_err().msg, "missing <");
        // No name at all, with or without the closing '>'.
        assert_eq!(parse_str(r"\g<", 1).unwrap_err().msg, "missing group name");
        assert_eq!(parse_str(r"\g<>", 1).unwrap_err().msg, "missing group name");
    }

    #[test]
    fn unknown_group_name_is_index_error() {
        let names = HashMap::from([("x", 1usize)]);
        let err = parse(b"\\g<y>", 1, &names, true).unwrap_err();
        assert!(err.index_error);
        assert_eq!(err.msg, "unknown group name 'y'");
    }

    #[test]
    fn malformed_names_are_pattern_errors() {
        for (tpl, msg, pos) in [
            (r"\g<1a>", "bad character in group name '1a'", 3),
            (r"\g<-1>", "bad character in group name '-1'", 3),
            (r"\g<1.5>", "bad character in group name '1.5'", 3),
            (r"\g< 1>", "bad character in group name ' 1'", 3),
            (r"\g<+1>", "bad character in group name '+1'", 3),
            (r"\g<1 >", "bad character in group name '1 '", 3),
            (r"\g<a-b>", "bad character in group name 'a-b'", 3),
            (r"\g<0x1>", "bad character in group name '0x1'", 3),
        ] {
            let err = parse_str(tpl, 1).unwrap_err();
            assert_eq!(
                (err.msg.as_str(), err.pos, err.index_error),
                (msg, pos, false),
                "{tpl}"
            );
        }
        // Raw bytes that are not ASCII show as escaped bytes.
        let err = parse(b"\\g<\xc3\xa9>", 0, &HashMap::new(), true).unwrap_err();
        assert_eq!(err.msg, r"bad character in group name '\xc3\xa9'");
        // A valid identifier that is not a pattern name stays an IndexError.
        let err = parse(b"\\g<x>", 0, &HashMap::new(), true).unwrap_err();
        assert!(err.index_error);
    }

    #[test]
    fn expansion_pieces() {
        let names = HashMap::from([("x", 1usize)]);
        let t = parse(b"a\\g<x>b\\1", 1, &names, true).unwrap();
        let spans = vec![Some((0, 4)), Some((1, 3))];
        let hay = b"wxyzw";
        let mut out = Vec::new();
        expand(&t, b"a\\g<x>b\\1", &spans, hay, true, false, &mut out);
        assert_eq!(out, b"axybxy");
    }

    #[test]
    fn expansion_restores_group_text_only() {
        // `a<U+F0000>b` holds a stand-in for U+D800; the template's own
        // U+F0000 must stay.
        let hay = "a\u{F0000}b";
        let tpl = "\u{F0000}\\1";
        let t = parse(tpl.as_bytes(), 1, &HashMap::new(), false).unwrap();
        let spans = vec![Some((0, hay.len())), Some((0, hay.len()))];
        let mut out = Vec::new();
        expand(
            &t,
            tpl.as_bytes(),
            &spans,
            hay.as_bytes(),
            true,
            true,
            &mut out,
        );
        let want = [
            "\u{F0000}a".as_bytes(),
            b"\xED\xA0\x80", // the restored surrogate
            b"b",
        ]
        .concat();
        assert_eq!(out, want);
    }
}
