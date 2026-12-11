# A `str` without a validated layout is read by code point

Date: 2026-12-10
Status: accepted

## Context

The PEP 393 layout is detected and validated once, at import (ADR-0012,
ADR-0032). If that fails, `layout` returns `None`, and until now every
`str` haystack went through `to_cow`, CPython's strict UTF-8 encoder.
That encoder cannot hold a lone surrogate, so on such an interpreter
`rurex.compile("c").search("ab\ud800cd")` raised `UnicodeEncodeError`
where `re` matches, for an exact `str` and for a subclass. The same
fallback served a pre-3.12 legacy string that was never readied
(`Stored::Unknown`). The documentation qualified the parity claims on
"layout detection must validate", and nothing tested the fallback,
because every CI interpreter validates.

## Decision

1. **Read the window by code point.** `utf8_by_code_point` takes the
   call's window (`Window::units`, as the layout path does), reads each
   code point with `PyUnicode_ReadChar` (limited API; it reads any `str`
   without calling an overridden method and readies a legacy string),
   and transcodes the `u32` units with `transcode(Kind::Ucs4, ..)`. The
   output, the stand-in mapping, the collision rule and the first error
   are therefore those of the layout path, by construction, and the
   result carries the window's `base`. `utf8_of_filtered` calls it where
   it called `to_cow`, for both `layout() == None` and `Stored::Unknown`.
   Readying a legacy string can fail, and `PyUnicode_GetLength`, which
   readies it, then returns `-1` with an exception set; the path returns
   that exception instead of reading on. The string is ready after that,
   so the `(Py_UCS4)-1` check on each read only honours the C contract.
   The transcode keeps the GIL rule of ADR-0014 (a window of at least
   32 KB of source, counted at four bytes a unit, detaches).
2. **It is slow and that is accepted.** One C call per character and a
   four-byte copy per character; no prefilter, no UTF-8 cache fill, no
   reuse fill. The path runs only when detection fails, which the CI
   matrix does not reproduce, so speed there is not worth a second
   transcoder.
   `benchmarks/no_layout_speed.py` measures it (`make build-test`, then
   `.venv/bin/python benchmarks/no_layout_speed.py`; M2 Pro, Python
   3.15.2, best of 12 cold 1M-character strings per storage kind). The
   read took 3.0 ms for UCS-1, 3.5 ms for UCS-2 and 4.2 ms for UCS-4
   (0.57 to 0.95 GB/s of UTF-8), against 0.9, 1.5 and 1.8 ms with the
   layout (2.3 to 3.3 times faster) and 0.46, 1.2 and 1.1 ms for CPython's
   `str.encode` on the same strings. The text is uniform, so these are
   ratios for one shape of input, not a rate for real text.
3. **A test hook turns the layout off.** With the `counters` feature
   (ADR-0028) the extension gains `rurex._layout_off(bool)`, which makes
   `layout` answer `None` for the process. It is an atomic flag read at
   the top of `layout`; a build without the feature has neither the flag
   nor the check, and the function is not in `__all__` outside that
   build. The `layout_off` fixture in `tests/conftest.py` sets and clears
   it. `tests/test_no_layout.py` runs with it: the AC case for an exact
   `str` and a subclass, and the differential tests of
   `tests/test_str_subclass.py`, `tests/test_surrogates.py`,
   `tests/test_sub_surrogates.py`,
   `tests/test_surrogate_stand_in_collision.py` and the window edge tests
   of `tests/test_window_transcode.py`, imported so that they run again
   against `re` with the layout off. A Rust unit test compares
   `utf8_by_code_point` with `utf8_of_filtered` on random strings, windows
   and `stand_in` settings (text, `mapped`, `base`, verdict).
   `test_the_hook_sends_a_cold_str_down_the_fallback` shows the hook
   takes effect: a cold non-ASCII `str` without the prefilter's required
   byte is transcoded (`transcoded > 0`) with the hook on, and answered by
   the prefilter (`transcoded == 0`) with it off.
   `Stored::Unknown` needs no hook, but a legacy string exists only before
   CPython 3.12, so `tests/test_legacy_str.py` runs on 3.10 and 3.11 and
   skips elsewhere. It builds the string with
   `PyUnicode_FromUnicode(NULL, n)` and compares its answers with `re`,
   including a lone surrogate; a `transcoded` count shows the prefilter
   did not apply; and a wide character above U+10FFFF, which makes
   readying fail with `ValueError`, shows the error is raised as `re`
   raises it. Any call that needs the length readies the string first,
   so each use gets a fresh one.

This revises ADR-0012 (the `to_cow` fallback), ADR-0032 (decisions 2 and
3 and the consequence that every `str` uses CPython's encoder), ADR-0034
(decision 9: the iterator view is the window, never the whole text, when
the layout was not validated) and ADR-0028 (the test hook).

## Alternatives rejected

- **Keep `to_cow` and map surrogates around it.** The encoder fails on
  the first surrogate; a retry would still need a code-point read of the
  string to map it, and the strict encode would run first on every call.
- **`PyUnicode_AsUCS4` or `PyUnicode_AsUTF16String`-style bulk copies.**
  They copy the whole string for every call, and the windowed callers
  must not pay for the part outside `[pos - 1, endpos)` (ADR-0034).
  Reading the window by index keeps the cost proportional to it.
- **An environment variable or a runtime option to disable detection.**
  It would be public surface, and a user could turn the fast path off
  by accident. The hook exists only in the counting build.
- **Leave the fallback untested and keep the documentation qualifier.**
  Parity would hold on every interpreter CI runs and be unproven on the
  one where a future CPython changes the layout, which is when it
  matters.
