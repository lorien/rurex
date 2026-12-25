## Report on task: Answer `Match.end()` and `Match.start()` without PyO3's argument handling

### Done

- `offset_call` in `src/match_.rs`: two `METH_FASTCALL | METH_KEYWORDS`
  functions answer `m.start()` and `m.end()` with no argument. They pass every
  other call unchanged to the functions PyO3 generated. `install` puts their
  method descriptors in the place of PyO3's when the module is imported.
- The names, docs, signatures, arguments and errors stay those of the
  `#[pymethods]` definition. The `abi3` build keeps PyO3's methods.
- Tests in `tests/test_match.py`, written first and passing on the build
  before the change: `start`, `end` and `span`, bound and through the type,
  with 22 argument tuples on `str` and `bytes` against `re`; wrong argument
  counts and keywords; receivers that are not a `Match`; name, doc, signature,
  `help()`. A subprocess test imports the module a second time after
  `Match.end` was left alone, patched or deleted.

PyO3 0.30.1 has no supported way to do this. Its macros choose the calling
convention from the signature alone, and one optional argument always gives the
generic extraction.

### Evidence

Apple M2 Pro, macOS, CPython 3.15.2 (GIL), release builds.
`benchmarks/ab.py --instructions` of the `bench/fast-ab` branch, one thread,
5 pairs of new processes, with the rows of `benchmarks/small_call.py` added as
a workload (that module is not in the repository). Figures are the median
instructions retired per call, or per token of a lexer loop. They include
the harness's own loop.
"Before" is the parent commit.

| Row | `re` | Before | After | Change |
| --- | --- | --- | --- | --- |
| lexer loop, non-ASCII | 2926 | 2946 | 2776 | -5.8% |
| lexer loop, ASCII | 2920 | 2734 | 2567 | -6.1% |
| `m.end()` | 757 | 929 | 759 | -18.3% |
| `m.end(1)` | 861 | 1049 | 1060 | +1.1% |
| short `search`, non-ASCII | 2402 | 2449 | 2449 | 0.0% |
| short `search`, ASCII | 2402 | 2277 | 2271 | -0.3% |
| 3-character window, match | 2268 | 2795 | 2793 | -0.1% |
| 3-character window, miss | 1270 | 1610 | 1621 | +0.6% |

Against `re`, the non-ASCII lexer loop goes from +0.7% to -5.2%
instructions, and the ASCII loop from -6.3% to -12.1%. A call with an argument
costs about 11 instructions more, for the forwarding.

In wall time, the harness gives the lexer loops -6.7% (95% interval -7.0% to
-6.0%) and -7.2% (-8.4% to -6.5%) against "before", and -3.3% and -8.3%
against `re`.

`findall`, `finditer` and `sub` on 200K text change by -0.20% to +0.05%.
`findall`, `is_match` and a `search` miss on short text change by -0.95% to
+0.50%; a second build of the old source, with only unused functions
added, moves the short `findall` rows by -0.72% and -0.90%. The harness's own
`synthetic` forms change by -1.2% to +0.14%, with 2,000 iterations for
`bytes-like-match` and `window-search`, 40 for `group-str` and `rotating-32`,
and 5 for the rest.

Tried and dropped:

- PyO3's checked `cast` for the receiver: slower, for a check that the method
  descriptor makes before the call. A debug assertion checks it in debug
  builds.
- `span` by the same mechanism: it must also build a tuple, which needs more
  `unsafe` code and its own error paths.

### Docs checked

- `spec/docs/architecture.md:349` — the places `unsafe` is confined to — made
  complete: the list did not name `offset_call`, `Match::group_value` and four
  functions of `src/regex.rs`; searched all of `src/` for `unsafe`.
- `spec/docs/architecture.md:370` — how `start` and `end` are called, what the
  raw functions rely on, sub-interpreters, and the `abi3` exception — read the
  code; imported the module and called `end()` in both kinds of
  sub-interpreter: the one that shares the GIL loads it and has the same type
  object, the isolated one raises `ImportError`; built with `--features abi3`
  and ran `tests/test_match.py`.
- `spec/docs/api.md:315` — `start(group=0)`, `end(group=0)`, `span(group=0)`,
  and -1 for an unmatched group — no change; `tests/test_match.py` passes on
  the builds before and after.

### Spec amendments

- [acted] The rules of this change are in `spec/docs/architecture.md`.

### Future-task notes

- [open] `m.span()` costs 804 instructions against 554 in `re`. Measure again
  after a PyO3 upgrade.
- [open] `m.end("w")`, with a group name, costs about 3,120 instructions against
  571 in `re`, before and after this change.
- [open] A group argument whose `__index__` raises gives `IndexError`, where
  `re` lets that exception through, before and after this change.
- [open] On free-threaded 3.14.2, the interpreter can crash when a
  sub-interpreter of the legacy kind that imported the module is destroyed
  (in `finalize_interp_clear`), before and after this change. The cause was
  not looked for.

### Tooling/process

- [open] The `abi3` step in CI does not run `tests/test_match.py`, and it is the
  only build where `start` and `end` are PyO3's methods.
