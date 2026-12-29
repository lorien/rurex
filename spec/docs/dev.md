# Local Development

## Prerequisites

- Rust stable toolchain (rustup).
- Python 3.10 or newer.
- A virtualenv with the dev tools:

      python -m venv .venv
      source .venv/bin/activate
      pip install maturin pytest 'tomli; python_version < "3.11"'

  or simply `make venv`, which creates `.venv` with the full dev set
  (maturin, pytest, matplotlib, markdown, py-spy, and `tomli` on
  Python 3.10, where the corpus loader needs it in place of `tomllib`).
- Missing a tool you need (profiler, debugger, utility)? Ask the
  owner to install it — see "Missing instruments" in
  `spec/skills/work.md`. Do not improvise substitutes.

## Build and run

The extension is built into the active environment with maturin:

    make build            # release build (default; benchmark-ready)
    make build-debug      # debug build, fine for day-to-day work
    make build-free      # optional release build in .venv-t

or directly:

    maturin develop --release
    maturin develop              # debug

    make build-test       # release build with the work counters

`make build-test` (`maturin develop --release --features counters`) is the
build the cost tests need: it adds the private `rurex._counters()`.
Without it those tests skip, unless `RUREX_REQUIRE_COUNTERS=1` is set, which
makes the missing counters a failure. Never benchmark or publish this
build; the benchmark runners refuse to start on it
(`benchmarks/measurement.py`). The one exception is
`benchmarks/no_layout_speed.py`, which times the `str` read
without the PEP 393 layout: `rurex._layout_off` exists only in this build.
The counters add a constant per call, not per character, so the ratios it
prints on 1M-character strings hold. It takes the core lock with no cores
named, because it does not pin.

`make build` is deliberately a release build. A debug extension left
installed silently makes every benchmark several times slower; use
`make build-debug` when debug assertions are what you want.

Smoke check:

    python -c "import rurex; print(rurex.__version__)"

## Checks before committing

    make check

Stage the files first (`git add`): `tools/check_docs.py` reads
`git ls-files`, so markdown that is not yet tracked is invisible to it and
a passing local run can still fail the docs job.

`make check` runs `cargo fmt --check`, `cargo clippy --all-targets --
-D warnings` (with and without the `counters` feature), `cargo test`,
`make test-all`, and `tools/check_docs.py` (the wrap rule, links, the
artifact count; see `conventions.md` and `skills/doc_sync.md`). The report
gate needs the new report to exist, so it is
a separate target, `make docs-report`, run once the report is written.
`make test-all` builds the counting test extension
(`make build-test`), runs `pytest tests/` with `RUREX_REQUIRE_COUNTERS=1`,
runs the conformance suites, reinstalls the plain release build and runs
the suite against it once more (the work-counting tests skip there), so
the installed artifact stays benchmark-ready and the configuration users
install is the one that was tested. The pytest suite and each
conformance suite run in their own process, because the CPython harness
replaces `re` process-wide (see `spec/docs/testing.md`).

## Agent loop: issue to PR

`.pi/skills/issue-to-pr/SKILL.md` holds the protocol for taking a GitHub
issue to a reviewed pull request: an author subagent plans, implements and
opens the PR, a fresh reviewer subagent decides that plan before any code
exists and reviews each round, and the session drives the rounds. The skill
does not load on its own (`disable-model-invocation`); the only entry point
is `/issue-to-pr <number>` (`.pi/prompts/issue-to-pr.md`). The author
otherwise follows `spec/skills/work.md` (report, docs sync, `make check`,
`make docs-report`), except that the plan reviewer replaces the owner's plan
approval, and it reports `ALREADY DONE` instead of opening a PR when
`origin/main` already satisfies the issue. Nothing in the loop merges; the
owner merges. `.pi/` resources load only after the project-trust decision.
Both subagents inherit the session's model; the loop pins none.

A change that only edits markdown, comments or test files skips the plan
review: round 0 returns a line inventory, and the session skips the plan
phase only when every listed line is markdown, a standalone comment, or a
line inside a `tests/test_*.py` file. Anything else keeps the plan phase,
and the staged diff is classified before the commit, so a code change cannot
slip through on a text-only claim.

## Agent skill: one PR review

`.pi/skills/pr-review/SKILL.md` reviews an existing pull request in one
pass. It reads the PR's live state (the diff with the surrounding code, the
CI for the head SHA, the earlier reviews with the commits after them, and
the issues whose bodies name the PR), composes one `COMMENT` review, and
asks that every finding be fixed on the branch or tracked by an issue that
names the PR. It never creates or edits an issue and never posts without a
go-ahead: it shows the exact text and waits, so the trigger message is
never consent. The entry point is `/pr-review <number>`
(`.pi/prompts/pr-review.md`), and the skill also loads when a message
contains that literal text. It does not merge.

## Merging

`gh pr merge` occasionally returns a 5xx from the GraphQL API. Run by hand,
with the token from `.env`:

    set -a; . ./.env; set +a
    gh api -X PUT repos/lorien/rurex/pulls/<n>/merge -f merge_method=squash

The loop itself never merges; this is the owner's step.

## Benchmarks

    make bench            # main suite + charts
    make bench-telegram   # 1M-post Telegram suite + charts
    make bench-html       # frontend HTML href/src suite + charts

`make bench-telegram` and `make bench-html` also run `make build-free`
when `.venv-t` exists, because those benchmarks measure both the GIL
and free-threaded interpreters. All benchmark targets depend on
`build-release`.

`make bench` ends with `benchmarks/bench_tables.py`, which rewrites the
result tables in `docs/benchmarks.md` from `results.json` (the prose
around them is hand-written). Its `--check` mode exits non-zero when the
page is stale, so a run that forgot the step is visible; the tables used
to be maintained by copy-paste, which is how some of them came to show
another test's numbers. Because the header row belongs to the page and
the data rows belong to the generator, it also refuses to write a row
whose cell count differs from its header's: `--check` alone cannot see
that, since it regenerates the same wrong rows.

Tests 10-19 sweep the haystack's encoding regime rather than a size:
the same document as compact ASCII, Latin-1, Cyrillic, Cyrillic plus an
astral character (each `str` with CPython's UTF-8 cache cold and warm)
and as UTF-8 `bytes`. A cold row is one rurex has not encoded. rurex
fills the cache of a string that one thread reads through its end twice
in a row, so a cold row rotates over equal copies prepared
before the timer, and no call reads the object that the call before it
read. A warm row is created with two such reads of one string. The run
aborts if a cold string holds a UTF-8 copy after its timing, if the
warmer fills nothing, or if `re`'s cold and warm columns disagree,
because `re` never encodes.

**Run published benchmarks on the benchmark host, not on the laptop.**
The machine is part of the measurement: published numbers come from
`web@regexus:/web/benchmark/rurex` (13th Gen Intel Core i5-13500,
10 physical / 20 logical CPUs, idle, governor `performance`), and
laptop numbers are not comparable with them. Sync the working tree
(no commit for transport), build both venvs there, run the target, and
copy the result file and charts back:

    rsync -a --exclude .env --exclude .venv --exclude .venv-t \
        --exclude target --exclude var ./ web@regexus:/web/benchmark/rurex/
    ssh web@regexus 'cd /web/benchmark/rurex \
        && make build-release build-free && make bench'
    rsync -a web@regexus:/web/benchmark/rurex/benchmarks/results.json \
        benchmarks/results.json
    rsync -a web@regexus:/web/benchmark/rurex/docs/img/ docs/img/

`make bench` rebuilds both interpreters, so the free-threaded tests
cannot silently run against a stale `.venv-t`. Every result file —
`results.json` and the two real-world suites' (`telegram_results.json`,
`frontend_html_results.json`) — records the CPU, the measurement
timestamp and each interpreter's extension sha256, so every row is
traceable to a machine, a moment and a binary; if the environment says a
laptop CPU, the run must not be published. The real-world pages take
their "measured on" date from that timestamp, not from the day the page
was rendered.

The real-world benchmarks pin the process to physical CPUs,
pin free-threaded workers one per core (GIL workers share the process
affinity), run a fixed CPU warm-up on a separate buffer before the
timed barrier, and record governor, load average and per-CPU frequency. Set
`RUREX_WARMUP=0` only for a smoke run; the published pages assume the
default 1 s warm-up. The measured corpus is never touched by the
warm-up.

Every benchmark runner holds `/tmp/core4.lock` for the whole matrix.
The lease is a host-local `flock`; the lock file is mode 0666 and carries
JSON owner metadata (user, PID, host, CPU list, start time, command). A
second run prints the owner, waits up to `RUREX_CORE_LOCK_TIMEOUT`
(default 600 s), and then hard-fails. Crash/exit releases the flock
automatically; stale metadata is harmless.

Each point also measures CPU efficiency: process CPU / wall for GIL
points, and the minimum worker CPU / wall for free-threaded points.
Points below `RUREX_MIN_EFFICIENCY` (default 0.90) or above
`RUREX_MAX_LOAD` are rejected and retried up to `RUREX_RETRIES`
(default 2). Repeated failure aborts instead of publishing a
contaminated number. In the paired runner below, the thing rejected and
retried is a pair of bursts (`ab.py:paired_bursts`); under its
`--instructions` nothing is rejected, because a count does not depend on
efficiency or load.

The paired runner scores its bursts from each thread's own CPU time
(`worker.py:efficiency`): on a free-threaded build the lowest thread's CPU /
wall. On a GIL build threads wait for one another by design, so it also asks
how long they were ready to run but had no core. The score there is the
lowest of: the CPU of all threads together / the longest wall; that CPU /
(that CPU + the time lost); and, where the wait is known per thread, the
lowest thread's 1 - lost / wall. Linux reports the wait per thread (field 2
of `/proc/thread-self/schedstat`). macOS reports it for the whole process
where `proc_pid_rusage` provides it (`ri_runnable_time` less the CPU time),
so there one thread that loses less than about a tenth of the CPU time of
all threads is not detected. Where neither is known, the rule of the
published runs applies (`measurement.py:efficiency`): once the CPU sum
shows that the threads ran in parallel, it takes the lowest thread's CPU
/ wall, and so rejects waits for the GIL too.

Non-Python runners use the same lease through the wrapper:

    python benchmarks/corelock.py -- cargo run --release --example bench

For A/B work use the paired runner rather than two separate benchmark
runs:

    python benchmarks/ab.py --bench homepage --threads 1,4 \
        --forms str,bytes \
        --baseline var/baseline-so --candidate var/candidate-so

A timed run needs one physical core per thread, because threads that share a
core also time each other. The runner refuses a `--threads` list with a count
above the cores the process can use, before it waits for the core lock
(`ab.py:check_cores`, `measurement.py:usable_physical_cores`). On Linux these
are the physical cores of the CPUs in the process's affinity, so SMT siblings
count once. On macOS they are the performance cores. Where the host does not
report its cores, each CPU counts as one. No option overrides the refusal.
`--instructions` runs are exempt, because a count needs no free core.

A pair is one timed burst of each side, in random order
(`ab.py:paired_bursts`), each in a new worker process (`benchmarks/worker.py`,
`ab.py:measure_cell`). A process keeps a timing offset of its own, which pairs
taken from the same two processes cannot average out, so their interval would
be too narrow. A pair's two workers load the bench and then run their bursts
one at a time, asked and answered with one JSON line each on standard input and
output. The two load in parallel. A worker ends right after its burst, and the
driver waits for that exit before the other side's burst (`ab.py:Side.burst`),
so that exit work does not run beside a timed burst and the first side's corpus
is freed before the second side decodes its own. A row's first two workers,
which calibrate where the row calibrates, also warm up for `--warmup` seconds
(1), and every burst follows a short warm-up (`--burst-warmup`, 50 ms). A
missing corpus cache is built by the driver before the first worker starts
(`ab.py:build_corpus_cache`), so no worker is counted while it builds one. A
run that fails, or that Ctrl-C interrupts, kills its open workers at once
(`ab.py:OpenSides`). A worker that stays for 30 s after its input ends is
killed too (`ab.py:Worker.close`).

- A `synthetic` or `small_call` burst repeats the form's calls for at least
  `--burst` seconds: 0.25, or 0.05 under `--instructions`. `--iterations`
  sets the count instead, and a count stops at the form's
  `workload.max_iterations` even if the burst is then shorter
  (`worker.py:Bursts.calibrate`). Both sides of a row calibrate, in two
  workers of their own, which time no burst (`ab.py:measure_cell`). Every
  burst of the row then runs the baseline's iteration count, so all do
  identical work. `--json` records it as `iterations`.
- A lexer row of `small_call` lexes one new string per iteration. They are
  all made before the burst and freed after it, so a burst has at most 512
  iterations (`small_call.py:LEXER_MAX_STRINGS`).
- A corpus burst is one pass over the corpus, in a process that has not
  read it before (`telegram.py:workload`, `frontend_html.py:workload`).

Both corpus benches load from a parsed cache in `var/bench-data/`. That of
telegram, `tg-posts-*.bin` (`telegram.py:load_posts`), holds the posts as
UTF-8, one file per source path, so an `RUREX_TG_DATA` override has its own;
`RUREX_TG_CACHE` puts it in another directory. It is built again when the
source's size or modification time, the pinned corpus checksum or the cache
format changes, or when the file is unreadable, not whole or its post lengths
do not add up to its size (`telegram.py:read_posts`); a source that changes
but keeps its size and modification time is not noticed. A published
`telegram.py` run does not read it.

The runner reports the median paired ratio and a bootstrap 95% confidence
interval. It takes at least `--samples` pairs (8, or 5 under
`--instructions`) and stops as soon as the
half-width of the interval, (high - low) / 2, is at most `--ci` percent
(0.5), or at `--max-samples` pairs (30, or `--samples` if that is larger)
(`ab.py:stop_reason`). An asymmetric interval can therefore reach further
than `--ci` from the median on one side. Stopping when the interval looks
narrow also makes the reported 95% interval cover somewhat less than 95%. A
line that ends in `NOT CONVERGED` stopped at the maximum, with a half-width
above `--ci` (`ab.py:row_line`).
`--max-samples` equal to `--samples` fixes the count. `--aa` runs the same
extension on both sides to calibrate the noise floor.

`--bench telegram` also takes `--op findall|split|sub|subn` and
`--pattern REGEX` (default: findall with the published `@username`
pattern) to A/B other operations on the same corpus. They are passed to
`telegram.py` as `RUREX_TG_OP`/`RUREX_TG_PATTERN`, and a full
`telegram.py` run refuses to start with either set, so the published
`telegram_results.json` cannot be overwritten by A/B work.

On a host with little memory, `RUREX_TG_LIMIT=100000` limits each Telegram
A/B worker to the first 100,000 posts of the default 1M-post corpus, a tenth
of its posts and of the per-worker corpus data:

    RUREX_TG_LIMIT=100000 python benchmarks/ab.py --bench telegram \
        --baseline var/baseline-so --candidate var/candidate-so

A cache that is missing is still built from the whole source by the driver
before workers start (`ab.py:build_corpus_cache`, `telegram.py:load_posts`),
so the limit reduces worker memory only after that build.

The driver is one, the workload modules are one per measurement shape:
`telegram.py` and `frontend_html.py` are findall-shaped corpus runs, and
`synthetic.py` times **single calls** on synthetic documents — a literal
and a group-reference `sub`, a zero-width pattern, a non-ASCII haystack,
a document whose result has to be restored from a lone surrogate, a
cold UCS-to-UTF-8 transcode probe, and a windowed search:

    python benchmarks/ab.py --bench synthetic --threads 1 \
        --forms literal-str,group-str --baseline A --candidate B

`--forms` names one scenario per form (`synthetic.py` lists them; the
registry is `FORMS`), and every document holds the same number of
characters and marker tokens, so a row difference is a difference in the
operation or in the storage kind. Four of the forms measure shapes the
corpus runs cannot: `rotating-32` rotates a round over 32 compiled
patterns on one document, a shape the old four-slot per-thread table
rebuilt a cold lazy DFA for on nearly every call (the handoff keeps each
engine's four bundles with the engine, so a sequential round now reuses
one and rebuilds nothing, and only more than four searches in flight on
one engine reach the busy path), `bytes-like-match` calls
`match(buf, pos)` at every position of a `bytearray` (a one-shot call
that reads it in place through a held buffer export; the abi3
wheel and a strided view still copy), `window-search` reads
`search(s, len - 8, len)` on a cold string, so its cost must not follow
the document length, and `split-str` splits one large document, where a
per-piece cost is a per-call cost (the corpus `--op split` row holds
about one piece per short post, so its million calls hide it). The
`window-search` row is the one the window-bounded transcode makes
possible; before it, every such call encoded the whole string.
Four forms time a whole `finditer` or scanner `search` loop
(`finditer-words`, `finditer-markers`, `finditer-first`, `scanner-words`):
they scan ahead of the caller and release the GIL once per batch, so
they are the ones to run with `--threads 1,4,8`. Two more
(`early-stop-finditer`, `early-stop-scanner`) pull 2,100 matches from a
document that has 2,100 of them in its first 4,200 bytes and none in the next
8 MiB, then stop: they time what a caller that stops early pays for the
look-ahead, which must not scan the suffix.
A burst reports a `check` field — a checksum of its result — and
the driver aborts when the two sides disagree, because a build that
produces the wrong result, or skips the work, would otherwise read as a
speedup. The corpus modules digest the result of every document, which
costs a full pass after the timed and counted one, so only the two bursts
of a row's first accepted pair report it
(`telegram.py:results_check`, `frontend_html.py:result_hash`).
`synthetic.py` publishes nothing: its numbers are review evidence, not a
page.

`benchmarks/small_call.py` times a short `search` that returns a `Match`
(ASCII and non-ASCII `str`), `is_match`, a 3-character window of a warm
1M-character string with and without a match, and a lexer loop
(`\w+|.` through `match(s, pos)`, 200K characters of a new string) against
`re` in one process, so the ratio holds on a development machine where
absolute numbers do not:

    make build-release && .venv/bin/python benchmarks/small_call.py

With `--row ROW --engine rurex --calls N --repeat 1` it runs one row, which
is what macOS `/usr/bin/time -l` needs to compare two builds by
instructions retired. It refuses the `counters` build, as the other
runners do. The same rows are a paired A/B bench, with result checksums
and `--instructions` instruction ratios, for comparing two extensions or
running the rows across a Python-version matrix:

    python benchmarks/ab.py --bench small_call --threads 1 \
        --baseline var/baseline-so --candidate var/candidate-so \
        --instructions

`small_call` is single-threaded, so its default `--threads` is `1`; the
other benches default to `1,4`. Without the driver on Linux, use
`perf stat -e instructions` in place of `/usr/bin/time -l`.

Two floors bound different things, and a row below the second is not a
result. `--aa` repeats one extension, so it bounds the sampling noise of a
single build. A real A/B compares two builds, and the compiler lays the
hot loops out differently between them (`lto = "fat"`, `codegen-units =
1` in `Cargo.toml`) — which `--aa` cannot see, because both of its sides
are the same machine code. `--layout-floor DIR` takes a second build of
the same source whose layout has only moved, for example

    RUSTFLAGS='-C llvm-args=-align-all-functions=5' maturin build --release

runs the same matrix against it, and refuses a directory whose extension
is byte-identical to the baseline (that would measure nothing but sampling
noise). On a per-call row that costs microseconds, the layout floor is
several percent.

`--instructions` is the layout-insensitive check: it counts instructions
retired and reports only the instruction ratio and its interval, which the
stopping rule reads. Instructions do not move with layout, so they are what
separates "does less work" from "lands in a better place". Layout floors
therefore do not apply, and `--layout-floor` and `--require-floor` are
refused with it. The ratio is per call for `synthetic` and `small_call` and
per pass for the corpus runs. The rows carry no wall times.

A count needs neither a steady clock nor a free core, so the run does less
than a timed one:

- There is no warm-up, and no pair is rejected for efficiency or load.
- A calibrated burst lasts 0.05 s. A count over a much shorter burst
  varies more from one process to the next, so that a row needs more pairs.
  A count also covers the fixed cost of the barriers and clocks around the
  burst: on macOS about 0.3M instructions with 1 thread and 0.7M with 4. A
  default burst of `finditer-words` counts about 1.07G, of which 0.3M is
  0.03%, but a small `--iterations` can let the fixed cost dominate. On macOS
  this prints the fixed cost for 1 and 4 threads, then that burst:

      PYTHONPATH=benchmarks RUREX_WARMUP=0 .venv/bin/python -c '
      import synthetic, worker
      noop = worker.Workload(lambda *a: None, lambda *a: None, None, None)
      print([worker.Bursts(n).run(noop, 1)["instructions"] for n in (1, 4)])
      words, bursts = synthetic.workload("finditer-words"), worker.Bursts(1)
      count = bursts.calibrate(words, 0.05)
      print(bursts.run(words, count)["instructions"])'

  No run needs `--iterations`, which sets the count by hand, or `--burst`.
  `--iterations` is refused below 1, above 512 for the lexer rows, without
  `--instructions`, and for a corpus bench, whose burst is one pass.
- A row takes at least 5 pairs: the fewest whose full range covers the
  median about 95% of the time (93.75%), and the bootstrap interval of 5
  pairs is that range (`ab.py:MIN_COUNTED_PAIRS`).
- Single-threaded rows run `--jobs` at a time (`ab.py:run_at_once`): by
  default one per performance core on macOS, and one per locked core on
  Linux, where each row is held to a core of its own that its workers
  inherit (`ab.py:job_slots`), so `--jobs` cannot exceed the locked cores.
  Rows with more threads run alone, after those, because GIL hand-offs and
  lock waits depend on timing and change the count. Each row draws the order
  of its pairs from `--seed` and its own name, and rows are printed as they
  finish and stored in matrix order.

The pairs of one row still run one after the other, so a matrix takes at
least as long as its longest row. Where the count comes from depends on the
host:

- macOS: the worker reads its own `proc_pid_rusage` counter just outside
  its burst's timed window (`measurement.py:instructions_retired`), so
  start-up, warm-up and preparation are not in it. A virtual machine
  (including GitHub's macOS runners) reports 0; `instructions_retired`
  returns `None` there and `ab.py:perf_required` refuses `--instructions`.
- Linux: the worker runs under `perf stat -e instructions` (`ab.py:perf_stat`),
  which starts with counting disabled. The worker has `perf` enable it and
  disable it at the two points where it reads its counter on macOS, over
  `--control` FIFOs, and waits for each acknowledgement
  (`worker.py:PerfControl`), so the same work is left out. It needs `perf`
  5.10 or later. Before the matrix the driver runs it once on a process that
  enables and disables the counting, and reads the count. It refuses a `perf`
  that fails, does not finish within 30 s or cannot count instructions
  (`ab.py:perf_required`). `perf` and its worker get a process group of their
  own, so that a kill reaches both. A terminal's Ctrl-C then reaches the
  driver only, which kills them. The two also share a standard error, which
  the driver prints when it closes the worker, without the `Events enabled`
  and `Events disabled` lines of `perf` (`ab.py:Side.close`).

A new SIMD helper is confirmed the same way: build it and a build without
it, and compare instruction counts on the benchmark host. A missing
`#[target_feature(enable = "avx2")]` turns an inlined compare into a call
per chunk — six times the cost, invisible in the source and in a wall
clock that is already noisy.

The mechanical half is a source test, and its rule is an allowlist, not a
token search: every function in `src/utf8/simd.rs` carries the attribute
unless it is on `ALLOWED`, because a helper can reach an intrinsic through
another helper and no text search can tell whether the attribute is
needed. `bmi2` works the same way one level down: reaching `pext`/`pdep`
directly or through a helper requires it. The rule is split for the
allowlist, deliberately: an allowlisted function may not use an intrinsic
itself, but it may call an attributed helper — `transcode` calls the
kernel exactly once per call, after `supported()`, and that un-inlined
call is what the dispatcher exists to make. A `cfg_attr`-wrapped
`target_feature` is reported rather than read: the guard cannot evaluate
the condition, so an AVX2 helper writes the attribute directly. The
allowlist also has to keep matching the file
(`tests/test_simd_target_features.py`).

Whether the compiler inlined a hot path is read from the symbols, not from
the wall clock: build with `strip = false`, run `nm -n` on the `.so`, and a
function or closure of the path that has its own symbol went out of line. For
the GIL-held pull of `finditer` and the scanner, `step_one` and its closures
must not appear, also in builds with one more call site of `step_one::<false>`
or a bigger `ScanCursor::search`.

A floor belongs to the host and the build recipe, not to a run, so it is
measured once and recorded: `benchmarks/floors.py --record FILE` stores the
`--layout-floor` rows of an `ab.py --json` payload in
`benchmarks/floors.json` (keyed by host, bench, form and thread count), and
every later timed run reads them back — `--floors PATH` points elsewhere. A
row whose candidate delta is inside its stored floor says so and says to run
with `--instructions`; a row with no floor at all says that too.
`--require-floor` turns either gap into an error, and the
published runs gate on it: `make bench`, `make bench-telegram` and
`make bench-html` start with `floors.py --require`, so a host that never
measured its floor cannot produce a page.

The real-world pages (`telegram-benchmark.md`,
`homepage-benchmark.md`) publish the median of three complete runs. Run
the benchmark three times, copy each result file, then merge them:

    python benchmarks/telegram.py && cp benchmarks/telegram_results.json run1.json
    python benchmarks/telegram.py && cp benchmarks/telegram_results.json run2.json
    python benchmarks/telegram.py && cp benchmarks/telegram_results.json run3.json
    python benchmarks/merge_runs.py run1.json run2.json run3.json \
        -o benchmarks/telegram_results.json

Use `benchmarks/frontend_html.py` and `frontend_html_results.json` for
the homepage benchmark.

`docs/benchmarks.md` (Tests 1-19, `benchmarks/run.py`) publishes **one**
complete run: every point there is already the median of three repeats
of the timed loop, and `benchmarks/merge_runs.py` has no mode for
`results.json`'s nested format, so a republication is one `run.py`
execution followed by `bench_tables.py` and `make_charts.py`.

Third-party comparison: `make bench-rebar` (or
`python benchmarks/rebar_run.py`) measures rurex next to `python/re` and
`rust/regex` with [rebar](https://github.com/BurntSushi/rebar), rebuilds
`docs/rebar-benchmark.md` and its HTML twin, and refuses to publish if a
point failed. The rebar-side setup (runner, engine registration,
definition edits) lives in `benchmarks/rebar/README.md`. Like every
published benchmark it takes the core lease and runs on the benchmark
host.

See `spec/docs/testing.md` for what each of these covers.

## Documents

`docs/` holds two Typst documents about the UCS to UTF-8 problem that
`src/utf8.rs` works around: a 14-page explainer (`ucs-explainer.typ`)
and a 9-slide deck (`ucs-slides.typ`). The compiled PDFs are committed
next to the sources, so reading them needs nothing installed.

    make docs-pdf

rebuilds both. It requires `typst`, a single static binary from
https://github.com/typst/typst/releases — not a Python or Cargo
dependency, and not needed for any other target. Regenerate the PDFs
whenever a `.typ` changes and commit the pair together.

Both sources pin `date` in `#set document`, so the output does not
depend on when it was built: rebuilding an unchanged source reproduces
the committed PDF byte for byte, and editing one `.typ` does not churn
the other document's file.

## Repository and CI

- Remote: `git@github.com:lorien/rurex.git` (already configured as
  `origin`). Web: https://github.com/lorien/rurex
- Authentication: the `gh` CLI, account `lorien`; the token lives in
  the OS keyring (via `gh auth login`), never in the repo, docs, or
  environment.
- Pushing: `git push -u origin main`. Every push and PR to `main`
  runs CI (`.github/workflows/ci.yml`).
- macOS arm64 is a separate workflow (`.github/workflows/macos.yml`)
  on a weekly schedule, a release tag, or dispatch: it is portability
  coverage for the source install, not a wheel platform and not a PR
  gate. One `macos-15` job runs the Rust checks and the Python 3.13 source
  install; the arm64 Linux cells in `ci.yml` cover that code path on every
  PR. A job cancelled before its first step with the hosted-runner
  annotation is a capacity miss; `.github/workflows/macos-retry.yml`
  re-runs it after a backoff. `release.yml` stays manylinux-only.
- Watching runs: `gh run watch` or
  https://github.com/lorien/rurex/actions

## Releasing

1. Pre-flight on a clean `main` whose CI is green: `make check`, the
   free-threaded venv's `pytest`, and (because the wheel matrix covers
   them) the oldest supported interpreters. uv makes throwaway venvs
   cheap: `uv venv var/venv-310 --python 3.10 --seed`, then
   `VIRTUAL_ENV=$PWD/var/venv-310 var/venv-310/bin/python -m maturin
   develop --release`.
2. Bump the version in **both** `Cargo.toml` and `pyproject.toml`
   (maturin reads the latter, cargo the former; a mismatch is caught by
   building a local wheel and importing it), plus `Cargo.lock` via a
   build. Update any page that names the measured version.
3. If the release is about performance, re-run the benchmarks **after**
   the bump so `results.json` records the released version and the
   extension hashes match the wheel.
4. Commit, push, confirm CI is green on that commit, then
   `git tag -a vX.Y.Z -m "rurex X.Y.Z"` and `git push origin vX.Y.Z`.
5. The Release workflow builds 19 artifacts (9 x86_64 including the
   abi3 fallback, 9 aarch64, 1 sdist), publishes to PyPI through OIDC
   trusted publishing (environment `pypi`) and attaches the files to the
   GitHub release. Watch it with
   `gh run list --workflow release.yml`; the job asserts the artifact
   count before uploading.
6. Verify from the index, not the tree: fresh venv,
   `pip install rurex==X.Y.Z`, check `rurex.__version__` and run a smoke
   script. Build the sdist once (`pip install --no-binary :all:`) to
   prove the source path.

A published version cannot be replaced: a bad release is yanked on PyPI
and followed by a patch release; the tag is not moved.

## Project configuration notes

- `pyproject.toml` uses the `maturin` build backend; the Python
  requirement (>=3.10) lives there. Wheel strategy is hybrid: default
  builds are version-specific; the abi3-py310 fallback wheel is built
  with `--features abi3`.
- Release builds use the speed-tuned profile (`opt-level = 3`,
  `lto = "fat"`, `codegen-units = 1`, `strip = true`) and unwinding
  panics, because PyO3 catches them.
- maturin generates a package layout (`rurex/__init__.py` re-exporting
  the extension via `from .rurex import *`); PyO3 maintains `__all__`
  on the extension module, which drives the re-export. The submodule
  name `rurex.rurex` visible in editable installs is an artifact of
  this shim, not part of the API.
- Dependency versions are pinned in `Cargo.toml`; run `cargo update`
  deliberately, not in passing.
