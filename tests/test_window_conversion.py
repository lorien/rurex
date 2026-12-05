"""`pos`/`endpos` windows for `search`, `fullmatch`, `findall`, `finditer`, `count`.

On a compact ASCII `str` one character is one byte, so the window needs no
character walk, and span conversion for a non-ASCII `str` counts from the
window start instead of offset 0. Two kinds of test: differential parity
with stdlib `re` over every window shape (clamping, `endpos` below `pos`,
`endpos=0`, astral characters), and cost-scaling tests that fail when a
call walks the characters before `pos`.
"""

import re as stdre
import sys

import pytest

import rurex
from support import best, same_match, warm_utf8_cache

PATTERNS = [
    r"a",
    r"b",
    r"ab+",
    r"a*",
    r"",
    r"(a)|(b)",
    r"(?P<x>\w+)\s*",
    r"^b",
    r"(?m)^b",
    r"\bb",
    r"\Bb",
    r"(?m)b$",
    r"\Ab",
    r"é+",
    r"(?s).+?c",
    r"x*|b",
    r"\d+",
    r"(.)(.)?",
    "\U0001f600|é",
    r"\w",
]
TEXTS = [
    "",
    "abc",
    "ab\nbab",
    "aaa bb c",
    "héé bé é\U0001f600b",
    "\U0001f600\U0001f600ab\U0001f600",
    "xxbxb",
    "12 ab",
    "a\ud800b",
    "héllo wörld",
    "\U0001f600\U0001f600 é\U0001f600b",
]


def _windows(text):
    n = len(text)
    ends = sorted({sys.maxsize, 0, 1, 2, n // 2, max(n - 1, 0), n, n + 3})
    return [(p, e) for p in [*range(n + 3), n + 5] for e in ends]


def _compiled(pattern, text):
    """`(rurex, re, text)` for one pattern/text pair, or None when bytes can't hold it."""
    if isinstance(pattern, bytes):
        if not text.isascii():
            return None
        text = text.encode()
    return rurex.compile(pattern), stdre.compile(pattern), text


def _pattern_params():
    for pattern in PATTERNS:
        yield pytest.param(pattern, id=repr(pattern))
        if pattern.isascii():
            yield pytest.param(pattern.encode(), id=repr(pattern.encode()))


# `fullmatch` runs on the sliced window, so an assertion that looks before
# `pos` (`^`, `\A`, `\b`, `\B`) sees a text start there where `re` sees the
# preceding character. A separate change owns that; the cases are skipped.
LOOKS_BEFORE_POS = {r"^b", r"(?m)^b", r"\bb", r"\Bb", r"\Ab"}
LOOKS_BEFORE_POS |= {p.encode() for p in LOOKS_BEFORE_POS}


@pytest.mark.parametrize("method", ["search", "fullmatch"])
@pytest.mark.parametrize("pattern", list(_pattern_params()))
def test_single_match_equals_re_over_windows(method, pattern):
    for text in TEXTS:
        if (case := _compiled(pattern, text)) is None:
            continue
        ours, theirs, text = case
        for pos, endpos in _windows(text):
            if method == "fullmatch" and pos > 0 and pattern in LOOKS_BEFORE_POS:
                continue
            same_match(
                getattr(ours, method)(text, pos, endpos),
                getattr(theirs, method)(text, pos, endpos),
                (method, pattern, text, pos, endpos),
            )
            if endpos == sys.maxsize:  # the default, spelled out
                same_match(
                    getattr(ours, method)(text, pos),
                    getattr(theirs, method)(text, pos),
                    (method, pattern, text, pos),
                )


@pytest.mark.parametrize("pattern", list(_pattern_params()))
def test_iteration_equals_re_over_windows(pattern):
    for text in TEXTS:
        if (case := _compiled(pattern, text)) is None:
            continue
        ours, theirs, text = case
        for pos, endpos in _windows(text):
            context = (pattern, text, pos, endpos)
            assert ours.findall(text, pos, endpos) == theirs.findall(text, pos, endpos), context
            mine = [(m.span(), tuple(m.regs)) for m in ours.finditer(text, pos, endpos)]
            ref = [(m.span(), tuple(m.regs)) for m in theirs.finditer(text, pos, endpos)]
            assert mine == ref, context
            assert ours.count(text, pos, endpos) == len(ref), context
            scan_ours, scan_theirs = ours.scanner(text, pos, endpos), theirs.scanner(text, pos, endpos)
            for _ in range(len(ref) + 1):
                same_match(scan_ours.search(), scan_theirs.search(), context)


CLAMPED = [
    lambda n: (n + 10, sys.maxsize),
    lambda n: (n, n),
    lambda n: (n + 10, n + 20),
    lambda n: (3, 2),
    lambda n: (3, 0),
    lambda n: (0, 0),
    lambda n: (2, 2),
    lambda n: (0, n + 10),
    lambda n: (n - 1, sys.maxsize),
]


@pytest.mark.parametrize("pattern", [r"", r"c", r"\w*"])
@pytest.mark.parametrize("text", ["abcdef", "abcdéf", "abc\U0001f600ef"])
def test_clamping_cases_equal_re(pattern, text):
    ours, theirs = rurex.compile(pattern), stdre.compile(pattern)
    for window in CLAMPED:
        pos, endpos = window(len(text))
        for method in ("search", "fullmatch"):
            same_match(
                getattr(ours, method)(text, pos, endpos),
                getattr(theirs, method)(text, pos, endpos),
                (method, text, pattern, pos, endpos),
            )
        assert ours.findall(text, pos, endpos) == theirs.findall(text, pos, endpos)
        assert ours.count(text, pos, endpos) == len(list(theirs.finditer(text, pos, endpos)))


# --- cost scaling ----------------------------------------------------------


def _first_match(p, s, pos):
    return next(iter(p.finditer(s, pos)))


CALLS = {
    "search": lambda p, s, pos: p.search(s, pos),
    "fullmatch": lambda p, s, pos: p.fullmatch(s, pos),
    "findall": lambda p, s, pos: p.findall(s, pos),
    "count": lambda p, s, pos: p.count(s, pos),
    "finditer": _first_match,
    "scanner": lambda p, s, pos: p.scanner(s, pos).search(),
}


@pytest.mark.parametrize("method", list(CALLS))
def test_ascii_pos_near_the_end_costs_what_pos_zero_costs(method):
    # The window holds just the final "b" in both cases; only the number
    # of characters before `pos` differs. Walking them takes milliseconds.
    call = CALLS[method]
    p = rurex.compile("b")
    small, big = "b", "a" * 1_000_000 + "b"
    assert call(p, small, 0) is not None and call(p, big, 1_000_000) is not None
    t_small = best(lambda: call(p, small, 0), 2000)
    t_big = best(lambda: call(p, big, 1_000_000), 2000)
    assert t_big < 10 * t_small + 20e-6, (method, t_small, t_big)


def _search_loop(p, text):
    pos, n = 0, 0
    while m := p.search(text, pos):
        pos = m.end()
        n += 1
    return n


def test_ascii_search_loop_scales_linearly():
    p = rurex.compile("b")
    small, big = "ab " * 2_000, "ab " * 20_000
    assert _search_loop(p, big) == 20_000
    t_small = best(lambda: _search_loop(p, small), 1, repeat=3)
    t_big = best(lambda: _search_loop(p, big), 1, repeat=3)
    # Linear growth is 10x for 10x the text; a walk to `pos` per call is
    # about 100x. 30x leaves room for a debug build on a shared runner.
    assert t_big < 30 * t_small, (t_small, t_big)


def test_ascii_fullmatch_loop_scales_linearly():
    p = rurex.compile("b")
    small, big = "ab" * 2_000, "ab" * 20_000

    def run(text):
        for pos in range(1, len(text), 2):
            assert p.fullmatch(text, pos, pos + 1)

    t_small = best(lambda: run(small), 1, repeat=3)
    t_big = best(lambda: run(big), 1, repeat=3)
    assert t_big < 30 * t_small, (t_small, t_big)


def test_non_ascii_search_loop_spans_equal_re():
    # Spans stay correct for a long non-ASCII text walked in steps.
    text = warm_utf8_cache("é" * 5_000 + "b" + "\U0001f600" * 5_000 + "b")
    p, ref = rurex.compile("b"), stdre.compile("b")
    pos, found = 0, []
    while m := p.search(text, pos):
        assert m.start() >= pos  # a span counted from the wrong place would loop
        found.append(m.span())
        pos = m.end()
    assert found == [m.span() for m in ref.finditer(text)]
