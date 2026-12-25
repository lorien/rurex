"""Paired A/B runner for the real-world benchmarks.

Runs baseline and candidate extensions in separate fresh processes with
the benchmark's CPU-pinned warm-up protocol, alternating the order and
reporting the paired ratio distribution. Use --aa to calibrate the
measurement noise floor with the same protocol.

    python benchmarks/ab.py --bench homepage --threads 1,4 \
        --forms str,bytes --samples 6 \
        --baseline var/baseline-so313 --candidate var/candidate-so313

    python benchmarks/ab.py --bench homepage --aa --samples 10

    python benchmarks/ab.py --bench telegram --op sub --pattern '@[a-z]{5,}' \\
        --forms str --baseline var/baseline-so --candidate var/candidate-so

    python benchmarks/ab.py --bench synthetic --forms literal-str,group-str \
        --threads 1 --baseline var/baseline-so --candidate var/candidate-so

`--op` (findall, split, sub, subn) and `--pattern` apply to the telegram
bench only; see `telegram.py`. `small_call` rows are single-threaded, so
its default is one thread.

Each workload module is one measurement shape: `telegram.py` and
`frontend_html.py` are findall-shaped corpus runs, `synthetic.py` times
single calls on synthetic documents, and `small_call.py` times the fixed
cost of short searches and lexer loops. A point that reports a `check`
field carries a checksum of its result; a point's two sides are compared
whenever both report one, and any disagreement aborts the matrix, because
otherwise a build that produces the wrong result — or skips the work —
would read as a speedup. The corpus modules report no checksum, so they
are never compared.

Two floors, because they bound different things. `--aa` runs the same
extension on both sides, which bounds the noise of one build. A real A/B
compares two builds of the same source, and the compiler places the hot
loops differently between them (`lto = "fat"`, `codegen-units = 1`), which
`--aa` cannot see: `--layout-floor DIR` takes a second build of the same
source whose layout only has moved, runs the same matrix against it, and
refuses a directory whose extension is byte-identical to the baseline. On
a build whose per-call cost is small, that floor is several percent.

`--instructions` wraps every child in `perf stat -e instructions` and
reports the instruction ratio beside the wall ratio. Instructions do not
move with layout, so they are what separates "does less work" from "lands
in a better place" — a claim below the layout floor needs them.

Each side directory must contain an importable rurex extension (for
example `rurex.cpython-313-x86_64-linux-gnu.so`). With no directory the
currently installed rurex is used. The whole paired matrix holds
`/tmp/core4.lock`; child processes inherit the lease marker.
"""

import argparse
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

HERE = pathlib.Path(__file__).parent
SCRIPTS = {
    "telegram": HERE / "telegram.py",
    "homepage": HERE / "frontend_html.py",
    "synthetic": HERE / "synthetic.py",
    "small_call": HERE / "small_call.py",
}

# The `--forms` values each workload module takes when the flag is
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

# The field a workload point uses to report its result checksum.
CHECK_FIELD = "check"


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
    if shutil.which("perf") is None:
        return "--instructions needs `perf` on PATH (Linux perf_event)"
    return None


def run_point(python, bench, nthreads, form, directory, warmup,
              instructions=False, iterations=None):
    env = dict(os.environ)
    env["RUREX_WARMUP"] = str(warmup)
    if instructions:
        # The CPU warm-up exists to stabilise wall time; it also adds a
        # variable chunk of instructions to the total, which is the one
        # thing this mode must not have.
        env["RUREX_WARMUP"] = "0"
    if iterations:
        # A fixed count instead of the workload's calibration: the calibrated
        # count differs per build, and the instruction total would then
        # measure the calibration rather than the work.
        env["RUREX_ITERATIONS"] = str(iterations)
    env = py_path(directory, env)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        out = tf.name
    perf_out = None
    command = [
        python,
        str(SCRIPTS[bench]),
        "--point",
        "rurex",
        str(nthreads),
        form,
        out,
    ]
    if instructions:
        with tempfile.NamedTemporaryFile(suffix=".csv", delete=False) as pf:
            perf_out = pf.name
        command = [
            "perf", "stat", "-x,", "-e", "instructions", "-o", perf_out,
        ] + command
    try:
        subprocess.run(
            command,
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        data = json.loads(pathlib.Path(out).read_text())
        if instructions:
            data["instructions"] = parse_perf_count(
                pathlib.Path(perf_out).read_text()
            )
    finally:
        pathlib.Path(out).unlink(missing_ok=True)
        if perf_out is not None:
            pathlib.Path(perf_out).unlink(missing_ok=True)
    return data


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


def run_matrix(args, rng, forms, candidate, floor=None):
    """One paired matrix: `args.baseline` against `candidate`.

    `floor` labels the run when the "candidate" is a second build of the
    baseline, used to measure layout noise, so those rows cannot be
    mistaken for a comparison of two different sources.
    """
    results = []
    for nthreads in parse_csv(args.threads, int):
        for form in forms:
            base = []
            cand = []
            base_checks = []
            cand_checks = []
            base_instructions = []
            cand_instructions = []
            per_call_instructions = True
            for _ in range(args.samples):
                order = ["baseline", "candidate"]
                rng.shuffle(order)
                for side in order:
                    directory = (
                        args.baseline if side == "baseline" else candidate
                    )
                    point = run_point(
                        args.python,
                        args.bench,
                        nthreads,
                        form,
                        directory,
                        warmup=args.warmup,
                        instructions=args.instructions,
                        iterations=args.iterations if args.instructions else None,
                    )
                    (base if side == "baseline" else cand).append(
                        point["wall_s"]
                    )
                    (base_checks if side == "baseline"
                     else cand_checks).append(point.get(CHECK_FIELD))
                    if args.instructions:
                        # A point whose work scales with a calibrated
                        # iteration count reports that count, so the total is
                        # read per call. A single-pass point reports none and
                        # its total is the pass, the same work on both sides.
                        calls = (point.get("measurement") or {}).get("calls")
                        if not calls:
                            per_call_instructions = False
                        value = (point["instructions"] / calls if calls
                                 else point["instructions"])
                        (base_instructions if side == "baseline"
                         else cand_instructions).append(value)
                mismatch = check_mismatch(base_checks, cand_checks)
                if mismatch is not None:
                    raise SystemExit(
                        f"result checksum mismatch: {args.bench} {form} "
                        f"threads={nthreads}: baseline={mismatch[0]} "
                        f"candidate={mismatch[1]} - the two sides did not "
                        "do the same work, so their wall times are not "
                        "comparable"
                    )
            ratios = [(c - b) / b for b, c in zip(base, cand)]
            med = statistics.median(ratios)
            lo, hi = bootstrap_ci(ratios)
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
            }
            if args.instructions:
                ins = [(c - b) / b
                       for b, c in zip(base_instructions, cand_instructions)]
                row["baseline_instructions"] = base_instructions
                row["candidate_instructions"] = cand_instructions
                row["instructions_per_call"] = per_call_instructions
                row["instructions_ratio_median"] = statistics.median(ins)
            results.append(row)
            label = f"floor={floor} " if floor else ""
            line = (
                f"threads={nthreads} {label}{form:14} "
                f"base={row['baseline_median']:.3f}s "
                f"cand={row['candidate_median']:.3f}s "
                f"ratio={med:+.4f} "
            )
            if lo is not None:
                line += f"ci95=[{lo:+.4f},{hi:+.4f}] "
            if args.instructions:
                line += f"ins={row['instructions_ratio_median'] * 100:+.2f}%"
            print(line, flush=True)
    return results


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
    ap.add_argument("--bench", choices=sorted(SCRIPTS), default="homepage")
    ap.add_argument("--python", default=str(HERE.parent / ".venv/bin/python"))
    ap.add_argument("--threads", default=None)
    ap.add_argument("--forms", default="",
                    help="comma-separated forms; defaults per bench")
    ap.add_argument("--samples", type=int, default=6)
    ap.add_argument("--warmup", type=float, default=1.0)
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
                    help="count instructions per point with `perf stat`")
    ap.add_argument("--floors", default="",
                    help="stored layout floors to read (default: "
                         "benchmarks/floors.json)")
    ap.add_argument("--require-floor", action="store_true",
                    help="fail unless every row has a layout floor, measured "
                         "or stored")
    ap.add_argument("--iterations", type=int, default=50,
                    help="fixed timed-round iterations under --instructions "
                         "(the calibrated count differs per build)")
    ap.add_argument("--json", default="")
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()
    if args.threads is None:
        args.threads = "1" if args.bench == "small_call" else "1,4"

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
    results = run_matrix(args, rng, forms, args.candidate)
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
        # The children inherit these variables, so record what they saw;
        # the homepage bench ignores them.
        "op": (os.environ.get("RUREX_TG_OP") or None)
        if args.bench == "telegram" else None,
        "pattern": (os.environ.get("RUREX_TG_PATTERN") or None)
        if args.bench == "telegram" else None,
        "samples": args.samples,
        "warmup_s": args.warmup,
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
