"""Speed of a cold `str` read with and without the PEP 393 layout (ADR-0043).

Needs the `counters` build, which carries the `_layout_off` hook:

    make build-test && .venv/bin/python benchmarks/no_layout_speed.py

This is the one benchmark that times the counters build, which every other
runner refuses (`measurement.require_plain_build`): `_layout_off` exists
only there. The counters add a constant per call, not per character, so
the ratios between the three columns hold on 1M-character strings.

For each storage kind it builds a fresh 1M-character non-ASCII `str` per
repetition (so the string is cold) and times `search` with a pattern that
has no literal, which transcodes the whole text. The third column times
CPython's `str.encode` on the same kind of string. The figure is the best
of `--repeat` runs, as milliseconds and as GB/s of UTF-8 produced. Local
development-machine numbers, not benchmark-host numbers. It holds the core
lock like the other runners, with no cores named, because it does not pin.
"""

import argparse
import sys
import time

import corelock
import measurement
import rurex

KINDS = {
    "UCS-1": "\u00e9",  # 2 UTF-8 bytes
    "UCS-2": "\u0436",  # 2 UTF-8 bytes
    "UCS-4": "\U0001f600",  # 4 UTF-8 bytes
}
CHARS = 1_000_000


def best_of(unit, repeat, call):
    best = float("inf")
    for _ in range(repeat):
        text = unit * CHARS
        # A new string can sit at the address of the last one read cold.
        measurement.forget_last_cold_read()
        start = time.perf_counter()
        call(text)
        best = min(best, time.perf_counter() - start)
    return best


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=12)
    args = parser.parse_args()
    if not hasattr(rurex, "_layout_off"):
        raise SystemExit("needs the counters build: make build-test")
    with corelock.CoreLock(cpus=[], command=sys.argv):
        report(args.repeat)


def report(repeat):
    search = rurex.compile(".").search
    print(f"{'kind':6} {'layout':>10} {'code point':>12} {'str.encode':>12}   ms, GB/s of UTF-8")
    for kind, unit in KINDS.items():
        out_bytes = len(unit.encode()) * CHARS
        cells = []
        for off in (False, True):
            rurex._layout_off(off)
            try:
                seconds = best_of(unit, repeat, search)
            finally:
                rurex._layout_off(False)
            cells.append(seconds)
        cells.append(best_of(unit, repeat, str.encode))
        shown = [f"{s * 1e3:5.2f} {out_bytes / s / 1e9:4.2f}" for s in cells]
        print(f"{kind:6} {shown[0]:>10} {shown[1]:>12} {shown[2]:>12}")


if __name__ == "__main__":
    main()
