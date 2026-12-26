"""Paired A/B runner for the real-world benchmarks.

A pair is one timed burst with the baseline extension and one with the
candidate, in random order, each in a new worker process (`worker.py`),
and pairs are taken until the bootstrap confidence interval of the median
paired ratio is narrow enough. Use --aa to calibrate the measurement noise
floor with the same protocol.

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
with an iteration count calibrated once per row on the baseline and used by
every burst of the row). A burst that
reports a `check` field carries a checksum of its result; a cell's two
sides are compared whenever both report one, and any disagreement aborts
the matrix, because otherwise a build that produces the wrong result — or
skips the work — would read as a speedup. The corpus modules report no
checksum, so they are never compared.

A cell takes at least `--samples` pairs and stops at the first pair after
that where the half-width, (high - low) / 2, of the 95% interval of the
median ratio is at most `--ci` percent, or at `--max-samples` pairs;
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

`--instructions` counts instructions retired with a fixed iteration count
(`--iterations`) and reports the instruction ratio beside the wall ratio;
the stopping rule then reads the instruction ratio. Instructions do not
move with layout, so they are what separates "does less work" from "lands
in a better place" — a claim below the layout floor needs them. On macOS
a worker reads its own counter around its burst; on Linux it runs under
`perf stat -e instructions`, and the count is the whole process, start-up
included.

Each side directory must contain an importable rurex extension (for
example `rurex.cpython-313-x86_64-linux-gnu.so`). With no directory the
currently installed rurex is used. The whole paired matrix holds
`/tmp/core4.lock`; the workers run under that lease.
"""

import argparse
import contextlib
import hashlib
import json
import os
import pathlib
import platform
import random
import shutil
import statistics
import subprocess
import sys
import tempfile

import corelock
import floors
import measurement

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
MAX_PAIRS = 30
SIDES = ("baseline", "candidate")
# How long a worker may take to exit once its input has ended: it may still
# be loading a corpus or finishing a burst.
CLOSE_TIMEOUT_S = 30


def parse_csv(text, cast=str):
    return [cast(x.strip()) for x in text.split(",") if x.strip()]


def check_mismatch(baseline_checks, candidate_checks):
    """The first two reported checksums that disagree, else None.

    A checksum is compared only when both sides report one, so a module
    that reports none (the corpus runs) is unaffected. The values inside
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
    stripped anyway in case an older `perf` prints them.
    """
    total = 0
    found = False
    for line in text.splitlines():
        fields = line.strip().split(",")
        if len(fields) < 3:
            continue
        name = fields[2]
        if name != event and not name.endswith(f"/{event}/"):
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


def perf_required():
    """The error for `--instructions` on a host without usable `perf`."""
    if sys.platform != "darwin" and shutil.which("perf") is None:
        return "--instructions needs `perf` on PATH (Linux perf_event)"
    return None


class Worker:
    """One `worker.py` process, started with one side's extension. It loads
    its form while the caller goes on; `wait_ready` waits for that."""

    def __init__(self, python, bench, nthreads, form, directory, warmup,
                 wrapper=()):
        env = py_path(directory, dict(os.environ))
        env["RUREX_WARMUP"] = str(warmup)
        self.process = subprocess.Popen(
            [*wrapper, python, str(WORKER), bench, str(nthreads), form],
            env=env, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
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
            self.process.kill()
            # Not `communicate()`: under `perf` the worker itself outlives
            # the killed wrapper and still holds the pipe.
            self.process.stdout.close()
            self.process.wait()


class Side:
    """One side of one pair: a worker for one burst. To count instructions
    without a per-process counter (Linux), it runs under `perf stat`, and
    the burst ends it to read the count."""

    def __init__(self, args, nthreads, form, directory, warmup):
        self.perf = None
        wrapper = ()
        if args.instructions and sys.platform != "darwin":
            self.perf = tempfile.TemporaryDirectory()
            self.counts = pathlib.Path(self.perf.name, "perf.csv")
            wrapper = ("perf", "stat", "-x,", "-e", "instructions",
                       "-o", str(self.counts))
            warmup = 0  # it would add a variable number of instructions
        self.worker = Worker(
            args.python, args.bench, nthreads, form, directory, warmup,
            wrapper)

    def wait_ready(self):
        return self.worker.wait_ready()

    def calibrate(self, target_s):
        return self.worker.request(
            cmd="calibrate", target_s=target_s)["iterations"]

    def burst(self, iterations, warmup_s):
        if self.perf:
            warmup_s = 0
        reply = self.worker.request(
            cmd="burst", iterations=iterations, warmup_s=warmup_s)
        if self.perf:
            self.worker.close()
            reply["instructions"] = parse_perf_count(self.counts.read_text())
        return reply

    def close(self):
        self.worker.close()
        if self.perf:
            self.perf.cleanup()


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
            if not args.instructions:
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


def measure_cell(args, rng, directories, nthreads, form, floor, builds):
    """One row of the matrix: pairs of bursts until the stopping rule.

    `directories` maps each side to its extension directory; `builds`
    receives the identity of the extension each side loaded.
    """
    iterations = args.iterations if args.instructions else None
    first = True

    @contextlib.contextmanager
    def open_pair():
        nonlocal iterations, first
        sides = {}

        def wait(name):
            builds[name] = sides[name].wait_ready()["extension"]

        try:
            # The row's first workers start one after the other, so that one
            # alone builds a corpus cache that is not there yet. Those of a
            # later pair start before either is waited for, and load together.
            for name in SIDES:
                sides[name] = Side(args, nthreads, form, directories[name],
                                   args.warmup if first else 0)
                if first:
                    wait(name)
            if not first:
                for name in SIDES:
                    wait(name)
            first = False
            if iterations is None:
                # Both sides calibrate, so that both enter the first pair
                # equally warm; every burst of the row then runs the
                # baseline's count, which makes their work the same.
                iterations = [sides[name].calibrate(args.burst)
                              for name in SIDES][0]
            yield lambda name: sides[name].burst(
                iterations, args.burst_warmup)
        finally:
            for side in sides.values():
                side.close()

    def relative(field):
        return lambda pair: (
            (field(pair["candidate"]) - field(pair["baseline"]))
            / field(pair["baseline"]))

    wall = relative(lambda reply: reply["wall_s"])
    instructions = relative(instruction_count)
    pairs = []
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
                "do the same work, so their wall times are not "
                "comparable"
            )
        stopped = stop_reason(
            [(instructions if args.instructions else wall)(p)
             for p in pairs],
            args.samples, args.max_samples, args.ci / 100)
        if stopped:
            break

    base = [p["baseline"]["wall_s"] for p in pairs]
    cand = [p["candidate"]["wall_s"] for p in pairs]
    ratios = [wall(p) for p in pairs]
    med = statistics.median(ratios)
    lo, hi = bootstrap_ci(ratios)
    single_pass = not pairs[0]["baseline"].get("calls")
    row = {
        "threads": nthreads,
        "input": form,
        "floor": floor,
        "baseline": base,
        "candidate": cand,
        "check": base_checks[0],
        "check_compared": (base_checks[0] is not None
                           and cand_checks[0] is not None),
        "ratio_median": med,
        "ratio_mean": statistics.mean(ratios),
        "ratio_ci95": [lo, hi],
        "baseline_median": statistics.median(base),
        "candidate_median": statistics.median(cand),
        "pairs": len(pairs),
        "stopped": stopped,
        "iterations": None if single_pass else iterations,
    }
    if args.instructions:
        for side in ("baseline", "candidate"):
            row[f"{side}_instructions"] = [
                instruction_count(p[side]) for p in pairs]
        row["instructions_per_call"] = not single_pass
        row["instructions_ratio_median"] = statistics.median(
            [instructions(p) for p in pairs])
    label = f"floor={floor} " if floor else ""
    # One unit for both sides, so that they compare at a glance.
    scale, unit = time_unit(
        min(row["baseline_median"], row["candidate_median"]))
    line = (
        f"threads={nthreads} {label}{form:14} "
        f"base={row['baseline_median'] * scale:.3f}{unit} "
        f"cand={row['candidate_median'] * scale:.3f}{unit} "
        f"ratio={med:+.4f} "
    )
    if lo is not None:
        line += f"ci95=[{lo:+.4f},{hi:+.4f}] "
    line += f"pairs={len(pairs)}{'(cap)' if stopped == 'cap' else ''} "
    if args.instructions:
        line += f"ins={row['instructions_ratio_median'] * 100:+.2f}%"
    print(line, flush=True)
    return row


def run_matrix(args, rng, forms, candidate, floor=None, builds=None):
    """One paired matrix: `args.baseline` against `candidate`.

    `floor` labels the run when the "candidate" is a second build of the
    baseline, used to measure layout noise, so those rows cannot be
    mistaken for a comparison of two different sources. `builds` receives
    the identity of the extension each side loaded.
    """
    directories = {"baseline": args.baseline, "candidate": candidate}
    builds = {} if builds is None else builds
    return [
        measure_cell(args, rng, directories, nthreads, form, floor, builds)
        for nthreads in parse_csv(args.threads, int)
        for form in forms
    ]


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", choices=sorted(FORMS_DEFAULTS),
                    default="homepage")
    ap.add_argument("--python", default=str(HERE.parent / ".venv/bin/python"))
    ap.add_argument("--threads", default=None)
    ap.add_argument("--forms", default="",
                    help="comma-separated forms; defaults per bench")
    ap.add_argument("--samples", type=int, default=MIN_PAIRS,
                    help="minimum pairs per row")
    ap.add_argument("--max-samples", type=int, default=None,
                    help="maximum pairs per row (default: "
                         f"{MAX_PAIRS}, or --samples if that is larger)")
    ap.add_argument("--ci", type=float, default=0.5,
                    help="stop a row when the half-width, (high - low) / 2, "
                         "of the 95%% interval of its median ratio is at most "
                         "this many percent; stopping on the interval makes "
                         "it cover somewhat less than 95%%")
    ap.add_argument("--burst", type=float, default=0.25,
                    help="seconds a calibrated burst lasts at least")
    ap.add_argument("--warmup", type=float, default=1.0,
                    help="seconds of CPU warm-up of a row's first workers")
    ap.add_argument("--burst-warmup", type=float, default=0.05,
                    help="seconds of CPU warm-up before each burst")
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
                    help="count instructions per burst (macOS: in "
                         "process; Linux: `perf stat`)")
    ap.add_argument("--floors", default="",
                    help="stored layout floors to read (default: "
                         "benchmarks/floors.json)")
    ap.add_argument("--require-floor", action="store_true",
                    help="fail unless every row has a layout floor, measured "
                         "or stored")
    ap.add_argument("--iterations", type=int, default=50,
                    help="fixed burst iterations under --instructions")
    ap.add_argument("--json", default="")
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()
    if args.threads is None:
        args.threads = "1" if args.bench == "small_call" else "1,4"
    if args.bench == "small_call" and set(parse_csv(args.threads, int)) != {1}:
        ap.error("small_call rows are single-threaded; use --threads 1")
    if args.max_samples is None:
        args.max_samples = max(MAX_PAIRS, args.samples)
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
    if args.instructions:
        reason = perf_required()
        if reason:
            ap.error(reason)
    if args.layout_floor:
        check_layout_floor(ap, args.baseline, args.layout_floor)

    rng = random.Random(args.seed)
    forms = parse_csv(args.forms or FORMS_DEFAULTS[args.bench])
    builds = {}
    results = run_matrix(args, rng, forms, args.candidate, builds=builds)
    floor_results = None
    if args.layout_floor:
        floor_results = run_matrix(
            args, rng, forms, args.layout_floor, floor="layout"
        )

    attach_floors(results, floor_results, args, floor_host())

    payload = {
        "bench": args.bench,
        "python": args.python,
        "baseline": args.baseline,
        "candidate": args.candidate,
        "aa": args.aa,
        "layout_floor": args.layout_floor or None,
        "bounded": bool(results) and all(
            row["layout_floor_pct"] is not None for row in results
        ),
        "floors_path": str(args.floors or floors.PATH),
        "floors_host": floor_host(),
        "instructions": args.instructions,
        "forms": forms,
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
    if floor_results is not None:
        payload["layout_floor_results"] = floor_results
        print("candidate against the layout floor of the same source:",
              flush=True)
        for row, floor_row in zip(results, floor_results):
            ins = ("" if "instructions_ratio_median" not in row else
                   f" ins={row['instructions_ratio_median'] * 100:+.2f}%")
            print(
                f"  threads={row['threads']} {row['input']:14} "
                f"candidate={row['ratio_median'] * 100:+7.2f}% "
                f"layout_floor={floor_row['ratio_median'] * 100:+7.2f}%"
                f"{ins}",
                flush=True,
            )
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(payload, indent=2))
        print(f"wrote {args.json}")


if __name__ == "__main__":
    with corelock.CoreLock(command=sys.argv):
        os.environ[corelock.HELD_ENV] = "1"
        main()
