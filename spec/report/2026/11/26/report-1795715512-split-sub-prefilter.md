## Report on task: Wire the cold-str prefilter into `split`/`sub`/`subn`

### Task (archived from plan.md)

## Wire the cold-str prefilter into `split`/`sub`/`subn`

Status: done

ADR-0013's required-first-byte prefilter covers `findall`, `finditer`,
`search`, `match`/`prefixmatch`, `fullmatch` and `is_match`, but not
`split`/`sub`/`subn`: those still transcode every cold non-ASCII `str`
before discovering there is nothing to do. A no-match answer there has to
reproduce `re`'s output exactly — a plain `str` (or `bytes`) copy of the
input, including subclass behaviour — so the work is to make the
"nothing matched" answer a copy of the original object rather than the
result of a scan, then gate the transcode on the same prefilter.

The `CaptureLocations` part of grouped `findall` is tracked in its own
record; this one is only the prefilter wiring.

References: ADR-0013,
`spec/report/2026/10/18/report-1792325206-findall-prefilter-speedup.md`

### Done

- `split_from` and `substitute` (`src/regex.rs`) now call `hay_with` with
  the pattern's `cold()` resolver, the same call `findall`, `search`,
  `match`, `fullmatch`, `finditer` and `is_match` already make, instead
  of `hay`. When the required first byte is absent the haystack is never
  transcoded and the answer is built from the original object.
- The no-match answer is the haystack object itself, which is what `re`
  returns for an exact `str` (`split` gives `[s]`, `sub` gives `s`,
  `subn` gives `(s, 0)`). Only an exact compact `str` reaches it, so no
  copy or encode is needed and lone surrogates are fine. `sub`/`subn`
  still parse `repl` before the haystack is touched, so an invalid
  template raises as it did, and a callable `repl` is not called.
- A `str` subclass instance is a non-compact string, so `utf8::inspect`
  reports it as unknown layout and it never reaches the prefilter, for
  any method. Its result type is therefore still decided by the existing
  `text_result` path; the test locks type parity with `re`.
- Tests (`tests/test_prefilter.py`): `split` (maxsplit 0/1), `sub` and
  `subn` (literal, group and `\g<0>` templates, count 0/1, callable
  `repl` never called, invalid template still raises), module-level
  functions, an alignment false positive, the prefilter-pass case, bytes,
  bytes subclass and bytearray, all against stdlib `re` for exact result
  types and values. The observable seam for "the transcode did not run"
  is the existing one from `test_surrogates.py`: a haystack holding the
  surrogate stand-in block collision (`"\U000f0000\ud800"`) raises
  `UnicodeEncodeError` if it is transcoded, so a clean answer proves the
  skip. Those cases failed with that error before the change and pass now.
- ADR-0013 (decisions 3 and 6, status line) and `architecture.md`
  updated; no new ADR, since the result object was dictated by `re`
  rather than chosen among alternatives.

### Measured

**Laptop numbers, unpinned, not published.** The user has no `regexus`
host (`ssh web@regexus` fails with `Could not resolve hostname`), so the
A/B ran on the development Mac. Nothing was written to
`telegram_results.json` or the docs; the A/B tool cannot (a full
`telegram.py` run refuses to start with `RUREX_TG_OP`/`RUREX_TG_PATTERN`
set).

- Machine: Apple M2 Pro, macOS 27.0.1 (Darwin), on AC power, Python 3.15.2
  GIL build (no free-threaded venv here). There is no `sched_setaffinity`,
  cpufreq or `/proc` on macOS, so the points are unpinned (`affinity_pinned`
  false, `affinity_cpus` null), the governor and frequency are not
  recorded, and load comes from `os.getloadavg()`. The 1 s CPU warm-up and
  the CPU-efficiency gate (>= 0.90, up to 4 retries; none rejected) still
  applied. The 4-thread points were not run (GIL, unpinned).
- Date: 2026-11-26. Corpus: the 1M-post Telegram corpus (470 MB of UTF-8).
- Baseline: `67f0b7f`, built in a throwaway worktree with
  `maturin build --release`; sha256
  `cf5530841118bf6b51cddd3088fd631bd40a3a2f4674cde753b6c2998c2d9c72`.
  Candidate: this working tree, same command; sha256
  `ef9856ba9e692cee006ee9038b56d98d35de196e8126c0a79c1efb291355467c`. Only
  the candidate skips the transcode (checked: `split` of a haystack holding
  the surrogate stand-in collision raises `UnicodeEncodeError` on the
  baseline, returns on the candidate).
- Commands, from the repository root, one process per point, 8 paired
  samples with alternating order, `--threads 1 --retries 4`:

      ab.py --bench telegram --op OP --pattern PAT --forms str[,bytes] \
          --baseline var/baseline-so --candidate var/candidate-so
      ab.py --bench telegram --aa --op split --pattern PRE --forms str \
          --baseline var/baseline-so            # and: --op sub, PAT=CTL

  PRE = `@[a-zA-Z][a-zA-Z0-9_]{4,31}` (the benchmark pattern; the required
  first byte `@` is in 22.8% of posts, and 18.6% of posts have a match);
  CTL = `' \S+'` (required byte is a space; 89.7% of posts have a match, so
  the prefilter almost never fires).
- Noise floor (`--aa`, same extension both sides): split/PRE str -0.07%
  (CI -0.36..+0.54%); sub/CTL str +0.04% (CI -0.37..+1.21%).

Median paired wall-time change (candidate vs baseline; negative is
faster), 1 thread, one pass over 1M posts:

| op | pattern | input | baseline s | candidate s | change | 95% CI |
|---|---|---|---:|---:|---:|---|
| split | PRE | str | 1.364 | 0.701 | -48.5% | -49.4..-47.3% |
| sub | PRE | str | 1.865 | 0.918 | -50.4% | -51.2..-50.0% |
| subn | PRE | str | 1.852 | 0.919 | -50.4% | -50.8..-50.1% |
| split | CTL | str | 4.557 | 4.539 | -0.4% | -0.8..-0.0% |
| sub | CTL | str | 3.747 | 3.720 | -0.7% | -1.4..+0.7% |
| subn | CTL | str | 3.759 | 3.748 | -0.1% | -0.7..-0.0% |
| split | PRE | bytes | 0.213 | 0.213 | +0.1% | -2.3..+1.7% |
| sub | PRE | bytes | 0.279 | 0.284 | +1.9% | -5.4..+5.5% |
| subn | PRE | bytes | 0.290 | 0.294 | +1.4% | -0.1..+2.5% |

Reading: where the prefilter fires on most posts (PRE, str) the three ops
roughly halve (about 2x). The control (CTL, str) and the bytes inputs,
which never consult the prefilter, are inside the noise floor (the bytes
rows are noisier: they run in 0.2-0.3 s, so +/-2-5% is a few milliseconds).
For comparison the baseline `re` was not run; this is rurex before/after.

### Spec/ADR amendments

- [acted] ADR-0013 and `architecture.md` now list `split`/`sub`/`subn`
  among the prefiltered methods and state their no-match answers.

### Future-task notes

- [acted] Add a `split`/`sub` mode to `benchmarks/telegram.py`: done as
  `--op`/`--pattern` on `ab.py` (env `RUREX_TG_OP`/`RUREX_TG_PATTERN`).
- [acted] Measure it on `regexus`: the user has no such host, so the A/B
  was taken on the development laptop (unpinned, see Measured). The
  regexus-grade protocol (pinned CPUs, governor, free-threaded) was not
  met and the numbers are not published.
- [open] `str` subclasses never reach the prefilter (non-compact layout),
  so a subclass haystack always pays the transcode for every method. It
  is a rare input, so nothing was done.

### Tooling/process

- `make test-all` on Python 3.15 still stops in the CPython harness
  (`sre_*` modules gone) and shows 9 live-`re` failures in the rustregex
  and divergences suites; the set is unchanged by this work (see
  report-1795708249-sub-literal-fast-path).
