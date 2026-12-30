# rurex — faster, linear-time regular expressions for Python with a re-compatible API

[![CI](https://github.com/lorien/rurex/actions/workflows/ci.yml/badge.svg)](https://github.com/lorien/rurex/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/rurex.svg)](https://pypi.org/project/rurex/)

Python bindings to the Rust [`regex`](https://crates.io/crates/regex)
crate. rurex provides a `re`-compatible API and guarantees linear-time
matching, so catastrophic backtracking (ReDoS) cannot occur, even on
untrusted patterns or input.

It is often faster than `re` for scanning and extraction. See
Performance below for choosing between `str` and `bytes`.

## Installation

```sh
pip install rurex
```

Binary wheels ship for Linux (x86_64 and aarch64, glibc 2.28+) across
CPython 3.10–3.15, plus `abi3` fallback and free-threaded (`3.14t`,
`3.15t`) wheels. Other platforms install from source and need a
[Rust toolchain](https://rustup.rs):

```sh
git clone https://github.com/lorien/rurex
cd rurex
pip install .
```

## Quick start

### Matching and groups

```python
import rurex

rx = rurex.compile(r"(?P<year>\d{4})-(\d{2})", rurex.IGNORECASE)

rx.search("released 2024-10-07")      # first match anywhere
rx.prefixmatch("2024-10-07: log")     # anchored at the start
rx.fullmatch("2024-10")               # the whole string must match

m = rx.search("released 2024-10-07")
m["year"], m.span(1)                  # ('2024', (9, 13))
m.group(0, 2), m.groupdict()          # ('2024-10', '10'), {'year': '2024'}
```

`prefixmatch()` is the Python 3.15 preferred name for `match()`; both
methods have identical behavior, as they do in Python 3.15.

### Searching, replacing, and iterating

```python
rurex.findall(r"\d+", "a1b22c333")                   # ['1', '22', '333']
[m.span() for m in rurex.finditer(r"a*", "baac")]    # [(0, 0), (1, 3), (3, 3), (4, 4)]

rurex.split(r"[\s,]+", "a b, c")                     # ['a', 'b', 'c']
rurex.sub(r"(\w+) (\w+)", r"\2 \1", "hello world")   # 'world hello'
rurex.subn(r"a", "b", "banana", count=2)             # ('bbnbna', 2)

rurex.search(r"\d+", "ab123").span()                 # (2, 5)
```

Module-level functions mirror `re` and use a bounded pattern cache, just
like `re`.

### Many patterns in one pass

```python
patterns = rurex.compile_set([r"\d+", r"[a-z]+"])
patterns.is_match("abc 12")  # True
patterns.matches("abc 12")   # [True, True]
```

### Bytes

```python
data = "café".encode()                              # b'caf\xc3\xa9'
rurex.findall(rb"\w+", data)                        # [b'caf']
rurex.compile(rb"(?u:\w+)").search(data).group()    # b'caf\xc3\xa9'
```

Bytes patterns use ASCII semantics like `re`. A `(?u:...)` group opts a
region into UTF-8-aware matching.

### Compile errors

Unsupported constructs fail at compile time:

```python
rurex.compile(r"(\w+)\1")
# raises rurex.error: backreferences are not supported at position 5
```

## Compatibility with `re`

`import rurex as re` is a drop-in for patterns that use supported
syntax. Names, flags, keyword arguments, `Match` behavior, error
messages, and error positions follow `re`. Compatibility is checked
continuously against a pinned copy of CPython's `re` test suite and a
differential suite. This section summarizes the main porting
differences; see [spec/docs/api.md](spec/docs/api.md) for the complete
contract.

### Pattern syntax not supported

These constructs raise `rurex.error` at compile time:

- Lookaround: `(?=...)`, `(?!...)`, `(?<=...)`, `(?<!...)`
- Backreferences: `\1`, `(?P=name)`
- Conditional groups: `(?(1)yes|no)`
- Atomic groups: `(?>...)`
- `\Z`; use `\z` for the absolute-end anchor
- Octal escapes such as `\101`; use `\xNN`

Invalid flag combinations raise `ValueError` before the signed 32-bit
range check can raise `OverflowError`. `LOCALE` is unsupported. Negative
masks preserve `DEBUG`, bit 1 and unknown bits without enabling debug
output or template semantics. Non-negative masks reject those bits.
`rurex.error` and
`rurex.PatternError` are the same class; the name shown in tracebacks
follows the running interpreter's `re` (`error` before Python 3.13,
`PatternError` from 3.13).

### Patterns that compile with different behavior

- Possessive quantifiers (`a*+`) compile as nested repetition with
  different semantics instead of being rejected. Each one, including
  in `compile_set` and a `Scanner` lexicon, emits a
  `rurex.PossessiveQuantifierWarning`. Turn it into an error while
  porting with
  `warnings.simplefilter("error", rurex.PossessiveQuantifierWarning)`.
- `$` matches only at the end of the haystack, not before a trailing
  newline. Use `\n?$` to emulate `re`.
- Under `VERBOSE`, Unicode whitespace outside a character class is
  ignored too (`re` ignores ASCII whitespace only).
- Capture groups inside an unbounded loop report the engine's last
  successful iteration: `^((x|y)*)*` gives `"xyy"` for group 1 where
  `re` gives `""`.

Other edge cases include narrower group-name characters, `endpos < pos`,
`fullmatch` with `pos > 0` and explicit anchors, `ASCII` class limits,
and lone-surrogate handling. The complete list is in
[spec/docs/api.md](spec/docs/api.md).

### Beyond `re`

- **Unicode-first:** `\p{Greek}`-style classes and full case folding
  are available by default.
- **`RegexSet`:** compile many patterns and scan for all of them in one
  pass.
- **Bytes with an opt-in:** `(?u:...)` adds UTF-8-aware matching inside
  bytes patterns.
- **`Pattern.count()`:** count matches without building result objects.

## Why linear time?

`re` is a backtracking engine. For patterns such as `(a+)+b` on
adversarial input, matching time grows exponentially, which is the
classic ReDoS denial-of-service risk. rurex compiles patterns to finite
automata and guarantees *O(m·n)* worst-case time, where m is the
pattern size and n is the input size. Constructs that cannot fit that
guarantee, such as backreferences and lookaround, are rejected rather
than offered with weaker worst-case behavior.

## Performance: `str` vs `bytes`

The rurex engine matches UTF-8 directly. CPython stores `str` as UCS-1,
UCS-2, or UCS-4, so a non-ASCII `str` may be transcoded to UTF-8;
`bytes` input needs no conversion. Workload matters:

- **Large documents and long scans:** rurex leads on both `str` and
  `bytes` and scales with worker threads once operations are large
  enough to release the GIL.
- **Many short non-ASCII `str` inputs scanned once:** `re` can be
  faster single-threaded because rurex pays for per-call encoding. On
  free-threaded Python, higher worker counts can also favor `re` for
  short texts in both forms.
- **UTF-8 data that is already bytes:** prefer bytes patterns for files,
  network payloads, JSONL, and log streams. This avoids conversion;
  rurex leads single-threaded, while the short-text caveat above still
  applies under free-threaded multi-worker use.

For methodology, measurements, and thread scaling, see:

- [docs/benchmarks.md](docs/benchmarks.md)
- [docs/telegram-benchmark.md](docs/telegram-benchmark.md)
- [docs/homepage-benchmark.md](docs/homepage-benchmark.md)

## Development

```sh
python -m venv .venv && source .venv/bin/activate
pip install maturin pytest 'tomli; python_version < "3.11"'
make build      # release build
make test
make check      # fmt, docs, clippy, cargo test, full conformance suite
```

Design documents live in [`spec/docs/`](spec/docs/index.md), and the API
contract is [`spec/docs/api.md`](spec/docs/api.md). CI runs fmt, clippy,
and the full test suite across Python 3.10–3.15 on every push.

## License

MIT — see [LICENSE](LICENSE).
