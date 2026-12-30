# Python API

The module is `rurex`. Names mirror Python's `re` module where the
engines share semantics; deliberate deviations are listed at the bottom.
This document is the contract the implementation is written against.

## Module attributes and functions

- `rurex.__version__` — package version (from Cargo metadata).
- `rurex.compile(pattern, flags=0) -> Pattern` — validate and compile
  once. The pattern's type selects the mode: `str` compiles a Unicode
  regex, `bytes` compiles a bytes regex.
- `rurex.compile_set(patterns, flags=0) -> RegexSet` — compile many
  patterns at once for single-pass membership matching.
- `rurex.escape(pattern) -> str | bytes` — escape all regex
  metacharacters (ASCII specials and whitespace; other characters
  pass through), mirroring `re.escape` for both types.
- `rurex.error` — exception raised for pattern errors; subclasses
  `Exception`, exactly like `re.error`.
- `rurex.PossessiveQuantifierWarning` — `UserWarning` subclass emitted
  when a pattern uses a possessive quantifier.

Flags are a `RegexFlag` `IntFlag` mirroring `re`'s (Python 3.11+):
same members and values, short names (`I`, `M`, `S`, `U`, `X`, `A`,
`L`) as aliases, and `str(rurex.I)` renders as `rurex.IGNORECASE`.
`LOCALE` and `DEBUG` exist as constants. See the flag rules below for
negative masks. `Pattern.flags` returns a plain int.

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
of the shared cache (compared by pattern type and bytes, no lock and
no hashing), and `purge()` clears that front cache as well. All error paths are
identical to `rurex.compile` since they share it. The compile-once
advice still applies to hot loops, though a module call is now within a
few percent of a compiled pattern's.

## Flags

Int constants at the stdlib `re` bit values, so `re.IGNORECASE` and
friends can be passed directly:

| Constant          | Value | Effect                                                        |
|-------------------|-------|---------------------------------------------------------------|
| `NOFLAG`          | 0     | no flags (the explicit default)                               |
| `IGNORECASE`/`I`  | 2     | case-insensitive matching                                     |
| `MULTILINE`/`M`   | 8     | `^`/`$` match at line boundaries                              |
| `DOTALL`/`S`      | 16    | `.` matches newlines                                          |
| `UNICODE`/`U`     | 32    | no-op for `str` (Unicode is the default), error for `bytes`   |
| `VERBOSE`/`X`     | 64    | whitespace and `#` comments ignored in the pattern            |
| `ASCII`/`A`       | 256   | ASCII-only `\w` `\d` `\s` `\b` and case folding (`str` only)  |

`compile` and the cached module functions reject nonzero flags with a
compiled pattern, even for integers outside the signed 32-bit range.
For source patterns, `src/flags.rs:translate_arg` checks mode conflicts
before that range. A `str` pattern rejects `LOCALE` and the combination
`ASCII | UNICODE`. A `bytes` pattern rejects `UNICODE` and the combination
`ASCII | LOCALE`. These raise `ValueError` even for mixed flags like
`1 | 4` on `str`. The range error is `OverflowError` with the message
`Python int too large to convert to C int`.

Within range, rurex rejects `LOCALE` on bytes even by itself. Non-negative
masks also reject `TEMPLATE` (1), `DEBUG` (128) and unknown bits with
`ValueError`. Negative masks preserve those bits in two's complement
without enabling template semantics or debug output. `Pattern.flags`
reports the signed mask with `UNICODE` set for `str` without `ASCII`.
For example, `-512` becomes `-480` on `str` and stays `-512` on `bytes`.
`ASCII` alone has no effect on bytes matching.

In a Unicode `str` pattern `\s` and `\S` follow `str.isspace()`, like
`re`: `\s` includes U+001C-U+001F, which the engine's own `\s` (the
Unicode `White_Space` property) does not. The compile step rewrites them;
`Pattern.pattern` still returns the text you passed. `bytes`
patterns and `ASCII` mean `[ \t\n\r\f\v]`, as in `re`.

`ASCII` (and a scoped `(?a:`) limits `\w` `\d` `\s` `\b` `\B` and case
folding to ASCII and nothing else, as in `re`: `\S` `\W` `\D`, `[^a]`,
`.` and non-ASCII characters or `\xe9` escapes still match any code point,
and `IGNORECASE` folds only the ASCII letters (not `K` with U+212A, nor
`é` with `É`). The compile step arranges this in any non-Unicode
region of a `str` pattern: the `ASCII` flag, `(?a:`, and the
engine's own `(?-u:`, which `re` rejects but rurex accepts. `(?-u:.)`
matches any code point and `(?-u:\xFF)` matches U+00FF.

There is no `SWAP_GREED` flag: swapped greediness is pattern syntax,
`(?U)a+?`.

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
  same method, exactly as in `re`.
- `fullmatch(text, pos=0, endpos=None) -> Match | None` — the whole
  window must match.
- `is_match(text) -> bool` — cheap existence check, no Match built.
- `findall(text, pos=0, endpos=None) -> list` — strings for patterns
  without groups; tuples of group strings when the pattern has
  groups; unmatched groups are the empty string (like `re.findall`;
  `re.split` is the method that yields `None`).
- `finditer(text, pos=0, endpos=None) -> FindIter` — a lazy iterator
  of `Match`, with the same results as `re`. A pull finds the one match
  asked for and keeps the GIL, like `re`, until the scan has covered 4 KB.
  After that it scans ahead of the caller (as many matches as it has found
  so far, up to 1024) and releases the GIL once per batch, not once per
  match. A caller that stops early has found at most twice the matches it
  took. For a pattern that needs no look-ahead past a match's end, the
  search for the extra ones starts no match more than 64 KiB past the end of
  the first match of its batch, so it does not read the rest of the text; a
  pattern that reads on after a match (`a.*z|a`) can still read to the end
  of the text for each match. This happens only after the GIL was released.
  The scan reads a snapshot of a bytes-like `text` made at
  creation, so a later write is not seen. The cold `str` transcode at
  creation can release the GIL too.
- `count(text, pos=0, endpos=None) -> int` — the number of matches in
  the window, exactly `len(finditer(text, pos, endpos))` and therefore
  `len(findall(...))`: same window, same left-to-right advancement,
  same zero-width rule. No `Match`, no capture group and no result
  value is built — one Rust pass over the window with the GIL released
  for a large one. **A rurex extension:** `re` has no equivalent, and
  `len(findall(text))` materialises one value per match for a number
  the caller usually discards.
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
  anchored at the cursor). `.search()` scans ahead like `finditer` and
  `.match()` does not: it drops the matches found ahead and matches at
  the cursor, so mixing the two gives `re`'s answers.
  `SRE_Scanner` parity quirk preserved: a `match()` miss ends the
  scanner — every later `match()` and `search()` returns `None`.

`Pattern` supports `copy`/`deepcopy` and pickling via `__reduce__`
(recompiles from `pattern` + `flags`; a compiled program is not
pickled). `repr(rx)` renders as `rurex.compile('a+')`, with flags when
non-default. Negative masks include a signed hexadecimal remainder.
For example, `rurex.compile('a', int(rurex.ASCII)|-0x200)` preserves
`-256` by doing the final bitwise OR on plain integers.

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

`rurex.Scanner(lexicon, flags=0)` mirrors `re.Scanner`:
`lexicon` is a sequence of `(pattern, action)` pairs combined into
one compound pattern `"(p1)|(p2)|..."`. `scan(string)` walks
anchored matches and applies the action of the branch that matched
(`m.lastindex - 1`): callable actions are invoked as
`action(scanner, token)` with the matched text (the last such match
is available as `scanner.match`), non-callable actions are used
as-is, `None` results are dropped, and a zero-width match stops the
scan. `scan` returns `(results, rest)`. Attributes: `scanner` (the
compiled compound `Pattern`), `lexicon`, `match`.

An empty lexicon is accepted here, where `re.Scanner([])` raises
`RuntimeError: invalid SRE code` on 3.10 through 3.15: CPython builds
a compound `BRANCH` with no alternatives, and `_sre.compile` rejects
it. An empty lexicon is a valid empty sequence of `(pattern, action)`
pairs, so `rurex.Scanner([])` builds the empty compound pattern and
scans to nothing: `rurex.Scanner([]).scan("abc")` is `([], 'abc')`.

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
`bytes`. An exact `bytes` is read in place; an instance of a `bytes`
subclass is read through its buffer, so an overridden `__buffer__` (PEP
688, Python 3.12+) is honored as in `re` for the haystack, for `repl`,
and for `Match` reads of the haystack. A bytes-subclass template passed
to `expand` still uses the object's internal storage, as `re` does.
`Match` reads (`group`, `groups`, `groupdict`, `m[...]`, `expand`) copy
only the slice they return and see the object's current contents,
clamped to its current length, as `re` does. A read holds its own short
export while copying; on a free-threaded build a concurrent
`ctypes.resize` can still move or free a ctypes array, or a memoryview
over one, during that copy. One-shot methods
(`search`, `match`, `fullmatch`, `findall`, `split`, `sub`, `subn`,
`count`, `is_match`, the module-level forms and `RegexSet`'s methods)
read such an input in place and do not copy it, so
`p.match(buf, pos)` in a loop over a
`bytearray` costs the same at any buffer size. As in `re`,
the buffer is exported for the call: while it runs, resizing the object
(from a callable `repl`, or another thread on a free-threaded build) raises
`BufferError` when the backing memory owner honors exports (`bytearray`,
`array.array`, `mmap`, and memoryviews over them; `ctypes.resize` does not,
including through a memoryview over a ctypes array). Writes to the contents
are not blocked. A haystack whose backing memory owner ignores exports
is unsupported during a scan or a `Match` read: a ctypes array, or a
memoryview over one, can still be resized while the export is held, so
the bytes rurex reads can be moved or freed while the call runs. On a
free-threaded build the same applies to the `finditer`/scanner snapshot
copy, which takes its short export through `bytes_like`. An exception
raised by a haystack's `__buffer__` is reported as the same `TypeError`
`re` raises, and the exporter is asked once; a template `repl`'s
exception keeps its own type and message, as in `re`. A callable's
returned exporter still takes rurex's `TypeError` message, matching
`re`'s type but not its wording. A one-shot scan (`search`, `count`, ...)
over any buffer but a `memoryview` of a `bytes` object keeps the GIL (a
read-only mmap or NumPy view can still sit over writable memory), so on a
GIL build no other Python thread writes the buffer meanwhile, and only
`bytes` data lets other threads run during a long one-shot scan. `finditer`
and the scanner scan a snapshot (below), so they can release the GIL over
any bytes-like input. A callable `repl` can still write the buffer between
steps.
On a free-threaded build a thread that writes the buffer during a scan
can make its results wrong or inconsistent. That is formally undefined
behavior in Rust terms and the same exposure as `re` there; for a
haystack whose backing memory owner honors exports, the scan does not
read outside the buffer, because the export prevents a resize. A ctypes
array, or a memoryview over one, can still move or free it, from a
callable `repl` in `sub`/`subn` on any build or from another thread on a
free-threaded build, so the scan can read freed memory. Unlike `re`,
which raises
`TypeError` for a non-contiguous buffer (for example
`memoryview(b"abcd")[::2]`), rurex accepts it and reads a copy of its
bytes in C order. The abi3 fallback wheel copies every bytes-like
input, because the stable ABI has no buffer access before Python 3.11.
`finditer` and `scanner` copy once at creation — iteration sees a
snapshot, so unlike `re` (which locks the buffer and raises
`BufferError` on resize during iteration), mutation is simply invisible
to the iterator. Threads may pull from one `finditer` iterator or one
scanner, and every match goes to exactly one caller. As in `re`, the calls
run one at a time while the interpreter has a GIL (a pull that finds
another one running waits), and without one (a free-threaded build, unless
`PYTHON_GIL=1`) the second caller raises ValueError "regular expression
scanner already executing".

## RegexSet objects

`rurex.compile_set(patterns, flags=0)` compiles any iterable of
patterns into a `RegexSet` that scans for all of them in a single
pass; the flags value applies to every pattern. The first pattern's
type sets the mode (`str` or `bytes`); a later pattern of the other
type raises `TypeError: patterns must be all str or all bytes`. An
empty pattern list is allowed and never matches. The v0 surface is
membership only:

- `is_match(text) -> bool` — true if any pattern matches.
- `matches(text) -> list[bool]` — one boolean per pattern, in order.

No offsets, captures, or `pos`/`endpos` in v0. Text arguments follow
the same mode-mismatch `TypeError`s as `Pattern`, and a bad pattern
raises `rurex.error` with the full attribute set — `pattern` and
`pos` refer to the first invalid pattern in list order. A set-level
error, such as the engine's size limit for the patterns together, names
no single pattern, so `pattern` and `pos` are `None`. A stacked
quantifier in any pattern is `multiple repeat`, as in `compile`.

## Match objects

Attributes: `re` (the Pattern), `string` (the original scanned text —
the Python object, not a re-encoded copy), `pos`, `endpos`,
`lastindex`, `lastgroup`, `regs` (legacy span table: a tuple of
`(start, end)` per group, `(-1, -1)` for non-participating).

Methods and accessors:

- `group(*groups)`, `__getitem__(n)` — group by number or name; `0`
  is the whole match. Unmatched groups yield `None`.
- `groups(default=None) -> tuple`.
- `groupdict(default=None) -> dict` — named groups only.
- `start(group=0)`, `end(group=0)`, `span(group=0) -> (start, end)` —
  code-point offsets; unmatched groups yield `-1`.
- `expand(template) -> str` — expand an `re`-style template
  (`\1`, `\g<name>`, `\g<0>`) against this match.

A group covering the whole haystack returns that object itself for an
exact `str`/`bytes`, and a plain copy for a subclass.

`repr(m)` renders like `<rurex.Match span=(0, 2), match='aa'>`.

## Template errors

`sub`/`subn`/`expand` templates are parsed eagerly (before scanning,
like `re`): a bad template raises even when nothing matches. The
messages mirror `re` (`bad escape \q at position 0`, `invalid group
reference 1 at position 1`, `missing >, unterminated name`). A group
name in `\g<...>` is validated first: an empty name is `missing group
name`, and a malformed name is `bad character in group name '1a'` at
the first character inside `<` (`bytes` templates show non-ASCII bytes
escaped). One CPython quirk is preserved: a valid but unknown name in
`\g<name>` raises `IndexError: unknown group name 'x'`, not
`rurex.error`.

A template that parses is cached on its pattern (16 per pattern, oldest
dropped first), so repeating `sub`, `subn` or `expand` with it does not
parse it again; a template that fails is never cached and raises the same
error on every call.

## Errors

Error messages and positions follow the Python 3.13+ `re` wording
on every interpreter version rurex supports (including the
3.11+ rule that global inline flags must lead the pattern). The one
exception is the `TypeError` for a haystack that is not a buffer
(`expected string or bytes-like object`): like `re`, it appends
`, got '<type>'` only from Python 3.11.

`rurex.error` subclasses `Exception` like `re.error` and carries the
same attribute set: `msg` (short reason), `pattern` (the pattern that
failed), `pos`, `lineno`, `colno`. `rurex.error` and `rurex.PatternError`
are one class. Its `__name__` and `__qualname__` follow the running
interpreter's `re`: `error` before Python 3.13, `PatternError` from 3.13.
(Stdlib `re` has no `PatternError` attribute before 3.13; rurex exposes
it on every version.)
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
- Group names follow the engine's capture-name characters, which are
  narrower than `re`'s `str.isidentifier()`: a name containing a
  combining mark, ZWNJ or ZWJ is rejected, though `re` accepts it. A
  name `re` rejects (`(?P<a²>a)`) gets `re`'s message.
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
  patterns on that empty window (`compile("").match("abcd", 1, 0)` on
  every version; from Python 3.14 also `\b` or `\B`, depending on the
  character before `pos`), contrary to its own docs; rurex does not
  reproduce that quirk.
- `prefixmatch` is the preferred name for `re.match`, which also
  ships as `match` (soft deprecated, like Python 3.15).
- `Pattern.count(text, pos=0, endpos=None)` is an addition, not a
  divergence in behaviour: there is no `re.Pattern.count`, nothing in
  `re`'s surface changes, and the module namespace stays `re`'s (no
  module-level `rurex.count`). Use it where `re` code writes
  `len(re.findall(...))`.
- `fullmatch` with `pos > 0` on patterns containing an explicit
  `^`/`\A` anchors at the window start instead of failing (the
  whole-window engine operates on the window); plain
  `fullmatch(text)` is unaffected.
- Under `ASCII` (or `(?a:`) in a `str` pattern, a class that needs Unicode
  matching (it is negated, holds `\S`, `\W` or `\D`, or has a member above
  U+007F) and that holds an unescaped `[`, `&&`, `--` or `~~` fails to
  compile, although `re` accepts it: the engine reads those as nested
  classes and set operators, so the rewrite leaves the class alone.
  Examples: `[^a&&b]`, `[^+--]`, `[a[^b]]`. Escape the character
  (`[^a\&&b]`, `[^+\-\-]`, `[a\[^b]]`). Without `ASCII` such a class
  compiles, with the engine's meaning.
  This limit is intentional. `re` reads these characters as literals, so
  a pattern from `re` that compiled with the engine's meaning would match
  different text without an error. The compile error makes the user
  check the pattern.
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
- `[]-a]` and `[^]-a]` hold a range from `]` to `a` in `re` and the three
  members `]`, `-` and `a` in the engine, with or without `VERBOSE`.
- Under `VERBOSE` (the flag, or `(?x)` and `(?x:` in the pattern), a
  character class reads whitespace and `#` as members, as `re` does:
  `[a ]` matches a space, `[a#]` a `#`, `[ -#]` is the range from space to
  `#`, `[ ^a]` is no negation, and an escaped space or `\#` is the same
  member. This holds for `str` and `bytes` patterns, with or without
  `ASCII`, in `compile` and in `compile_set`
  (`flags::spell_as_re`, called by `flags::engine_text`).
  Three differences remain:
  - Outside a class the engine's rules stand: it ignores Unicode
    whitespace (e.g. `\x85`, `\xa0`), where `re` ignores ASCII whitespace
    only.
  - A class that holds an unescaped `[`, `&&`, `--` or `~~` keeps the
    engine's reading under `VERBOSE` too (see the `ASCII` entry above):
    the engine skips the whitespace and `#` comments in it, and `re` reads
    them as members. `[a [b] ]` is a class of `a` and `b`.
  - A `bytes` class that holds a non-ASCII character is read as the
    engine reads it: the engine rejects such a character, except Unicode
    whitespace, which it skips under `VERBOSE` (a class holding the two
    UTF-8 bytes of U+00A0 matches neither byte). Write those bytes as
    `\xNN` escapes.
- Stacked quantifiers (`a**`, `a*{1,2}`) are rejected as
  `multiple repeat`, like `re`, in `compile`, the module functions and
  each pattern of `compile_set`. The scan finds a counted quantifier by
  the same rule as the braces entry below. Stacking has two remaining
  divergences: a later stacked quantifier is reported when the pattern's
  first error is another one (`?[a]{2,3}{2}` says `multiple repeat at
  position 9` where `re` says `nothing to repeat at position 0`;
  `)[a]**` says `multiple repeat at position 5` where `re` says
  `unbalanced parenthesis at position 0`); and `a*+` is possessive in
  `re` (3.11+) but compiles here as nested repetition — possessive
  semantics are unsupported. Each possessive
  modifier (`*+`, `++`, `?+`, `{m,n}+`) emits one
  `rurex.PossessiveQuantifierWarning` at compile time, naming the
  operator, its position and the nested repetition. That
  holds for every pattern of `compile_set` too, with the position in
  that pattern and the pattern's index in the list ("at position 1 of
  the pattern at index 3"). A `Scanner` lexicon warns the same way, with
  the position in the entry as written and the entry's index in the
  lexicon, not the position in the compound pattern. The warning
  reports the caller's file and line, also for the module functions,
  `compile_set` and `Scanner`; a pattern
  served from the module cache does not warn again. Filter it with
  `warnings` like any other, for example
  `warnings.simplefilter("error", rurex.PossessiveQuantifierWarning)`;
  `python -W error::rurex.PossessiveQuantifierWarning` works only when
  `rurex` is importable at interpreter start (Python ignores the option
  otherwise). The scan reads the `VERBOSE` flag and scoped
  `(?x:`/`(?-x:` groups as `re` does: the modifier must
  directly follow its quantifier, so under `VERBOSE`, `a* +` and `a* ?`
  are a second repeat and raise `multiple repeat`, as in `re`, while
  `a *+` warns.
- `{` is read as `re` reads it. It starts a counted quantifier only as
  `{n}`, `{n,}`, `{,n}`, `{n,m}` or `{,}`, with ASCII digits and no space
  inside, even under `VERBOSE`. Any other `{` is a literal character:
  `a{2, 3}`, `a{ 2}`, `a{}`, `a{1` and `{` match their own text, and under
  `VERBOSE` the whitespace and comments in it are dropped as usual, so
  `a{2, 3}` matches `a{2,3}`. `{,n}` is `{0,n}` and `{,}` is `{0,}`.
  rurex rewrites the text for the engine only: `Pattern.pattern` does
  not change, and the rewrite moves no error position. This holds for
  `str` and `bytes`, in `compile`, `compile_set` and `Scanner`
  (`flags::spell_as_re`). A possessive form such as `a{,3}+` still differs
  from `re` on more than three `a`s, because it is a nested repetition
  (see the stacked-quantifiers entry above). Three other differences remain:
  - Braces that belong to an engine escape keep the engine's reading:
    `\x{41}`, `\u{..}`, `\U{..}`, `\p{..}` and `\P{..}`, which `re`
    rejects, and the word boundaries `\b{start}`, `\b{end}`,
    `\b{start-half}` and `\b{end-half}`. `re` reads the last four as `\b`
    and then literal text. Write `\b\{start}` for that meaning.
  - The engine repeats an assertion, which `re` refuses as `nothing to
    repeat`: `^{,3}` and `\b{2}` compile, as `^*` does.
  - In a `bytes` pattern, any quantifier after a non-ASCII UTF-8 literal
    repeats the whole character, where `re` repeats its last byte:
    `"é{2}".encode()` matches `"éé".encode()` only in rurex.
- Global inline flags must lead the pattern (`a(?i)b` and `((?i)a)`
  raise `global flags not at the start of the expression`, like
  Python 3.11+, also under `VERBOSE` with space after the `(`); scoped
  groups (`(?i:...)`) are legal anywhere.
- **Lone surrogates in a `str` haystack are matched, like `re`.** The
  engine works on UTF-8, which cannot encode U+D800..U+DFFF, so each
  lone surrogate is mapped to a private-use stand-in (U+F0000 plus the
  surrogate offset) while matching and restored when a result string is
  built. Private-use characters are indistinguishable from surrogates
  across `re`'s whole class vocabulary (not `\w`, `\d`, `\s`, matched
  by `.` and negated classes, no case mapping), and the mapping is one
  code point per code point, so spans and `pos`/`endpos` are unchanged.
  Two corners still raise `UnicodeEncodeError` rather than risk a
  wrong answer: a call whose `[pos, endpos)` window (and the character
  before `pos`) holds both a lone surrogate and a real character from
  that stand-in block, in either order (a block character alone is
  ordinary text and matches like `re`); and a haystack whose window
  holds a lone surrogate when the pattern names the block (literally or
  through a `\x{...}` escape) or asks for `\p{Co}`. In both corners the
  window is the units the call reads, `[pos - 1, endpos)`, or the whole
  string for `split`, `sub`, `is_match` and a regex set. A lone surrogate
  outside it does not raise. A string that holds a lone surrogate never
  has a UTF-8 cache, so it always takes this path.
  Such a pattern compiles and matches every other haystack normally.
  (The engine rejects `\p{Cs}` at compile time.) A pattern that itself
  contains a surrogate is rejected at compile time (pattern-side parity
  is a separate task).
  An exact `str` without a surrogate is untouched, so its fast paths
  and cost are unchanged. A `str` subclass instance gives the same
  answers as an exact `str`, and none of its overridden methods is
  called. Its cost differs, as described below. A subclass instance
  fills its own UTF-8 cache with CPython's encoder on its first read
  through the end, so a reused instance is encoded once; an exact `str`
  is filled only by the reuse fill described below. A call with an
  `endpos` before the end does not fill a subclass instance either. A
  call that the prefilter proves has no match does not fill the cache and
  is about 20 times faster for a new subclass instance. A subclass
  instance that holds a lone surrogate cannot be encoded, so rurex
  transcodes it on every call, as for an exact `str`. A read through the
  end first makes one pass over its
  units to find the surrogate (about 3% of a search at the end of a
  600K-character haystack); a call with an earlier `endpos`
  skips the pass and reads its window only. The fill holds the GIL, so
  a large subclass instance does not release it during the encode, as a
  windowed transcode does. The answers do not depend on
  the import-time layout detection: if it fails, rurex reads each `str`
  (a subclass instance included) one code point at a time, which is
  slower and gives the same answers. `sub`/`subn` restore
  only text taken from the haystack (the gaps and group copies); a `str`
  `repl` or callable result is used as given, lone surrogates and
  stand-in-block characters included. Adjacent lone surrogates in a
  result stay two code points, as in `re`.
- **A `str` read through its end twice in a row keeps a UTF-8 copy.** A
  non-ASCII `str` is matched as UTF-8. The first call reads only the
  window it needs (`[pos, endpos)` and the character before `pos`) and
  leaves the string untouched. When the next call on the same thread reads
  the same string again through its end (no `endpos`), rurex has CPython
  fill the string's own UTF-8 cache, which later calls reuse; the copy
  lives as long as the string and shows in `sys.getsizeof` (up to 4
  bytes per character, typically 1 to 3). A call with an `endpos`
  before the end never fills it, and a string holding a lone surrogate is
  never filled. An instance of a `str` subclass is the one exception: its
  first read through the end that passes the prefilter fills it.
- **The last large warm non-ASCII `str` a thread searched stays alive.**
  A call with `pos > 0` or an `endpos` on a non-ASCII `str` of at least
  16,384 characters whose UTF-8 copy exists (see above) leaves a reference to
  it in a per-thread cursor, so a loop that feeds `m.end()` back as `pos`
  costs the same per call at any `pos`. The string, with its UTF-8 copy,
  outlives its last reference until that thread's next such call on another
  string. When the thread exits, the reference is only queued; it is dropped
  at the next rurex call from any thread, or never if there is none (a
  `__del__` or weak-reference callback on a `str` subclass instance runs
  then, not at `del`). The cursor holds one string per thread and nothing per
  call.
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
