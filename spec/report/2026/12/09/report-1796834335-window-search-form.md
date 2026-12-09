## Report on task: A synthetic form for a windowed search

### Task

The measurement comment on PR#23 reproduced the ADR-0034 and ADR-0035
rows with a scratch script in `var/`, so the numbers were posted but the
code that produced them was not in the repository. The committed harness
had no scenario for a windowed call: `cold-ucs4` times a whole-string
transcode, and the row the ADR is about is `search(s, len - 8, len)`. Add
one form, so the table can be reproduced through `ab.py` on any host.

**Status:** done

### Done

- `benchmarks/synthetic.py` gains a `window` field on `Form`
  (`(start, end)` counted from the end of the document, so the scenario
  does not depend on its length) and one form, `window-search`: a cold
  UCS-2 document, `search(s, len - 8, len)`, one call per fresh string.
  `build()` turns the window into positional `pos`/`endpos`, so the
  checksum path and the driver need no change.
- `benchmarks/ab.py` lists the form in the `synthetic` defaults, which a
  test pins against the registry.
- `tests/test_bench_harness.py`: the form is in the pinned registry tuple,
  and a new test asserts it is a cold search over `(8, 0)`, hands out
  `COLD_STRINGS` distinct documents, produces a match inside the last
  eight characters on every one, and reports a match checksum.
- `spec/docs/dev.md` names the form among the three the corpus runs cannot
  measure, and says what it is for.
- Review follow-up: `window` is typed `tuple | None` and `build()` asserts
  that a window is declared only on a search form, so a `Form(op="sub",
  window=...)` fails instead of silently timing a search. A test covers
  the rejected shape.
- Ran it end to end with two real builds: `ab.py --bench synthetic
  --forms window-search` against `main` and the PR#23 head reported
  `ratio=-0.9990` (the candidate answers in about a thousandth of the
  baseline time), which is the ADR-0034 expectation and shows the form
  measures what it claims.

### Docs checked

- `spec/docs/dev.md:175` — the list of synthetic shapes — re-read against
  `benchmarks/synthetic.py:FORMS` and `benchmarks/ab.py:FORMS_DEFAULTS`;
  the new form is named in both and in the sentence that says three forms
  measure shapes the corpus runs cannot.
- `spec/docs/dev.md:186` — "every document holds the same number of
  characters and marker tokens" — still true: `window-search` uses
  `make_document` and the default token, and
  `test_every_form_document_carries_the_same_marker_density` covers it.
- `spec/docs/adr/0034-window-bounded-transcode.md` — lives in PR#23, not on
  `main`, so `dev.md` names the row instead of linking to it; a link would
  be broken on `main` until that PR merges, which the `links` check would
  flag.
- No other document describes the synthetic registry: searched
  `rg -n 'synthetic|forms' spec/docs docs README.md`.
- `benchmarks/synthetic.py:241` — the window is a search-only shape —
  re-read against `build()`'s dispatch order; the assertion makes the
  contract explicit and `test_a_window_on_a_non_search_form_is_rejected`
  pins it.

### Spec/ADR amendments

- [acted] `spec/docs/dev.md` names `window-search` and what it measures.
- No ADR: this adds an instrument, not a decision.

### Future-task notes

- [open] ADR-0035's cursor rows (a `search(s, pos)` loop over a warm
  string) still have no form; if those become a recurring claim, a
  `pos-loop` form would be the same kind of change.
- [open] The form's window is fixed at the last eight characters. A second
  row at the middle of the document would need either a second form or a
  window list; the ADR quotes both, so decide when the numbers next move.

### Tooling/process

- The test that pins the registry caught both places a new form must be
  registered (`ab.FORMS_DEFAULTS` and the test's tuple) by failing before
  anything ran. That is the shape to copy for the next form.
- A cross-build A/B needs no layout floor when the gap is thousands of
  percent: `ab.py` printed the floor warning and the row was still
  unambiguous.
