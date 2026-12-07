"""Synthetic single-call workloads for the paired A/B driver.

The corpus benchmarks (`telegram.py`, `frontend_html.py`) are
findall-shaped: one scan per document over a whole pile, `--op` only
reaches the Telegram corpus, and the published suite in `run.py` times
piles of operations rather than one call. This module measures the other
shape: **one regex call on one document**, timed per call, which is how
per-call costs (a `sub` with a literal template, a group-reference
template, a zero-width pattern, a result string that has to be restored
from a lone surrogate) actually show up.

    python benchmarks/ab.py --bench synthetic --forms literal-str \
        --threads 1 --samples 6 --baseline A --candidate B

    python benchmarks/synthetic.py --point RE NTHREADS FORM OUT.json  # child

Documents come from `suite.script_text`/`regime_text`, so every form
holds the same number of characters and the same number of marker
tokens, and a row difference is a difference in the operation or in the
storage kind, never in the input size.

Two properties the driver relies on:

- `check` — every point reports a checksum of its result, so `ab.py` can
  abort when the two sides did different work (a build that skips work
  would otherwise read as a speedup).
- `cold-ucs4` and `mapped-sub` build their documents fresh inside the
  timed loop, because CPython caches the UTF-8 form per `str` object;
  every other form is warmed once with `suite.warm_utf8_cache` before
  the timer starts. The warmer is the engine-independent one on purpose:
  both A/B sides must start from the same storage state, which is not
  true of a warmer that goes through the library under test.
"""

import hashlib
import json
import pathlib
import statistics
import sys
import threading
import time
from typing import NamedTuple

import corelock
import measurement
import suite

DOC_CHARS = 256 * 1024
MARKER = "@user"
ROUNDS = 5
TARGET_S = 0.25
COLD_STRINGS = 36


class Form(NamedTuple):
    """One named scenario.

    `storage` is what the document must be (`str` kinds by name, or
    `bytes`); `chars` is the fixed character count the documents are
    built at; `fresh` marks a form whose timed calls must each get a new
    `str` object, so no UTF-8 cache can serve them.
    """

    storage: str
    pattern: object
    repl: object = None
    op: str = "sub"
    token: object = MARKER
    fresh: bool = False


FORMS = {
    # Literal replacement template: one `find_iter` scan that collects
    # spans only (ADR-0022), on a document whose storage is zero-copy.
    "literal-str": Form(storage="ascii", pattern=r"\s+", repl=" "),
    "literal-bytes": Form(storage="bytes", pattern=rb"\s+", repl=b" "),
    # Group-reference template: the replacement has to expand captures,
    # on ASCII and on a 2-byte script.
    "group-str": Form(storage="ascii", pattern=r"(\w+)@", repl=r"\1 at"),
    "group-nonascii": Form(storage="ucs2", pattern=r"(\w+)", repl=r"[\1]"),
    # Zero-width pattern: a match at every position, so the result is
    # built from one replacement per character.
    "zero-width": Form(storage="ascii", pattern=r"x*", repl="-"),
    # A document that can never have its UTF-8 cached: lone surrogates
    # are not encodable, so every call transcodes and every result gap
    # goes through the surrogate-preserving decode (ADR-0023).
    "mapped-sub": Form(
        storage="surrogate", pattern=r"\s+", repl="-", fresh=True
    ),
    # The cold transcode probe: one search per fresh string, so the
    # UCS-4 encode is inside the timed window on every call.
    "cold-ucs4": Form(
        storage="ucs4", pattern=".", op="search", repl=None, fresh=True
    ),
}

class Call(NamedTuple):
    """One timed unit: the document and the zero-argument call on it."""

    doc: object
    fn: object


def make_document(form):
    """Build the form's document. A new object every call: only the
    point decides whether to reuse it, which is what makes the `fresh`
    forms cold."""
    if form.storage == "bytes":
        return suite.regime_text("bytes", DOC_CHARS, token=form.token)
    return suite.script_text(form.storage, DOC_CHARS, token=form.token)


def result_check(value):
    """A stable digest of a call result, so both A/B sides can be shown
    to have produced the same thing."""
    if isinstance(value, bytes):
        return {
            "kind": "bytes",
            "size": len(value),
            "sha1": hashlib.sha1(value).hexdigest()[:16],
        }
    if isinstance(value, str):
        return {
            "kind": "str",
            "chars": len(value),
            "sha1": hashlib.sha1(value.encode("utf-8", "surrogatepass"))
            .hexdigest()[:16],
        }
    if value is None:
        return {"kind": "miss"}
    return {"kind": "match", "span": list(value.span())}


def build(form):
    """Return `(builder, check)` for one form.

    `builder()` yields the list of `Call`s for one timed round: a warm
    form hands out the same warmed object every time, a fresh form hands
    out new objects, because CPython caches the UTF-8 form per `str`.
    """
    import rurex

    rx = rurex.compile(form.pattern)

    if form.op == "search":
        def one(doc):
            return rx.search(doc)
    else:
        sub = rx.sub

        def one(doc, repl=form.repl):
            return sub(repl, doc)

    if form.fresh:
        def builder():
            return [Call(doc, lambda doc=doc: one(doc))
                    for doc in (make_document(form)
                                for _ in range(COLD_STRINGS))]
    else:
        doc = make_document(form)
        if isinstance(doc, str):
            suite.warm_utf8_cache(doc)

        def builder():
            return [Call(doc, lambda: one(doc))]

    check = result_check(one(make_document(form)))
    return builder, check


def _one_round(builder, iterations):
    """Seconds for `iterations` passes over one round's calls, the CPU
    time spent on them, and the call count (raw values, one worker)."""
    calls = builder()
    t0 = time.perf_counter()
    c0 = time.process_time()
    for _ in range(iterations):
        for call in calls:
            call.fn()
    return time.perf_counter() - t0, time.process_time() - c0, len(calls)


def _calibrate(builder):
    """Iterations that put one round just over `TARGET_S`."""
    n = 1
    while True:
        wall, _, calls = _one_round(builder, n)
        if wall >= TARGET_S or n >= 1 << 16:
            return max(n, 1), calls
        n = max(2, min(1 << 16, n * max(2, int(TARGET_S / max(wall, 1e-9)))))


def single_point(nthreads, engine, form):
    """One timed point in THIS (fresh) process. Returns the seconds per
    call, the CPU efficiency of the measured window, and the checksum."""
    builder, check = build(form)
    cpus, distinct = measurement.pick_physical_cpus(nthreads)
    pinned = measurement.pin_process(cpus)
    env_before = measurement.environment(cpus)
    warm_s = measurement.warmup_seconds()
    warm_buf = measurement.make_warmup_buffer() if warm_s > 0 else b""
    iterations, calls = _calibrate(builder)
    start = threading.Barrier(nthreads)
    run = threading.Barrier(nthreads)
    walls = [0.0] * nthreads
    cpu_s = [0.0] * nthreads
    worker_pinned = [False] * nthreads
    pin_workers = not measurement.gil_enabled()

    def work(i):
        worker_pinned[i] = (
            measurement.pin_current(cpus[i]) if pin_workers else pinned
        )
        start.wait()                            # all workers warm together
        if warm_s > 0:
            measurement.warm_up(warm_s, warm_buf)
        run.wait()                              # all workers released
        walls[i], cpu_s[i], _ = _one_round(builder, iterations)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(nthreads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    env_after = measurement.environment(cpus)
    eff, eff_kind = measurement.efficiency(cpu_s, walls)
    info = measurement.warmup_summary(warm_s, distinct, cpus, pinned)
    info.update({
        "worker_affinity_pinned": worker_pinned,
        "worker_pinning": "per-core" if pin_workers else "process",
        "worker_wall_s": walls,
        "worker_cpu_s": cpu_s,
        "efficiency": eff,
        "efficiency_kind": eff_kind,
        "loadavg_before": env_before["loadavg"],
        "loadavg_after": env_after["loadavg"],
        "governor": env_before["governor"],
        "frequency_before_khz": env_before["freq_khz"],
        "frequency_after_khz": env_after["freq_khz"],
    })
    return max(walls) / (iterations * calls), check, info


def single_point_median(nthreads, engine, form):
    """The point's per-call cost: median of `ROUNDS` rounds."""
    per_call = []
    for _ in range(ROUNDS):
        wall, check, info = single_point(nthreads, engine, form)
        per_call.append(wall)
    return statistics.median(per_call), check, info


def _child_main():
    """`--point ENGINE NTHREADS FORM OUT.json`: run one point, exit."""
    i = sys.argv.index("--point")
    engine, nthreads, form_name, out = (
        sys.argv[i + 1],
        int(sys.argv[i + 2]),
        sys.argv[i + 3],
        sys.argv[i + 4],
    )
    if form_name not in FORMS:
        raise SystemExit(
            f"unknown form {form_name!r}; forms: {', '.join(FORMS)}"
        )
    form = FORMS[form_name]
    min_eff = measurement.min_efficiency()
    max_load = measurement.max_load()
    rejected = []
    for attempt in range(measurement.retries() + 1):
        wall_s, check, info = single_point_median(nthreads, engine, form)
        ok, reason = measurement.quality_ok(info, min_eff, max_load)
        if ok:
            break
        rejected.append({"reason": reason,
                         "efficiency": info["efficiency"],
                         "loadavg": info.get("loadavg_before")})
        print(f"  rejected {engine} {form_name} threads={nthreads}: {reason}",
              flush=True)
    else:
        raise SystemExit(
            f"benchmark point rejected after {measurement.retries() + 1} "
            f"attempts: {rejected[-1]['reason']}"
        )
    result = {
        "engine": engine,
        "threads": nthreads,
        "form": form_name,
        "wall_s": wall_s,
        "unit": "s/call",
        "check": check,
        "measurement": info,
        "attempts": attempt + 1,
        "rejected": rejected,
        "min_efficiency": min_eff,
    }
    pathlib.Path(out).write_text(json.dumps(result))
    print(
        f"  {engine:5} {form_name:14} threads={nthreads} "
        f"{wall_s * 1e6:9.1f} us/call ({check.get('kind')}, "
        f"eff={info['efficiency']:.2f})",
        flush=True,
    )


def main():
    if "--point" in sys.argv:
        with corelock.CoreLock(command=sys.argv):
            _child_main()
        return
    print(__doc__.strip())


if __name__ == "__main__":
    main()
