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
bench only; see `telegram.py`.

Each workload module is one measurement shape: `telegram.py` and
`frontend_html.py` are findall-shaped corpus runs, `synthetic.py` times
single calls on synthetic documents. A point that reports a `check`
field carries a checksum of its result; a point's two sides are compared
whenever both report one, and any disagreement aborts the matrix,
because otherwise a build that produces the wrong result — or skips the
work — would read as a speedup. The corpus modules report no checksum,
so they are never compared.

Each side directory must contain an importable rurex extension (for
example `rurex.cpython-313-x86_64-linux-gnu.so`). With no directory the
currently installed rurex is used. The whole paired matrix holds
`/tmp/core4.lock`; child processes inherit the lease marker.
"""

import argparse
import json
import os
import pathlib
import random
import statistics
import subprocess
import sys
import tempfile

import corelock

HERE = pathlib.Path(__file__).parent
SCRIPTS = {
    "telegram": HERE / "telegram.py",
    "homepage": HERE / "frontend_html.py",
    "synthetic": HERE / "synthetic.py",
}

# The `--forms` values each workload module takes when the flag is
# omitted. The corpus modules select the storage form (`str`, `bytes`);
# `synthetic.py` names one scenario per form, and
# `tests/test_bench_harness.py` pins this list to that module's registry
# so the two cannot drift.
FORMS_DEFAULTS = {
    "telegram": "str,bytes",
    "homepage": "str,bytes",
    "synthetic": (
        "literal-str,literal-bytes,group-str,group-nonascii,zero-width,"
        "mapped-sub,cold-ucs4"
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


def run_point(python, bench, nthreads, form, directory, warmup):
    env = dict(os.environ)
    env["RUREX_WARMUP"] = str(warmup)
    env = py_path(directory, env)
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
        out = tf.name
    try:
        subprocess.run(
            [
                python,
                str(SCRIPTS[bench]),
                "--point",
                "rurex",
                str(nthreads),
                form,
                out,
            ],
            check=True,
            env=env,
            stdout=subprocess.DEVNULL,
        )
        data = json.loads(pathlib.Path(out).read_text())
    finally:
        pathlib.Path(out).unlink(missing_ok=True)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bench", choices=sorted(SCRIPTS), default="homepage")
    ap.add_argument("--python", default=str(HERE.parent / ".venv/bin/python"))
    ap.add_argument("--threads", default="1,4")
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
    ap.add_argument("--json", default="")
    ap.add_argument("--seed", type=int, default=1234)
    args = ap.parse_args()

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
    rng = random.Random(args.seed)
    results = []
    forms = parse_csv(args.forms or FORMS_DEFAULTS[args.bench])
    for nthreads in parse_csv(args.threads, int):
        for form in forms:
            base = []
            cand = []
            base_checks = []
            cand_checks = []
            for _ in range(args.samples):
                order = ["baseline", "candidate"]
                rng.shuffle(order)
                for side in order:
                    directory = (
                        args.baseline if side == "baseline" else args.candidate
                    )
                    point = run_point(
                        args.python,
                        args.bench,
                        nthreads,
                        form,
                        directory,
                        args.warmup,
                    )
                    (base if side == "baseline" else cand).append(
                        point["wall_s"]
                    )
                    (base_checks if side == "baseline" else cand_checks).append(
                        point.get(CHECK_FIELD)
                    )
                mismatch = check_mismatch(base_checks, cand_checks)
                if mismatch is not None:
                    raise SystemExit(
                        f"result checksum mismatch: {args.bench} {form} "
                        f"threads={nthreads}: baseline={mismatch[0]} "
                        f"candidate={mismatch[1]} — the two sides did not "
                        "do the same work, so their wall times are not "
                        "comparable"
                    )
            ratios = [(c - b) / b for b, c in zip(base, cand)]
            med = statistics.median(ratios)
            lo, hi = bootstrap_ci(ratios)
            row = {
                "threads": nthreads,
                "input": form,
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
            results.append(row)
            print(
                f"threads={nthreads} {form:14} "
                f"base={row['baseline_median']:.3f}s "
                f"cand={row['candidate_median']:.3f}s "
                f"ratio={med:+.4f} "
                f"ci95=[{lo:+.4f},{hi:+.4f}]"
                if lo is not None
                else f"threads={nthreads} {form} ratio={med:+.4f}",
                flush=True,
            )

    payload = {
        "bench": args.bench,
        "python": args.python,
        "baseline": args.baseline,
        "candidate": args.candidate,
        "aa": args.aa,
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
    if args.json:
        pathlib.Path(args.json).write_text(json.dumps(payload, indent=2))
        print(f"wrote {args.json}")


if __name__ == "__main__":
    with corelock.CoreLock(command=sys.argv):
        os.environ[corelock.HELD_ENV] = "1"
        main()
