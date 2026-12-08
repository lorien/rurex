"""Stored layout floors for the paired A/B driver (issue #10).

`ab.py --aa` bounds the sampling noise of one build. A build-to-build
comparison also inherits code layout: with `lto = "fat"` and
`codegen-units = 1`, a change anywhere in `src/` moves the hot loops, and a
per-call row that costs microseconds moves by several percent on identical
work. That floor is a property of the host, the build recipe and the form,
not of a run, so it is measured once with `ab.py --layout-floor`, recorded
here, and read back by every later run — which is what makes an ordinary
run able to say "this delta is inside the floor" without paying for a
second build.

    python benchmarks/floors.py --list
    python benchmarks/floors.py --require --bench telegram
    python benchmarks/floors.py --record var/ab.json

Records are keyed by host (`platform.node()`), bench and form; a record
with `threads` only matches that thread count.
"""

import argparse
import datetime
import json
import pathlib
import platform
import sys

HERE = pathlib.Path(__file__).parent
PATH = HERE / "floors.json"


def load(path=None):
    """The stored records; an absent file is an empty history."""
    path = pathlib.Path(path) if path else PATH
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    return data.get("records", [])


def save(records, path=None):
    path = pathlib.Path(path) if path else PATH
    payload = {
        "note": (
            "Layout floors measured with `ab.py --layout-floor`; see "
            "`benchmarks/floors.py`. `floor_pct` is the observed ratio "
            "between two builds of the same source that differ in layout "
            "only, so its magnitude is the fence a real A/B must clear."
        ),
        "records": sorted(
            records,
            key=lambda r: (r["host"], r["bench"], r["form"], r.get("threads") or 0),
        ),
    }
    path.write_text(json.dumps(payload, indent=2) + "\n")


def lookup(records, host, bench, form, threads):
    """The narrowest record for this point: exact threads, then any."""
    exact = None
    broad = None
    for record in records:
        if record["host"] != host or record["bench"] != bench:
            continue
        if record["form"] != form:
            continue
        if record.get("threads") == threads:
            exact = record
        elif record.get("threads") in (None, 0) and broad is None:
            broad = record
    return exact or broad


def from_payload(payload, host=None):
    """Records for one `ab.py --json` payload that measured a floor.

    Rows of the layout-floor matrix are the measurement: the candidate
    matrix of the same run is a different source and says nothing about
    layout, so it is not recorded.
    """
    host = host or platform.node()
    rows = payload.get("layout_floor_results") or []
    if not rows:
        return []
    measured = datetime.date.today().isoformat()
    bench = payload.get("bench")
    records = []
    for row in rows:
        records.append({
            "host": host,
            "bench": bench,
            "form": row["input"],
            "threads": row["threads"],
            "floor_pct": round(row["ratio_median"] * 100, 2),
            "samples": len(row["baseline"]),
            "measured": measured,
            "recipe": payload.get("layout_floor") or None,
        })
    return records


def merge(records, new_records):
    """Replace a record with the same key, keep the rest."""
    def key(record):
        return (record["host"], record["bench"], record["form"],
                record.get("threads") or 0)

    by_key = {key(record): record for record in records}
    for record in new_records:
        by_key[key(record)] = record
    return list(by_key.values())


def missing(records, host, bench, rows):
    """The points of `rows` that no stored record covers."""
    gaps = []
    for row in rows:
        form = row["input"] if isinstance(row, dict) else row
        threads = row.get("threads") if isinstance(row, dict) else None
        if lookup(records, host, bench, form, threads) is None:
            gaps.append((form, threads))
    return gaps


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=platform.node())
    ap.add_argument("--path", default=str(PATH))
    ap.add_argument("--list", action="store_true", help="print the records")
    ap.add_argument("--require", action="store_true",
                    help="fail unless the bench has a floor for this host")
    ap.add_argument("--bench", default="",
                    help="bench name the publication will quote")
    ap.add_argument("--record", default="",
                    help="an `ab.py --json` file whose floor rows to store")
    args = ap.parse_args()

    records = load(args.path)
    if args.record:
        payload = json.loads(pathlib.Path(args.record).read_text())
        new = from_payload(payload, host=args.host)
        if not new:
            raise SystemExit(
                f"{args.record} holds no layout-floor rows: measure one with "
                "`ab.py --layout-floor DIR` and record that run"
            )
        records = merge(records, new)
        save(records, args.path)
        print(f"recorded {len(new)} floor rows into {args.path}")

    if args.list or not (args.require or args.record):
        for record in records:
            threads = f" threads={record['threads']}" if record.get("threads") else ""
            print(f"{record['host']:12} {record['bench']:10} {record['form']:16}"
                  f" floor={record['floor_pct']:+.2f}%{threads}"
                  f" ({record.get('measured', '?')})")

    if args.require:
        if not args.bench:
            raise SystemExit("--require needs --bench")
        covered = [r for r in records
                   if r["host"] == args.host and r["bench"] == args.bench]
        if not covered:
            raise SystemExit(
                f"no layout floor recorded for host {args.host!r} and bench "
                f"{args.bench!r} in {args.path}: published numbers cannot be "
                "told apart from build layout without one. Measure it with "
                "`ab.py --bench "
                f"{args.bench} --layout-floor DIR --json FILE`, then "
                "`floors.py --record FILE`."
            )
        print(f"{len(covered)} layout floor record(s) for {args.host}/"
              f"{args.bench}", file=sys.stderr)


if __name__ == "__main__":
    main()
