"""Paired A/B runner for the real-world benchmarks.

A pair is one timed burst with the baseline extension and one with the
candidate, in random order, each in a new worker process (`worker.py`)
that ends before the other one's burst, and pairs are taken until the
bootstrap confidence interval of the median paired ratio is narrow enough.
Use --aa to calibrate the measurement noise floor with the same protocol.

    python benchmarks/ab.py --bench homepage --threads 1,4 \
        --forms str,bytes \
        --baseline var/baseline-so313 --candidate var/candidate-so313

    python benchmarks/ab.py --bench homepage --aa

    python benchmarks/ab.py --bench telegram --op sub --pattern '@[a-z]{5,}' \\
        --forms str --baseline var/baseline-so --candidate var/candidate-so

    python benchmarks/ab.py --bench synthetic --forms literal-str,group-str \
        --threads 1 --baseline var/baseline-so --candidate var/candidate-so

`--op` (findall, split, sub, subn) and `--pattern` apply to the telegram
bench only; see `telegram.py`. `small_call` rows are single-threaded, so
its default is one thread.

Each workload module is one measurement shape: `telegram.py` and
`frontend_html.py` are findall-shaped corpus runs (a burst is one pass
over fresh objects), `synthetic.py` times single calls on synthetic
documents, and `small_call.py` times the fixed cost of short searches and
lexer loops (a burst of these two repeats the calls for `--burst` seconds,
with an iteration count calibrated once per row on the baseline, in workers
that time no burst, and used by every burst of the row). A burst
reports in `check` a checksum of its result: every burst of `synthetic` and
`small_call`, and of the corpus benches, where it costs a full pass, the two
of a row's first accepted pair. The two sides of a cell are compared, and
any disagreement aborts the matrix, because otherwise a build that produces
the wrong result — or skips the work — would read as a speedup.

A cell takes at least `--samples` pairs (8, or 5 under `--instructions`)
and stops at the first pair after that where the half-width,
(high - low) / 2, of the 95% interval of the median ratio is at most `--ci`
percent, or at `--max-samples` pairs;
`--max-samples` equal to `--samples` fixes the count. An asymmetric
interval can therefore reach further than `--ci` from the median on one
side, and because the run stops when the interval looks narrow, the
reported 95% interval covers somewhat less than 95%.

Two floors, because they bound different things. `--aa` runs the same
extension on both sides, which bounds the noise of one build. A real A/B
compares two builds of the same source, and the compiler places the hot
loops differently between them (`lto = "fat"`, `codegen-units = 1`), which
`--aa` cannot see: `--layout-floor DIR` takes a second build of the same
source whose layout only has moved, runs the same matrix against it, and
refuses a directory whose extension is byte-identical to the baseline. On
a build whose per-call cost is small, that floor is several percent.

`--instructions` compares the work and not the time: it counts instructions
retired and reports only the instruction ratio and its interval, which the
stopping rule reads. A row's iteration count is calibrated as above
(`--iterations` gives a count instead, except for a corpus bench, whose burst
is one pass). Instructions do not move with layout, so they are what separates
"does less work" from "lands in a better place" — a claim below the layout
floor needs them, and floors do not apply to them. Counts need no steady clock
and no free core either: there is no warm-up, no pair is rejected for
efficiency or load, and `--jobs` single-threaded rows run at once, on Linux
each held to one of the locked cores. Rows with more threads run alone, after
those, because GIL hand-offs and lock waits depend on timing and change the
count.
On macOS a worker reads its own counter around its burst, where the host
reports one (virtual machines expose no CPU counters, and `--instructions`
is refused there); on Linux it runs under `perf stat -e instructions`, which
starts disabled and which the worker enables around its burst (`--control`,
perf 5.10 or later).

Each side directory must contain an importable rurex extension (for
example `rurex.cpython-313-x86_64-linux-gnu.so`). With no directory the
currently installed rurex is used. The whole paired matrix holds
`/tmp/core4.lock`; the workers run under that lease. A corpus cache that is
missing is built before the first worker starts.

A timed run of more threads than the process has physical cores (performance
cores on macOS) is refused before it waits for that lock.
"""

import argparse
import concurrent.futures
import contextlib
import hashlib
import json
import os
import pathlib
import platform
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading

import corelock
import floors
import measurement
import worker

HERE = pathlib.Path(__file__).parent
WORKER = HERE / "worker.py"

# The benches, and the `--forms` values each workload module takes when the flag is
# omitted. The corpus modules select the storage form (`str`, `bytes`);
# `synthetic.py` names one scenario per form, and
# `tests/test_bench_harness.py` pins this list to that module's registry
# so the two cannot drift. `small_call.py` names one per row.
FORMS_DEFAULTS = {
    "telegram": "str,bytes",
    "homepage": "str,bytes",
    "synthetic": (
        "literal-str,literal-bytes,group-str,group-nonascii,zero-width,"
        "mapped-sub,cold-ucs4,window-search,rotating-32,bytes-like-match,"
        "split-str,finditer-words,finditer-markers,finditer-first,"
        "scanner-words,early-stop-finditer,early-stop-scanner"
    ),
    "small_call": (
        "search-ascii,search-nonascii,is-match-nonascii,window-match,"
        "window-miss,lexer-200k,lexer-ascii-200k"
    ),
}

# The field a burst uses to report its result checksum.
CHECK_FIELD = "check"

MIN_PAIRS = 8
# The minimum under `--instructions`: 5 is the fewest pairs whose full range
# covers the median about 95% of the time (93.75%), and the bootstrap
# interval of 5 pairs is that range.
MIN_COUNTED_PAIRS = 5
MAX_PAIRS = 30
# Seconds a calibrated burst lasts at least (`--burst`), and under
# `--instructions`, where a count needs no long timed window.
BURST_S = 0.25
COUNTED_BURST_S = 0.05
# The benches whose burst is one pass over a corpus: no count to calibrate.
CORPUS_BENCHES = ("telegram", "homepage")
SIDES = ("baseline", "candidate")
# How long a worker may take to exit once its input has ended: it may still
# be loading a corpus or finishing a burst.
CLOSE_TIMEOUT_S = 30
PERF_PROBE_TIMEOUT_S = 30
# What `perf_required` runs under `perf`: a burst's switching of the counting,
# around nothing.
PERF_PROBE = """\
import os, sys
sys.path.insert(0, sys.argv[1])
import worker
control = worker.PerfControl(
    *os.environ[worker.PERF_CONTROL_ENV].split(os.pathsep))
control.send("enable")
control.send("disable")
"""
# What `perf` writes to standard error when its counting starts disabled and at
# each command on `--control`.
PERF_NOTICES = ("Events disabled", "Events enabled")
# A notice line, optionally prefixed by ANSI escapes or a debug timestamp.
PERF_NOTICE_LINE = re.compile(
    r"(?:\x1b\[[0-9;]*[A-Za-z])*"
    r"(?:\[[^\]\r\n]*\]\s*)?"
    r"(?:" + "|".join(map(re.escape, PERF_NOTICES)) + r")"
    r"(?:\x1b\[[0-9;]*[A-Za-z])*"
)


def parse_csv(text, cast=str):
    return [cast(x.strip()) for x in text.split(",") if x.strip()]


def check_mismatch(baseline_checks, candidate_checks):
    """The first two reported checksums that disagree, else None.

    A checksum is compared only when both sides report one; a burst that
    was not asked for its own reports none. The values inside
    one side are compared too: a form that reports one result on one
    sample and a different one on the next did not do the same work
    twice, and its wall time measures nothing.
    """
    base = [c for c in baseline_checks if c is not None]
    cand = [c for c in candidate_checks if c is not None]
    if not base or not cand:
        return None
    for value in cand + base:
        if value != base[0]:
            return [base[0], value]
    return None


def py_path(directory, env):
    if not directory:
        return env
    old = env.get("PYTHONPATH")
    env["PYTHONPATH"] = directory + (os.pathsep + old if old else "")
    return env


def extension_fingerprint(directory):
    """A fingerprint of every extension file in a side directory.

    `None` when the directory has no extension of its own (the installed
    one is then used) or when it cannot be read, in which case the caller
    cannot prove that a floor build differs from the baseline.
    """
    if not directory:
        return None
    root = pathlib.Path(directory)
    files = sorted(p for p in root.rglob("*.so") if p.is_file())
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.read_bytes())
    return digest.hexdigest()


def same_build(first, second):
    """True when two side directories hold byte-identical extensions."""
    left = extension_fingerprint(first)
    right = extension_fingerprint(second)
    return left is not None and left == right


def parse_perf_count(text, event="instructions"):
    """One counter from `perf stat -x,` CSV output.

    A row is `value,unit,event,...`, so the event name identifies it. A
    hybrid CPU reports the event once per core type (`cpu_core/instructions`
    and `cpu_atom/instructions`), so every row that names the event is
    summed; the count is plain digits, but thousands separators are
    stripped anyway in case an older `perf` prints them. The name carries
    the modifiers `perf` counted with: `instructions:u` for an unprivileged
    user, `cpu_core/instructions/u` on a hybrid CPU.
    """
    names = re.compile(rf"{event}(:[a-zA-Z]+)?|[^/]+/{event}/[a-zA-Z]*")
    total = 0
    found = False
    for line in text.splitlines():
        fields = line.strip().split(",")
        if len(fields) < 3:
            continue
        if not names.fullmatch(fields[2]):
            continue
        value = fields[0].strip().replace(" ", "").replace("\u2009", "")
        # A hybrid CPU reports the unused core type's event as
        # `<not counted>` when the process is pinned to the other type.
        if not value or not value.lstrip("-").isdigit():
            continue
        total += int(value)
        found = True
    if not found:
        raise ValueError(f"no {event} count in perf output: {text!r}")
    return total


def perf_stat(directory):
    """`(command, environment, counts)`: the `perf stat` command prefix that
    counts a worker into the file `counts` in `directory`, and what that
    worker needs in its environment. Counting starts disabled, and the worker
    switches it around its burst over the two FIFOs made here
    (`worker.PerfControl`), so start-up, preparation and the check are not
    in the count."""
    root = pathlib.Path(directory)
    ctl, ack, counts = root / "ctl", root / "ack", root / "perf.csv"
    os.mkfifo(ctl)
    os.mkfifo(ack)
    command = ("perf", "stat", "-x,", "-e", "instructions",
               "-o", str(counts), "--delay=-1", f"--control=fifo:{ctl},{ack}")
    env = {worker.PERF_CONTROL_ENV: f"{ctl}{os.pathsep}{ack}"}
    return command, env, counts


def without_perf_notices(text):
    return "".join(
        line for line in text.splitlines(keepends=True)
        if PERF_NOTICE_LINE.fullmatch(line.rstrip("\r\n")) is None
    )


def perf_required():
    """The error for `--instructions` on a host without a usable counter:
    on Linux a `perf` that cannot switch its counting over `--control` or
    cannot count the event; on macOS a host whose kernel reports no
    retired instructions (a virtual machine)."""
    if sys.platform == "darwin":
        try:
            counted = measurement.instructions_retired() is not None
        except OSError as error:
            return ("--instructions needs a macOS host that reports retired "
                    f"instructions; proc_pid_rusage failed: {error}")
        if not counted:
            return ("--instructions needs a macOS host that reports retired "
                    "instructions; this host reports none (virtual machines "
                    "do not count them)")
        return None
    if shutil.which("perf") is None:
        return "--instructions needs `perf` on PATH (Linux perf_event)"
    needs = ("--instructions needs `perf stat --control` (perf 5.10 or later) "
             "that can count instructions")
    with tempfile.TemporaryDirectory() as directory:
        try:
            command, env, counts = perf_stat(directory)
            probe = subprocess.run(
                [*command, sys.executable, "-c", PERF_PROBE, str(HERE)],
                env=dict(os.environ, **env), capture_output=True, text=True,
                errors="replace", timeout=PERF_PROBE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            return (f"{needs}, and the `perf` on PATH did not finish within "
                    f"{PERF_PROBE_TIMEOUT_S} s")
        except OSError as error:
            return f"{needs}, and the `perf` on PATH failed: {error}"
        lines = without_perf_notices(probe.stderr).splitlines()
        said = [line.strip() for line in lines if line.strip()]
        if probe.returncode == 0:
            try:
                parse_perf_count(counts.read_text())
                return None
            except (OSError, ValueError) as error:
                said.insert(0, str(error))
    return f"{needs}, and the `perf` on PATH failed: {' '.join(said[:5])}"


class Worker:
    """One `worker.py` process, started with one side's extension. It loads
    its form while the caller goes on; `wait_ready` waits for that."""

    def __init__(self, python, bench, nthreads, form, directory, warmup,
                 wrapper=(), wrapper_env=(), stderr=None):
        env = py_path(directory, dict(os.environ))
        env["RUREX_WARMUP"] = str(warmup)
        env.update(wrapper_env)
        # Behind a wrapper such as `perf` the worker is a second process,
        # which a kill has to reach too, so the two get a process group of
        # their own. A terminal's Ctrl-C does not reach that group; the
        # driver kills it.
        self.grouped = bool(wrapper)
        self.process = subprocess.Popen(
            [*wrapper, python, str(WORKER), bench, str(nthreads), form],
            env=env, text=True, start_new_session=self.grouped,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
        )

    def _reply(self):
        line = self.process.stdout.readline()
        if not line:
            raise SystemExit(
                f"benchmark worker exited with status {self.process.wait()}; "
                "its error is above"
            )
        return json.loads(line)

    def wait_ready(self):
        return self._reply()

    def request(self, **message):
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        return self._reply()

    def close(self):
        """End the input, which ends the worker, and kill one that stays:
        the driver holds the core lock and must not wait for ever."""
        if self.process.stdin.closed:
            return
        try:
            self.process.communicate(timeout=CLOSE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.kill()
            self.process.stdout.close()
            self.process.wait()

    def kill(self):
        """End the worker at once, and its wrapper with it. Any thread may
        call this, while the owner waits for a reply too."""
        if not self.grouped:
            self.process.kill()
        elif self.process.returncode is None:
            # The owner may have just reaped it, and macOS refuses a group
            # that holds only an exited process.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)


class Side:
    """One side of a pair or of a calibration: a worker for one burst, which
    ends it, or for one calibration. To count instructions without a
    per-process counter (Linux), it runs under `perf stat`, whose standard
    error, the worker's too, is printed on close without `perf`'s notices."""

    def __init__(self, args, nthreads, form, directory, warmup):
        self.perf = None
        wrapper, wrapper_env, stderr = (), (), contextlib.nullcontext()
        try:
            if args.instructions and sys.platform != "darwin":
                self.perf = tempfile.TemporaryDirectory()
                wrapper, wrapper_env, self.counts = perf_stat(self.perf.name)
                self.said = pathlib.Path(self.perf.name) / "stderr"
                stderr = open(self.said, "w")
            with stderr as said:
                self.worker = Worker(
                    args.python, args.bench, nthreads, form, directory, warmup,
                    wrapper, wrapper_env, said)
        except BaseException:
            if self.perf is not None:
                perf, self.perf = self.perf, None
                with contextlib.suppress(OSError):
                    perf.cleanup()
            raise

    def wait_ready(self):
        return self.worker.wait_ready()

    def calibrate(self, target_s):
        return self.worker.request(
            cmd="calibrate", target_s=target_s)["iterations"]

    def burst(self, iterations, warmup_s, check):
        reply = self.worker.request(
            cmd="burst", iterations=iterations, warmup_s=warmup_s,
            check=check)
        # Ended before the other side's burst: a corpus worker holds GBs, and
        # its exit must not run beside a timed burst.
        self.worker.close()
        if self.perf:
            try:
                reply["instructions"] = parse_perf_count(
                    self.counts.read_text())
            except (OSError, ValueError) as error:
                raise SystemExit(
                    f"cannot read the instruction count: {error}") from error
        return reply

    def kill(self):
        self.worker.kill()

    def close(self):
        try:
            self.worker.close()
            if self.perf:
                try:
                    sys.stderr.write(without_perf_notices(
                        self.said.read_text(errors="replace")))
                except (OSError, ValueError):
                    pass
        finally:
            perf, self.perf = self.perf, None
            if perf is not None:
                with contextlib.suppress(OSError):
                    perf.cleanup()


class OpenSides:
    """The sides that are open, of every row. `stop` kills their workers and
    refuses new sides, so that no row stays blocked on the reply of a worker
    once the run has failed."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sides = set()
        self._stopped = False

    def open(self, *args):
        """`Side(*args)`, under the lock: `stop` comes before the worker
        starts, or after and reaches it."""
        with self._lock:
            if self._stopped:
                raise SystemExit("stopped: the run has failed")
            side = Side(*args)
            self._sides.add(side)
            return side

    def close(self, side):
        side.close()  # listed until then, for `stop` to reach a slow exit
        with self._lock:
            self._sides.discard(side)

    def stop(self):
        with self._lock:
            self._stopped = True
            for side in self._sides:
                side.kill()


def paired_bursts(open_pair, rng, retries):
    """Endless pairs `{"baseline": reply, "candidate": reply}`.

    `open_pair()` is a context that gives `burst(side)`, which runs one
    burst of that side; each pair opens its own and runs the two in a
    random order. A pair with a rejected burst is measured again, and
    `retries` rejections in a row beyond the first abort the run.
    """
    attempts = 0
    while True:
        order = list(SIDES)
        rng.shuffle(order)
        with open_pair() as burst:
            pair = {side: burst(side) for side in order}
        rejected = [f"{side}: {pair[side]['rejected']}" for side in order
                    if pair[side].get("rejected")]
        if not rejected:
            attempts = 0
            yield pair
            continue
        attempts += 1
        if attempts > retries:
            raise SystemExit(
                f"benchmark pair rejected after {attempts} attempts: "
                f"{rejected[0]}"
            )
        print(f"  rejected pair, {rejected[0]}", flush=True)


def instruction_count(reply):
    """A burst's instructions per call, or per pass for a corpus."""
    if reply["instructions"] is None:
        raise SystemExit(
            "the host reported no instruction count for a burst; "
            "--instructions needs a host that counts retired instructions"
        )
    calls = reply.get("calls")
    return reply["instructions"] / calls if calls else reply["instructions"]


def time_unit(seconds):
    """`(units per second, name)` of the largest unit that shows `seconds`
    as at least 1, and nanoseconds below that."""
    for scale, name in ((1, "s"), (1e3, "ms"), (1e6, "µs")):
        if seconds * scale >= 1:
            return scale, name
    return 1e9, "ns"


def bootstrap_ci(samples, rounds=2000, seed=1234):
    if len(samples) < 2:
        return (None, None)
    rng = random.Random(seed)
    meds = []
    for _ in range(rounds):
        pick = [samples[rng.randrange(len(samples))] for _ in samples]
        meds.append(statistics.median(pick))
    meds.sort()
    return meds[int(0.025 * rounds)], meds[int(0.975 * rounds)]


def stop_reason(ratios, min_pairs, max_pairs, target):
    """Why a cell needs no further pair, else None.

    "ci": at least `min_pairs` are in and the half-width of the 95% interval
    of their median is at most `target`. "cap": `max_pairs` are in.
    """
    if len(ratios) >= min_pairs:
        lo, hi = bootstrap_ci(ratios)
        if lo is not None and (hi - lo) / 2 <= target:
            return "ci"
    if len(ratios) >= max_pairs:
        return "cap"
    return None


def floor_host():
    return platform.node()


def attach_floors(results, floor_rows, args, host):
    """Put a layout floor on every row, and say when a delta is inside it.

    A floor measured in this run wins over a stored one: it is the same
    build recipe as the candidate. A stored floor comes from
    `floors.json` (`--record` a run that measured one), which is what lets
    an ordinary A/B interpret a small delta without paying for a second
    build. The magnitude of the floor is the fence; the sign is only
    provenance.
    """
    measured = {}
    for row in floor_rows or ():
        measured[(row["threads"], row["input"])] = row["ratio_median"] * 100
    stored_records = floors.load(args.floors or None)
    notes = []
    unbounded = []
    for row in results:
        key = (row["threads"], row["input"])
        if key in measured:
            value = measured[key]
            source = "measured in this run"
            date = ""
        else:
            record = floors.lookup(stored_records, host, args.bench,
                                   row["input"], row["threads"])
            if record is None:
                row["layout_floor_pct"] = None
                row["layout_floor_source"] = None
                unbounded.append(row)
                continue
            value = record["floor_pct"]
            source = f"stored for {record['host']}/{record['bench']}"
            date = f", {record['measured']}" if record.get("measured") else ""
        row["layout_floor_pct"] = value
        row["layout_floor_source"] = ("measured" if key in measured
                                     else "stored")
        row["inside_layout_floor"] = (
            abs(row["ratio_median"] * 100) <= abs(value)
        )
        if row["inside_layout_floor"]:
            notes.append(
                f"note: {row['input']} threads={row['threads']} "
                f"candidate={row['ratio_median'] * 100:+.2f}% is inside the "
                f"{abs(value):.2f}% layout floor ({source}{date})"
            )
            notes.append(
                "warning: no instruction check on that row; re-run with "
                "--instructions to see whether the work changed at all"
            )
    for line in notes:
        print(line, flush=True)
    if unbounded:
        names = ", ".join(f"{row['input']}/{row['threads']}t"
                          for row in unbounded)
        if args.require_floor:
            raise SystemExit(
                f"no layout floor for {names}: measure one with "
                f"`--bench {args.bench} --layout-floor DIR`, or record a past "
                f"run with `benchmarks/floors.py --record FILE`"
            )
        print(
            "no layout floor for "
            f"{names}: this run cannot separate a small delta from build "
            "layout (issue #10)",
            flush=True,
        )
    return results


def measure_cell(args, directories, nthreads, form, floor, builds,
                 open_sides):
    """One row of the matrix: pairs of bursts until the stopping rule.

    `directories` maps each side to its extension directory; `builds`
    receives the identity of the extension each side loaded. The row's sides
    are opened through `open_sides`, which ends them when the run fails.
    """
    # Each row has its own generator, so that the order of its pairs depends
    # on `--seed` and not on which rows run beside it.
    rng = random.Random(f"{args.seed}:{floor}:{nthreads}:{form}")
    iterations = args.iterations
    warmup = args.warmup
    pairs = []

    @contextlib.contextmanager
    def started():
        """A new, loaded worker of each side, ended on the way out. The row's
        first two warm up for `--warmup`."""
        nonlocal warmup
        warm_s, warmup = warmup, 0
        sides = {}
        try:
            # Both start before either is waited for, and load together.
            for name in SIDES:
                sides[name] = open_sides.open(
                    args, nthreads, form, directories[name], warm_s)
            for name in SIDES:
                builds[name] = sides[name].wait_ready()["extension"]
            yield sides
        except BaseException:
            # Nothing reads this pair any more, and a stuck worker would
            # hold up the end of the run.
            for side in sides.values():
                side.kill()
            raise
        finally:
            for side in sides.values():
                open_sides.close(side)

    @contextlib.contextmanager
    def open_pair():
        with started() as sides:
            # A corpus check is a full pass: the first pair that counts
            # carries it, and a rejected one before that does not.
            check = args.bench not in CORPUS_BENCHES or not pairs

            def burst(name):
                reply = sides[name].burst(
                    iterations, args.burst_warmup, check)
                if args.instructions:
                    # A count does not depend on the efficiency or the load.
                    reply["rejected"] = None
                return reply

            yield burst

    if iterations is None and args.bench not in CORPUS_BENCHES:
        # In workers of their own: a burst runs in a worker that has only
        # loaded the row's form before it. Every burst of the row runs the
        # baseline's count, which makes their work the same.
        with started() as sides:
            iterations = [sides[name].calibrate(args.burst)
                          for name in SIDES][0]

    def relative(field):
        return lambda pair: (
            (field(pair["candidate"]) - field(pair["baseline"]))
            / field(pair["baseline"]))

    ratio = relative(instruction_count if args.instructions
                     else lambda reply: reply["wall_s"])
    for pair in paired_bursts(open_pair, rng, measurement.retries()):
        pairs.append(pair)
        base_checks = [p["baseline"].get(CHECK_FIELD) for p in pairs]
        cand_checks = [p["candidate"].get(CHECK_FIELD) for p in pairs]
        mismatch = check_mismatch(base_checks, cand_checks)
        if mismatch is not None:
            raise SystemExit(
                f"result checksum mismatch: {args.bench} {form} "
                f"threads={nthreads}: baseline={mismatch[0]} "
                f"candidate={mismatch[1]} - the two sides did not "
                "do the same work, so they are not comparable"
            )
        ratios = [ratio(p) for p in pairs]
        stopped = stop_reason(
            ratios, args.samples, args.max_samples, args.ci / 100)
        if stopped:
            break

    single_pass = not pairs[0]["baseline"].get("calls")
    row = {
        "threads": nthreads,
        "input": form,
        "floor": floor,
        "check": base_checks[0],
        "check_compared": (base_checks[0] is not None
                           and cand_checks[0] is not None),
        "pairs": len(pairs),
        "stopped": stopped,
        "iterations": None if single_pass else iterations,
    }
    med = statistics.median(ratios)
    lo, hi = bootstrap_ci(ratios)
    if args.instructions:
        # No wall times: rows that run at once disturb each other's.
        for side in SIDES:
            row[f"{side}_instructions"] = [
                instruction_count(p[side]) for p in pairs]
        row["instructions_per_call"] = not single_pass
        row["instructions_ratio_median"] = med
        row["instructions_ratio_ci95"] = [lo, hi]
    else:
        base = [p["baseline"]["wall_s"] for p in pairs]
        cand = [p["candidate"]["wall_s"] for p in pairs]
        row["baseline"] = base
        row["candidate"] = cand
        row["ratio_median"] = med
        row["ratio_mean"] = statistics.mean(ratios)
        row["ratio_ci95"] = [lo, hi]
        row["baseline_median"] = statistics.median(base)
        row["candidate_median"] = statistics.median(cand)
    return row


def row_line(row):
    """The line printed for one finished row."""
    label = f"floor={row['floor']} " if row["floor"] else ""
    line = f"threads={row['threads']} {label}{row['input']:14} "
    pairs = f"pairs={row['pairs']}"
    if row["stopped"] == "cap":
        pairs += " NOT CONVERGED: interval wider than --ci at --max-samples"
    if "instructions_ratio_median" in row:
        line += f"ins={row['instructions_ratio_median'] * 100:+.2f}% "
        lo, hi = row["instructions_ratio_ci95"]
        if lo is not None:
            line += f"ci95=[{lo * 100:+.2f}%,{hi * 100:+.2f}%] "
        return line + pairs
    # One unit for both sides, so that they compare at a glance.
    scale, unit = time_unit(
        min(row["baseline_median"], row["candidate_median"]))
    line += (
        f"base={row['baseline_median'] * scale:.3f}{unit} "
        f"cand={row['candidate_median'] * scale:.3f}{unit} "
        f"ratio={row['ratio_median']:+.4f} "
    )
    lo, hi = row["ratio_ci95"]
    if lo is not None:
        line += f"ci95=[{lo:+.4f},{hi:+.4f}] "
    return line + pairs


def job_slots(ap, jobs, locked_cpus):
    """One entry per single-threaded row that may run at once under
    `--instructions`: the CPU its workers are held to, or None where workers
    do not pin (macOS).

    Elsewhere a worker pins itself to the first core it may run on, so each
    of these rows gets a core of the lock of its own. Take these CPUs from
    the core lock: `measurement.pick_physical_cpus` exits on a counters
    build, which the harness tests run under.
    """
    if sys.platform == "darwin":
        return [None] * (jobs or measurement.performance_cores())
    # The lock of a host with fewer than four cores names one twice.
    cpus = list(dict.fromkeys(locked_cpus)) or [None]
    if jobs is None:
        return cpus
    if jobs > len(cpus):
        ap.error(f"--jobs {jobs} needs that many locked cores; the core lock "
                 f"holds {len(cpus)}")
    return cpus[:jobs]


def run_at_once(measure, indexes, slots, finish, stop):
    """`finish(index, measure(index))` for every index, `len(slots)` at a
    time, each thread held to one slot's CPU: the workers it starts inherit
    that. The first failure, or an interrupt, calls `stop`, which ends the
    workers of the running rows, drops the rows that have not started and is
    raised once the threads are done."""
    free = list(slots)

    def hold_cpu():
        cpu = free.pop()
        if cpu is not None:
            measurement.pin_current(cpu)

    with concurrent.futures.ThreadPoolExecutor(
            len(slots), initializer=hold_cpu) as pool:
        try:
            futures = {pool.submit(measure, i): i for i in indexes}
            for future in concurrent.futures.as_completed(futures):
                finish(futures[future], future.result())
        except BaseException:
            stop()
            pool.shutdown(cancel_futures=True)
            raise


def run_matrix(args, candidate, slots, floor=None, builds=None):
    """One paired matrix: `args.baseline` against `candidate`, the rows in
    matrix order whatever order they finish in.

    Under `--instructions` the single-threaded rows run first, at once (see
    `job_slots` for `slots`); every other row runs alone.

    `floor` labels the run when the "candidate" is a second build of the
    baseline, used to measure layout noise, so those rows cannot be
    mistaken for a comparison of two different sources. `builds` receives
    the identity of the extension each side loaded.
    """
    directories = {"baseline": args.baseline, "candidate": candidate}
    builds = {} if builds is None else builds
    forms = parse_csv(args.forms or FORMS_DEFAULTS[args.bench])
    cells = [(nthreads, form)
             for nthreads in parse_csv(args.threads, int)
             for form in forms]
    results = [None] * len(cells)
    open_sides = OpenSides()

    def measure(index):
        nthreads, form = cells[index]
        return measure_cell(args, directories, nthreads, form, floor, builds,
                            open_sides)

    def finish(index, row):
        results[index] = row
        print(row_line(row), flush=True)

    at_once = [i for i, (nthreads, _) in enumerate(cells)
               if args.instructions and nthreads == 1]
    try:
        if at_once:
            run_at_once(measure, at_once, slots, finish, open_sides.stop)
        for index in range(len(cells)):
            if index not in at_once:
                finish(index, measure(index))
    except BaseException:
        # An interrupt can arrive while workers close, past their own kill.
        open_sides.stop()
        raise
    return results


def build_corpus_cache(bench):
    """Build a corpus cache that is not there yet, before any worker starts:
    rows that run at once must not build it together."""
    if bench == "telegram":
        import telegram
        telegram.load_posts(limit=1)
    elif bench == "homepage":
        import frontend_html
        frontend_html.resolve_corpus()


def check_layout_floor(ap, baseline, layout_floor):
    """Refuse a floor build that cannot be shown to differ from the baseline."""
    if not baseline:
        ap.error("--layout-floor needs --baseline: the floor is the same "
                 "source, built again")
    if layout_floor == baseline:
        ap.error("--layout-floor is --baseline; build the same source with "
                 "a different layout instead")
    if same_build(baseline, layout_floor):
        ap.error(
            "--layout-floor is byte-identical to --baseline, so it measures "
            "nothing but sampling noise; build the same source with a layout "
            "perturbation, for example "
            "RUSTFLAGS='-C llvm-args=-align-all-functions=5'"
        )
    if extension_fingerprint(layout_floor) is None:
        print("warning: cannot fingerprint the floor build; it is used as "
              "given", file=sys.stderr)


def check_cores(ap, threads):
    """Refuse threads that would share a physical core: a timed run would
    measure that too."""
    most = max(parse_csv(threads, int), default=0)
    cores = measurement.usable_physical_cores()
    if most > cores:
        kind = "performance" if sys.platform == "darwin" else "physical"
        ap.error(f"a timed run needs one {kind} core per thread. --threads "
                 f"asks for {most} threads. {kind.capitalize()} cores "
                 f"available to this process: {cores}. Use --threads {cores} "
                 "or lower.")


def parse_args():
    """`(parser, args)` of the command line. Exits on a usage error, and on a
    host that cannot run it, so that neither waits for the core lock. Only
    `--jobs` is checked later, against the locked cores."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", choices=sorted(FORMS_DEFAULTS),
                    default="homepage")
    ap.add_argument("--python", default=str(HERE.parent / ".venv/bin/python"))
    ap.add_argument("--threads", default=None)
    ap.add_argument("--forms", default="",
                    help="comma-separated forms; defaults per bench")
    ap.add_argument("--samples", type=int, default=None,
                    help=f"minimum pairs per row (default: {MIN_PAIRS}, or "
                         f"{MIN_COUNTED_PAIRS} under --instructions)")
    ap.add_argument("--max-samples", type=int, default=None,
                    help="maximum pairs per row (default: "
                         f"{MAX_PAIRS}, or --samples if that is larger)")
    ap.add_argument("--ci", type=float, default=0.5,
                    help="stop a row when the half-width, (high - low) / 2, "
                         "of the 95%% interval of its median ratio is at most "
                         "this many percent; stopping on the interval makes "
                         "it cover somewhat less than 95%%")
    ap.add_argument("--burst", type=float, default=None,
                    help="seconds a calibrated burst lasts at least (default: "
                         f"{BURST_S}, or {COUNTED_BURST_S} under "
                         "--instructions)")
    ap.add_argument("--warmup", type=float, default=1.0,
                    help="seconds of CPU warm-up of a row's first workers "
                         "(none under --instructions)")
    ap.add_argument("--burst-warmup", type=float, default=0.05,
                    help="seconds of CPU warm-up before each burst (none "
                         "under --instructions)")
    ap.add_argument("--min-efficiency", type=float, default=None)
    ap.add_argument("--retries", type=int, default=None)
    ap.add_argument("--max-load", type=float, default=None)
    ap.add_argument("--op", default="",
                    choices=("", "findall", "split", "sub", "subn"),
                    help="telegram only: findall (default), split, sub, subn")
    ap.add_argument("--pattern", default="",
                    help="telegram only: replace the benchmark pattern")
    ap.add_argument("--baseline", default="")
    ap.add_argument("--candidate", default="")
    ap.add_argument("--aa", action="store_true",
                    help="run the same extension on both sides")
    ap.add_argument("--layout-floor", default="",
                    help="a second build of the same source whose layout "
                         "only has moved; the same matrix runs against it as "
                         "a layout-noise floor")
    ap.add_argument("--instructions", action="store_true",
                    help="count instructions per burst and report their "
                         "ratio only (macOS: in process, refused where the "
                         "host reports no counter; Linux: `perf stat`)")
    ap.add_argument("--jobs", type=int, default=None,
                    help="--instructions only: single-threaded rows that run "
                         "at once (default: the performance cores on macOS, "
                         "the locked cores on Linux)")
    ap.add_argument("--floors", default="",
                    help="stored layout floors to read (default: "
                         "benchmarks/floors.json)")
    ap.add_argument("--require-floor", action="store_true",
                    help="fail unless every row has a layout floor, measured "
                         "or stored")
    ap.add_argument("--iterations", type=int, default=None,
                    help="--instructions only, not for a corpus bench: "
                         "iterations of every burst, in place of calibrating "
                         "them")
    ap.add_argument("--json", default="")
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()
    if args.threads is None:
        args.threads = "1" if args.bench == "small_call" else "1,4"
    if args.bench == "small_call" and set(parse_csv(args.threads, int)) != {1}:
        ap.error("small_call rows are single-threaded; use --threads 1")
    if args.samples is None:
        args.samples = (MIN_COUNTED_PAIRS if args.instructions
                        else MIN_PAIRS)
    if args.max_samples is None:
        args.max_samples = max(MAX_PAIRS, args.samples)
    if args.burst is None:
        args.burst = COUNTED_BURST_S if args.instructions else BURST_S
    if not 1 <= args.samples <= args.max_samples:
        ap.error("--samples must be at least 1 and at most --max-samples")
    if args.aa:
        args.candidate = args.baseline
    if (args.op or args.pattern) and args.bench != "telegram":
        ap.error("--op and --pattern apply to --bench telegram only")
    if args.op:
        os.environ["RUREX_TG_OP"] = args.op
    if args.pattern:
        os.environ["RUREX_TG_PATTERN"] = args.pattern
    if args.min_efficiency is not None:
        os.environ["RUREX_MIN_EFFICIENCY"] = str(args.min_efficiency)
    if args.retries is not None:
        os.environ["RUREX_RETRIES"] = str(args.retries)
    if args.max_load is not None:
        os.environ["RUREX_MAX_LOAD"] = str(args.max_load)
    if args.jobs is not None:
        if not args.instructions:
            ap.error("--jobs applies to --instructions only: rows that run "
                     "at once disturb each other's wall time")
        if args.jobs < 1:
            ap.error("--jobs must be at least 1")
    if args.iterations is not None:
        if not args.instructions:
            ap.error("--iterations applies to --instructions only: a timed "
                     "row calibrates its count")
        if args.bench in CORPUS_BENCHES:
            ap.error("--iterations does not apply to a corpus bench: a corpus "
                     "burst is one pass")
        if args.iterations < 1:
            ap.error("--iterations must be at least 1")
        if args.bench == "small_call":
            import small_call

            most = small_call.LEXER_MAX_STRINGS
            forms = parse_csv(args.forms or FORMS_DEFAULTS[args.bench])
            if (args.iterations > most
                    and not small_call.LEXER_UNITS.keys().isdisjoint(forms)):
                ap.error(f"--iterations is at most {most} for the lexer rows")
    if args.instructions:
        if args.layout_floor or args.require_floor:
            ap.error("layout does not move instruction counts: "
                     "--layout-floor and --require-floor apply to wall time, "
                     "without --instructions")
        reason = perf_required()
        if reason:
            ap.error(reason)
        # Warm-up only steadies the clock speed, which counts do not read.
        args.warmup = args.burst_warmup = 0
    if args.layout_floor:
        check_layout_floor(ap, args.baseline, args.layout_floor)
    if not args.instructions:
        # A count needs no free core.
        check_cores(ap, args.threads)
    return ap, args


def main(locked_cpus=(), parsed=None):
    """`locked_cpus` are the CPUs of the core lock that the caller holds, and
    `parsed` what `parse_args` returned before the caller took it."""
    ap, args = parsed or parse_args()
    slots = None
    if args.instructions:
        slots = job_slots(ap, args.jobs, locked_cpus)
    build_corpus_cache(args.bench)
    builds = {}
    results = run_matrix(args, args.candidate, slots, builds=builds)
    floor_results = None
    if args.layout_floor:
        floor_results = run_matrix(
            args, args.layout_floor, slots, floor="layout"
        )

    payload = {
        "bench": args.bench,
        "python": args.python,
        "baseline": args.baseline,
        "candidate": args.candidate,
        "aa": args.aa,
        "instructions": args.instructions,
        "jobs": len(slots) if args.instructions else None,
        "forms": parse_csv(args.forms or FORMS_DEFAULTS[args.bench]),
        # The workers inherit these variables, so record what they saw;
        # the homepage bench ignores them.
        "op": (os.environ.get("RUREX_TG_OP") or None)
        if args.bench == "telegram" else None,
        "pattern": (os.environ.get("RUREX_TG_PATTERN") or None)
        if args.bench == "telegram" else None,
        "samples": args.samples,
        "max_samples": args.max_samples,
        "ci_target_pct": args.ci,
        "burst_s": args.burst,
        "warmup_s": args.warmup,
        "burst_warmup_s": args.burst_warmup,
        "builds": builds,
        "min_efficiency": args.min_efficiency,
        "retries": args.retries,
        "max_load": args.max_load,
        "results": results,
    }
    if not args.instructions:
        attach_floors(results, floor_results, args, floor_host())
        payload["layout_floor"] = args.layout_floor or None
        payload["bounded"] = bool(results) and all(
            row["layout_floor_pct"] is not None for row in results)
        payload["floors_path"] = str(args.floors or floors.PATH)
        payload["floors_host"] = floor_host()
    if floor_results is not None:
        payload["layout_floor_results"] = floor_results
        print("candidate against the layout floor of the same source:",
              flush=True)
        for row, floor_row in zip(results, floor_results):
            print(
                f"  threads={row['threads']} {row['input']:14} "
                f"candidate={row['ratio_median'] * 100:+7.2f}% "
                f"layout_floor={floor_row['ratio_median'] * 100:+7.2f}%",
                flush=True,
            )
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(payload, indent=2))
        print(f"wrote {args.json}")


if __name__ == "__main__":
    parsed = parse_args()
    with corelock.CoreLock(command=sys.argv) as lock:
        os.environ[corelock.HELD_ENV] = "1"
        main(lock.cpus, parsed)
