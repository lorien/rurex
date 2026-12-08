## Report on task: Stored layout floors and a publication gate

### Done

- `benchmarks/floors.py`: records and looks up layout floors in
  `benchmarks/floors.json`, keyed by host, bench, form and thread count.
  `--list`, `--record FILE` (from the `--layout-floor` rows of an
  `ab.py --json` payload) and `--require --bench B`. The file ships with
  the two rows measured on the benchmark host while reviewing PR #9.
- `ab.py` reads them (`--floors PATH`), prefers the floor measured in the
  current run, and annotates every row with the floor it was judged
  against: inside the floor says so and suggests `--instructions` when the
  work was not counted, no floor at all says that instead of looking
  bounded. `--require-floor` makes either gap an error. The payload gains
  `bounded`, `floors_path`, `floors_host` and per-row floor fields.
- `make bench`, `make bench-telegram` and `make bench-html` begin with
  `floors.py --require`, so a host with no recorded floor stops before the
  measuring rather than after it.
- `dev.md` documents the record/read-back loop and the gate.
- Harness tests: lookup precedence, a record without threads, recording
  and replacing a record, bounded against unbounded runs, the
  inside-the-floor note, and `--require-floor`.

### Spec/ADR amendments

- `dev.md` A/B section: how a floor is recorded, read back, and required
  before a publication.

### Future-task notes

- [open] `benchmarks/floors.json` holds only the two `synthetic` rows for
  `regexus`. `make bench`, `bench-telegram` and `bench-html` will refuse on
  that host until floors are measured and recorded for `suite`,
  `telegram` and `homepage` — which is the intended gate, and the next
  publication run is where to satisfy it.
- [open] A stored floor ages: it is a property of a host, a compiler
  version and a build recipe. Nothing expires a record today; a `measured`
  date and a `--max-age` check on `--require` would be the small next step.
- [open] The floor is measured with one perturbation (alignment), so the
  recorded number is a sample of the layout lottery, not an upper bound.
  A second record per form from a different perturbation would let the
  driver print a range.
- [open] A floor row's own `ins` ratio is noise (alignment padding executes
  NOPs), so recordings should carry wall rows only — they do, but the
  `ab.py` summary still prints `ins` on floor rows.

### Tooling/process

- Making the floor a stored fact turns the honest interpretation into the
  cheap one: an ordinary A/B now says "inside the 4.65% floor" without a
  second build, instead of merely printing a number that cannot be read.
- A gate placed before the measuring protects the hour it would otherwise
  waste, which matters because the publication targets rebuild both
  interpreters and run the whole suite.
