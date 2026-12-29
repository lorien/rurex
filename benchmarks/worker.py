"""Measurement worker of the paired A/B driver.

`ab.py` starts a new pair of workers, one per side, for every pair of
timed bursts: a process keeps its memory layout and with it an offset of a
percent or so, which only more processes average out. A row that calibrates
does so in two more workers, which time no burst. A worker loads one
form, pins itself and warms up, then answers one JSON object per line on
stdin with one line on stdout:

    python benchmarks/worker.py BENCH NTHREADS FORM

    <- {"ready": true, "extension": {...}, ...}
    -> {"cmd": "calibrate", "target_s": 0.25}
    <- {"iterations": n}                  (null for a single-pass bench)
    -> {"cmd": "burst", "iterations": n, "warmup_s": 0.05, "check": true}
    <- {"wall_s": ..., "calls": ..., "check": ..., "instructions": ...,
        "efficiency": ..., "rejected": null}
    -> EOF, and the worker exits; `ab.py` sends it right after a burst

Under `ab.py --instructions` `wall_s` and `rejected` are ignored, and rows
run at once: on Linux the driver holds the thread that starts a row's workers
to one CPU, which they inherit and pin to. There the worker also runs under
`perf stat`, which counts only while the worker has it enabled, around the
burst (`PerfControl`).

A bench module supplies the work as `workload(form)`; `Workload` says what
it has to provide. The worker times it, with `nthreads` barrier-started
threads, and reports `wall_s` as seconds per call (per pass for a
single-pass bench). A burst is rejected when its efficiency, from each
thread's own CPU time and on a GIL build the time threads waited for a core
(`efficiency`), is too low.
"""

import importlib
import json
import math
import os
import select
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
# The control and acknowledgement FIFOs of the `perf stat` a worker runs under,
# joined by `os.pathsep`; `ab.py` sets it.
PERF_CONTROL_ENV = "RUREX_PERF_CONTROL"
PERF_ACK_TIMEOUT_S = 10


class Workload(NamedTuple):
    """One form of one bench.

    `prepare(index, nthreads, iterations)` runs untimed on measuring thread
    `index` and returns what `run(prepared, iterations)`, the timed part,
    works on. `calls` is how many calls one iteration makes on one thread,
    or None for a single pass over a corpus that the threads split.
    `check(states)` digests the results of every thread's prepared state.
    A burst takes at most `max_iterations`.
    """

    prepare: object
    run: object
    calls: int | None
    check: object
    max_iterations: int = MAX_ITERATIONS


def efficiency(cpu_s, walls, lost_s=None, process_lost_s=None):
    """The CPU efficiency of a burst, from each thread's own CPU time.

    A free-threaded build runs every thread on a core of its own, so the
    lowest thread counts. Under the GIL threads wait for one another by
    design, so a low CPU time does not show a stolen core. The time threads
    were ready to run but had none does: `lost_s` of each thread (Linux),
    or `process_lost_s` of all of them together (macOS). The score is the
    lowest of the CPU time of all threads per longest wall, that CPU time's
    share of itself and the lost time, and, with `lost_s`, each thread's
    share of its wall that it did not lose.

    With neither wait known, `measurement.efficiency` judges: once the sum
    shows that the threads ran in parallel, it takes the lowest thread and so
    rejects waits for the GIL too. A wait known only for the process does not
    single out a thread: one that loses less than about a tenth of the CPU
    time of all threads goes unnoticed.
    """
    if not measurement.gil_enabled():
        return measurement.efficiency(cpu_s, walls, gil=False)[0]
    kept = 1.0
    if lost_s is not None:
        lost = sum(lost_s)
        kept = min(1 - part / wall for part, wall in zip(lost_s, walls))
    elif process_lost_s is not None:
        lost = process_lost_s
    else:
        return measurement.efficiency(cpu_s, walls, gil=True)[0]
    cpu = sum(cpu_s)
    share = cpu / (cpu + lost) if cpu else 0.0
    # A wait spans the clock reads around the wall, so it can exceed it.
    return max(0.0, min(cpu / max(walls), share, kept))


class PerfControl:
    """Switches the counting of the `perf stat` this worker runs under, over
    its `--control` FIFOs. `perf` holds both open before it starts the worker;
    the opens here do not block, so a `perf` that does not is an error and
    not a hang."""

    def __init__(self, ctl, ack):
        self.ctl = os.open(ctl, os.O_WRONLY | os.O_NONBLOCK)
        self.ack = os.open(ack, os.O_RDONLY | os.O_NONBLOCK)

    def send(self, command):
        """Send "enable" or "disable" and wait until `perf` has done it."""
        os.write(self.ctl, f"{command}\n".encode())
        got = b""
        while b"ack\n" not in got:
            if not select.select([self.ack], [], [], PERF_ACK_TIMEOUT_S)[0]:
                raise SystemExit(f"perf did not acknowledge `{command}`")
            chunk = os.read(self.ack, 64)
            if not chunk:
                raise SystemExit(f"perf closed its control before `{command}`")
            got += chunk


class Bursts:
    """The timed bursts of one worker: its CPUs, warm-up and threads."""

    def __init__(self, nthreads):
        self.nthreads = nthreads
        self.cpus, self.distinct = measurement.pick_physical_cpus(nthreads)
        self.pinned = measurement.pin_process(self.cpus)
        self.pin_workers = not measurement.gil_enabled()
        self.warm_s = measurement.warmup_seconds()
        self.warm_buf = measurement.make_warmup_buffer()
        control = os.environ.get(PERF_CONTROL_ENV)
        self.perf = (PerfControl(*control.split(os.pathsep)) if control
                     else None)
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

    def run(self, workload, iterations, warmup_s=0.0, check=False):
        """One timed burst and what it measured, with the digest of its
        results if `check`."""
        n = self.nthreads
        gates = Gates(n, self.perf)
        walls = [0.0] * n
        cpu_s = [0.0] * n
        lost_s = [None] * n
        # Keeps each thread's prepared state alive until the counters are
        # read: freeing a corpus slice is not part of the work.
        prepared = [None] * n

        def work(i):
            state = prepared[i] = workload.prepare(i, n, iterations)
            if warmup_s > 0:
                measurement.warm_up(warmup_s, self.warm_buf)
            # Outside the gates: reading the file hands the GIL over, which
            # would stagger the starts, and must not be counted. A thread
            # that waits at a gate is not ready to run.
            d0 = measurement.thread_run_delay_s()
            gates.ready.wait()
            gates.go.wait()
            c0 = time.thread_time()
            t0 = time.perf_counter()
            workload.run(state, iterations)
            walls[i] = time.perf_counter() - t0
            cpu_s[i] = time.thread_time() - c0
            gates.done.wait()
            gates.release.wait()
            if d0 is not None:
                lost_s[i] = measurement.thread_run_delay_s() - d0

        load_before = measurement.loadavg()
        self._threads(work, gates)
        load_after = measurement.loadavg()
        # Outside the timed and counted window.
        checked = workload.check(prepared) if check else None
        prepared.clear()
        calls = (None if workload.calls is None
                 else n * iterations * workload.calls)
        wall = max(walls)
        if calls is not None:
            wall /= iterations * workload.calls
        score = efficiency(cpu_s, walls,
                           None if None in lost_s else lost_s, gates.lost_s)
        ok, reason = measurement.quality_ok(
            {"efficiency": score,
             "loadavg_before": load_before,
             "loadavg_after": load_after},
            measurement.min_efficiency(), measurement.max_load())
        return {
            "wall_s": wall,
            "burst_s": max(walls),
            "calls": calls,
            "check": checked,
            "instructions": gates.instructions,
            "efficiency": score,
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
            if wall >= target_s or n >= workload.max_iterations:
                return n
            # 5% over the estimate, so that noise does not leave the next
            # burst just short of the target.
            estimate = math.ceil(n * target_s * 1.05 / max(wall, 1e-9))
            n = min(workload.max_iterations, max(n + 1, estimate))


class Gates:
    """The barriers of one burst, shared with the coordinating thread,
    which reads the instruction counter just outside the timed window, or
    has `perf` count between the same two points. There it also reads how
    long the process's threads waited for a core, where the host says."""

    def __init__(self, nthreads, perf=None):
        self.ready, self.go, self.done, self.release = (
            threading.Barrier(nthreads + 1) for _ in range(4))
        self.perf = perf
        self.instructions = None
        self.lost_s = None

    def follow(self):
        try:
            self.ready.wait()
            if self.perf:
                self.perf.send("enable")
            times = measurement.process_times_s()
            before = measurement.instructions_retired()
            self.go.wait()
            self.done.wait()
            after = measurement.instructions_retired()
            times_after = measurement.process_times_s()
            if self.perf:
                self.perf.send("disable")
            if before is not None and after is not None:
                self.instructions = after - before
            if times is not None:
                cpu, runnable = (b - a for a, b in zip(times, times_after))
                self.lost_s = max(0.0, runnable - cpu)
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
                workload, request["iterations"], request["warmup_s"],
                request["check"]))


def main():
    bench, nthreads, form = sys.argv[1], int(sys.argv[2]), sys.argv[3]
    # The protocol owns stdout; anything a bench module prints goes to
    # stderr with the tracebacks.
    replies = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    serve(bench, nthreads, form, sys.stdin, replies)


if __name__ == "__main__":
    main()
