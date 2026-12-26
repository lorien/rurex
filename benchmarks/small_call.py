"""Per-call cost of a small `search` against `re`.

    make build-release && .venv/bin/python benchmarks/small_call.py

One process times each row with rurex and with `re`, side by side, so the
ratio is not a comparison between two sessions. Rows: a short `search`
that returns a `Match` on ASCII and on non-ASCII `str`, `is_match` on the
same string (`re`: `search(...) is not None`), a 3-character window of a
warm 1M-character string with and without a match, and a lexer loop
(`\\w+|.` through `match(s, pos)`) over 200K characters of a new string
per run, on non-ASCII and on ASCII text. The figure is the best of
`--repeat` rounds, in nanoseconds per call (the lexer rows in milliseconds
per loop). Local development-machine numbers, not benchmark-host numbers.

The same rows are a paired A/B bench for `benchmarks/ab.py`, which loads
the baseline and candidate extensions in `worker.py` processes, compares the
result checksums and reports the instruction ratio under `--instructions`:

    python benchmarks/ab.py --bench small_call --threads 1 \
        --baseline var/baseline-so --candidate var/candidate-so \
        --instructions

The wall time of two builds of the same source moves 3-8% with code
layout (AGENTS.md, "Measuring single-thread cost"); to compare builds
without the driver on macOS, run one row under `/usr/bin/time -l` with
`--row` and `--repeat 1`, which prints the instructions retired for a fixed
number of calls:

    /usr/bin/time -l .venv/bin/python benchmarks/small_call.py \
        --row search-nonascii --engine rurex --calls 2000000 --repeat 1

On Linux use `perf stat -e instructions` around the same command (or
`ab.py --bench small_call --instructions`). The bench holds the core lock
like the other runners, with no cores named, because it does not pin.
"""

import argparse
import itertools
import re
import sys
import time

import corelock
import measurement
import rurex
import worker

SHORT_ASCII = "hello world, 42"
SHORT_NONASCII = "h\u00e9llo w\u00f6rld, 42"
WINDOW_CHARS = 1_000_000
WINDOW = (900_000, 900_003)
LEXER_CHARS = 200_000
LEXER_UNITS = {
    "lexer-200k": "h\u00e9llo w\u00f6rld, 42 + \u00fcn\u00efcode; ",
    "lexer-ascii-200k": "hello world, 42 + uncode; ",
}
DEFAULT_CALLS = 200_000
DEFAULT_REPEAT = 7
# Calls of a short-search row in one iteration of an `ab.py` burst: enough
# that the calls outweigh process start-up in the whole-process instruction
# count that `--instructions` takes on Linux.
BURST_CALLS = 20_000


def lexer_text(row):
    """A new string of `LEXER_CHARS` characters per call."""
    unit = LEXER_UNITS[row]
    text = (unit * (LEXER_CHARS // len(unit) + 1))[:LEXER_CHARS]
    return "".join(list(text))


def lex(match, text):
    """The loop a hand-written lexer runs: one `match` per token."""
    pos, n, tokens = 0, len(text), 0
    while pos < n:
        m = match(text, pos)
        pos = m.end()
        tokens += 1
    return tokens


class Row:
    """A call to time: `make(module)` returns `(function, arguments)`."""

    def __init__(self, make):
        self.make = make


def row_search(text, pattern=r"\w+"):
    def make(module):
        return module.compile(pattern).search, (text,)

    return Row(make)


def row_is_match(text, pattern=r"\w+"):
    def make(module):
        # `re` has no `is_match`: its `search(...) is not None` builds the
        # `Match` this row exists to compare against, so the timed call is
        # `search`; the `is not None` test is not worth a bytecode loop.
        if module is rurex:
            return rurex.compile(pattern).is_match, (text,)
        return module.compile(pattern).search, (text,)

    return Row(make)


def row_window(pattern):
    # The first two calls read the string through its end, which fills
    # CPython's UTF-8 cache, so the timed calls are warm.
    text = "\u0436" * WINDOW_CHARS

    def make(module):
        search = module.compile(pattern).search
        search(text)
        search(text)
        return search, (text, *WINDOW)

    return Row(make)


ROWS = {
    "search-ascii": row_search(SHORT_ASCII),
    "search-nonascii": row_search(SHORT_NONASCII),
    "is-match-nonascii": row_is_match(SHORT_NONASCII),
    "window-match": row_window(r"\w+"),
    "window-miss": row_window(r"\d"),
}
FORM_NAMES = (*ROWS, *LEXER_UNITS)


def run_calls(function, arguments, calls):
    """Make `calls` calls and drop their results.

    `map` over repeated arguments runs the loop in C, so the time holds
    the call and its result's disposal and no bytecode of the harness.
    """
    feeds = [itertools.repeat(a, calls) for a in arguments]
    for _ in map(function, *feeds):
        pass


def best_ns(function, arguments, calls, repeat):
    """Nanoseconds per call, best of `repeat` rounds of `calls` calls."""
    best = float("inf")
    for _ in range(repeat):
        start = time.perf_counter_ns()
        run_calls(function, arguments, calls)
        best = min(best, (time.perf_counter_ns() - start) / calls)
    return best


def best_lexer_ms(module, row, repeat):
    """Milliseconds per loop over a new string, best of `repeat`."""
    match = module.compile(r"\w+|.").match
    best = float("inf")
    for _ in range(repeat):
        text = lexer_text(row)
        measurement.forget_last_cold_read()
        start = time.perf_counter()
        lex(match, text)
        best = min(best, time.perf_counter() - start)
    return best * 1e3


def result_check(value):
    """A stable checksum of one row's result, for `ab.py` to compare."""
    if value is None:
        return {"kind": "miss"}
    if isinstance(value, bool):
        return {"kind": "bool", "value": value}
    if isinstance(value, int):
        return {"kind": "count", "n": value}
    return {"kind": "match", "span": list(value.span())}


def lexer_workload(row):
    """One iteration lexes one new string."""
    match = rurex.compile(r"\w+|.").match

    def run(text, iterations):
        for _ in range(iterations):
            # A string that was lexed before keeps its UTF-8 form. The slice
            # is one memory copy, so making the new string inside the timed
            # window costs well under 1% of the loop.
            fresh = (" " + text)[1:]
            measurement.forget_last_cold_read()
            lex(match, fresh)

    return worker.Workload(
        prepare=lambda index, nthreads: lexer_text(row),
        run=run,
        calls=1,
        check=lambda text: result_check(lex(match, text)),
        clock=time.process_time,
    )


def workload(row):
    """The `worker.Workload` of one row."""
    if row not in FORM_NAMES:
        raise SystemExit(f"unknown row {row!r}; rows: {', '.join(FORM_NAMES)}")
    if row in LEXER_UNITS:
        return lexer_workload(row)
    function, arguments = ROWS[row].make(rurex)
    return worker.Workload(
        prepare=lambda index, nthreads: None,
        run=lambda _, iterations: run_calls(
            function, arguments, iterations * BURST_CALLS),
        calls=BURST_CALLS,
        check=lambda _: result_check(function(*arguments)),
        clock=time.process_time,
    )


def report(repeat, calls):
    print(f"{'row':20} {'re':>9} {'rurex':>9} {'rurex/re':>9}")
    for name, row in ROWS.items():
        cells = []
        for module in (re, rurex):
            cells.append(best_ns(*row.make(module), calls, repeat))
        print(f"{name:20} {cells[0]:7.1f}ns {cells[1]:7.1f}ns {cells[1] / cells[0]:9.2f}")
    for row in LEXER_UNITS:
        cells = [best_lexer_ms(module, row, repeat) for module in (re, rurex)]
        print(f"{row:20} {cells[0]:7.1f}ms {cells[1]:7.1f}ms {cells[1] / cells[0]:9.2f}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=DEFAULT_REPEAT)
    parser.add_argument("--calls", type=int, default=DEFAULT_CALLS)
    parser.add_argument("--row", choices=[*FORM_NAMES])
    parser.add_argument("--engine", choices=["re", "rurex"], default="rurex")
    args = parser.parse_args()
    if hasattr(rurex, "_counters"):
        sys.exit("needs the plain build: make build-release")
    with corelock.CoreLock(cpus=[], command=sys.argv):
        if args.row is None:
            report(args.repeat, args.calls)
            return
        module = rurex if args.engine == "rurex" else re
        if args.row in LEXER_UNITS:
            print(f"{best_lexer_ms(module, args.row, args.repeat):.1f} ms")
            return
        function, arguments = ROWS[args.row].make(module)
        print(f"{best_ns(function, arguments, args.calls, args.repeat):.1f} ns")


if __name__ == "__main__":
    main()
