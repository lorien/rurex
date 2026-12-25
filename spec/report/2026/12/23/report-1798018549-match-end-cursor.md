## Report on task: Cut the cost of the non-ASCII `match` lexer loop

### Done

- `match`/`prefixmatch` with `pos > 0` or an `endpos` leave the thread's
  `pos` cursor at the end of the match instead of at the window start
  (`src/regex.rs`, `match_from`). Any other call still does not move the
  cursor. In a loop that feeds `m.end()` back as `pos`, a call after such a
  `match` finds its `pos` at the cursor. Before, it counted the previous match
  a second time before the scan could start.
- `text_view` is split: `locate_window` finds the window and only reads the
  cursor, and `text_view` also moves it to the window start, for `search`,
  `fullmatch`, `findall`, `finditer` and `count`. `WarmText::remember` is the
  function `utf8::remember`; its path for another string is out of line. The
  order of the two cells and of the release is unchanged.
- `match_from` and `search_from` return early on a miss instead of building
  the `Match` in an `Option::map` closure. The closure's captures and result
  were copied through the stack.
- The matching methods and `split`/`sub`/`subn` take `&Bound<Self>`, so a
  call no longer takes and releases a second reference to the pattern
  (`py_handle` is removed).
- Tests in `tests/test_pos_cursor.py`: a `match` at the previous end does not
  count the previous match again (30,000 characters before, at most 2 now);
  calls after, inside and before a long match equal `re`, for `match`,
  `search`, `fullmatch`, `findall`, `finditer` and `count`; a first `match` at
  `pos` 0 with an older cursor in place, then the calls at its end; a finalizer
  that calls `match` while the cursor moves.

### Evidence

Apple M2 Pro, macOS, CPython 3.15.2 (GIL), release builds.
`benchmarks/ab.py --instructions` of the `bench/fast-ab` branch, one thread,
5 pairs of new processes, with the rows of `benchmarks/small_call.py` added as
a workload (that module is not in the repository). Figures are the median
instructions retired per call, or per token of a lexer loop. They include
the harness's own loop.
"Before" is the parent
commit.

| Row | `re` | Before | After | Change |
| --- | --- | --- | --- | --- |
| lexer loop, non-ASCII | 2926 | 3055 | 2942 | -3.7% |
| lexer loop, ASCII | 2920 | 2827 | 2738 | -3.2% |
| short `search`, non-ASCII | 2402 | 2538 | 2448 | -3.5% |
| short `search`, ASCII | 2402 | 2362 | 2273 | -3.8% |
| 3-character window, match | 2268 | 2889 | 2794 | -3.3% |
| 3-character window, miss | 1270 | 1675 | 1614 | -3.6% |

The non-ASCII lexer loop executes 0.7% more instructions than `re` after this
change. In wall time it is 2-11% slower, depending on the session; an
earlier figure of 5% came from one favourable session.

`findall`, `finditer`, `sub` and `is_match`, short and 200K text, ASCII and
non-ASCII, best of 3 runs of a similar script: instructions change by -0.63% to
+0.10%. A `match` repeated at one fixed `pos` now
counts back over its match: +0.3% instructions for matches of 300 and 10,000
characters, -1.4% for 3.

Tried and dropped:

- Returning the cursor's `WarmText` from `text_view` to move it later: no
  gain in cycles, 40 more instructions (large moves).
- Branch-free counting of short matches in `to_py_spans`: 411-418 cycles per
  `match` against 402.
- `Match.end` as a hand-written `METH_FASTCALL` function: it removes
  most of the gap to `re` in `m.end()`, which is in PyO3's argument handling.
  Left out of this change because it adds `unsafe` code; done in
  `report-1798032095-match-offset-calls.md`.

### Docs checked

- `spec/docs/architecture.md:226` — which calls move the cursor, where they
  leave it, and which function reads the header — read `text_window`,
  `locate_window`, `text_view` and `match_from` in `src/regex.rs`;
  `tests/test_pos_cursor.py` fails if the recorded byte offset is off by one.
- `spec/docs/architecture.md` (list of places `unsafe` is confined to) — no
  change, this work adds no `unsafe` — read the diff.
- `spec/docs/api.md:533` — one string per thread is kept alive, by the same
  calls, until the next such call — still true; the condition
  (`CURSOR_MIN_UNITS`, a filled UTF-8 cache, `pos > 0` or an `endpos`) did not
  change; ran `tests/test_pos_cursor.py`.

### Spec amendments

- [acted] The cursor rule of this change is in `spec/docs/architecture.md`.

### Future-task notes

- [acted] The non-ASCII lexer loop is not reliably within 10% of `re` in wall
  time. The largest known cost left is `m.end()`, below. Acted: with a direct
  `m.end()` the loop executes 5.2% fewer instructions than `re`
  (`report-1798032095-match-offset-calls.md`).
- [acted] `m.end()`, `m.start()` and `m.span()` cost more than in `re`, mostly in
  PyO3's argument handling (instructions: `end()` 541 against 369, `span()` 804
  against 554). Measure again after a PyO3 upgrade before writing them by
  hand. Acted: `end()` and `start()` with no argument are written by hand and
  cost the same as in `re`. `span()` is an open item of
  `report-1798032095-match-offset-calls.md`.

### Tooling/process

- [open] `small_call.py` prints ratios with two decimals, so a row printed as
  1.10 can be 1.104. Print three decimals when a limit is 1.10.
