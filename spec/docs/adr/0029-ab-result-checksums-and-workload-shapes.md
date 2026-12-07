# A/B points carry result checksums, one workload module per shape

Date: 2026-12-07
Status: accepted

## Context

`benchmarks/ab.py` is the only paired A/B driver: it runs each side in a
fresh process, alternates the order, and reports the median paired ratio
with a bootstrap interval, so a wall-time difference can be read against
a measured `--aa` noise floor. What it never checked is whether the two
sides did the same work. A build that drops a call, returns the input
unchanged, or skips a step measures faster for the wrong reason, and the
driver reports it as a speedup. The corpus points report counts
(`mentions`, `matches`), but a count is blind to content: two wrong
results with the same number of matches agree.

Its workloads were also one per corpus (`telegram.py`,
`frontend_html.py`), both findall-shaped, and the `--op`/`--pattern`
selector reaches only the Telegram corpus. The other measurement shape —
one regex call on one document, where per-call costs such as a literal
template's single scan (ADR-0022) or a result restored from a lone
surrogate (ADR-0023) actually show — had no home in `benchmarks/`. The
evidence for it lived as a scratch script in `var/`, which drove the
driver through a monkeypatched copy, was covered by no test, and got its
own document's storage kind wrong (a lone surrogate is below `0x10000`,
so on its own it buys 2-byte storage, not 4).

## Decision

1. **A point may report a `check`: a checksum of its result.** The
   driver compares a point's two sides whenever both report one, and
   aborts the whole matrix on disagreement — including a side that
   disagrees with itself across samples, because that wall time measures
   nothing either. Modules whose points report no checksum (the corpus
   runs) are not compared at all, so they are unaffected.
2. **One workload module per measurement shape**, registered in
   `SCRIPTS`: `telegram.py` and `frontend_html.py` stay the findall-shaped
   corpus runs; `synthetic.py` is the single-call shape. `--op`/`--pattern`
   remain Telegram-only; a second selector on top of `--forms` would make
   `--bench synthetic --op sub` ambiguous.
3. **Single-call documents come from `suite.script_text`/`regime_text`**
   at one fixed character count and one marker density, so a row
   difference is a difference in the operation or in the storage kind.
   The per-bench default forms live in `ab.FORMS_DEFAULTS`, pinned to the
   module's `FORMS` registry by a test so the two cannot drift.
4. **`suite` gains a `surrogate` unit** — the UCS-4 unit with one word
   broken by a lone surrogate: the astral code point keeps the storage
   kind at `ucs4`, the lone surrogate makes the UTF-8 cache impossible so
   every call transcodes and every result gap goes through the
   restoring decode. `script_text` now reaches **exactly** `chars`
   characters when a token is given, by counting units from the shortest
   rendered unit (plain or marked); before, a marker shorter than the
   word it replaced left the non-ASCII kinds a fraction of a percent
   short of the ASCII row. Marker counts stay equal only within the
   tolerance the suite already used, because the marker replaces a word
   whose width depends on the script.
5. **One UTF-8 cache warmer**: `suite.warm_utf8_cache`, the
   engine-independent one (`PyUnicode_AsUTF8`), used by `synthetic.py`
   and re-exported by `tests/support.py`. `run.py` keeps its own
   rurex-based warmer deliberately: the published warm rows there exist
   to prove that *rurex* fills the cache (ADR-0025). A/B evidence needs
   the opposite property — both sides starting from the same storage
   state, which a warmer that goes through the library under test cannot
   guarantee.

## Alternatives rejected

- **Comparing the existing counts** (`mentions`, `matches`): blind to
  content, and it would have forced a checksum into the corpus modules
  anyway.
- **Comparing checksums unconditionally**: the corpus points have none,
  so the comparison would either fail or have to invent a value. "Compare
  when both sides report one" leaves them untouched.
- **One module with `--op`, like `telegram.py`**: the shapes differ — a
  pile of documents scanned once versus one call timed per call — and
  `--forms` already names a scenario; two selectors would collide.
- **Patching the astral character out of the UCS-4 unit inside
  `synthetic.py`**: keeps the character count but puts the document
  shape outside the module whose storage-kind invariants are tested, and
  it recreates exactly the mistake the scratch script made.
- **Warming the haystack through rurex in the synthetic bench**: a
  candidate that does not fill the cache would then carry its own state
  into the comparison.
- **Promoting the scratch script as-is**: it drove the driver through a
  monkeypatched `SCRIPTS` copy, had no tests, and asserted a storage
  kind it did not have.
