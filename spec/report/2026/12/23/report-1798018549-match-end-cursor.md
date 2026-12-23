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

Apple M2 Pro, macOS, CPython 3.15.2 (GIL), release build. Cycles and
instructions are per call or per token. A throwaway script (not in the
repository) produced them: it read the process's counters with
`proc_pid_rusage` around copies of the `small_call.py` loops (200,000
calls per round, or one lexer loop over a new 200K-character string), and kept
the round with the fewest cycles of 30. The ranges are over 3 runs, alternating
the two builds.

| Row | Before (cycles / instr.) | After (cycles / instr.) |
| --- | --- | --- |
| lexer loop, non-ASCII | 532-536 / 2871 | 484-485 / 2777 |
| lexer loop, ASCII | 478-483 / 2597 | 452-455 / 2521 |
| short `search`, non-ASCII | 419-420 / 2489 | 395-396 / 2397 |
| short `search`, ASCII | 395-398 / 2325 | 367-369 / 2233 |
| 3-character window, match | 491-493 / 2826 | 464-467 / 2731 |
| 3-character window, miss | 275 / 1678 | 259 / 1612 |

The `search` and window rows can be reproduced with the plain release build.
Run the command with two values of `N` and divide the difference by the
difference in calls, which removes the start-up cost:

```
/usr/bin/time -l .venv/bin/python benchmarks/small_call.py \
    --row search-nonascii --engine rurex --calls N --repeat 1
```

The rows are `search-nonascii`, `search-ascii`, `window-match` and
`window-miss`. With 1,000,000 and 3,000,000 calls, "instructions retired" gives
2391-2396, 2233-2235, 2724-2731 and 1612-1615 after the change, and 2479-2491,
2319-2322, 2825-2826 and 1679 before it. "cycles elapsed" varies more, by up to
31 cycles between two runs.

The cursor move alone is worth about 16 cycles per token of the non-ASCII loop
(486-487 with it and 502-504 without it, in one alternating comparison).

`benchmarks/small_call.py --repeat 15`, 9 runs, rurex/re: non-ASCII lexer
1.07-1.10, ASCII lexer 1.00-1.04, ASCII `search` 0.92-0.96, non-ASCII
`search` 0.99-1.04, `is_match` 0.29-0.30, window match 1.18-1.24, window miss
1.22-1.26. The non-ASCII lexer row without rounding, 25 runs interleaved with
the old build: 1.021-1.089 (median 1.054), against 1.090-1.174 (median
1.140).

That median did not reproduce. The same binary, measured again later that day
with the host at a load average of 5-6, gave medians of 1.056-1.106 for the
non-ASCII lexer row. On top of the scan-ahead branch (`a866950`), this
change gives medians of 1.073-1.108 in six sets of 7 processes, with single
processes from 1.03 to 1.13. The order of the rows and engines made no
difference. The loop is about 10% slower than `re`: at the limit, not safely
within it.

`findall`, `finditer`, `sub` and `is_match`, short and 200K text, ASCII and
non-ASCII, best of 3 runs of a similar script: instructions change by -0.63% to
+0.10%, cycles by -2.3% to +1.3%. A `match` repeated at one fixed `pos` now
counts back over its match: +0.3% instructions for matches of 300 and 10,000
characters, -1.4% for 3.

Tried and dropped:

- Returning the cursor's `WarmText` from `text_view` to move it later: no
  gain in cycles, 40 more instructions (large moves).
- Branch-free counting of short matches in `to_py_spans`: 411-418 cycles per
  `match` against 402.
- `Match.end` as a hand-written `METH_FASTCALL` function: `m.end()` costs 75
  cycles against 49 in `re`, most of the gap in PyO3's argument handling, and
  51 when hand-written. The lexer row falls to a median of 1.031 on an
  earlier build of this change, measured in the same session as the 1.054
  above. Left out because it adds `unsafe` code.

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

- [open] The non-ASCII lexer loop is not reliably within 10% of `re` (medians
  1.07-1.11). The largest known cost left is `m.end()`, below.
- [open] `m.end()`, `m.start()` and `m.span()` cost more than in `re`, mostly in
  PyO3's argument handling (`end()` 75 cycles against 49, `span()` 148 against
  77). Measure again after a PyO3 upgrade before writing them by
  hand.

### Tooling/process

- [open] `small_call.py` prints ratios with two decimals, so a row printed as
  1.10 can be 1.104. Print three decimals when a limit is 1.10.
