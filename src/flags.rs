//! Flag constants and their translation to engine builder options.
//!
//! Flag bits are value-compatible with the stdlib `re` module, so users
//! can pass `re.IGNORECASE` (and friends) directly to `rurex.compile`.
//! Negative masks retain unused bits. LOCALE is always unsupported.

use std::borrow::Cow;

use pyo3::exceptions::{PyOverflowError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyString;

/// Case-insensitive matching (`re.IGNORECASE`).
pub const IGNORECASE: i32 = 2;
/// `^`/`$` match at line boundaries (`re.MULTILINE`).
pub const MULTILINE: i32 = 8;
/// `.` matches newlines (`re.DOTALL`).
pub const DOTALL: i32 = 16;
/// Unicode matching (`re.UNICODE`): no-op for `str`, error for `bytes`.
pub const UNICODE: i32 = 32;
/// Whitespace and `#` comments ignored in the pattern (`re.VERBOSE`).
pub const VERBOSE: i32 = 64;
/// ASCII-only classes and case folding (`re.ASCII`).
pub const ASCII: i32 = 256;

/// Engine configuration derived from flag bits.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Config {
    pub case_insensitive: bool,
    pub multi_line: bool,
    pub dot_matches_new_line: bool,
    pub ignore_whitespace: bool,
    pub unicode: bool,
    /// The value reported from `Regex.flags`, mirroring CPython's
    /// `fix_flags` (UNICODE is forced on for str patterns without ASCII).
    pub stored_flags: i32,
}

/// A `flags` argument: any Python int, as `re` takes it.
///
/// `re` reads the pattern type rules off the int's bits and converts it
/// to a C int last, in `_sre.compile`. `bits` holds the low 32 bits (two's
/// complement); `fits` is false for an int outside the C int range, which
/// [`translate_arg`] reports after the pattern type rules.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FlagsArg {
    pub bits: i32,
    pub fits: bool,
}

impl FlagsArg {
    /// The default, `flags=0`.
    pub const ZERO: FlagsArg = FlagsArg {
        bits: 0,
        fits: true,
    };

    /// Whether the int is non-zero (an out-of-range int always is).
    pub fn is_set(self) -> bool {
        self.bits != 0 || !self.fits
    }
}

impl<'a, 'py> FromPyObject<'a, 'py> for FlagsArg {
    type Error = PyErr;

    fn extract(obj: pyo3::Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        match obj.extract::<i32>() {
            Ok(bits) => Ok(FlagsArg { bits, fits: true }),
            Err(err) if err.is_instance_of::<PyOverflowError>(obj.py()) => {
                let low = obj.bitand(0xFFFF_FFFFu32)?.extract::<u32>()?;
                Ok(FlagsArg {
                    bits: low as i32,
                    fits: false,
                })
            }
            Err(err) => Err(err),
        }
    }
}

/// [`translate`] for a `flags` argument, in `re`'s order: the pattern
/// type rules, then the C int range, then the bits only rurex refuses.
/// The range error is CPython's own `OverflowError`.
pub fn translate_arg(flags: FlagsArg, bytes_mode: bool) -> PyResult<Config> {
    if !flags.fits {
        check_mode(flags.bits, bytes_mode).map_err(PyValueError::new_err)?;
        return Err(PyOverflowError::new_err(
            "Python int too large to convert to C int",
        ));
    }
    translate(flags.bits, bytes_mode).map_err(PyValueError::new_err)
}

/// Translate flag bits into an engine [`Config`].
///
/// `bytes_mode` selects the pattern type (`bytes` versus `str`).
/// Returns a `ValueError`-bound message on unsupported or contradictory
/// flags; the messages match CPython's where CPython has them.
///
/// `flags` is signed like `re`'s C int. A negative value is a
/// two's-complement bit pattern: it goes through the pattern type rules
/// only, so its `TEMPLATE`, `DEBUG` and unknown high bits are accepted,
/// as in `re`.
pub fn translate(flags: i32, bytes_mode: bool) -> Result<Config, String> {
    check_mode(flags, bytes_mode)?;
    if bytes_mode && flags & 4 != 0 {
        return Err("LOCALE is not supported by the rurex engine".to_string());
    }
    // Negative masks preserve unused bits without enabling template
    // semantics or debug output.
    if flags >= 0 {
        for (bit, name) in [(1, "TEMPLATE"), (128, "DEBUG")] {
            if flags & bit != 0 {
                return Err(format!("unsupported flag: {name}"));
            }
        }
        let unknown = flags & !(IGNORECASE | MULTILINE | DOTALL | UNICODE | VERBOSE | ASCII);
        if unknown != 0 {
            return Err(format!("unknown flag bits: 0x{unknown:x}"));
        }
    }

    // Bytes patterns use the engine's non-Unicode mode so `\w` and
    // friends are ASCII-only single bytes, exactly like `re`; `(?u:...)`
    // groups in the pattern can still opt regions back into UTF-8-aware
    // matching.
    let unicode = !bytes_mode && flags & ASCII == 0;
    Ok(Config {
        case_insensitive: flags & IGNORECASE != 0,
        multi_line: flags & MULTILINE != 0,
        dot_matches_new_line: flags & DOTALL != 0,
        ignore_whitespace: flags & VERBOSE != 0,
        unicode,
        stored_flags: if unicode { flags | UNICODE } else { flags },
    })
}

/// The pattern type rules of CPython's `fix_flags`, which `re` applies
/// before anything else looks at the flags.
fn check_mode(flags: i32, bytes_mode: bool) -> Result<(), String> {
    if bytes_mode {
        if flags & UNICODE != 0 {
            return Err("cannot use UNICODE flag with a bytes pattern".to_string());
        }
        // `re` refuses LOCALE on bytes only together with ASCII; rurex
        // refuses it alone too, in `translate`, after the C int range.
        if flags & (ASCII | 4) == (ASCII | 4) {
            return Err("LOCALE is not supported by the rurex engine".to_string());
        }
    } else {
        if flags & 4 != 0 {
            return Err("cannot use LOCALE flag with a str pattern".to_string());
        }
        if flags & (ASCII | UNICODE) == (ASCII | UNICODE) {
            return Err("ASCII and UNICODE flags are incompatible".to_string());
        }
    }
    Ok(())
}

/// Scan pattern text (skipping escapes and character classes) and:
///
/// - fold leading global inline groups `(?imsxa)` into extra flag
///   bits (CPython reports them via `Pattern.flags`) — the engine
///   handles `imsx` natively; a global `(?a)` is stripped and turned
///   into the `ASCII` bit, which the builder cannot see as text;
/// - rewrite scoped `(?a:...)` groups to the engine's `(?-u:...)`
///   (same shape, non-capturing, ASCII semantics inside).
///
/// Offsets move where this strips text (leading global groups, and
/// verbose whitespace and comments while no atom has started) and where
/// `(?a:` becomes the longer `(?-u:`. The third value records those
/// moves. An offset in the result goes through [`original_offset`] before
/// an error or a warning reports it. The `Err` offset, of a global flag
/// group that does not lead, is already one in `text`.
pub fn inline_adjust(text: &str, verbose_arg: bool) -> Result<(String, i32, Shifts), usize> {
    let b = text.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(b.len());
    let mut shifts = Shifts::new();
    let mut extra: i32 = 0;
    let mut leading = true;
    let mut i = 0usize;

    const FLAG_CHARS: &[u8] = b"aimsxuUL-";

    // In verbose mode, leading whitespace and `#` comments are
    // transparent for the "flags at the start" rule (CPython: both
    // `(?x) a` and ` (?x) a` under VERBOSE compile).
    let verbose_now = |extra: i32| verbose_arg || extra & VERBOSE != 0;

    while i < b.len() {
        let c = b[i];
        if leading && verbose_now(extra) && (is_verbose_space(c) || c == b'#') {
            let start = i;
            if c == b'#' {
                while i < b.len() && b[i] != b'\n' {
                    i += 1;
                }
            }
            i += 1;
            shifts.add(out.len(), (i.min(b.len()) - start) as isize);
            continue;
        }
        if c == b'\\' {
            leading = false;
            out.push(c);
            if i + 1 < b.len() {
                out.push(b[i + 1]);
                i += 1;
            }
            i += 1;
            continue;
        }
        if c == b'[' {
            leading = false;
            let start = i;
            i += 1;
            if i < b.len() && b[i] == b'^' {
                i += 1;
            }
            if i < b.len() && b[i] == b']' {
                i += 1;
            }
            while i < b.len() && b[i] != b']' {
                if b[i] == b'\\' {
                    i += 1;
                }
                i += 1;
            }
            i = (i + 1).min(b.len());
            out.extend_from_slice(&b[start..i]);
            continue;
        }
        if c == b'(' && i + 1 < b.len() && b[i + 1] == b'?' {
            // Try to parse `(?flags)` or `(?flags:` with flags from
            // FLAG_CHARS only; anything else is copied verbatim.
            let mut j = i + 2;
            while j < b.len() && FLAG_CHARS.contains(&b[j]) {
                j += 1;
            }
            if j > i + 2 && j < b.len() && (b[j] == b')' || b[j] == b':') {
                let flags = &b[i + 2..j];
                let scoped = b[j] == b':';
                let all_global = flags
                    .iter()
                    .all(|f| matches!(f, b'a' | b'i' | b'm' | b's' | b'x' | b'u' | b'L'));
                if !scoped && all_global && !leading {
                    // CPython 3.11+: global flags must lead the pattern.
                    return Err(i);
                }
                if !scoped
                    && leading
                    && flags
                        .iter()
                        .all(|f| matches!(f, b'a' | b'i' | b'm' | b's' | b'x'))
                {
                    // Leading global group: fold into flags, strip.
                    for &f in flags {
                        extra |= match f {
                            b'a' => ASCII,
                            b'i' => IGNORECASE,
                            b'm' => MULTILINE,
                            b's' => DOTALL,
                            b'x' => VERBOSE,
                            _ => 0,
                        };
                    }
                    shifts.add(out.len(), (j + 1 - i) as isize);
                    i = j + 1;
                    continue;
                }
                if scoped && flags.len() == 1 && flags[0] == b'a' {
                    // `(?a:` -> `(?-u:`: one byte longer.
                    out.extend_from_slice(b"(?-u:");
                    shifts.add(out.len(), -1);
                    i = j + 1;
                    continue;
                }
            }
            leading = false;
            out.push(c);
            i += 1;
            continue;
        }
        // Any other character, a bare `(` included, starts an atom or a
        // group, so a global flag group after it is not at the start.
        leading = false;
        out.push(c);
        i += 1;
    }
    Ok((
        String::from_utf8(out).unwrap_or_else(|_| text.to_string()),
        extra,
        shifts,
    ))
}

/// How a rewrite moved offsets: at each recorded offset of its output, the
/// text before it was shorter (or longer) than its input by the recorded
/// amount. `inline_adjust` records the text it strips and the `(?a:` it
/// lengthens; `spell_as_re` records each member it spells as a longer
/// escape and each byte it adds to a `{`.
#[derive(Default)]
pub struct Shifts(Vec<(usize, isize)>);

impl Shifts {
    fn new() -> Self {
        Self::default()
    }

    /// Record that the output at `at` lacks `delta` bytes of the original
    /// (a negative `delta`: has one too many).
    fn add(&mut self, at: usize, delta: isize) {
        match self.0.last_mut() {
            Some((last, total)) if *last == at => *total += delta,
            _ => self.0.push((at, delta)),
        }
    }
}

/// The offset in the input of a rewrite (`inline_adjust` or `spell_as_re`)
/// of the byte at `at` in its output, given the [`Shifts`] that rewrite
/// returned.
pub fn original_offset(shifts: &Shifts, at: usize) -> usize {
    let moved: isize = shifts
        .0
        .iter()
        .take_while(|&&(from, _)| from <= at)
        .map(|&(_, delta)| delta)
        .sum();
    at.wrapping_add_signed(moved)
}

/// Whether `c` is whitespace under `VERBOSE`: the ASCII set `re` ignores,
/// including the vertical tab that `u8::is_ascii_whitespace` leaves out.
fn is_verbose_space(c: u8) -> bool {
    c.is_ascii_whitespace() || c == 0x0B
}

/// The engine's `\s` is Unicode `White_Space`. In a Unicode `str`
/// pattern `re` defines `\s` as `str.isspace()`, which adds the
/// information separators U+001C-U+001F.
const SEPARATORS: &str = "\\x1C-\\x1F";

/// The engine's non-Unicode mode, which `ASCII` selects, reads a class
/// as bytes and refuses a pattern that could match invalid UTF-8. In
/// `re`, `ASCII` limits only `\w`, `\d`, `\s`, `\b` and case folding;
/// every other construct keeps its Unicode meaning. These are the
/// ASCII classes that the rewrite spells out where a negation or a
/// non-ASCII member needs Unicode matching.
const ASCII_WORD: &str = "0-9A-Z_a-z";
const ASCII_DIGIT: &str = "0-9";
const ASCII_SPACE: &str = "\\x09-\\x0D\\x20";
/// An island of Unicode matching inside a non-Unicode region: Unicode on,
/// and case folding off because the rewrite folds ASCII letters itself.
const ISLAND: &str = "(?u-i:";

/// The settings that vary through a pattern: Unicode matching, verbose
/// mode and case folding. A scoped flag group overrides them until its
/// closing parenthesis.
#[derive(Clone, Copy)]
struct Mode {
    unicode: bool,
    verbose: bool,
    icase: bool,
}

/// The text the engine compiles for a validated pattern. Returns `None`
/// when it is the pattern as written.
///
/// [`spell_as_re`] first spells what the engine would read differently from
/// `re` (verbose class members and braces), in a `str` and in a `bytes`
/// pattern. A `str` pattern then gets the rewrite of [`rewrite_str`], which
/// a `bytes` pattern, with no Unicode to match, never gets.
///
/// The result is for the engine only. The scans read the text before the
/// rewrite. The validator parses the output of its first step,
/// [`spell_as_re`], and maps the offsets back; the step for a `str`
/// pattern moves offsets and records none of them.
pub fn engine_text(text: &str, cfg: &Config, bytes_mode: bool) -> Option<String> {
    let spelled = spell_as_re(text, cfg, bytes_mode).map(|(spelled, _)| spelled);
    if bytes_mode {
        return spelled;
    }
    rewrite_str(spelled.as_deref().unwrap_or(text), cfg).or(spelled)
}

/// Spell what `re` reads as text and the engine does not, so that the
/// engine reads it as `re` does:
///
/// - Where `VERBOSE` is on, every unescaped whitespace character and `#`
///   that is a class member becomes an escape: `\x20`, and `\u00A0` for the
///   Unicode whitespace that the engine skips too (a `bytes` pattern gets
///   the ASCII ones). A range endpoint is a member like any other (`[ -#]`).
///   The text outside a class keeps the engine's verbose rules.
/// - A `{` that starts no counted quantifier ([`counted_end`]) is escaped:
///   the engine reads `{ 2}` as repetition and rejects a lone `{`. A missing
///   minimum is written out (`{,3}` as `{0,3}`, `{,}` as `{0,}`), which
///   the engine needs. The braces of an engine escape are part of it
///   ([`escape_end`]).
///
/// A class that the engine reads differently from `re` for another reason
/// (`engine_reads_differently`) is left as written, with everything the
/// engine reads inside it, so the scan resumes where the engine's class
/// ends (`engine_class_end`). Returns `None` when nothing was spelled,
/// otherwise the text and the offsets it moved ([`original_offset`] maps
/// an offset in it back).
pub fn spell_as_re(text: &str, cfg: &Config, bytes_mode: bool) -> Option<(String, Shifts)> {
    let b = text.as_bytes();
    let mut out: Vec<u8> = Vec::new();
    let mut shifts = Shifts::new();
    // Where the part of `text` not yet in `out` starts.
    let mut copied = 0usize;
    for construct in constructs(text, cfg) {
        match construct {
            Construct::Class(span, class, verbose) => {
                if verbose && !class.engine_differs {
                    out.extend_from_slice(&b[copied..span.start]);
                    copied = span.end;
                    spell_members(text, span, bytes_mode, &mut out, &mut shifts);
                }
            }
            Construct::Brace(at) => {
                if counted_end(b, at).is_none() {
                    out.extend_from_slice(&b[copied..at]);
                    out.push(b'\\');
                    copied = at;
                    shifts.add(out.len(), -1);
                } else if b[at + 1] == b',' {
                    out.extend_from_slice(&b[copied..=at]);
                    out.push(b'0');
                    copied = at + 1;
                    shifts.add(out.len(), -1);
                }
            }
        }
    }
    // Only ASCII bytes were inserted, and the copied slices keep their
    // order, so the output is valid UTF-8.
    (!shifts.0.is_empty()).then(|| {
        out.extend_from_slice(&b[copied..]);
        (
            String::from_utf8(out).expect("ASCII edits keep UTF-8"),
            shifts,
        )
    })
}

/// What [`constructs`] finds in a pattern.
enum Construct {
    /// A class: the span the engine reads, its scan as `re` reads it, and
    /// whether `VERBOSE` is on there. The span of a class that the engine
    /// reads differently from `re` is the engine's (`engine_class_end`).
    Class(std::ops::Range<usize>, Class, bool),
    /// The offset of a `{` that is no part of a class or of an engine escape
    /// ([`escape_end`]).
    Brace(usize),
}

/// The classes and braces of `text` outside comments, in order.
fn constructs<'a>(text: &'a str, cfg: &Config) -> impl Iterator<Item = Construct> + 'a {
    let b = text.as_bytes();
    let mut cur = Mode {
        unicode: cfg.unicode,
        verbose: cfg.ignore_whitespace,
        icase: cfg.case_insensitive,
    };
    let mut stack: Vec<Mode> = Vec::new();
    let mut i = 0usize;
    std::iter::from_fn(move || {
        while i < b.len() {
            match b[i] {
                b'\\' => i = escape_end(text, i, cur.verbose),
                b'#' if cur.verbose => {
                    i = b[i..]
                        .iter()
                        .position(|&c| c == b'\n')
                        .map_or(b.len(), |n| i + n);
                }
                b'[' => {
                    let start = i;
                    let class = parse_class(text, start, false);
                    i = if class.engine_differs {
                        engine_class_end(text, start, cur.verbose)
                    } else {
                        class.end
                    };
                    return Some(Construct::Class(start..i, class, cur.verbose));
                }
                b'{' => {
                    i += 1;
                    return Some(Construct::Brace(i - 1));
                }
                b'(' => i = open_group(b, i, &mut cur, &mut stack),
                b')' => {
                    if let Some(outer) = stack.pop() {
                        cur = outer;
                    }
                    i += 1;
                }
                _ => i += 1,
            }
        }
        None
    })
}

/// An endpoint of a range as `re` reads it.
pub(crate) struct RangeEnd {
    /// The token `re` quotes: a character, or a backslash and the
    /// character it escapes. A non-ASCII byte of a `bytes` pattern is
    /// quoted as `\xhh`.
    pub token: String,
    /// The length of the token before that quoting, in characters.
    pub len: usize,
    /// The offset after the whole endpoint, hex digits included. `bad_range`
    /// gives it in the pattern.
    pub end: usize,
    /// The code point, or `None` for `\d` and the other class escapes.
    value: Option<u32>,
}

/// Read the endpoint at `span` of a range. `None` for an escape that `re`
/// rejects. For a `bytes` pattern `text` holds one character per byte.
fn range_end(text: &str, span: (usize, usize), bytes_mode: bool) -> Option<RangeEnd> {
    let item = &text[span.0..span.1];
    let value = if item == "\\b" {
        Some(0x08)
    } else if bytes_mode && (item.starts_with("\\u") || item.starts_with("\\U")) {
        return None;
    } else {
        match atom(text, span)? {
            // `re` rejects an escape past the last code point, and takes a
            // surrogate.
            Atom::Value(value) if value > u32::from(char::MAX) => return None,
            Atom::Value(value) => Some(value),
            Atom::Class(_) => None,
        }
    };
    let token: String = item
        .chars()
        .take(if item.starts_with('\\') { 2 } else { 1 })
        .collect();
    let len = token.chars().count();
    let token = match value {
        Some(byte) if bytes_mode && !token.is_ascii() => format!("\\x{byte:02x}"),
        _ => token,
    };
    Some(RangeEnd {
        token,
        len,
        end: span.1,
        value,
    })
}

/// The first range that `re` calls bad in the class that holds `at`, the
/// offset of the engine's error: an endpoint is a class escape, or the two
/// are in reverse order. The engine can stop at a later range, or at one
/// that `re` accepts. `None` when `re`'s reading of the class has no bad
/// range, or has an escape that `re` rejects first.
pub(crate) fn bad_range(
    text: &str,
    cfg: &Config,
    bytes_mode: bool,
    at: usize,
) -> Option<[RangeEnd; 2]> {
    let span = constructs(text, cfg).find_map(|construct| match construct {
        Construct::Class(span, ..) => span.contains(&at).then_some(span),
        Construct::Brace(_) => None,
    })?;
    // `re` reads a `bytes` pattern byte by byte, so its class is scanned
    // with one character for each byte.
    let rest: Cow<str> = if bytes_mode {
        let bytes = &text.as_bytes()[span.start..];
        Cow::Owned(bytes.iter().map(|&b| char::from(b)).collect())
    } else {
        Cow::Borrowed(&text[span.start..])
    };
    for item in &parse_class(&rest, 0, false).items {
        // `re` reads the items in order, so an escape it rejects ends the
        // search. That also covers `\x{41}`, which `parse_class` splits.
        let lo = range_end(&rest, item.lo, bytes_mode)?;
        let Some(hi_span) = item.hi else {
            continue;
        };
        let mut hi = range_end(&rest, hi_span, bytes_mode)?;
        let in_order = matches!((lo.value, hi.value), (Some(a), Some(b)) if a <= b);
        if !in_order {
            let len = if bytes_mode {
                rest[..hi.end].chars().count()
            } else {
                hi.end
            };
            hi.end = span.start + len;
            return Some([lo, hi]);
        }
    }
    None
}

/// Append the class `text[class]` to `out`, each of its whitespace and `#`
/// members spelled as an escape, and record how each move shifts offsets.
fn spell_members(
    text: &str,
    class: std::ops::Range<usize>,
    bytes_mode: bool,
    out: &mut Vec<u8>,
    shifts: &mut Shifts,
) {
    let mut at = class.start;
    while at < class.end {
        let c = text[at..].chars().next().expect("on a character boundary");
        let member = (c == '#' || c.is_whitespace()) && (c.is_ascii() || !bytes_mode);
        if c == '\\' {
            let len = item_len(text, at);
            out.extend_from_slice(&text.as_bytes()[at..at + len]);
            at += len;
        } else if member {
            let escape = if c.is_ascii() {
                format!("\\x{:02X}", c as u32)
            } else {
                format!("\\u{:04X}", c as u32)
            };
            out.extend_from_slice(escape.as_bytes());
            shifts.add(out.len(), c.len_utf8() as isize - escape.len() as isize);
            at += c.len_utf8();
        } else {
            let mut buf = [0u8; 4];
            out.extend_from_slice(c.encode_utf8(&mut buf).as_bytes());
            at += c.len_utf8();
        }
    }
}

/// Rewrite a validated `str` pattern, which `spell_as_re` has already
/// spelled, into the text the engine compiles.
///
/// - Where Unicode matching is on, `\s` and `\S` include and exclude
///   U+001C-U+001F as `re` does: `\s` becomes `[\s\x1C-\x1F]` and `\S`
///   becomes `[^\s\x1C-\x1F]`. Both are one class item, so the same text
///   is right outside a class and as an item inside one (the engine
///   nests classes).
/// - Where it is off (the `ASCII` flag, `(?a:`), the construct the engine
///   would refuse as able to match invalid UTF-8 becomes a Unicode
///   island, `(?u-i:...)`: `\S`, `\W`, `\D`, `.`, and every class that is
///   negated, holds `\S`, `\W`, `\D`, or has a member above U+007F. The
///   island spells `\w`, `\d` and `\s` as ASCII sets and, under
///   `IGNORECASE`, adds the other case of every ASCII letter in the
///   class, so folding stays ASCII-only. `\xHH` above 0x7F outside a class
///   becomes `\u00HH`, a character rather than a byte. Everything else
///   stays in the non-Unicode mode.
///
/// `cfg` carries the pattern-wide settings; scoped flag groups (`(?u:`,
/// `(?-u:`, `(?x:`, `(?i:`) override them until their closing
/// parenthesis. `inline_adjust` writes a `(?-u:` for each `(?a:`, and the
/// scan cannot tell it from one the user wrote. Escapes, class
/// bodies and verbose comments are skipped as in `inline_adjust`. A
/// class that `re` would reject, because a class escape is a range
/// endpoint (`[\s-a]`) or because it holds an escape this pass does not
/// know (`[\p{L}]`), is left alone: the rewritten form could compile
/// where the original must fail. So is a class that the engine reads
/// differently from `re` (it nests `[` and reads `&&`, `--`, `~~` as set
/// operators), together with everything the engine reads inside it. Such
/// a class, which `spell_as_re` left as written, is scanned as
/// the engine reads it under `VERBOSE` (whitespace and comments skipped),
/// so it gets the text it got before verbose members were spelled.
/// Returns `None` when nothing was rewritten.
fn rewrite_str(text: &str, cfg: &Config) -> Option<String> {
    let b = text.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(b.len() + 16);
    let mut rewrote = false;
    // The mode in effect, and the enclosing groups' modes.
    let mut cur = Mode {
        unicode: cfg.unicode,
        verbose: cfg.ignore_whitespace,
        icase: cfg.case_insensitive,
    };
    let mut stack: Vec<Mode> = Vec::new();
    let mut i = 0usize;

    while i < b.len() {
        match b[i] {
            b'\\' => {
                if cur.unicode {
                    if let Some(&s @ (b's' | b'S')) = b.get(i + 1) {
                        push_separator_class(&mut out, s == b'S');
                        rewrote = true;
                        i += 2;
                        continue;
                    }
                } else if let Some(rewrite) = ascii_escape(text, i) {
                    out.extend_from_slice(rewrite.text.as_bytes());
                    rewrote = true;
                    i += rewrite.len;
                    continue;
                }
                let end = (i + 2).min(b.len());
                out.extend_from_slice(&b[i..end]);
                i = end;
            }
            b'.' if !cur.unicode => {
                out.extend_from_slice(b"(?u:.)");
                rewrote = true;
                i += 1;
            }
            b'#' if cur.verbose => {
                let end = b[i..]
                    .iter()
                    .position(|&c| c == b'\n')
                    .map_or(b.len(), |n| i + n);
                out.extend_from_slice(&b[i..end]);
                i = end;
            }
            b'[' => {
                let class = parse_class(text, i, cur.verbose);
                if !cur.unicode && class.engine_differs {
                    // Leave the class as written, with whatever the engine
                    // reads inside it: it may be an error, as before.
                    let end = engine_class_end(text, i, cur.verbose);
                    out.extend_from_slice(&b[i..end]);
                    i = end;
                    continue;
                }
                if !cur.unicode
                    && let Some(island) = ascii_island(text, &class, cur.icase)
                {
                    out.extend_from_slice(island.as_bytes());
                    rewrote = true;
                    i = class.end;
                    continue;
                }
                out.push(b'[');
                if class.negated {
                    out.push(b'^');
                }
                for item in &class.items {
                    out.extend_from_slice(&b[item.gap..item.lo.0]);
                    let end = item.hi.map_or(item.lo.1, |hi| hi.1);
                    if item.hi.is_none()
                        && cur.unicode
                        && matches!(&b[item.lo.0..end], b"\\s" | b"\\S")
                    {
                        push_separator_class(&mut out, b[item.lo.0 + 1] == b'S');
                        rewrote = true;
                    } else {
                        out.extend_from_slice(&b[item.lo.0..end]);
                    }
                }
                out.extend_from_slice(&b[class.tail..class.end]);
                i = class.end;
            }
            b'(' => {
                let j = open_group(b, i, &mut cur, &mut stack);
                out.extend_from_slice(&b[i..j]);
                i = j;
            }
            b')' => {
                if let Some(outer) = stack.pop() {
                    cur = outer;
                }
                out.push(b')');
                i += 1;
            }
            c => {
                out.push(c);
                i += 1;
            }
        }
    }
    // Only ASCII bytes were inserted, and the copied slices keep their
    // order, so the output is valid UTF-8.
    rewrote.then(|| String::from_utf8(out).expect("ASCII edits keep UTF-8"))
}

/// Read the group opener at `at` (a `(`): save the mode on `stack`, apply
/// the flags of `(?flags:` or `(?flags)` to `cur`, and return the offset
/// after the opener. A `(?flags)` opens no group, so its flags last to the
/// end of the enclosing one. Any other `(?` is returned after the `?`.
fn open_group(b: &[u8], at: usize, cur: &mut Mode, stack: &mut Vec<Mode>) -> usize {
    stack.push(*cur);
    let mut j = at + 1;
    if b.get(j) == Some(&b'?') {
        j += 1;
        let flags_start = j;
        while j < b.len() && b"aimsxuULR-".contains(&b[j]) {
            j += 1;
        }
        if j > flags_start && matches!(b.get(j), Some(b':' | b')')) {
            let mut on = true;
            for &f in &b[flags_start..j] {
                match f {
                    b'-' => on = false,
                    b'u' => cur.unicode = on,
                    b'a' => cur.unicode = false,
                    b'x' => cur.verbose = on,
                    b'i' => cur.icase = on,
                    _ => {}
                }
            }
            if b[j] == b')' {
                stack.pop();
            }
            j += 1;
        } else {
            j = flags_start;
        }
    }
    j
}

/// What replaces an escape outside a class, and how many bytes of the
/// pattern it covers.
struct EscapeRewrite {
    text: String,
    len: usize,
}

/// The rewrite of the escape at `at` (a backslash) in a non-Unicode
/// region, if it has one: a negated class escape becomes an island, and
/// `\xHH` above 0x7F, which the engine reads there as a byte, becomes the
/// character `\u00HH`.
fn ascii_escape(text: &str, at: usize) -> Option<EscapeRewrite> {
    let set = match text.as_bytes().get(at + 1)? {
        b'S' => ASCII_SPACE,
        b'W' => ASCII_WORD,
        b'D' => ASCII_DIGIT,
        b'x' => {
            let (value, len) = hex_escape(text, at).filter(|&(v, _)| v >= 0x80)?;
            return Some(EscapeRewrite {
                text: format!("\\u{value:04X}"),
                len,
            });
        }
        _ => return None,
    };
    Some(EscapeRewrite {
        text: format!("{ISLAND}[^{set}])"),
        len: 2,
    })
}

/// The value and byte length of the `\xHH`, `\uHHHH` or `\UHHHHHHHH`
/// escape at `at`, if it is one.
fn hex_escape(text: &str, at: usize) -> Option<(u32, usize)> {
    let b = text.as_bytes();
    let digits = match b.get(at + 1)? {
        b'x' => 2,
        b'u' => 4,
        b'U' => 8,
        _ => return None,
    };
    let hex = text.get(at + 2..at + 2 + digits)?;
    if !hex.bytes().all(|c| c.is_ascii_hexdigit()) {
        return None;
    }
    Some((u32::from_str_radix(hex, 16).ok()?, 2 + digits))
}

/// One item of a class: the gap (verbose-mode whitespace and comments)
/// before it, and the byte spans of the item itself, or of the two ends
/// of a range.
struct ClassItem {
    gap: usize,
    lo: (usize, usize),
    hi: Option<(usize, usize)>,
}

/// A class scanned the way `re` reads one (and the engine, except where
/// `engine_reads_differently`).
struct Class {
    negated: bool,
    items: Vec<ClassItem>,
    /// Where the text after the last item starts: the gap before the
    /// closing `]`.
    tail: usize,
    /// Whether a closing `]` was found.
    closed: bool,
    /// The offset after the class: after its `]`, or the end of the text.
    end: usize,
    /// Whether the engine reads the class differently from `re`, so this
    /// scan does not model it (`engine_reads_differently`).
    engine_differs: bool,
}

/// Scan the class that opens at `start` (a `[`).
///
/// With `verbose` off this is how `re` reads a class, and how
/// `spell_as_re` reads one: whitespace and `#` are members.
/// `rewrite_str` passes the verbose mode in effect, which makes no
/// difference to a class `spell_as_re` spelled (it holds no
/// whitespace or `#`) and reads a class it left as written the way the
/// engine does: it skips whitespace and comments between items, around a
/// range `-` and after the `[` or `^`. `X-Y` is a range unless the `-`
/// closes the class, and a `]` that comes first is a member.
fn parse_class(text: &str, start: usize, verbose: bool) -> Class {
    let b = text.as_bytes();
    let mut at = start + 1;
    let negated = b.get(at) == Some(&b'^');
    if negated {
        at += 1;
    }
    let mut items = Vec::new();
    loop {
        let gap = at;
        let lo_start = skip_verbose_space(text, at, verbose);
        if lo_start >= b.len() || (b[lo_start] == b']' && !items.is_empty()) {
            let end = (lo_start + 1).min(b.len());
            return Class {
                negated,
                items,
                tail: gap,
                closed: lo_start < b.len(),
                end,
                engine_differs: engine_reads_differently(text, start, end),
            };
        }
        let lo = (lo_start, lo_start + item_len(text, lo_start));
        let dash = skip_verbose_space(text, lo.1, verbose);
        let hi = (b.get(dash) == Some(&b'-'))
            .then(|| skip_verbose_space(text, dash + 1, verbose))
            .filter(|&hi_start| hi_start < b.len() && b[hi_start] != b']')
            .map(|hi_start| (hi_start, hi_start + item_len(text, hi_start)));
        at = hi.map_or(lo.1, |hi| hi.1);
        items.push(ClassItem { gap, lo, hi });
    }
}

/// Whether the engine reads the class `text[start..end]` (it opens with a
/// `[`) differently from `re`, setting aside the whitespace and `#` that
/// `spell_as_re` spells out. The engine nests classes
/// (`[a[b]]`) and reads `&&`, `--` and `~~` as set operators; `re` reads
/// `[` and the doubled characters as members. A rewrite of such a class
/// would give it the meaning `re` has, which the engine does not give the
/// unrewritten text, and could misplace the rewrite around it.
fn engine_reads_differently(text: &str, start: usize, end: usize) -> bool {
    let b = text.as_bytes();
    let mut at = start + 1;
    while at < end {
        match b[at] {
            b'\\' => at += 2,
            b'[' => return true,
            c @ (b'&' | b'-' | b'~') if b.get(at + 1) == Some(&c) => return true,
            _ => at += 1,
        }
    }
    false
}

/// The offset after the class that the engine reads from `start` (a `[`):
/// it nests classes, so the class ends at the `]` that closes the first
/// `[`.
fn engine_class_end(text: &str, start: usize, verbose: bool) -> usize {
    let b = text.as_bytes();
    let mut depth = 0usize;
    let mut at = start;
    while at < b.len() {
        match b[at] {
            b'\\' => at += item_len(text, at),
            b'[' => {
                // Inside a class, `[:alpha:]` is one item.
                let posix = text[at + 1..]
                    .strip_prefix(':')
                    .and_then(|rest| rest.split_once(":]"))
                    .filter(|(name, _)| name.chars().all(|c| c == '^' || c.is_ascii_alphabetic()))
                    .filter(|_| depth > 0);
                if let Some((name, _)) = posix {
                    at += name.len() + 4;
                    continue;
                }
                depth += 1;
                at = skip_verbose_space(text, at + 1, verbose);
                if b.get(at) == Some(&b'^') {
                    at = skip_verbose_space(text, at + 1, verbose);
                }
                // A `]` that comes first is a member.
                if b.get(at) == Some(&b']') {
                    at += 1;
                }
            }
            b']' => {
                depth -= 1;
                at += 1;
                if depth == 0 {
                    return at;
                }
            }
            b'#' if verbose => at = skip_verbose_space(text, at, true),
            _ => at += text[at..].chars().next().map_or(1, char::len_utf8),
        }
    }
    b.len()
}

/// A class item as `re` reads it.
enum Atom {
    /// `\w`, `\d`, `\s` or their negations, by letter.
    Class(u8),
    /// One code point, written literally or as an escape.
    Value(u32),
}

/// Read the class item at `span`. `None` for an escape that this pass
/// does not know (`\p{L}`, `\b`, an octal escape). As in `re`, a
/// backslash before an ASCII character that is not a letter or a digit
/// is that character.
fn atom(text: &str, span: (usize, usize)) -> Option<Atom> {
    let item = &text[span.0..span.1];
    let Some(escaped) = item.strip_prefix('\\') else {
        return item.chars().next().map(|c| Atom::Value(c as u32));
    };
    if let Some((value, _)) = hex_escape(text, span.0) {
        return Some(Atom::Value(value));
    }
    Some(match escaped.chars().next()? {
        c @ ('w' | 'd' | 's' | 'W' | 'D' | 'S') => Atom::Class(c as u8),
        'a' => Atom::Value(0x07),
        't' => Atom::Value(0x09),
        'n' => Atom::Value(0x0A),
        'v' => Atom::Value(0x0B),
        'f' => Atom::Value(0x0C),
        'r' => Atom::Value(0x0D),
        c if c.is_ascii() && !c.is_ascii_alphanumeric() => Atom::Value(c as u32),
        _ => return None,
    })
}

/// Append the class member `value` (written as `item`) to an island's
/// body. Characters above U+007F keep their text; ASCII ones are written
/// as a letter, a digit or a hex escape, so that none of them can read as
/// class syntax next to its neighbours.
fn push_member(body: &mut String, item: &str, value: u32) {
    match char::from_u32(value) {
        Some(c) if value < 0x80 && c.is_ascii_alphanumeric() => body.push(c),
        _ if value < 0x80 => body.push_str(&format!("\\x{value:02X}")),
        _ => body.push_str(item),
    }
}

/// The class members that add the other case of the ASCII letters in
/// `lo..=hi`, as hex ranges.
fn push_other_case(body: &mut String, lo: u32, hi: u32) {
    for (from, to, swap) in [(0x61, 0x7A, -0x20_i32), (0x41, 0x5A, 0x20)] {
        let (a, b) = (lo.max(from), hi.min(to));
        if a <= b {
            let shift = |v: u32| v.checked_add_signed(swap).expect("a letter");
            body.push_str(&format!("\\x{:02X}-\\x{:02X}", shift(a), shift(b)));
        }
    }
}

/// The Unicode island that replaces `class` in a non-Unicode region, or
/// `None` when the class can stay as it is: it is not negated, holds no
/// `\S`, `\W` or `\D` and no member above U+007F, or it holds something
/// that `re` rejects (a class escape as a range endpoint) or that this
/// pass does not know.
///
/// Each member is spelled out: `\w`, `\d`, `\s` as ASCII sets, their
/// negations as nested negated classes, and, when `icase` is on, the other
/// case of each ASCII letter or range, because the island turns the
/// engine's Unicode case folding off. That folding would also fold the
/// non-ASCII letters, which `re` does not do under `ASCII`.
fn ascii_island(text: &str, class: &Class, icase: bool) -> Option<String> {
    if !class.closed {
        return None;
    }
    let mut needed = class.negated;
    let mut body = String::new();
    for item in &class.items {
        let lo = atom(text, item.lo)?;
        let lo_text = &text[item.lo.0..item.lo.1];
        match (lo, item.hi) {
            (Atom::Class(c), None) => {
                needed |= c.is_ascii_uppercase();
                let set = match c.to_ascii_lowercase() {
                    b'w' => ASCII_WORD,
                    b'd' => ASCII_DIGIT,
                    _ => ASCII_SPACE,
                };
                if c.is_ascii_uppercase() {
                    body.push_str(&format!("[^{set}]"));
                } else {
                    body.push_str(set);
                }
            }
            (Atom::Value(v), None) => {
                needed |= v >= 0x80;
                push_member(&mut body, lo_text, v);
                if icase && char::from_u32(v).is_some_and(|c| c.is_ascii_alphabetic()) {
                    push_other_case(&mut body, v, v);
                }
            }
            (Atom::Value(lo), Some(hi_span)) => {
                let Atom::Value(hi) = atom(text, hi_span)? else {
                    return None;
                };
                needed |= lo >= 0x80 || hi >= 0x80;
                push_member(&mut body, lo_text, lo);
                body.push('-');
                push_member(&mut body, &text[hi_span.0..hi_span.1], hi);
                if icase {
                    push_other_case(&mut body, lo, hi);
                }
            }
            (Atom::Class(_), Some(_)) => return None,
        }
    }
    let negation = if class.negated { "^" } else { "" };
    needed.then(|| format!("{ISLAND}[{negation}{body}])"))
}

/// The length in bytes of the class item at `at`: one character, a
/// backslash and the character it escapes, or a whole hex escape
/// (`\xHH`, `\uHHHH`, `\UHHHHHHHH`). `at` is on a character
/// boundary and before the end of `text`.
fn item_len(text: &str, at: usize) -> usize {
    let char_len = |from: usize| text[from..].chars().next().map_or(0, char::len_utf8);
    let first = char_len(at);
    if text.as_bytes()[at] != b'\\' {
        first
    } else if let Some((_, len)) = hex_escape(text, at) {
        len
    } else {
        first + char_len(at + first)
    }
}

/// The offset after the escape at `at` (a backslash), with the braces that
/// the engine reads as part of it: `\x{..}`, `\u{..}`, `\U{..}`, `\p{..}`,
/// `\P{..}` and the four special word boundaries, such as `\b{start}`. Under
/// `VERBOSE` the engine skips whitespace and comments before and inside
/// those braces, but not between `\b` and `{`. Any other escape is two
/// bytes, so the `{` in `\b{x}` is read on its own.
fn escape_end(text: &str, at: usize, verbose: bool) -> usize {
    let b = text.as_bytes();
    let short = (at + 2).min(b.len());
    let boundary = b.get(at + 1) == Some(&b'b');
    let open = match b.get(at + 1) {
        Some(b'x' | b'u' | b'U' | b'p' | b'P') => skip_verbose_space(text, short, verbose),
        Some(b'b') => short,
        _ => return short,
    };
    if b.get(open) != Some(&b'{') {
        return short;
    }
    // Only a word boundary reads its name, and no name holds a `\`, so
    // the scan of one `\b{` stops before the next: a run of unclosed ones
    // costs linear time.
    let in_braces = |c: char| match boundary {
        true => c.is_ascii_alphabetic() || c == '-',
        false => c != '}',
    };
    let mut name = String::new();
    let mut i = skip_verbose_space(text, open + 1, verbose);
    while let Some(c) = text[i..].chars().next().filter(|&c| in_braces(c)) {
        if boundary {
            name.push(c);
        }
        i = skip_verbose_space(text, i + c.len_utf8(), verbose);
    }
    let named = matches!(name.as_str(), "start" | "end" | "start-half" | "end-half");
    if boundary && !(named && b.get(i) == Some(&b'}')) {
        return short;
    }
    (i + 1).min(b.len())
}

/// The offset of the first byte at or after `at` that the engine's
/// parser reads as pattern text rather than as whitespace or a `#`
/// comment (`regex-syntax`'s `bump_space`). `at` itself when `verbose`
/// is off.
fn skip_verbose_space(text: &str, mut at: usize, verbose: bool) -> usize {
    while verbose && at < text.len() {
        let c = text[at..].chars().next().expect("on a character boundary");
        if c.is_whitespace() {
            at += c.len_utf8();
        } else if c == '#' {
            at = text[at..].find('\n').map_or(text.len(), |n| at + n + 1);
        } else {
            break;
        }
    }
    at
}

/// Append the class that replaces `\s` (or `\S` when `negated`).
fn push_separator_class(out: &mut Vec<u8>, negated: bool) {
    out.extend_from_slice(if negated { b"[^\\s" } else { b"[\\s" });
    out.extend_from_slice(SEPARATORS.as_bytes());
    out.push(b']');
}

/// A possessive quantifier (`*+`, `++`, `?+`, `{m,n}+`): `re` never
/// gives characters back, the engine reads it as nested repetition.
pub struct Possessive {
    /// Byte offset of the quantifier, before its `+` modifier.
    pub at: usize,
    /// The operator without whitespace or comments, e.g. `{2,3}+`.
    pub operator: String,
}

/// Reject stacked quantifiers the way CPython does (`a**`, `a*{1,2}`
/// → `multiple repeat`), which the engine would silently accept as
/// nested repetition; the error is the byte offset of the offending
/// second operator. One `?` (lazy) or `+` (possessive) modifier right
/// after a quantifier is legal. `verbose` skips whitespace and `#` comments
/// between tokens, so a modifier they separate from its quantifier is a
/// second repeat, as in `re`. A scoped `(?x:` or `(?-x:` group turns that
/// skipping on or off. A `{` is a quantifier only where [`counted_end`]
/// finds one, and a group opener is no atom to repeat. The `Ok` value lists
/// the possessive quantifiers in pattern order.
pub fn check_repeats(pattern: &str, verbose: bool) -> Result<Vec<Possessive>, usize> {
    let b = pattern.as_bytes();
    let mut possessive = Vec::new();
    // Byte range of the quantifier just consumed, without its modifier.
    let mut quantifier = 0..0;
    let mut i = 0usize;
    // quantified: a quantifier (and its optional single modifier) was
    // just consumed; atom: a literal/escape/class/group was consumed.
    let mut quantified = false;
    let mut modifier_used = false;
    let mut atom_seen = false;
    // Only `verbose` of the mode is read here.
    let mut cur = Mode {
        unicode: true,
        verbose,
        icase: false,
    };
    let mut stack: Vec<Mode> = Vec::new();
    while i < b.len() {
        let c = b[i];
        if cur.verbose && (c == b'#' || is_verbose_space(c)) {
            if c == b'#' {
                while i < b.len() && b[i] != b'\n' {
                    i += 1;
                }
            } else {
                i += 1;
            }
            continue;
        }
        if c == b'\\' {
            // `\x{41}`, `\p{L}` and `\b{start}` are one atom, braces
            // included.
            i = escape_end(pattern, i, cur.verbose);
            (quantified, modifier_used) = (false, false);
            atom_seen = true;
            continue;
        }
        if c == b'[' {
            i += 1;
            if i < b.len() && b[i] == b'^' {
                i += 1;
            }
            if i < b.len() && b[i] == b']' {
                i += 1;
            }
            while i < b.len() && b[i] != b']' {
                if b[i] == b'\\' {
                    i += 1;
                }
                i += 1;
            }
            i = (i + 1).min(b.len());
            (quantified, modifier_used) = (false, false);
            atom_seen = true;
            continue;
        }
        let counted = if c == b'{' { counted_end(b, i) } else { None };
        if c == b'*' || c == b'+' || c == b'?' || counted.is_some() {
            // `re` reads the modifier only as the character right after the
            // quantifier: verbose space or a comment between them leaves
            // a second repeat.
            if quantified && (!matches!(c, b'?' | b'+') || modifier_used || i != quantifier.end) {
                return Err(i);
            }
            if quantified && matches!(c, b'?' | b'+') {
                // The single lazy/possessive modifier.
                modifier_used = true;
                if c == b'+' {
                    possessive.push(Possessive {
                        at: quantifier.start,
                        operator: format!("{}+", &pattern[quantifier.clone()]),
                    });
                }
                i += 1;
                continue;
            }
            if atom_seen {
                quantified = true;
                modifier_used = false;
            }
            // else: a leading operator — the engine's own
            // `nothing to repeat` reports it; not a stacking error.
            let end = counted.unwrap_or(i + 1);
            quantifier = i..end;
            i = end;
            continue;
        }
        // A literal or group character: `)` and `|` leave an atom
        // boundary, everything else is (part of) an atom. So is a `{` that
        // is no counted quantifier.
        (quantified, modifier_used) = (false, false);
        atom_seen = c != b'(' && c != b'|';
        if c == b'(' {
            i = open_group(b, i, &mut cur, &mut stack);
            // An opener holds nothing yet, and so does a self-closed
            // `(?i)`: an operator after one has nothing to repeat, as in
            // `re`, and the engine's own error says so.
            i = skip_opener_tail(b, i);
            atom_seen = false;
        } else {
            if c == b')'
                && let Some(outer) = stack.pop()
            {
                cur = outer;
            }
            i += 1;
        }
    }
    Ok(possessive)
}

/// The offset after the counted quantifier that starts at `at` (a `{`), if
/// `re` reads one there: digits, an optional comma and digits, then `}`,
/// with no space allowed, even under `VERBOSE`. The minimum may be missing
/// (`{,3}`, `{,}`). Any other `{`, `{}` included, is literal text.
/// [`check_repeats`] and [`spell_as_re`] both follow this rule.
fn counted_end(b: &[u8], at: usize) -> Option<usize> {
    let digits = |from: usize| from + b[from..].iter().take_while(|c| c.is_ascii_digit()).count();
    let mut end = digits(at + 1);
    if b.get(end) == Some(&b',') {
        end = digits(end + 1);
    }
    (b.get(end) == Some(&b'}') && end > at + 1).then_some(end + 1)
}

/// The offset after the rest of a group opener, `at` being the offset
/// `open_group` returned: the `:`, `=`, `!`, `<=` or `<!` after a `(?`, or
/// the `P<name>` of a named group. Every other offset is returned as it
/// is.
fn skip_opener_tail(b: &[u8], at: usize) -> usize {
    if at < 2 || b[at - 1] != b'?' || b[at - 2] != b'(' {
        return at;
    }
    match (b.get(at), b.get(at + 1)) {
        (Some(b':' | b'=' | b'!'), _) => at + 1,
        (Some(b'<'), Some(b'=' | b'!')) => at + 2,
        (Some(b'P'), Some(b'<')) | (Some(b'<'), _) => b[at..]
            .iter()
            .position(|&c| c == b'>')
            .map_or(b.len(), |n| at + n + 1),
        _ => at,
    }
}

/// A group name as CPython shows it in an error. For a bytes pattern the
/// name is displayed as its bytes, escaped like `ascii()`: printable
/// ASCII as is, `\t`/`\n`/`\r` named, everything else as `\xNN`
/// (CPython decodes the bytes as latin-1 and reprs them). For a str
/// pattern it is CPython's `repr` of the name.
fn name_display(py: Python<'_>, name: &str, bytes_mode: bool) -> String {
    if !bytes_mode {
        return PyString::new(py, name)
            .repr()
            .map(|r| r.to_string_lossy().into_owned())
            .unwrap_or_else(|_| format!("'{name}'"));
    }
    let mut body = String::with_capacity(name.len());
    for &b in name.as_bytes() {
        match b {
            b'\\' => body.push_str("\\\\"),
            b'\t' => body.push_str("\\t"),
            b'\n' => body.push_str("\\n"),
            b'\r' => body.push_str("\\r"),
            0x20..=0x7e => body.push(b as char),
            _ => body.push_str(&format!("\\x{b:02x}")),
        }
    }
    // Python's repr picks the quote that needs no escaping.
    if body.contains('\'') && !body.contains('"') {
        format!("\"{body}\"")
    } else {
        format!("'{}'", body.replace('\'', "\\'"))
    }
}

/// `name.isidentifier()` as the running interpreter defines it.
pub(crate) fn is_identifier(py: Python<'_>, name: &str) -> bool {
    PyString::new(py, name)
        .call_method0("isidentifier")
        .and_then(|v| v.is_truthy())
        .unwrap_or(false)
}

/// Validate `(?P<name>` group names the way CPython does: the engine
/// accepts names the `re` parser rejects (e.g. `(?P<a.>)`). Returns
/// the CPython message and byte offset of the first bad name.
///
/// A bytes pattern's name is a bytes identifier, so it is ASCII-only
/// (`bytes.isidentifier`); a non-ASCII one is reported with its bytes
/// escaped (`'\xc3\xa9'`), as CPython does.
pub fn group_name_check(
    py: Python<'_>,
    pattern: &str,
    bytes_mode: bool,
) -> Option<(String, usize)> {
    let bytes = pattern.as_bytes();
    // Snap forward to a char boundary (escapes may skip into a
    // multi-byte character).
    let snap = |i: usize| -> usize {
        let mut i = i;
        while i < pattern.len() && !pattern.is_char_boundary(i) {
            i += 1;
        }
        i
    };
    let mut i = 0usize;
    while i + 4 < bytes.len() {
        if bytes[i] == b'\\' {
            i = snap(i + 2);
            continue;
        }
        if bytes[i] == b'[' {
            while i < bytes.len() && bytes[i] != b']' {
                if bytes[i] == b'\\' {
                    i += 1;
                }
                i += 1;
            }
            i = snap(i + 1);
            continue;
        }
        if bytes[i] == b'(' && pattern[i..].starts_with("(?P<") {
            let name_start = i + 4;
            // Only fully-closed, well-delimited names are checked
            // here; unterminated or paren-cut names keep the engine's
            // error path (mapped separately).
            let Some(end) = pattern[name_start..].find('>').map(|e| name_start + e) else {
                i = name_start;
                continue;
            };
            let name = &pattern[name_start..end];
            let valid = !name.is_empty()
                && if bytes_mode {
                    name.is_ascii()
                        && name
                            .chars()
                            .next()
                            .is_some_and(|c| c.is_ascii_alphabetic() || c == '_')
                        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')
                } else {
                    // Exactly `str.isidentifier()`, from the running
                    // interpreter (XID_Start/XID_Continue), as `re` uses.
                    is_identifier(py, name)
                };
            if !valid && !name.is_empty() {
                return Some((
                    format!(
                        "bad character in group name {}",
                        name_display(py, name, bytes_mode)
                    ),
                    name_start,
                ));
            }
            i = end + 1;
            continue;
        }
        i += 1;
    }
    None
}

/// The largest group number CPython accepts (`_sre.MAXGROUPS`), so a
/// reference at or above it is invalid even in a pattern with no groups.
const MAXGROUPS: u64 = 1_073_741_823;

/// One open group of the conditional scan below.
enum Frame {
    /// A plain group: capture or `(?:`-style.
    Group,
    /// A conditional's body, waiting for its closing `)`. `at` is the
    /// offset of its `(?(` and `pipes` counts the top-level `|` seen in
    /// it (a conditional takes at most two branches).
    Conditional { at: usize, pipes: usize },
}

/// Do the textual checks CPython's parser performs on conditionals,
/// `(?(`ref`)`yes`|`no`)`, and report the first violation as
/// (message, byte offset) — the same shape as `group_name_check`.
///
/// rurex does not support conditionals (the engine has none), so a
/// *valid* conditional still fails to compile; without this scan every
/// one of them reported the engine's generic
/// "unknown extension ?(", including the ones CPython rejects with a
/// specific message and position (`test_re_groupref_exists_errors`,
/// `test_re_groupref_overflow`). The scan only ever rejects patterns
/// CPython rejects, and only for the reason CPython gives first: it runs
/// left to right, skipping escapes and character classes, and validates
/// numeric references against the final group count (CPython counts the
/// implicit group 0, so `N` is valid when `N <= groups`).
pub fn conditional_check(pattern: &str) -> Option<(String, usize)> {
    let bytes = pattern.as_bytes();
    // Snap forward to a char boundary (escapes may skip into a
    // multi-byte character).
    let snap = |i: usize| -> usize {
        let mut i = i;
        while i < pattern.len() && !pattern.is_char_boundary(i) {
            i += 1;
        }
        i
    };
    let mut groups = 0usize;
    let mut names: Vec<&str> = Vec::new();
    // Numeric references are checked when the whole pattern has been
    // scanned, because CPython validates them against the final count.
    let mut digit_refs: Vec<(u64, usize)> = Vec::new();
    let mut frames: Vec<Frame> = Vec::new();
    let mut i = 0usize;
    while i < bytes.len() {
        match bytes[i] {
            b'\\' => {
                i = snap(i + 2);
            }
            b'[' => {
                i += 1;
                if i < bytes.len() && bytes[i] == b'^' {
                    i += 1;
                }
                if i < bytes.len() && bytes[i] == b']' {
                    i += 1;
                }
                while i < bytes.len() && bytes[i] != b']' {
                    if bytes[i] == b'\\' {
                        i += 1;
                    }
                    i += 1;
                }
                i = snap(i + 1);
            }
            b'|' => {
                // Only a `|` directly in a conditional body splits it.
                if let Some(Frame::Conditional { at, pipes }) = frames.last_mut() {
                    *pipes += 1;
                    if *pipes > 1 {
                        return Some((
                            "conditional backref with more than two branches".to_string(),
                            i,
                        ));
                    }
                    let _ = at;
                }
                i += 1;
            }
            b')' => {
                frames.pop();
                i += 1;
            }
            b'(' => {
                if bytes.get(i + 1) == Some(&b'?') && bytes.get(i + 2) == Some(&b'(') {
                    // `(?(`ref`)`: validate the reference, then scan the
                    // body as a conditional frame.
                    let name_start = i + 3;
                    let close = pattern[name_start..].find(')').map(|at| name_start + at);
                    let Some(close) = close else {
                        if name_start >= bytes.len() {
                            return Some(("missing group name".to_string(), name_start));
                        }
                        return Some(("missing ), unterminated name".to_string(), name_start));
                    };
                    let name = &pattern[name_start..close];
                    if name.is_empty() {
                        return Some(("missing group name".to_string(), name_start));
                    }
                    if name.bytes().all(|b| b.is_ascii_digit()) {
                        match name.parse::<u64>() {
                            Ok(0) => {
                                return Some(("bad group number".to_string(), name_start));
                            }
                            Ok(value) if value >= MAXGROUPS => {
                                return Some((
                                    format!("invalid group reference {value}"),
                                    name_start,
                                ));
                            }
                            Ok(value) => digit_refs.push((value, name_start)),
                            Err(_) => {
                                return Some((
                                    format!("invalid group reference {name}"),
                                    name_start,
                                ));
                            }
                        }
                    } else {
                        if !is_python_identifier(name) {
                            return Some((
                                format!("bad character in group name '{name}'"),
                                name_start,
                            ));
                        }
                        if !names.contains(&name) {
                            return Some((format!("unknown group name '{name}'"), name_start));
                        }
                    }
                    frames.push(Frame::Conditional { at: i, pipes: 0 });
                    i = close + 1;
                } else if bytes.get(i + 1) == Some(&b'?') && bytes.get(i + 2) == Some(&b'#') {
                    // A comment group closes at its first `)`.
                    match pattern[i + 3..].find(')') {
                        Some(at) => i = i + 3 + at + 1,
                        None => return Some(("missing ), unterminated comment".to_string(), i)),
                    }
                } else if pattern[i..].starts_with("(?P<") {
                    let name_start = i + 4;
                    let Some(end) = pattern[name_start..].find('>').map(|e| name_start + e) else {
                        i += 3;
                        continue;
                    };
                    names.push(&pattern[name_start..end]);
                    groups += 1;
                    frames.push(Frame::Group);
                    i = end + 1;
                } else if pattern[i..].starts_with("(?P=") {
                    // A backreference names an open group; no new group.
                    match pattern[i + 4..].find(')') {
                        Some(at) => i = i + 4 + at + 1,
                        None => i += 4,
                    }
                } else if bytes.get(i + 1) == Some(&b'?') {
                    // `(?:`, `(?i:`, `(?=`, `(?<name>` ...: no capture.
                    frames.push(Frame::Group);
                    i += 2;
                } else {
                    groups += 1;
                    frames.push(Frame::Group);
                    i += 1;
                }
            }
            _ => i += 1,
        }
    }
    // A conditional body still open at the end of the pattern.
    if let Some(Frame::Conditional { at, .. }) = frames.last() {
        return Some(("missing ), unterminated subpattern".to_string(), *at));
    }
    for (value, at) in digit_refs {
        if value > groups as u64 {
            return Some((format!("invalid group reference {value}"), at));
        }
    }
    None
}

/// Whether `name` is a Python identifier, which is what CPython requires
/// of a conditional's group name (`str.isidentifier`). The ASCII-ish
/// alphabetic/digit split is the same approximation `group_name_check`
/// uses: it accepts exactly the names CPython accepts for the cases that
/// matter and rejects digits, signs, spaces and symbol characters.
fn is_python_identifier(name: &str) -> bool {
    let mut chars = name.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !(first.is_alphabetic() || first == '_') {
        return false;
    }
    chars.all(|c| c.is_alphanumeric() || c == '_')
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rewrite(text: &str, unicode: bool, verbose: bool) -> Option<String> {
        let cfg = Config {
            unicode,
            ignore_whitespace: verbose,
            ..Config::default()
        };
        engine_text(text, &cfg, false)
    }

    #[test]
    fn str_defaults_to_unicode() {
        let cfg = translate(0, false).unwrap();
        assert!(cfg.unicode);
        assert_eq!(cfg.stored_flags, UNICODE);
        assert!(!cfg.case_insensitive && !cfg.multi_line);
    }

    #[test]
    fn bytes_defaults_to_non_unicode() {
        let cfg = translate(0, true).unwrap();
        assert!(!cfg.unicode);
        assert_eq!(cfg.stored_flags, 0);
    }

    #[test]
    fn ascii_disables_unicode_for_str() {
        let cfg = translate(ASCII, false).unwrap();
        assert!(!cfg.unicode);
        assert_eq!(cfg.stored_flags, ASCII);
    }

    #[test]
    fn ascii_is_noop_for_bytes() {
        let cfg = translate(ASCII, true).unwrap();
        assert!(!cfg.unicode);
    }

    #[test]
    fn mode_flags_map() {
        let cfg = translate(IGNORECASE | MULTILINE | DOTALL | VERBOSE, false).unwrap();
        assert!(cfg.case_insensitive && cfg.multi_line);
        assert!(cfg.dot_matches_new_line && cfg.ignore_whitespace);
    }

    #[test]
    fn unicode_flag_is_noop_for_str() {
        let cfg = translate(UNICODE, false).unwrap();
        assert!(cfg.unicode);
    }

    #[test]
    fn cpython_compatible_rejections() {
        assert_eq!(
            translate(UNICODE, true).err().unwrap(),
            "cannot use UNICODE flag with a bytes pattern"
        );
        assert_eq!(
            translate(4, false).err().unwrap(),
            "cannot use LOCALE flag with a str pattern"
        );
        assert_eq!(
            translate(ASCII | UNICODE, false).err().unwrap(),
            "ASCII and UNICODE flags are incompatible"
        );
    }

    #[test]
    fn conditional_groups_report_cpython_diagnostics() {
        // The cases CPython's own test_re.py asserts
        // (test_re_groupref_exists_errors / test_re_groupref_overflow),
        // with the positions CPython reports.
        let cases: &[(&str, &str, usize)] = &[
            (r"(?P<a>)(?(0)a|b)", "bad group number", 10),
            (r"()(?(-1)a|b)", "bad character in group name '-1'", 5),
            (r"()(?(+1)a|b)", "bad character in group name '+1'", 5),
            (
                r"()()()()()()()()()()(?(1_0)a|b)",
                "bad character in group name '1_0'",
                23,
            ),
            (r"()(?( 1 )a|b)", "bad character in group name ' 1 '", 5),
            (r"()(?(㊀)a|b)", "bad character in group name '㊀'", 5),
            (r"()(?(¹)a|b)", "bad character in group name '¹'", 5),
            (r"()(?(१)a|b)", "bad character in group name '१'", 5),
            (r"()(?(1", "missing ), unterminated name", 5),
            (r"()(?()", "missing group name", 5),
            (r"()(?(1)a", "missing ), unterminated subpattern", 2),
            (r"()(?(1)a|b", "missing ), unterminated subpattern", 2),
            (
                r"()(?(1)a|b|c",
                "conditional backref with more than two branches",
                10,
            ),
            (
                r"()(?(1)a|b|c)",
                "conditional backref with more than two branches",
                10,
            ),
            (
                r"(?(1)a|b|)",
                "conditional backref with more than two branches",
                8,
            ),
            (r"()(?(2)a)", "invalid group reference 2", 5),
            (r"()(?(foo)a)", "unknown group name 'foo'", 5),
            (
                r"(?P<a>)(?(1073741823))",
                "invalid group reference 1073741823",
                10,
            ),
        ];
        for &(pattern, msg, at) in cases {
            let got = conditional_check(pattern);
            // `at` is CPython's character position; the scan reports bytes.
            let byte_at = pattern
                .char_indices()
                .nth(at)
                .map_or(pattern.len(), |(b, _)| b);
            assert_eq!(
                got,
                Some((msg.to_string(), byte_at)),
                "pattern {pattern:?} (char position {at})"
            );
        }
    }

    #[test]
    fn valid_conditionals_are_left_to_the_engine() {
        // CPython accepts these; the scan must stay silent so the engine
        // reports its own "unsupported" error.
        for pattern in [
            r"()(?(1)a|b)",
            r"(?P<a>)(?(a)b|c)",
            r"()(?(1)(?(1)a|b)|c)",
            r"(?(1)a)(b)",
            r"()(?(01)a)",
            r"()(?(1)[|](?x:a))",
            r"()(?#(?(0))(?(1)a)",
        ] {
            assert_eq!(conditional_check(pattern), None, "pattern {pattern:?}");
        }
    }

    #[test]
    fn engine_and_unknown_rejections() {
        assert_eq!(
            translate(4, true).err().unwrap(),
            "LOCALE is not supported by the rurex engine"
        );
        assert_eq!(
            translate(1, false).err().unwrap(),
            "unsupported flag: TEMPLATE"
        );
        assert_eq!(
            translate(128, false).err().unwrap(),
            "unsupported flag: DEBUG"
        );
        assert_eq!(
            translate(1 << 12, false).err().unwrap(),
            "unknown flag bits: 0x1000"
        );
    }

    #[test]
    fn negative_masks_preserve_unused_bits_after_mode_checks() {
        // The values `re` 3.13 gives: TEMPLATE, DEBUG and unknown high bits
        // pass, UNICODE is forced on for a str pattern without ASCII.
        for (flags, bytes_mode, stored) in [
            (-512, false, -480),
            (-512, true, -512),
            (-256, false, -256),
            (-255, false, -255),
            (-128, true, -128),
            (i32::MIN, false, i32::MIN | UNICODE),
        ] {
            let cfg = translate(flags, bytes_mode).unwrap();
            assert_eq!(cfg.stored_flags, stored, "{flags} {bytes_mode}");
        }
        assert!(!translate(-256, false).unwrap().unicode);
        assert!(translate(-254, false).unwrap().case_insensitive);
        // The pattern type rules come first, for a negative value and for
        // a positive one with a bit rurex refuses.
        for (flags, bytes_mode, message) in [
            (-1, false, "cannot use LOCALE flag with a str pattern"),
            (-1, true, "cannot use UNICODE flag with a bytes pattern"),
            (-224, false, "ASCII and UNICODE flags are incompatible"),
            (-508, true, "LOCALE is not supported by the rurex engine"),
            (1 | 4, false, "cannot use LOCALE flag with a str pattern"),
            (
                128 | 32,
                true,
                "cannot use UNICODE flag with a bytes pattern",
            ),
        ] {
            assert_eq!(translate(flags, bytes_mode).err().unwrap(), message);
        }
    }

    #[test]
    fn flags_arg_preserves_range_even_when_low_bits_are_zero() {
        Python::attach(|py| {
            for (value, bits, fits) in [
                (0_i64, 0, true),
                (i64::from(i32::MIN), i32::MIN, true),
                (1 << 31, i32::MIN, false),
                (1 << 32, 0, false),
                (-(1 << 32) + 4, 4, false),
            ] {
                let arg = value
                    .into_pyobject(py)
                    .unwrap()
                    .extract::<FlagsArg>()
                    .unwrap();
                assert_eq!(arg, FlagsArg { bits, fits });
                assert_eq!(arg.is_set(), value != 0);
            }
        });
    }

    #[test]
    fn an_int_outside_the_c_int_range_fails_after_the_pattern_type_rules() {
        let wide = |bits| FlagsArg { bits, fits: false };
        Python::attach(|py| {
            // 2**32 + 4 and 2**32 - 1 break a pattern type rule first.
            for (bits, bytes_mode, message) in [
                (4, false, "cannot use LOCALE flag with a str pattern"),
                (-1, true, "cannot use UNICODE flag with a bytes pattern"),
            ] {
                let err = translate_arg(wide(bits), bytes_mode).unwrap_err();
                assert!(err.is_instance_of::<PyValueError>(py));
                assert_eq!(err.value(py).to_string(), message);
            }
            // Then the range, before the bits only rurex refuses: 2**32,
            // 2**32 + 1, 2**32 + 128, 2**32 + 4 on bytes, and 2**31.
            for (bits, bytes_mode) in [
                (0, false),
                (1, false),
                (128, true),
                (4, true),
                (i32::MIN, false),
            ] {
                let err = translate_arg(wide(bits), bytes_mode).unwrap_err();
                assert!(err.is_instance_of::<PyOverflowError>(py));
                assert_eq!(
                    err.value(py).to_string(),
                    "Python int too large to convert to C int"
                );
            }
            let fits = FlagsArg {
                bits: -256,
                fits: true,
            };
            assert_eq!(translate_arg(fits, false).unwrap().stored_flags, -256);
        });
    }

    #[test]
    fn separators_rewrite_outside_and_inside_classes() {
        let sep = |t: &str| rewrite(t, true, false);
        assert_eq!(sep(r"a\s+").unwrap(), r"a[\s\x1C-\x1F]+");
        assert_eq!(sep(r"\S").unwrap(), r"[^\s\x1C-\x1F]");
        assert_eq!(sep(r"[\s]").unwrap(), r"[[\s\x1C-\x1F]]");
        assert_eq!(sep(r"[^a\S]").unwrap(), r"[^a[^\s\x1C-\x1F]]");
        assert_eq!(sep(r"[]\s-]").unwrap(), r"[][\s\x1C-\x1F]-]");
        assert_eq!(sep("\u{e9}\\s").unwrap(), "\u{e9}[\\s\\x1C-\\x1F]");
    }

    #[test]
    fn separators_leave_other_text_alone() {
        let sep = |t: &str, unicode| rewrite(t, unicode, false);
        // Nothing to do, or Unicode matching is off.
        assert_eq!(sep(r"abc", true), None);
        assert_eq!(sep(r"\s[a\s]", false), None);
        // An escaped backslash is not an escape of `s`.
        assert_eq!(sep(r"\\s", true), None);
        assert_eq!(sep(r"[\\s]", true), None);
        // A class escape as a range endpoint stays an error for the engine.
        assert_eq!(sep(r"[\s-a]", true), None);
        assert_eq!(sep(r"[a-\s]", true), None);
        // A `(` in a class or after `\` opens no group.
        assert_eq!(sep(r"[(?-u:]\s", true).unwrap(), r"[(?-u:][\s\x1C-\x1F]");
        assert_eq!(sep(r"\((?-u:\s)", true), None);
    }

    #[test]
    fn separators_follow_scoped_flags() {
        let sep = |t: &str, unicode| rewrite(t, unicode, false);
        assert_eq!(sep(r"(?-u:\s)\s", true).unwrap(), r"(?-u:\s)[\s\x1C-\x1F]");
        assert_eq!(sep(r"(?u:\s)\s", false).unwrap(), r"(?u:[\s\x1C-\x1F])\s");
        assert_eq!(
            sep(r"(?-u:(?u:\s)\s)", true).unwrap(),
            r"(?-u:(?u:[\s\x1C-\x1F])\s)"
        );
        assert_eq!(sep(r"(?i-u:\s)", true), None);
        // `(?u)` opens no group, so it lasts to the end of the enclosing one.
        assert_eq!(
            sep(r"(?:(?u)\s)\s", false).unwrap(),
            r"(?:(?u)[\s\x1C-\x1F])\s"
        );
    }

    #[test]
    fn verbose_classes_read_whitespace_and_hash_as_members() {
        // `re` reads the space as a member, so `[\s -a]` is `\s` and the
        // range ` `-`a`, not a range with a class escape for an endpoint.
        assert_eq!(
            rewrite("[\\s -a]", true, true).unwrap(),
            "[[\\s\\x1C-\\x1F]\\x20-a]"
        );
        assert_eq!(
            rewrite("[A - \\s]", true, true).unwrap(),
            "[A\\x20-\\x20[\\s\\x1C-\\x1F]]"
        );
        // Without verbose mode the space is a literal too, and stays one.
        assert_eq!(
            rewrite("[\\s -a]", true, false).unwrap(),
            "[[\\s\\x1C-\\x1F] -a]"
        );
        // A `-` that closes the class is a literal, with or without space.
        assert_eq!(
            rewrite("[a \\s #c\n -]", true, true).unwrap(),
            "[a\\x20[\\s\\x1C-\\x1F]\\x20\\x23c\\x0A\\x20-]"
        );
        // A `]` after a `#` closes the class: `#` starts no comment there.
        assert_eq!(
            rewrite("[a #]\n \\s]", true, true).unwrap(),
            "[a\\x20\\x23]\n [\\s\\x1C-\\x1F]]"
        );
        // Unicode whitespace is a member too, which the engine would skip.
        assert_eq!(
            rewrite("[A\u{a0}-\u{a0}\\s]", true, true).unwrap(),
            "[A\\u00A0-\\u00A0[\\s\\x1C-\\x1F]]"
        );
    }

    /// `text` as `spell_as_re` spells it, for a `str` pattern (`bytes` is
    /// `false`) or a `bytes` pattern.
    fn spelled(text: &str, verbose: bool, bytes_mode: bool) -> Option<String> {
        let cfg = Config {
            unicode: !bytes_mode,
            ignore_whitespace: verbose,
            ..Config::default()
        };
        spell_as_re(text, &cfg, bytes_mode).map(|(spelled, _)| spelled)
    }

    #[test]
    fn a_brace_that_starts_no_counted_quantifier_is_escaped() {
        for (text, want) in [
            ("a{", r"a\{"),
            ("a{}", r"a\{}"),
            ("a{1,", r"a\{1,"),
            ("a{ 2}", r"a\{ 2}"),
            ("a{2, 3}+", r"a\{2, 3}+"),
            ("{{2}", r"\{{2}"),
            ("a{,3}?", "a{0,3}?"),
            ("a{,}", "a{0,}"),
            (r"\b{x}", r"\b\{x}"),
            (r"\B{start}", r"\B\{start}"),
            (r"\b {start}", r"\b \{start}"),
            (r"\b{,3}", r"\b{0,3}"),
            (r"\b{start", r"\b\{start"),
            (r"\b{start-halfs}", r"\b\{start-halfs}"),
            (r"\b{\b{end}", r"\b\{\b{end}"),
        ] {
            assert_eq!(spelled(text, false, false).unwrap(), want, "{text}");
            assert_eq!(spelled(text, true, true).unwrap(), want, "{text}");
        }
    }

    #[test]
    fn braces_of_other_constructs_are_left_alone() {
        for text in [
            "a{2}b{2,}c{2,3}",
            "[{,3}]",
            r"\{,3}",
            r"\x{41}\u{2603}\U{1F600}\p{Greek}\P{L}",
            r"\b{start}\b{end}\b{start-half}\b{end-half}",
        ] {
            assert_eq!(spelled(text, false, false), None, "{text}");
        }
        for text in [
            "a # {,3} {\n",
            "\\x {41}",
            "\\x # }\n{ 4 # }\n1 }",
            "\\p {L}",
            r"\b{ start }",
            "\\b{ st # }\nart - ha lf }",
        ] {
            assert_eq!(spelled(text, true, false), None, "{text}");
        }
        // Outside verbose mode `\x ` takes no brace.
        assert_eq!(spelled("\\x {", false, false).unwrap(), "\\x \\{");
    }

    #[test]
    fn a_rewritten_brace_keeps_offsets() {
        let cfg = Config::default();
        let (spelled, shifts) = spell_as_re("{a{,3}(", &cfg, false).unwrap();
        assert_eq!(spelled, r"\{a{0,3}(");
        for (at, original) in [(0, 0), (1, 0), (2, 1), (3, 2), (5, 3), (8, 6), (9, 7)] {
            assert_eq!(original_offset(&shifts, at), original, "{at}");
        }
    }

    #[test]
    fn verbose_members_are_spelled_where_verbose_mode_is_on() {
        assert_eq!(spelled("[a ]", true, false).unwrap(), "[a\\x20]");
        assert_eq!(spelled("[a#]", true, false).unwrap(), "[a\\x23]");
        assert_eq!(
            spelled("[ \t\n\r\x0b\x0c]", true, false).unwrap(),
            "[\\x20\\x09\\x0A\\x0D\\x0B\\x0C]"
        );
        assert_eq!(spelled("[ ^a]", true, false).unwrap(), "[\\x20^a]");
        assert_eq!(spelled("[^ ]", true, false).unwrap(), "[^\\x20]");
        assert_eq!(spelled("[] ]", true, false).unwrap(), "[]\\x20]");
        assert_eq!(spelled("[ -#]", true, false).unwrap(), "[\\x20-\\x23]");
        assert_eq!(
            spelled("[\u{85}\u{3000}]", true, false).unwrap(),
            "[\\u0085\\u3000]"
        );
        // Not in verbose mode, and an escape is not a member.
        assert_eq!(spelled("[a #]", false, false), None);
        assert_eq!(spelled("[a\\ \\#]", true, false), None);
        assert_eq!(spelled("[\\x20]", true, false), None);
        // The mode follows scoped flag groups and `(?x)`.
        assert_eq!(spelled("(?x:[ ])", false, false).unwrap(), "(?x:[\\x20])");
        assert_eq!(spelled("(?x)[ ]", false, false).unwrap(), "(?x)[\\x20]");
        assert_eq!(
            spelled("(?-x:[ ])[ ]", true, false).unwrap(),
            "(?-x:[ ])[\\x20]"
        );
        assert_eq!(spelled("(?x:a)[ ]", false, false), None);
        // Outside a class and in a comment, the engine's rules stand.
        assert_eq!(
            spelled("a [b ] # [c ]\n[d ]", true, false).unwrap(),
            "a [b\\x20] # [c ]\n[d\\x20]"
        );
        assert_eq!(spelled("\\[ [a ]", true, false).unwrap(), "\\[ [a\\x20]");
    }

    #[test]
    fn a_bytes_pattern_gets_only_the_ascii_members_spelled() {
        assert_eq!(spelled("[a #]", true, true).unwrap(), "[a\\x20\\x23]");
        assert_eq!(spelled("[\u{a0}]", true, true), None);
        let cfg = Config {
            ignore_whitespace: true,
            ..Config::default()
        };
        // The rest of the rewrite is for `str` patterns.
        assert_eq!(engine_text("[^a ]", &cfg, true).unwrap(), "[^a\\x20]");
        assert_eq!(engine_text("\\s", &cfg, true), None);
        let unicode = Config {
            unicode: true,
            ..cfg
        };
        assert_eq!(
            engine_text("\\s", &unicode, false).unwrap(),
            "[\\s\\x1C-\\x1F]"
        );
    }

    #[test]
    fn a_class_the_engine_reads_differently_is_left_as_the_engine_reads_it() {
        // The engine reads the whitespace in these as skipped, and nests
        // the inner class; `re` does not. They keep the engine's meaning,
        // and the scan resumes where the engine's class ends.
        for text in ["[a[b ]]", "[a [b] ]", "[a--b ]", "[a&&b #c\n]", "[a~~ b]"] {
            assert_eq!(spelled(text, true, false), None, "{text:?}");
        }
        assert_eq!(
            spelled("[a [b] ][c ]", true, false).unwrap(),
            "[a [b] ][c\\x20]"
        );
        assert_eq!(
            spelled("[[a][ b]][c ]", true, false).unwrap(),
            "[[a][ b]][c\\x20]"
        );
        assert_eq!(
            spelled("[a--b #]\n]][c ]", true, false).unwrap(),
            "[a--b #]\n]][c\\x20]"
        );
        // The same class with its whitespace spelled is not read differently.
        assert_eq!(spelled("[a ]", true, false).unwrap(), "[a\\x20]");
    }

    #[test]
    fn an_engine_read_class_keeps_the_engines_verbose_reading_in_unicode_mode() {
        // The engine nests `[` and skips verbose whitespace in these, so its
        // `-` makes `\s` the end of a range, or not: the rewrite reads the
        // class as the engine does and gives the text it always gave.
        for t in [
            "[\\s -c[d]]",
            "[-- \\s]",
            "[-- \\S]",
            "[--\n\\s]",
            "[a- \\s[b]]",
        ] {
            assert_eq!(rewrite(t, true, true), None, "{t:?}");
        }
        assert_eq!(
            rewrite("[ -\\s[d]]", true, true).unwrap(),
            "[ -[\\s\\x1C-\\x1F][d]]"
        );
        // Without verbose mode the space is a member, as before.
        assert_eq!(
            rewrite("[\\s -c[d]]", true, false).unwrap(),
            "[[\\s\\x1C-\\x1F] -c[d]]"
        );
    }

    #[test]
    fn spelled_offsets_map_back_to_the_pattern_as_written() {
        let cfg = Config {
            unicode: true,
            ignore_whitespace: true,
            ..Config::default()
        };
        let text = "[a #][\u{a0}]x(";
        let (spelled, shifts) = spell_as_re(text, &cfg, false).unwrap();
        assert_eq!(spelled, "[a\\x20\\x23][\\u00A0]x(");
        // The offsets of `x`, of `(`, and of the end of the text.
        for (at_spelled, at_text) in [(spelled.rfind('x').unwrap(), 9), (spelled.len() - 1, 10)] {
            assert_eq!(original_offset(&shifts, at_spelled), at_text);
        }
        // Before the first member, nothing moved.
        assert_eq!(original_offset(&shifts, 0), 0);
        assert_eq!(original_offset(&shifts, 2), 2);
    }

    #[test]
    fn separators_skip_verbose_comments() {
        assert_eq!(
            rewrite("a # \\s ( [\n\\s", true, true).unwrap(),
            "a # \\s ( [\n[\\s\\x1C-\\x1F]"
        );
        assert_eq!(
            rewrite("(?x:a # [\n)\\s", true, false).unwrap(),
            "(?x:a # [\n)[\\s\\x1C-\\x1F]"
        );
        // `#` is a literal outside verbose mode. Inside a verbose class it
        // is a member too, as `re` reads it.
        assert!(rewrite("# \\s", true, false).is_some());
        assert!(rewrite("[#]\\s", true, false).is_some());
        assert_eq!(
            rewrite("[#]\\s", true, true).unwrap(),
            "[\\x23][\\s\\x1C-\\x1F]"
        );
    }

    /// `text` rewritten for a pattern under `ASCII` (`icase` for
    /// `IGNORECASE`).
    fn ascii(text: &str, icase: bool) -> Option<String> {
        let cfg = Config {
            unicode: false,
            case_insensitive: icase,
            ..Config::default()
        };
        engine_text(text, &cfg, false)
    }

    #[test]
    fn ascii_negations_become_unicode_islands() {
        let island = |t: &str| ascii(t, false).unwrap();
        assert_eq!(island(r"\S"), r"(?u-i:[^\x09-\x0D\x20])");
        assert_eq!(island(r"a\Wb"), r"a(?u-i:[^0-9A-Z_a-z])b");
        assert_eq!(island(r"\D+"), r"(?u-i:[^0-9])+");
        assert_eq!(island("."), "(?u:.)");
        assert_eq!(island(r"[^a-z]"), r"(?u-i:[^a-z])");
        assert_eq!(island(r"[^\s]"), r"(?u-i:[^\x09-\x0D\x20])");
        assert_eq!(island(r"[a\W]"), r"(?u-i:[a[^0-9A-Z_a-z]])");
        assert_eq!(island(r"[\w\D\xe9]"), r"(?u-i:[0-9A-Z_a-z[^0-9]\xe9])");
        assert_eq!(island(r"\xe9"), r"\u00E9");
        assert_eq!(island(r"\x41\xff"), r"\x41\u00FF");
        // Members are spelled so that no neighbour can read as syntax.
        assert_eq!(island(r"[^]a-]"), r"(?u-i:[^\x5Da\x2D])");
        assert_eq!(island(r"[^+-\-]"), r"(?u-i:[^\x2B-\x2D])");
    }

    #[test]
    fn ascii_leaves_what_the_engine_accepts() {
        for t in [
            r"abc",
            r"\w+\d\s\b\B",
            r"[a-z\w\d\s]",
            r"\\S",
            r"\x41",
            r"\x4",
            r"[\x41]",
            "\u{e9}",
            // Rejected by `re`, or unknown to this pass: kept as written.
            r"[\w-a]",
            r"[^\W-a]",
            r"[^\p{L}]",
            r"[^\b]",
            r"[^a",
            r"\p{L}",
            // The engine reads these classes differently from `re` (it nests
            // `[`, and `&&`, `--` and `~~` are operators): kept as written.
            r"[[a]\S]",
            r"[a[^b]]",
            r"[[a].]",
            r"[^a--b]",
            r"[^a&&b]",
            r"[^a~~b]",
            r"[[:alpha:]\S]",
            r"[a[b[c]]\S]",
            r"(?x)[a[b ]\S]",
        ] {
            assert_eq!(ascii(t, false), None, "{t:?}");
        }
        // Under `VERBOSE` the space before the `^` is a member, as in `re`.
        assert_eq!(
            ascii(r"(?x)[ ^]\S]", false).unwrap(),
            r"(?x)[\x20^](?u-i:[^\x09-\x0D\x20])]"
        );
        // The rewrite resumes where the engine's class ends.
        assert_eq!(
            ascii(r"[a[b[c]]\S]\S.", false).unwrap(),
            r"[a[b[c]]\S](?u-i:[^\x09-\x0D\x20])(?u:.)"
        );
        assert_eq!(
            ascii(r"[[:alpha:]\S]\S", false).unwrap(),
            r"[[:alpha:]\S](?u-i:[^\x09-\x0D\x20])"
        );
    }

    #[test]
    fn the_engine_class_end_follows_the_engine() {
        for (text, verbose, end) in [
            ("[a]b]", false, 3),
            ("[a[b]]c]", false, 6),
            ("[a[:alpha:]]c", false, 12),
            ("[a[^]b]]]", false, 8),
            ("[]a]b]", false, 4),
            // At the top level `[:a:]` is a class of three characters.
            ("[:a:]x]", false, 5),
            // Verbose mode skips whitespace before the `^` and the member `]`.
            ("[ ^]a]b]", true, 6),
            ("[ ^ ]a]b]", true, 7),
            ("[ # c ]\n a]b]", true, 11),
            ("[a", false, 2),
        ] {
            assert_eq!(engine_class_end(text, 0, verbose), end, "{text:?}");
        }
    }

    #[test]
    fn ascii_reads_escaped_non_alphanumerics_as_themselves() {
        assert_eq!(ascii(r"[^\ ]", false).unwrap(), r"(?u-i:[^\x20])");
        assert_eq!(ascii("[^\\\t\\\n]", false).unwrap(), r"(?u-i:[^\x09\x0A])");
        assert_eq!(
            ascii(r"[\ \S]", false).unwrap(),
            r"(?u-i:[\x20[^\x09-\x0D\x20]])"
        );
    }

    #[test]
    fn ascii_folding_adds_the_other_case_in_islands_only() {
        let island = |t: &str| ascii(t, true).unwrap();
        assert_eq!(island(r"[^k]"), r"(?u-i:[^k\x4B-\x4B])");
        assert_eq!(island(r"[^K]"), r"(?u-i:[^K\x6B-\x6B])");
        assert_eq!(island(r"[^a-z]"), r"(?u-i:[^a-z\x41-\x5A])");
        assert_eq!(island(r"[^Z-b]"), r"(?u-i:[^Z-b\x41-\x42\x7A-\x7A])");
        assert_eq!(island(r"[^\x6b]"), r"(?u-i:[^k\x4B-\x4B])");
        assert_eq!(island("[^\u{e9}]"), "(?u-i:[^\u{e9}])");
        assert_eq!(island(r"[^0-9]"), r"(?u-i:[^0-9])");
        // A class that stays a byte class keeps the engine's own folding.
        assert_eq!(ascii(r"[a-z\w]", true), None);
    }

    #[test]
    fn ascii_rewrite_follows_scoped_flags() {
        let both = |t: &str, unicode, icase| {
            let cfg = Config {
                unicode,
                case_insensitive: icase,
                ..Config::default()
            };
            engine_text(t, &cfg, false)
        };
        // `(?-u:` (what `(?a:` became) switches the island rewrite on in a
        // Unicode pattern, `(?u:` switches it off in an ASCII one.
        assert_eq!(
            both(r"[^a](?-u:[^a])", true, false).unwrap(),
            r"[^a](?-u:(?u-i:[^a]))"
        );
        assert_eq!(
            both(r"(?u:[^a])\S", false, false).unwrap(),
            r"(?u:[^a])(?u-i:[^\x09-\x0D\x20])"
        );
        assert_eq!(
            both(r"(?u:\s)", false, false).unwrap(),
            r"(?u:[\s\x1C-\x1F])"
        );
        // Case folding follows `(?i:` and `(?-i:`.
        assert_eq!(
            both(r"(?-u:[^k])", true, true).unwrap(),
            r"(?-u:(?u-i:[^k\x4B-\x4B]))"
        );
        assert_eq!(
            both(r"(?-u:(?-i:[^k]))", true, true).unwrap(),
            r"(?-u:(?-i:(?u-i:[^k])))"
        );
        assert_eq!(
            both(r"(?i:(?-u:[^k]))", true, false).unwrap(),
            r"(?i:(?-u:(?u-i:[^k\x4B-\x4B])))"
        );
        assert_eq!(
            both(r"(?-u:(?i:[^k]))", true, false).unwrap(),
            r"(?-u:(?i:(?u-i:[^k\x4B-\x4B])))"
        );
        // The group's setting ends at its parenthesis.
        assert_eq!(both(r"(?-u:a)[^k]", true, false), None);
    }

    #[test]
    fn hex_escapes_are_one_class_item() {
        // `[\x41-\s]` is a range with a class escape for an endpoint: an
        // error for the engine, so the class must stay as it is.
        assert_eq!(rewrite(r"[\x41-\s]", true, false), None);
        assert!(rewrite(r"[\x41\s]", true, false).is_some());
        assert_eq!(ascii(r"[^\x41-\w]", false), None);
        assert_eq!(
            ascii(r"[^\u0041-\U0000005A]", false).unwrap(),
            r"(?u-i:[^A-Z])"
        );
    }

    /// The operators and offsets of the possessive modifiers, or the offset
    /// of the stacked quantifier.
    fn possessive(pattern: &str) -> Result<Vec<(usize, String)>, usize> {
        let found = check_repeats(pattern, false)?;
        Ok(found.into_iter().map(|p| (p.at, p.operator)).collect())
    }

    #[test]
    fn a_modifier_after_a_counted_quantifier_without_a_minimum_is_possessive() {
        assert_eq!(possessive("a{,3}+"), Ok(vec![(1, "{,3}+".to_string())]));
        assert_eq!(possessive("a{,}+"), Ok(vec![(1, "{,}+".to_string())]));
        assert_eq!(possessive("a{,3}*+"), Err(5));
    }

    #[test]
    fn an_unterminated_brace_is_text_and_makes_no_possessive_modifier() {
        // `re` reads `{2,3` as text, so the `+` repeats the `3`.
        assert_eq!(possessive("a{2,3+"), Ok(vec![]));
        assert_eq!(possessive("a{2,3++"), Ok(vec![(5, "++".to_string())]));
        assert_eq!(possessive("a{ 2}+"), Ok(vec![]));
    }
}
