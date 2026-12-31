# Architecture

## Components

The repository is a single Rust crate that produces one CPython extension
module, `rurex`.

    regex-automata (crates.io) the engine (regex only for RegexSet)
        |
    src/engine_cache.rs Engine a compiled meta::Regex that owns its caches
    src/regex.rs  Regex        Python-visible type; owns Engines (str and
        |                     bytes patterns differ only in how it is built)
    src/regexset.rs  RegexSet  multi-pattern membership in one scan
    src/match_.rs  Match       span/group view over one match
    src/prefilter.rs           lazily derived first-byte prefilter for cold str
    src/flags.rs               flag bit constants -> engine configuration
    src/error.rs               regex::Error -> rurex.error (Exception subclass)
    src/counters.rs            test-only work counters (`counters` feature)
        |
    src/lib.rs  #[pymodule]    module init, module-level functions (compile, escape)

## Compilation path

`rurex.compile(pattern, flags=0)` validates inputs in Python types,
maps flag bits to `regex::RegexBuilder` options in `src/flags.rs`
(mirroring CPython's `fix_flags`, including its error messages and
the `UNICODE`-forced-on normalization for `str` patterns), and builds
the compiled regex once, storing it inside the `Regex` pyclass as a
Rust struct field. Bytes patterns are built with the engine's Unicode
mode off, so classes are ASCII-only single bytes exactly like `re`.

The pattern text first goes through the cheap textual passes that
enforce `re`'s own rejections: leading global inline flags are folded
into flag bits, scoped `(?a:` groups are rewritten to the engine's
`(?-u:`, group names are checked against `re`'s rules, stacked
quantifiers are refused, and conditional groups are validated the way
CPython validates them (their reference, name and branch count) so an
invalid one reports `re`'s message and position instead of the engine's
"unknown extension ?(" — the engine rejects every conditional, valid or
not, so the scan only decides *which* error is reported. Those run on every
pattern, accepted or not, because they reject constructs the engine would
accept. The engine then builds the program, which parses the pattern
itself — that is the compile path's only parse. The `regex-syntax` pass
(the engine's own parser, under the same flag configuration) runs only
when the engine rejects the pattern, so syntax errors still carry
structured positions; `src/error.rs` turns them into `rurex.error`
instances with the full `re.error` attribute set (`msg`, `pattern`, `pos`,
`lineno`, `colno`).
A rejection that the validator accepts is an engine limit (compiled
program too large) and maps to `rurex.error` with `None` positions.

The scans and the validator read the output of one earlier pass,
`src/flags.rs:inline_adjust`, which folds leading global flags (`(?i)`
and the others) into the flag bits, drops the verbose space and comments
around them, and rewrites `(?a:` to `(?-u:`. These changes move offsets,
so the pass records each move, and `flags::original_offset` maps an
offset back before it becomes a `pos`, `lineno` or `colno`. The textual
scans, the global-flags check of `inline_adjust` and the `regex-syntax`
pass (`validate_pattern`) report through `src/regex.rs:scan_error`. It
maps the offset, then `src/error.rs:position` counts bytes for a `bytes`
pattern and characters for a `str` pattern. The global-flags offset is
already in the pattern as written. `scan_repeats` maps the offsets of the
possessive warning itself. `compile_set` does not run `inline_adjust`.

Two text rewrites follow those passes (`flags::engine_text`).

The first is for `str` and `bytes` patterns (`flags::spell_as_re`). It
spells what `re` reads as text and the engine does not. A `{` that starts
no counted quantifier gets a backslash, and a missing minimum gets its
`0` written out: `{,n}` as `{0,n}`, `{,}` as `{0,}`. The
counted-quantifier rule is `flags::counted_end`, which the
stacked-quantifier scan uses too. Both passes skip the braces that belong
to an engine escape (`flags::escape_end`). Under `VERBOSE` the engine also
skips whitespace and `#` comments inside a class, where `re` reads them
as members, so the rewrite spells each such member, range endpoints
included, as an escape (`\x20`, `\x23`, `\u00A0` for the Unicode
whitespace the engine skips; a `bytes` pattern gets the ASCII ones only).
It follows scoped `(?x:` and `(?-x:` groups and `(?x)`. A
class that the engine reads differently from `re` for another reason (it
nests `[` and reads `&&`, `--`, `~~` as set operators) is left as written,
and the scan resumes where the engine's class ends
(`flags::engine_class_end`), so what follows it is spelled as it
would be anywhere else. Text outside a class keeps the engine's verbose
rules.

The second is for `str` patterns only. `\s` and `\S`
become `[\s\x1C-\x1F]` and `[^\s\x1C-\x1F]` wherever Unicode matching is
on (the engine's `\s` lacks the information separators that `re`'s has).
Where it is off (the `ASCII` flag, or a `(?-u:` group, which `(?a:`
becomes and which a pattern may also hold as written) the
engine refuses every construct that could match invalid UTF-8, so the
rewrite turns each one into a Unicode island, `(?u-i:…)`: negated
classes, `\S` `\W` `\D`, `.` and classes with a member above U+007F,
with ASCII-only case folding spelled out in the island.
The scan follows scoped flag groups and verbose mode. The engine and
everything derived from the pattern text (prefilter, empty-match test,
retry engine) read the rewritten text, while the validator parses the
text from before the second rewrite (which records no offset moves), and
`Pattern.pattern` is the user's original. The validator parses with the
engine's UTF-8 check off first, so an invalid-UTF-8 error from a
rewritten-away construct does not hide a real one, then with it on, for
what the engine still refuses in a class the rewrite leaves as written.
It parses the text that `flags::spell_as_re` spells
(`regex::validate_pattern`), because the engine does not read that text as
written: otherwise a class such as `[#]`, or a lone `{`, would take the
blame for an error after it, an unclosed group for one.
It maps the error's offset back through the moves of that spelling
(`flags::original_offset`), builds the message from the output of
`inline_adjust`, and only then maps through the moves of `inline_adjust`.
The engine can stop at a range that is not the first one `re` rejects in
a class. `flags::bad_range` uses the engine's offset only to find the
class, reads it again as `re` does, through the same walk as the member
spelling (`flags::constructs`), and gives the ends of its first bad range.
`re` words and positions the error from them.
`RegexSet` applies the same rewrite, builds the set first and runs the
validator only on the first pattern that fails to compile alone.
Parsing every accepted pattern twice is what made rurex 1.4–2.5× the
engine's compile time; the ordering keeps that to one parse.

Each thread also keeps a one-entry front for the module cache: the
most recent (pattern bytes, flags, handle) is compared by slice, with
no lock and no hash, and a generation counter bumped by `purge()`
invalidates it everywhere. A call that misses the front writes its
pattern into the front's own key buffer and asks the shared cache with
it, so alternating between cached patterns allocates nothing. Module
functions call the same Rust implementation as the `Regex` methods
instead of dispatching through Python, so a module call costs a handful
of instructions more than a compiled-pattern call rather than a method
lookup.

`rurex.compile_set` does the same for `regex::RegexSet`,
storing one program that answers membership for all patterns in a
single scan. Compilation cost is paid once; matching methods reuse the
stored program.

## Matching path

- `Regex` holds the compiled engine; it is immutable after construction.
- Text inputs are accepted as `str` (Unicode) or `bytes`. The engine is a
  `regex_automata::meta::Regex` built in text or byte mode, which is fixed
  at compile time by the pattern's/flag's character mode, not per call.
- Matching calls release the GIL around the scan when the window is
  large enough to pay for the handoff (`py.detach` above the measured
  4 KB threshold): the borrowed text reference is obtained before the
  release and no Python objects are touched inside the closure. Short
  scans stay GIL-held, matching `re`'s own behavior and avoiding a
  lock convoy across threads. This gates single-window scans
  (`search`, `fullmatch`, `findall`, `is_match`, and `RegexSet`'s
  `is_match`/`matches`) on the size of the window the call scans, not on
  the text before `pos`: `search_from` and `fullmatch_from` (the
  whole-window engine) pass `eb - pb` to `maybe_detach`; `finditer` and
  the scanner's `search` scan ahead instead (next bullet). `split`, the
  general path of `sub` and the
  anchored `match` (also the scanner's `match`) hold the GIL per step,
  because a step normally ends a few bytes past the previous match (or,
  for `match`, where the pattern stops matching at the start position) and
  a handoff cannot be paid back (see `per_step`). The literal `sub` path
  below is a whole-scan loop and does gate.
- `finditer` and the scanner's `search` find matches ahead of the caller and
  release the GIL once per batch, but only once the scan is long enough to pay
  for it. Until then a pull holds the GIL (`ScanCursor::step_one`, which the
  scanner's `match` also runs): it searches for the match asked for (after an
  empty match, first the retry for a non-empty one at the same position),
  builds the `Match` from it, keeps no buffer and searches no further, because
  a search for a match nobody asked for scans to the end of the window when
  there is none. A refill (`ScanCursor::refill`) releases the GIL when the 4
  KB gate is open and at least 4 KB of window is left. It takes one engine
  bundle and keeps what it finds in a buffer (`Ahead`), already converted to
  Python offsets inside the released section; taking a match only moves the
  cursor and builds the `Match`. The gate opens once the pulls that held the
  GIL have covered 4 KB between them (a dense scan, whose matches span little
  text, gets there after a few hundred pulls) and stays open while each refill
  that released the GIL covers 4 KB itself. A refill that releases it looks
  ahead: it takes as many matches as the refills have found so far, up to
  1024, so a caller that stops after `n` matches has found at most `2n`, or
  fewer when its scan has progressed 64 KiB past the end of its first match.
  Progress is the end of the last match found, so a pattern of empty matches
  (`\b`, `x*`, `(?m)^`), which leaves the scan position where it was, is
  bounded and gated like any other. The first search of a refill is the
  caller's own and runs to its match. A later search starts only when a match
  is known to start before the 64 KiB mark (the first match's end plus 64
  KiB; a window that ends before the mark needs no check). `scan_ahead` asks
  for that with a probe: an earliest-match search of a span ending at the
  mark, over the whole haystack so `^`, `$` and `\b` read the text past it
  (`Search::is_match_within`). A match inside `[x, mark)` serves every search
  that starts at or before `x`, so the first search after the first match
  probes the last 4 KiB before the mark and, on a miss, the last 8, 16 and 32
  KiB. A hit at `x` covers every search up to `x`, and the batch ends once
  the scan has progressed past `x`: up to four far probes a refill instead of
  one per match, which would scan every gap twice. A refill that stops there,
  or at a search that an empty match or a multi-byte step carried past `x`
  (it reports `x`, at least 32 KiB past the first match), has covered at
  least 32 KiB, so the next pull still releases the GIL. When no far span
  holds a match, each search is probed from where it starts, one per search,
  except a search that starts inside a span that missed: it cannot find a
  match before the mark and ends the batch unprobed. A miss ends the batch
  and not the scan, and the refill reports the mark as covered, so the next
  pull searches from the cursor with the GIL released (the search it
  runs reads on for 64 KiB at least); a hit means the search finds a match
  starting before the mark. Only the yes or no is used,
  never a match from the cut span, because a search cut short returns other
  matches than the unbounded one (`abc|a` cut inside `abc` returns `a`;
  `a.*b` and `$` change too). For a pattern that
  needs no look-ahead past the end of a match, a caller that stops early
  therefore wastes the search of at most 64 KiB past its first match, the
  probes over the same text and the length of the last match, and never the
  suffix of the window. Other patterns are bounded per match, not per byte:
  once a match is found a leftmost-first search reads until its automaton
  dies, so `a.*z|a` over `"a " * N + "x" * 8 MiB` reads to the end of the
  window on every search, and the retry that runs before the probe is
  anchored but unbounded too (`|[^z]*z` with no `z`). What stays bounded is
  the number of matches: a refill takes at most as many as the refills
  before it found, so a caller that stops after `n` matches has paid for at
  most `2n`.
  After an empty match the pending retry runs first, as in `cpython_step`,
  and the probe starts where the unanchored search would, so a retry that
  matches costs no probe. The cursor's own
  position moves only when a match is taken, so the scanner's `match` drops
  the buffer and runs from the cursor.
  Each pull borrows the iterator mutably (`borrow_scan`): a thread that finds
  it borrowed waits, detached, while the interpreter has a GIL, and raises
  `re`'s `ValueError: regular expression scanner already executing` without
  one. The pull itself calls no Python code under the borrow. The one
  exception is a refill that releases the GIL: when the thread attaches
  again, PyO3 runs the releases that other threads queued, and those can run
  a `__del__`. The
  haystack is immutable for the scan (a `str`, `bytes`, or the snapshot of a
  bytes-like input), so nothing the scan reads can change while the GIL is
  released. On a free-threaded build there is no GIL to release and the change
  is neutral.
  The pull that holds the GIL is built so that the inliner has little to
  decide. `ScanCursor::search` only recognizes it (`looks_ahead` is the one
  predicate that tells it from a refill) and calls `search_held`, the only
  instance of `step_one::<false>`; `search_buffered` serves the rest. Both
  are `#[inline(never)]`. `step_one` and `take` are `#[inline(always)]` and
  so are the step helpers and the closures `step_one` passes them
  (`per_step`, `cpython_step`, `anchored_step`, `step_source`,
  `next_boundary`): an `#[inline(always)]` on a function does not reach its
  closures, and they went out of line with a second call site of `step_one`
  or a bigger caller. `captures_spans_*` and `anchored_spans` are
  `#[inline(never)]`, so the engine call from `step_one` is one fixed call.
  What was shown is that none of these symbols is outlined in the builds
  tried (`dev.md`); the held pull still varies by a few ns between builds,
  and the cause is not isolated.
- `match`/`prefixmatch` and the scanner's `match` ask a lazily built
  start-anchored engine (the `regex-automata` meta engine under the
  `regex` crate, same source and flags) for the match starting exactly
  at the window start, with the text before `pos` still visible to
  `^`/`\b`, so a miss costs what the pattern needs to fail there rather
  than a scan to the next match.
- `fullmatch` asks a second lazily built engine for the whole window: the
  parsed pattern between `\A` and `\z`, composed on the parsed pattern
  and not on its text (`Engine::new_whole`), so a trailing `# comment`
  under `VERBOSE` or `(?x)` cannot swallow the closing assertion. It
  keeps the pattern's capture groups and its leftmost-first preference.
  Both variants are built from the engine source under the pattern's own
  configuration (`Regex::variant`). The whole-window engine is built
  with no NFA size limit (`Engine::new_whole`): the main engine has
  already passed `NFA_SIZE_LIMIT` for the pattern and the two assertions
  add a constant, so a pattern just under the limit still has a
  `fullmatch` engine (`tests/test_fullmatch_verbose_comment.py`,
  `test_fullmatch_works_for_a_pattern_at_the_size_limit`). A variant build
  that fails for any other reason raises `RuntimeError` with the engine's
  message, and the message is cached; there is no search-and-compare
  fallback.
- `pos`/`endpos` become byte bounds in one place (`text_window`) for
  `search`, `match`, `fullmatch`, `findall`, `finditer`, `count` and the
  scanners. ASCII `str` and `bytes` take the clamped indices as byte
  offsets directly, so a call costs the same at any `pos`. A non-ASCII
  `str` reports the character index of the window start, and span
  conversion counts from there, never from the text start. For a warm
  string (`locate_window`, when the view is the string's own UTF-8 cache) the
  byte offsets come from a vectorized count over the string's UCS units,
  starting at a per-thread cursor when the string has at least 16,384 units
  (`WarmText`, `CURSOR_AT` and `CURSOR_HOLD` in `src/utf8.rs`). The
  cursor is two thread-locals: `CURSOR_AT` is plain data (string address,
  character index, byte offset), read on every call with no destructor
  check, and `CURSOR_HOLD` owns the strong reference that keeps that
  address from naming another string, and is touched only when the cursor
  moves to another string. `CURSOR_AT` names a string only while
  `CURSOR_HOLD` holds it: the hold's destructor clears `CURSOR_AT` first,
  and the old string is released after both cells hold the new entry,
  because its release can run a `str` subclass's `__del__`, which may call
  back in. The last call with `pos > 0` or an `endpos` leaves the cursor at
  its window start, or, if it was a `match` that matched, at the end of the
  match. Any other call does not move it. A loop that feeds `m.end()` back
  as `pos` then counts each match once, for its span, and not again to find
  the next `pos`. The exception is a first `match` at `pos` 0 with no
  `endpos`: the call after it counts from the text start or from an older
  cursor. `locate_window` reads the string's header once (`utf8::probe`, a
  `StrProbe`) and answers from it the window, whether byte and character
  offsets coincide, and the `endpos` a `Match` reports; `text_view` is
  `locate_window` plus the cursor move to the window start. Any other view
  (a cold string is transcoded for the window only, below) walks characters;
  the scanner and `finditer` convert incrementally.
- `sub`/`subn` take a whole-scan literal path when the parsed template
  has no group reference and the pattern cannot match empty text: one
  `find_iter` scan (spans only, no captures) appends each gap and the
  pre-expanded replacement to one buffer and counts in the same loop,
  under the same 4 KB detach gate as `findall`. Without empty matches
  the CPython zero-width rule never applies, so the result equals the
  general path's. "Can match empty" (`minimum_len() == Some(0)` of the
  engine source's HIR) is computed lazily on the first literal `sub`,
  like the prefilter and the retry engine, to keep the single-parse
  compile. Every other `sub` takes the general path, which
  expands templates directly into the output buffer and counts
  characters only for a callable `repl`.
  Parsed templates (with that pre-expanded literal) are cached per
  pattern, 16 entries FIFO, for `sub`, `subn` and `Match.expand`; a
  template that fails to parse is not cached.
- Results are converted back to Python objects (`Match`, tuples, lists)
  after the scan, under the GIL.
- On free-threaded CPython a whole-scan `findall` is the one workload
  that does not scale: stdlib `re`'s `findall` keeps scaling (208 -> 195
  ns per 470-byte post from one to four workers) while rurex's degrades
  (167 -> 302 ns), because the per-value Python objects sit on CPython's
  shared reference-count paths. The engine does scale (`is_match`:
  1.04× at four workers), so the remaining lever is fewer Python objects
  per call, which is an open API question.
- Every engine owns the caches it searches with (`src/engine_cache.rs`).
  A search takes a bundle (a lazy-DFA `meta::Cache` plus a
  capture-location scratch) out of one of the engine's four
  cache-line-padded atomic slots, runs on it exclusively, and puts it
  back: no lock, no shared cache. A shared `regex::Regex` serves all
  threads but its owner through a mutex-guarded pool, which is what
  stopped short-haystack scans from scaling (134 ns per `is_match` at
  four free-threaded workers against 89 ns with a cache the thread owns).
  A search that finds all four slots taken uses a bounded
  per-thread table of 16 bundles keyed by a never-reused engine id (a
  stale entry of a dropped engine is never hit again). Storage is at most
  four bundles per engine, freed with the pattern, plus 16 per thread.
- The capture scratch is part of that bundle, so a `search`, a
  `finditer` refill, a scanner step, the loop of `sub`'s general path, a
  whole `split` loop or a grouped `findall` match fills scratch instead
  of allocating a `Captures`. The `fullmatch` and
  start-anchored engines are built on first use and own their own
  slots.
- A `Match` holds its group spans inline for up to four groups (group 0
  plus three capture groups) and spills to a heap vector above that, so
  the usual `finditer` step allocates nothing for spans. The shared
  capture-name table exists only for patterns that actually name a
  group, so an unnamed pattern's match pays no refcount bump either.
  Group text is produced with `PyUnicode_Substring` (character indices)
  or `PyBytes_FromStringAndSize` (byte indices) rather than a
  Python-level slice, and is clamped to the haystack first, because a
  bytes-like haystack can be resized between the match and a later
  `group()` read. A bytes-like haystack (bytearray, memoryview, array)
  is read through `bytes_like_slice`, which copies only the piece, so a
  group read costs the piece, not the haystack. The default build takes
  a `PyBUF_SIMPLE` `Py_buffer` export, one `PyBytes_FromStringAndSize`
  over the range and a release, which costs about what a `bytes` read
  does; the buffer is not held between reads, so a bytearray stays
  resizable. The abi3 build (no `Py_buffer` before 3.11) and any object
  that refuses the flat export use a memoryview slice instead. Only a
  strided memoryview, which has no byte layout to slice, is flattened
  whole.
- `count` is the counting shape of the same whole-scan path: one Rust
  pass with `find_at` (group 0 only), no `Match`, no capture group and
  no result value, one integer at the end — the only entry point whose
  cost does not grow with the number of matches.
- `findall` is a dedicated whole-scan path: every match's spans are
  collected in one flat buffer in a single Rust pass (no `Captures`
  object and no per-match `Vec`; patterns without groups use
  `find_at`), then only the returned values (strings, or one string
  per group) are built. No `Match` objects are constructed.
- The zero-width must-advance retry engine is built on the first empty
  match, so a pattern that cannot match empty never produces one and
  never pays for it.
- Work proportional to the whole haystack must not run per call or
  per match: `Match.endpos` is fixed at construction to the clamped
  `endpos` or the haystack length, read off the object (O(1); no UTF-8
  view, so no cache fill, and a lone surrogate counts as one
  character), capture
  names are shared `Arc` data, and `pos`/`endpos` window conversion
  walks nothing for ASCII `str` or `bytes`, and at most once, only as
  far as the indices given, for other `str`.
- A pattern without capture groups reads its match from `find_at`
  (`find_anchored_at` for the anchored `match`) instead of the captures
  path: `spans_at_text`, `spans_at_bytes` and `anchored_spans` in
  `src/regex.rs` build the one span with `single_span` when
  `Search::groupless()` (the pattern's group count, not the scratch's:
  `Locs::len()` is 0 while the scratch holds no match), and fill no
  capture slot. Callers: `search`, `match`, `fullmatch`,
  `finditer` and the scanner's `search`, the scanner's `match`, `sub`,
  `subn` and `split`.
- Byte-to-character span conversion runs per returned `Match`, so it
  is in place: the group spans the engine filled are rewritten with a
  single sorted-offset walk into a stack buffer (heap only above 16
  groups), with no hash map and no second vector; a match without groups
  has one span and takes two counts (`to_py_spans`). For a compact ASCII
  `str` the PEP 393 `state.ascii` bit already tells the result path
  that byte offsets equal character offsets, and conversion is
  skipped outright (`utf8::is_ascii_obj`). Per-match loops pass the
  previous match's (byte, char) position as the walk's starting
  point, so each step counts only the characters it advanced over
  instead of re-walking the haystack from its start.

## Error handling

All fallible paths return `PyResult`. Rust panics must not cross into
Python: panicking code paths are bugs to fix, not to map. `regex::Error`
is the only expected failure at the boundary and always maps to
`rurex.error`.

## Memory and safety

Outside tests, `unsafe` is confined to:

- `src/utf8.rs`, `src/utf8/simd.rs` and the UCS scan in
  `src/prefilter.rs`: reading and transcoding `str` haystacks.
- `src/engine_cache.rs`, the cache handoff: one `Box::from_raw` in
  `Handoff::drop`, the dereference of a held slot pointer, one
  `ManuallyDrop::take`.
- `src/regex.rs`: the `Py_buffer` export of a bytes-like object, `Export`
  (`PyObject_GetBuffer`, `PyBuffer_Release`, one `slice::from_raw_parts`),
  and C API calls in `buffer_piece`, `decode_surrogatepass`,
  `str_surrogatepass`, `WindowIdx::extract` and `unmatched_text`.
- `src/match_.rs`: `PyUnicode_Substring` in `Match::group_value`, and the
  method descriptors of `Match.start` and `Match.end` (`offset_call`,
  below); and `impl Drop for Match` (two `ManuallyDrop::take` and
  `Python::assume_attached`), which releases `re` and `string` without
  `Py::drop`'s attach check. So a `Match` is dropped only while attached,
  which a debug build asserts, and is never built, moved into or dropped
  inside a detached `py.detach` or `maybe_detach` closure.

A pyclass must not need more than 16-byte alignment, so over-aligned state
(an `Engine`) sits behind a `Box`.
Everything else relies on PyO3 and the regex crates handling their own
internals. Wrapper types own their data; nothing borrowed from Python
outlives a call except through PyO3's checked lifetimes.

Releasing a Python object can run Python code: a `str` subclass's `__del__`
may call back into rurex on the same thread. A release under a lock then
deadlocks, and one under a `RefCell` borrow panics. So move the old value
out, finish the state updates, end the guard, and only then drop it:

- a module cache entry that is evicted, replaced or purged, and the previous
  front entry (`cached_compile` and `purge` in `src/lib.rs`);
- the previous `Scanner.match` (`Scanner::scan` in `src/regex.rs`);
- the previous cursor string (`remember_another` in `src/utf8.rs`).

`offset_call` replaces PyO3's method descriptors of `Match.start` and
`Match.end` when the module is imported. The replacements answer the call
with no argument, which a lexer loop makes once per token, and pass every
other call unchanged to the function PyO3 generated. The `#[pymethods]`
definition thus stays the only place for arguments, errors, signature and
docs. The raw functions rely on what the interpreter guarantees for a call
through a method descriptor: an attached thread, and a receiver that is a
`Match`. They must not panic or drop a Python reference, because PyO3
does not know that the thread is attached; the only error they raise is
the `MemoryError` of the result's allocation. The `Match` type is one
object per process, also for a sub-interpreter that shares the GIL, so one
set of statics is enough, and a repeated import leaves the type as it is.
CPython refuses to load the module in an isolated sub-interpreter. The
`abi3` build keeps PyO3's methods, because the limited API does not
expose the descriptor's layout. A replacement is recorded only after its
`setattr` succeeds, so a retry after a failed import still installs the
method that failed; a repeated successful import leaves the type as the
caller left it.

The `str` fast path reads PEP 393 fields through raw pointers, so it
depends on an object layout that differs between interpreters (GIL vs
free-threaded object headers, `wstr_length` before 3.12, the widened
`state.interned` on free-threaded builds). That layout is **detected
and validated once per process** when the module is imported; if
validation fails, a `str` is read one code point at a time through
`PyUnicode_ReadChar` and transcoded like a UCS-4 string, so the answers
are the fast path's, a lone surrogate included, only slower.
Never hard-code those offsets. The validation also builds `str` subclass
instances to prove the non-compact `data` pointer. The cell is a
`PyOnceLock`, so a thread waiting on it is detached and cannot deadlock
a free-threaded stop-the-world collection; detection runs at import, so
a finalizer that calls rurex cannot re-enter it during a first call.

## Text transcoding

`re` never converts: it matches UCS directly. rurex's engine matches
UTF-8, so a `str` haystack must be viewed as UTF-8, in three ways
(`src/utf8.rs`):

1. ASCII — the UCS-1 data is already valid UTF-8, borrowed zero-copy;
2. non-ASCII whose CPython UTF-8 cache is warm — borrowed zero-copy
   (rurex's transcode path never writes that cache: it is
   `PyMem_Malloc`-owned; the entry points that do fill it, among them
   `PyUnicode_AsUTF8AndSize`, are below);
3. non-ASCII with a cold cache — first checked against the pattern's
   required first byte (below); only if that byte occurs is it
   transcoded into an owned buffer, by the AVX2 kernel where available
   (x86_64 with AVX2+BMI2, 1.4–3.8 GB/s) and by a scalar loop
   everywhere else (~0.48 GB/s). For a source of at least 32 KB the
   GIL is released around the transcode, so other Python threads can
   run during the encode; shorter sources stay GIL-held because the
   handoff would cost more than the encode.

   A lone surrogate is mapped to the private-use stand-in block while
   the engine reads the text. A real block character would be
   indistinguishable from a mapped one, so a haystack holding both
   raises; that is proven by one scan of the UCS-4 units being
   transcoded (the call's window, see below), run when the first
   surrogate is about to be mapped, so a haystack without a surrogate
   pays nothing for the check.

Three paths make CPython fill that cache: the reuse fill described
next; the first read of a `str` subclass instance through its end (see
below); and the legacy `Scanner.scan`, which takes the haystack through
`extract::<&str>` (`PyUnicode_AsUTF8`). No other path fills it. The
fetch of `FindIter` and of `SreScanner`, per refill, per pull that holds
the GIL and per scanner `match` (a pull from the buffer fetches nothing),
calls
`extract::<&str>` only when the creation view was already a borrow, so it
finds a filled cache or ASCII data, and `Match.endpos` is a stored field.
One `finditer` step does not warm a string. The benchmark's warm encoding
regime is built with two whole-string reads in a row, and its cold
regime rotates over equal copies so that no string is read twice in a
row (`docs/benchmarks.md`).

A cold call transcodes, and runs the prefilter over, only the units it
can read: `[pos - 1, endpos)` clamped to the string, because a UCS index
is a unit index and the engine looks back one character (`Window::units`;
the whole string for `split`, `sub`, `is_match` and the regex set). The
view's first character index travels as `Utf8Scratch::base` and
`Hay::Text`'s third field, and `text_window` translates `pos`/`endpos`
through it. `finditer` and the scanner keep that view for their lifetime.
A read that goes through the end of the string, on a string the same
thread read the same way just before, fills CPython's cache with
`PyUnicode_AsUTF8AndSize` instead (`fill_on_reuse`, keyed on a
thread-local address record that holds no reference) and every later
call borrows it. A lone-surrogate string cannot be filled and is not
retried. The next section describes the warm read that followed the
fill and the lexer loop it makes linear.

A `str` subclass instance is not compact: its UCS data sits behind
the `data` pointer that `PyUnicodeObject` appends to the compact
fields. The validated layout covers that pointer too, so a subclass
takes the same three routes as an exact `str` (lone surrogates and the
prefilter included), and no overridden method is called, as in `re`.
One difference: after the prefilter, a cold non-ASCII subclass instance
fills its own UTF-8 cache with `PyUnicode_AsUTF8AndSize` on its first
read through the end, and borrows it, so a reused instance is encoded
once and never takes the reuse fill (`fill_on_reuse`). A call with an
earlier `endpos` neither fills nor probes: it takes the windowed Rust
transcode, so its cost does not follow the string length. An instance
that holds a lone surrogate (found by one pass over its units, made on
a read through the end only) skips the fill and takes the windowed Rust
transcode. An exact `str` is filled only by the reuse fill. Both fills
hold the GIL, so they do not get the transcode's GIL release. The legacy
`Scanner.scan` takes CPython's `str` extraction before the layout.
Otherwise only an object whose layout cannot be validated, or a
pre-3.12 legacy string that was never readied, is read without the
layout: `utf8_by_code_point` reads the call's window through
`PyUnicode_ReadChar` and transcodes it as UCS-4 units, so it maps lone
surrogates and applies the stand-in collision rule like the layout path.
It fills no cache and applies no prefilter.

The prefilter is derived from `regex-syntax`'s prefix-literal
extractor on the first cold transcode, not at compile time, and cached
on the pattern: a pattern that is only ever matched against ASCII or
warm-cache strings never pays for the parse it would need.
When every possible match starts with one of at most three distinct
ASCII bytes, that byte is searched in the raw UCS storage (with
unit-alignment checks for UCS-2/UCS-4). Its absence means no match can
exist, so the query returns its no-match answer without transcoding;
for `split`, `sub` and `subn` that answer is `re`'s own: the haystack
itself (a plain `str` copy for a subclass instance) as the lone `split`
element or the `sub` result, with a count of 0. The prefilter is only
consulted on the cold path.

The detach is safe because `utf8_of_filtered` holds the
`Bound<PyString>` for the whole call and `str` is immutable: the UCS
buffer cannot move or be freed while another Python thread runs. The
raw pointer crosses the detach as a `usize` because raw pointers are
not `Ungil`; the scratch still comes from the calling thread's pool.

A bytes-like haystack (bytearray, memoryview, array, mmap, ...) of a one-shot
call is borrowed the same way. `extract_hay` exports its `Py_buffer` (`Export`,
a `PyBUF_SIMPLE` request) and keeps it in `HayKeep::Buffer` until the call
returns, so a haystack whose backing memory owner honors exports cannot be
resized or freed while a scan runs: CPython raises `BufferError` on a resize
meanwhile, as in `re`. A ctypes array, or a memoryview over one, does not
qualify, because `ctypes.resize` ignores the export. The same applies to the
short export `bytes_like_slice` takes for `Match` reads (`buffer_piece`):
on a free-threaded build a concurrent `ctypes.resize` can move or free a
ctypes array, or a memoryview over one, during the copy. The
`finditer`/scanner snapshot (`extract_snapshot_hay`) copies through
`bytes_like` (`memoryview(obj).tobytes()`), whose export `ctypes.resize`
also ignores: on a free-threaded build the snapshot copy has the same
exposure. A C-contiguous export is read where it lies; anything else
(a strided memoryview, which `re` rejects) takes the old `bytes(obj)`
copy, which also raises `re`'s `TypeError` for non-buffers.

For a haystack whose backing memory owner honors exports, the export
stops a resize, not a write, so the GIL rule differs from `str` and
`bytes`: `HayKeep::detachable` is true for `str`, `bytes`,
copies, and a memoryview whose `.obj` is a `bytes` instance. That is an
allowlist, not a read-only check: a read-only export can sit over
writable memory (an `ACCESS_READ` mmap, a read-only NumPy view of a
writable array, `memoryview(bytearray).toreadonly()`, a PEP 688 exporter
returning a read-only view of a bytearray). Every
`maybe_detach` site and `RegexSet`'s scans take it, and a scan over a
writable buffer keeps the thread attached. On a GIL build no other Python
thread can then write the buffer during the scan; a callable `repl` can
still write it between steps, which is formally a data race (undefined
behavior in Rust terms) but benign in practice when the backing memory
owner honors exports. On a free-threaded build
no attach state excludes writers, and the scan can read bytes another
thread writes: results can be wrong or inconsistent. That is formally
undefined behavior. When the backing memory owner honors exports, the
read stays inside the allocation because the export blocks the resize;
`re` has the same exposure there. A ctypes array, or a memoryview over
one, can still move or free the buffer while the export is held, because
`ctypes.resize` ignores exports: from a callable `repl` in `sub`/`subn`
on any build or from another thread on a free-threaded build. Such a
haystack is unsupported during a scan, and the read can touch freed
memory.
`finditer` and the scanners ask
`extract_snapshot_hay` instead, which always copies, because the
iterator outlives the call. The abi3 build copies everywhere:
`Py_buffer` is stable-ABI only from 3.11 and the wheel targets 3.10.

The transcoded buffer lives for the duration of the call (`HayKeep`),
so re-scans of a string only rurex touched re-transcode each time —
cheap at those rates, and traded deliberately against a side cache
that would have to stay correct across `str` identity and lifetime.
