# Python API

The module is `rurex`. Names mirror Python's `re` module where the
engines share semantics; deliberate deviations are listed at the bottom
and recorded in ADR-0004 (revised). This document is the contract the
implementation is written against.

## Module attributes and functions

- `rurex.__version__` — package version (from Cargo metadata).
- `rurex.compile(pattern, flags=0) -> Pattern` — validate and compile
  once. The pattern's type selects the mode: `str` compiles a Unicode
  regex, `bytes` compiles a bytes regex.
- `rurex.compile_set(patterns, flags=0) -> RegexSet` — compile many
  patterns at once for single-pass membership matching.
- `rurex.escape(text) -> str | bytes` — escape all regex
  metacharacters (ASCII specials and whitespace; other characters
  pass through), mirroring `re.escape` for both types.
- `rurex.error` — exception raised for pattern errors; subclasses
  `Exception`, exactly like `re.error`.

Flags are a `RegexFlag` `IntFlag` mirroring `re`'s (Python 3.11+):
same members and values, short names (`I`, `M`, `S`, `U`, `X`, `A`,
`L`) as aliases, and `str(rurex.I)` renders as `rurex.IGNORECASE`.
`LOCALE` and `DEBUG` exist as constants like in `re` but raise
`ValueError` when used. `Pattern.flags` returns a plain int, exactly
like `re`'s.

Module-level convenience functions mirror `re`'s, with
`prefixmatch` alongside the historic `match` (both, exactly like
Python 3.15):

- `search(pattern, text, flags=0)`, `prefixmatch(...)`,
  `match(...)`, `fullmatch(...)`, `findall(...)`, `finditer(...)`
- `split(pattern, text, maxsplit=0, flags=0)`
- `sub(pattern, repl, text, count=0, flags=0)`,
  `subn(pattern, repl, text, count=0, flags=0)`
- `purge()` — clear the pattern cache

They are backed by a bounded pattern cache exactly like `re`'s:
keyed by pattern type, text, and flags; at most 512 entries with FIFO
eviction. Each thread additionally keeps its most recent hit in front
of the shared cache (compared by pattern bytes, no lock and no hashing),
and `purge()` clears that front cache as well. All error paths are
identical to `rurex.compile` since they share it (ADR-0006;
ADR-0002's compile-once advice still applies to hot loops, though a
module call is now within a few percent of a compiled pattern's).

## Flags

Int constants at the stdlib `re` bit values, so `re.IGNORECASE` and
friends can be passed directly:

| Constant          | Value | Effect                                                        |
|-------------------|-------|---------------------------------------------------------------|
| `IGNORECASE`/`I`  | 2     | case-insensitive matching                                     |
| `MULTILINE`/`M`   | 8     | `^`/`$` match at line boundaries                              |
| `DOTALL`/`S`      | 16    | `.` matches newlines                                          |
| `UNICODE`/`U`     | 32    | no-op for `str` (Unicode is the default), error for `bytes`   |
| `VERBOSE`/`X`     | 64    | whitespace and `#` comments ignored in the pattern            |
| `ASCII`/`A`       | 256   | ASCII-only `\w` `\d` `\s` `\b` and case folding (`str` only)  |

Validation mirrors CPython's `re._parser.fix_flags`, including its
messages: `UNICODE` with a `bytes` pattern raises `ValueError: cannot
use UNICODE flag with a bytes pattern`; `ASCII | UNICODE` raises
`ValueError: ASCII and UNICODE flags are incompatible`; `LOCALE` with
a `str` pattern raises CPython's message. Bits the engine cannot honor
are rejected loudly: `LOCALE` with `bytes` (`LOCALE is not supported
by the rurex engine`), `TEMPLATE` (1), `DEBUG` (128), and any unknown
bits (`unknown flag bits: 0x…`). `ASCII` on `bytes` is a no-op, as in
`re`. `Pattern.flags` reports the normalized value like `re` does:
`UNICODE` is forced on for `str` patterns compiled without `ASCII`.

There is no `SWAP_GREED` flag: swapped greediness is pattern syntax,
`(?U)a+?` (ADR-0004, revised).

## Pattern objects

`Pattern(pattern, flags=0)` is equivalent to `rurex.compile`.

Attributes: `pattern`, `flags`, `groups` (number of capture groups),
`groupindex` (name -> number mapping, read-only `mappingproxy` like
`re.Pattern.groupindex`).

Patterns compare by value — equal iff the pattern text (str vs bytes
distinguished) and the flags are equal — with a consistent `__hash__`,
so they work as dict keys exactly like `re.Pattern`. They are
weakref-able and typing-subscriptable (`rurex.Pattern[str]`,
`rurex.Match[str]`), like `re.Pattern`/`re.Match`. Unlike
`re.Pattern` (which cannot be instantiated directly),
`rurex.Pattern(...)` is public and equivalent to `rurex.compile`.

Methods. The five text methods accept `pos`/`endpos` logical bounds.
Exactly like `re`: `pos` only moves where the scan starts (`^`/`\A`
still anchor at the real text start, so `search(r'^b', 'ab', 1)` finds
nothing), and `endpos` behaves as if the text were truncated there.
Both are clamped to the text length first, a negative one reads as 0,
and an int beyond `Py_ssize_t` raises `OverflowError`; an `endpos`
below the clamped `pos` yields no match (an empty iterator for
`finditer`). `Match.pos` and `Match.endpos` are the clamped values (the
text length when no `endpos` was given), fixed when the match is built.
They are code-point indices for `str` and byte indices for `bytes`,
translated to engine byte offsets internally.

- `search(text, pos=0, endpos=None) -> Match | None` — first match
  anywhere in the window.
- `prefixmatch(text, pos=0, endpos=None) -> Match | None` — match
  anchored at the start of the window. The Python 3.15 preferred
  name; `match(...)` is the historic soft-deprecated name for the
  same method, exactly as in `re` (ADR-0007).
- `fullmatch(text, pos=0, endpos=None) -> Match | None` — the whole
  window must match.
- `is_match(text) -> bool` — cheap existence check, no Match built.
- `findall(text, pos=0, endpos=None) -> list` — strings for patterns
  without groups; tuples of group strings when the pattern has
  groups; unmatched groups are the empty string (like `re.findall`;
  `re.split` is the method that yields `None`).
- `finditer(text, pos=0, endpos=None) -> FindIter` — a lazy iterator
  of `Match`; the GIL is released around each scan step.
- `count(text, pos=0, endpos=None) -> int` — the number of matches in
  the window, exactly `len(finditer(text, pos, endpos))` and therefore
  `len(findall(...))`: same window, same left-to-right advancement,
  same zero-width rule. No `Match`, no capture group and no result
  value is built — one Rust pass over the window with the GIL released
  for a large one. **A rurex extension:** `re` has no equivalent, and
  `len(findall(text))` materialises one value per match for a number
  the caller usually discards (ADR-0020).
- `split(text, maxsplit=0) -> list` — splits on zero-width matches
  per Python 3.7+ `re` semantics.
- `sub(repl, text, count=0) -> str` — `repl` may be a string using
  `re` template syntax (`\1`, `\g<name>`, `\g<0>`) or a callable
  receiving each `Match`.
- `subn(repl, text, count=0) -> (str, int)`.
- `scanner(text, pos=0, endpos=None) -> SRE_Scanner` — successive
  `match()`/`search()` over one text, like `re.Pattern.scanner`
  (CPython's `_sre.SRE_Scanner`). The scanner exposes `.pattern`,
  `.search()` (next unanchored match) and `.match()` (next match
  anchored at the cursor).
  `SRE_Scanner` parity quirk preserved: a `match()` miss ends the
  scanner — every later `match()` and `search()` returns `None`
  (ADR-0026).

`Pattern` supports `copy`/`deepcopy` and pickling via `__reduce__`
(recompiles from `pattern` + `flags`; a compiled program is not
pickled). `repr(rx)` renders as `rurex.compile('a+')`, with flags when
non-default.

Zero-width matches follow CPython ≥3.7 semantics: after an empty
match at position `p`, iteration (`finditer`, `findall`, `split`,
`sub`, the scanners) retries at `p` requiring a non-empty match and
yields that before moving one unit past `p` — `re.findall(r'|b',
'abc')` is `['', '', 'b', '', '']`, like `re`. The retry runs on a
lazily built must-advance engine (a vendored PikeVM with an
empty-accept skip, `src/vendor/pikevm.rs`); patterns that never
match empty never build or invoke it.

Known divergence (by-design, same root cause as the vendored
suite's `test_bug_2537` entry): for a quantifier whose body can
match empty (`(|a)*`, `(a*)*`), CPython's empty-iteration loop
protection produces its own match sequence that no NFA engine
reproduces; rurex reports the engine's leftmost-first results
there (`re.findall(r'(a*)*', 'aaa')` is `['', '']` in `re`,
`['aaa', '']` in rurex).

## Scanner objects

`rurex.Scanner(lexicon, flags=0)` mirrors `re.Scanner` (ADR-0009):
`lexicon` is a sequence of `(pattern, action)` pairs combined into
one compound pattern `"(p1)|(p2)|..."`. `scan(string)` walks
anchored matches and applies the action of the branch that matched
(`m.lastindex - 1`): callable actions are invoked as
`action(scanner, token)` with the matched text (the last such match
is available as `scanner.match`), non-callable actions are used
as-is, `None` results are dropped, and a zero-width match stops the
scan. `scan` returns `(results, rest)`. Attributes: `scanner` (the
compiled compound `Pattern`), `lexicon`, `match`.

## Bytes mode

`bytes` patterns behave like `re`'s: character classes are ASCII-only
single bytes, and the default has no Unicode matching. The engine
superset remains available inside the pattern — a `(?u:...)` group
opts that region into UTF-8-aware matching, something `re` cannot do:

    rx = rurex.compile(rb"(?u:\w+)")
    # on b"caf\xc3\xa9" this matches the whole word (UTF-8 "café"),
    # while plain rb"\w+" stops at ASCII, like re.

Pattern text must be valid UTF-8 in both modes: a `bytes` pattern
containing raw non-UTF-8 bytes raises `rurex.error` (use `\xNN`
escapes, which under the ASCII default mean the raw byte).

Haystacks and `repl` accept any bytes-like object (`bytearray`,
`memoryview`, `array.array`, `bytes` subclasses), like `re`;
`Match.string` keeps the original object and `group()` returns plain
`bytes`. One-shot methods copy such inputs once per call; `finditer`
and `scanner` copy once at creation — iteration sees a snapshot, so
unlike `re` (which locks the buffer and raises `BufferError` on
resize during iteration), mutation is simply invisible to the
iterator.

## RegexSet objects

`rurex.compile_set(patterns, flags=0)` compiles any iterable of
patterns into a `RegexSet` that scans for all of them in a single
pass; the flags value applies to every pattern. The first pattern's
type sets the mode (`str` or `bytes`); a later pattern of the other
type raises `TypeError: patterns must be all str or all bytes`. An
empty pattern list is allowed and never matches. The v0 surface is
membership only (ADR-0004):

- `is_match(text) -> bool` — true if any pattern matches.
- `matches(text) -> list[bool]` — one boolean per pattern, in order.

No offsets, captures, or `pos`/`endpos` in v0. Text arguments follow
the same mode-mismatch `TypeError`s as `Pattern`, and a bad pattern
raises `rurex.error` with the full attribute set — `pattern` and
`pos` refer to the individual failing pattern.

## Match objects

Attributes: `re` (the Pattern), `string` (the original scanned text —
the Python object, not a re-encoded copy), `pos`, `endpos`,
`lastindex`, `lastgroup`, `regs` (legacy span table: `(start, end)`
per group, `(-1, -1)` for non-participating).

Methods and accessors:

- `group(*groups)`, `__getitem__(n)` — group by number or name; `0`
  is the whole match. Unmatched groups yield `None`.
- `groups(default=None) -> tuple`.
- `groupdict(default=None) -> dict` — named groups only.
- `start(group=0)`, `end(group=0)`, `span(group=0) -> (start, end)` —
  code-point offsets; unmatched groups yield `-1`.
- `expand(template) -> str` — expand an `re`-style template
  (`\1`, `\g<name>`, `\g<0>`) against this match.

`repr(m)` renders like `<rurex.Match span=(0, 2), match='aa'>`.

## Template errors

`sub`/`subn`/`expand` templates are parsed eagerly (before scanning,
like `re`): a bad template raises even when nothing matches. The
messages mirror `re` (`bad escape \q at position 0`, `invalid group
reference 1 at position 1`, `missing >, unterminated name`). One
CPPython quirk is preserved: an unknown name in `\g<name>` raises
`IndexError: unknown group name 'x'`, not `rurex.error`.

## Errors

Error messages and positions follow the Python 3.13+ `re` wording
on every interpreter version rurex supports (including the
3.11+ rule that global inline flags must lead the pattern).

`rurex.error` subclasses `Exception` like `re.error` and carries the
same attribute set: `msg` (short reason), `pattern` (the pattern that
failed), `pos`, `lineno`, `colno`. `rurex.error` and `rurex.PatternError`
are one class. Its `__name__` and `__qualname__` follow the running
interpreter's `re`: `error` before Python 3.13, `PatternError` from 3.13.
(Stdlib `re` has no `PatternError` attribute before 3.13; rurex exposes
it on every version; see
[adr/0024-pattern-error-name-by-version.md](adr/0024-pattern-error-name-by-version.md).)
Positions are
character indices for
`str` patterns and byte indices for `bytes` patterns, exactly as in
`re`. The exception message mirrors `re`'s formatting:
`"{msg} at position {pos}"`, with `(line L, column C)` for multi-line
patterns. Engine-limit errors (compiled program too large) have no
position: `pos`/`lineno`/`colno` are `None` and the message carries the
engine's text.

The structured positions come from parsing the pattern with
`regex-syntax` (the engine's own parser) when the engine rejects it;
messages and positions are rewritten to CPython's wording for every
case its test suite asserts (`tests/test_error_parity.py` locks them
differentially). Flag
problems are `ValueError` (bad arguments), pattern problems are
`rurex.error` — the same split `re` makes.

## Offsets

All public offsets — spans, `pos`/`endpos`, split points — are
code-point offsets into the Python text, exactly like `re`. The engine
works in UTF-8 byte offsets internally; the conversion happens inside
the Rust extension and never leaks (the rure-python lesson).

## Semantic differences from `re`

- No backreferences and no lookaround: patterns using them fail to
  compile with `rurex.error`.
- Conditional groups `(?(ref)yes|no)` are not supported either, so a
  valid one fails to compile. An *invalid* one is rejected before the
  engine ever sees it, with CPython's own message and position —
  `(?(0)…)` is `bad group number`, a name that is not an identifier is
  `bad character in group name '…'`, a reference to an unopened name or
  to a group number above the pattern's count is `unknown group name` /
  `invalid group reference N`, and a third branch is `conditional
  backref with more than two branches` — exactly as `re` reports them.
- When `endpos < pos` no match is found, for every method. CPython's
  `match`/`prefixmatch` and scanner `match()` still match for some
  patterns on that empty window (`compile("").match("abcd", 1, 0)`, `\b`),
  contrary to its own docs; rurex does not reproduce that quirk.
- `prefixmatch` is the preferred name for `re.match`, which also
  ships as `match` (soft deprecated, like Python 3.15; ADR-0007).
- `Pattern.count(text, pos=0, endpos=None)` is an addition, not a
  divergence in behaviour: there is no `re.Pattern.count`, nothing in
  `re`'s surface changes, and the module namespace stays `re`'s (no
  module-level `rurex.count`). Use it where `re` code writes
  `len(re.findall(...))`; ADR-0020 records why.
- `fullmatch` with `pos > 0` on patterns containing an explicit
  `^`/`\A` anchors at the window start instead of failing (the
  anchored fallback variant operates on the window); plain
  `fullmatch(text)` is unaffected.
- `re`'s absolute-end anchor `\Z` is spelled `\z` by the engine;
  `\Z` in a pattern is a compile error. `\A` works as in `re`.
- `$` matches at the end of the haystack only — unlike `re`, not
  before a trailing newline (emulate `re`'s `$` with `\n?$`).
- Octal escapes (`\101`) are not supported; the engine rejects them
  (with a backreference hint) rather than silently reinterpreting
  them. Use `\xNN`/`\u{..}`.
- Pattern text must be valid UTF-8, including for `bytes` patterns
  (raw non-UTF-8 bytes in the pattern are rejected; `\xNN` escapes
  produce raw-byte matching under the ASCII default).
- Under `VERBOSE`, the engine ignores Unicode whitespace (e.g.
  `\x85`, `\xa0`); `re` ignores ASCII whitespace only.
- Stacked quantifiers (`a**`, `a*{1,2}`) are rejected as
  `multiple repeat`, like `re`. The one divergence: `a*+` is
  possessive in `re` (3.11+) but compiles here as nested repetition
  — possessive semantics are unsupported (ADR-0002).
- Global inline flags must lead the pattern (`a(?i)b` raises
  `global flags not at the start of the expression`, like
  Python 3.11+); scoped groups (`(?i:...)`) are legal anywhere.
- **Lone surrogates in a `str` haystack are matched, like `re`.** The
  engine works on UTF-8, which cannot encode U+D800..U+DFFF, so each
  lone surrogate is mapped to a private-use stand-in (U+F0000 plus the
  surrogate offset) while matching and restored when a result string is
  built. Private-use characters are indistinguishable from surrogates
  across `re`'s whole class vocabulary (not `\w`, `\d`, `\s`, matched
  by `.` and negated classes, no case mapping), and the mapping is one
  code point per code point, so spans and `pos`/`endpos` are unchanged.
  Two corners still raise `UnicodeEncodeError` rather than risk a
  wrong answer: a haystack that holds both a lone surrogate and a real
  character from that stand-in block, in either order (a block
  character alone is ordinary text and matches like `re`); and a
  haystack that holds a lone surrogate when the pattern names the
  block (literally or through a `\x{...}` escape) or asks for `\p{Co}`.
  Such a pattern compiles and matches every other haystack normally.
  (The engine rejects `\p{Cs}` at compile time.) A pattern that itself
  contains a surrogate is rejected at compile time (pattern-side parity
  is a separate task).
  Strings without a surrogate are untouched, so the fast paths and
  their cost are unchanged. `sub`/`subn` restore only text taken from
  the haystack (the gaps and group copies); a `str` `repl` or callable
  result is used as given, lone surrogates and stand-in-block
  characters included. Adjacent lone surrogates in a result stay two
  code points, as in `re` (see
  [adr/0023-surrogate-pass-utf8-results.md](adr/0023-surrogate-pass-utf8-results.md)).
- Capture groups inside an unbounded loop report the engine's last
  successful iteration; `re` can re-enter a loop body for a final
  empty iteration (`^((x|y)*)*` group 1 is `""` in `re`, `"xyy"`
  here).
- Methods take the `re` keyword names (`string`, `pos`, `endpos`,
  `maxsplit`, `repl`, `count`) so keyword call sites port directly.
- `LOCALE` is unsupported on both pattern types (the engine has no
  locale mode); `re` allows it on bytes.
- Unicode is always on for `str` patterns; `\p{...}` Unicode classes
  and `(?P<name>...)` named groups are available. For `bytes`
  patterns Unicode classes require a `(?u:...)` group (see Bytes
  mode).
- The engine guarantees linear-time matching; catastrophic
  backtracking is impossible by construction.
