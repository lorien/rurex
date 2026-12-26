"""Measurement worker of the paired A/B driver.

`ab.py` starts a new pair of workers, one per side, for every pair of
timed bursts: a process keeps its memory layout and with it an offset of a
percent or so, which only more processes average out. A worker loads one
form, pins itself and warms up, then answers one JSON object per line on
stdin with one line on stdout:

    python benchmarks/worker.py BENCH NTHREADS FORM

    <- {"ready": true, "extension": {...}, ...}
    -> {"cmd": "calibrate", "target_s": 0.25}
    <- {"iterations": n}                  (null for a single-pass bench)
    -> {"cmd": "burst", "iterations": n, "warmup_s": 0.05}
    <- {"wall_s": ..., "calls": ..., "check": ..., "instructions": ...,
        "efficiency": ..., "rejected": null}
    -> EOF, and the worker exits

A bench module supplies the work as `workload(form)`; `Workload` says what
it has to provide. The worker times it, with `nthreads` barrier-started
threads, and reports `wall_s` as seconds per call (per pass for a
single-pass bench).
"""

import importlib
import json
import math
import os
import sys
import threading
import time
from typing import NamedTuple

import measurement

MODULES = {
    "telegram": "telegram",
    "homepage": "frontend_html",
    "synthetic": "synthetic",
    "small_call": "small_call",
}
MAX_ITERATIONS = 1 << 24


class Workload(NamedTuple):
    """One form of one bench.

    `prepare(index, nthreads)` runs untimed on measuring thread `index`
    and returns what `run(prepared, iterations)`, the timed part, works
    on. `calls` is how many calls one iteration makes on one thread, or
    None for a single pass over a corpus that the threads split. `check`
    digests the result of a prepared state, or is None. `clock` is the CPU
    clock behind the efficiency check.
    """

    prepare: object
    run: object
    calls: int | None
    check: object
    clock: object


class Bursts:
    """The timed bursts of one worker: its CPUs, warm-up and threads."""

    def __init__(self, nthreads):
        self.nthreads = nthreads
        self.cpus, self.distinct = measurement.pick_physical_cpus(nthreads)
        self.pinned = measurement.pin_process(self.cpus)
        self.pin_workers = not measurement.gil_enabled()
        self.warm_s = measurement.warmup_seconds()
        self.warm_buf = measurement.make_warmup_buffer()
        if self.warm_s > 0:
            self._threads(lambda i: measurement.warm_up(
                self.warm_s, self.warm_buf))

    def _pin(self, i):
        if self.pin_workers:
            measurement.pin_current(self.cpus[i])

    def _threads(self, work, between=None):
        """Run `work(i)` on every thread; `between` runs on this one while
        the threads are inside their work.

        An exception on this thread, Ctrl-C included, breaks the barriers of
        `between`: threads left waiting on them would never be joined, and
        the process would not exit.
        """
        errors = []

        def body(i):
            try:
                self._pin(i)
                work(i)
            except BaseException as exc:
                errors.append(exc)
                if between is not None:
                    between.abort()

        threads = [threading.Thread(target=body, args=(i,))
                   for i in range(self.nthreads)]
        try:
            for th in threads:
                th.start()
            if between is not None:
                between.follow()
            for th in threads:
                th.join()
        except BaseException:
            if between is not None:
                between.abort()
            raise
        if errors:
            raise errors[0]

    def run(self, workload, iterations, warmup_s=0.0):
        """One timed burst and what it measured."""
        n = self.nthreads
        gates = Gates(n)
        walls = [0.0] * n
        cpu_s = [0.0] * n
        # Keeps each thread's prepared state alive until the counters are
        # read: freeing a corpus slice is not part of the work.
        prepared = [None] * n
        checks = [None]

        def work(i):
            state = prepared[i] = workload.prepare(i, n)
            if warmup_s > 0:
                measurement.warm_up(warmup_s, self.warm_buf)
            gates.ready.wait()
            gates.go.wait()
            c0 = workload.clock()
            t0 = time.perf_counter()
            workload.run(state, iterations)
            walls[i] = time.perf_counter() - t0
            cpu_s[i] = workload.clock() - c0
            gates.done.wait()
            gates.release.wait()
            if i == 0 and workload.check is not None:
                checks[0] = workload.check(state)

        load_before = measurement.loadavg()
        self._threads(work, gates)
        prepared.clear()
        calls = (None if workload.calls is None
                 else n * iterations * workload.calls)
        wall = max(walls)
        if calls is not None:
            wall /= iterations * workload.calls
        efficiency = measurement.efficiency(cpu_s, walls)[0]
        ok, reason = measurement.quality_ok(
            {"efficiency": efficiency,
             "loadavg_before": load_before,
             "loadavg_after": measurement.loadavg()},
            measurement.min_efficiency(), measurement.max_load())
        return {
            "wall_s": wall,
            "burst_s": max(walls),
            "calls": calls,
            "check": checks[0],
            "instructions": gates.instructions,
            "efficiency": efficiency,
            "rejected": None if ok else reason,
        }

    def calibrate(self, workload, target_s):
        """Iterations that make one burst last at least `target_s`, or
        None for a single-pass workload."""
        if workload.calls is None:
            return None
        n = 1
        while True:
            wall = self.run(workload, n)["burst_s"]
            if wall >= target_s or n >= MAX_ITERATIONS:
                return n
            # 5% over the estimate, so that noise does not leave the next
            # burst just short of the target.
            estimate = math.ceil(n * target_s * 1.05 / max(wall, 1e-9))
            n = min(MAX_ITERATIONS, max(n + 1, estimate))


class Gates:
    """The barriers of one burst, shared with the coordinating thread,
    which reads the instruction counter just outside the timed window."""

    def __init__(self, nthreads):
        self.ready, self.go, self.done, self.release = (
            threading.Barrier(nthreads + 1) for _ in range(4))
        self.instructions = None

    def follow(self):
        try:
            self.ready.wait()
            before = measurement.instructions_retired()
            self.go.wait()
            self.done.wait()
            after = measurement.instructions_retired()
            if before is not None:
                self.instructions = after - before
            self.release.wait()
        except threading.BrokenBarrierError:
            pass  # a thread failed; `_threads` raises its exception

    def abort(self):
        for barrier in (self.ready, self.go, self.done, self.release):
            barrier.abort()


def serve(bench, nthreads, form, requests, replies):
    """Answer requests until the input ends."""
    def reply(message):
        replies.write(json.dumps(message) + "\n")
        replies.flush()

    workload = importlib.import_module(MODULES[bench]).workload(form)
    bursts = Bursts(nthreads)
    reply({
        "ready": True,
        "extension": measurement.extension_identity(),
        "affinity_cpus": bursts.cpus if bursts.pinned else None,
        "distinct_physical_cores": bursts.distinct,
    })
    for line in requests:
        request = json.loads(line)
        if request["cmd"] == "calibrate":
            reply({"iterations": bursts.calibrate(
                workload, request["target_s"])})
        else:
            reply(bursts.run(
                workload, request["iterations"], request["warmup_s"]))


def main():
    bench, nthreads, form = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    # The protocol owns stdout; anything a bench module prints goes to
    # stderr with the tracebacks.
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    serve(bench, nthreads, form, sys.stdin, replies)


if __name__ == "__main__":
    main()
