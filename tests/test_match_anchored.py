"""`match`/`prefixmatch` and the scanner's `match`: anchored at the start.

The match is asked of the engine at the window start, so a pattern that
fails there stops instead of scanning on to the next match or to the end
of the text. Two kinds of test: differential parity with stdlib `re`
(`pos`/`endpos` clamping, empty matches, look-behind context before
`pos`, the scanner's cursor), and cost-scaling tests that fail on a scan
whose cost follows the haystack length.
"""

import itertools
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
    r"(?i)B",
    r"é+",
    r"(?s).+?c",
    r"x*|b",
    r"\d+",
]
TEXTS = [
    "",
    "abc",
    "ab\nbab",
    "aaa bb c",
    "héé bé é\U0001f600b",
    "xxbxb",
    "12 ab",
]


def _windows(text):
    n = len(text)
    positions = sorted({0, 1, 2, n // 2, n - 1, n, n + 1, n + 5} - {-1})
    ends = [sys.maxsize, 0, 1, n // 2, n, n + 3]
    # `endpos` below `pos` is documented to yield no match (api.md), where
    # CPython's `match` can report an empty one; tested separately.
    return [(p, e) for p in positions for e in ends if min(e, n) >= min(p, n)]


@pytest.mark.parametrize("method", ["match", "prefixmatch"])
@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize("as_bytes", [False, True])
def test_match_equals_re_over_windows(method, pattern, as_bytes):
    # `re.Pattern.prefixmatch` exists only on Python 3.15+; `match` is the
    # same operation under its historic name, so both rurex names compare
    # to it.
    for text in TEXTS:
        if as_bytes:
            if not text.isascii():
                continue
            text, pat = text.encode(), pattern.encode()
        else:
            pat = pattern
        ours, theirs = rurex.compile(pat), stdre.compile(pat)
        for pos, endpos in _windows(text):
            same_match(
                getattr(ours, method)(text, pos, endpos),
                theirs.match(text, pos, endpos),
                (pattern, text, pos, endpos),
            )
            if endpos == sys.maxsize:  # the default, spelled out
                same_match(
                    getattr(ours, method)(text, pos),
                    theirs.match(text, pos),
                    (pattern, text, pos),
                )


def test_module_level_match_and_prefixmatch():
    for text in TEXTS:
        same_match(rurex.match(r"\w+", text), stdre.match(r"\w+", text), text)
        same_match(rurex.prefixmatch(r"\w+", text), stdre.match(r"\w+", text), text)
    assert rurex.match(r"b", "ab") is None
    assert rurex.prefixmatch(r"a", "ab").span() == (0, 1)


def test_match_sees_text_before_pos():
    # The anchored search starts at pos but assertions still look back.
    assert rurex.compile(r"\bb").match("ab", 1) is None
    assert rurex.compile(r"\Bb").match("ab", 1).span() == (1, 2)
    assert rurex.compile(r"(?m)^b").match("a\nb", 2).span() == (2, 3)
    assert rurex.compile(r"^b").match("ab", 1) is None
    assert rurex.compile(r"\Ab").match("ab", 1) is None
    assert rurex.compile(rb"\bb").match(b"ab", 1) is None


def test_match_endpos_acts_as_the_text_end():
    assert rurex.compile(r"a$").match("ab", 0, 1).span() == (0, 1)
    assert rurex.compile(r"ab").match("abab", 0, 1) is None
    assert rurex.compile(r"a*").match("aaaa", 1, 3).span() == (1, 3)
    assert rurex.compile(r"a").match("a", 1, 0) is None  # endpos < pos
    assert rurex.compile(r"").match("abc", 1, 0) is None


def test_match_is_leftmost_first():
    assert rurex.compile(r"a|ab").match("ab").span() == (0, 1)
    assert rurex.compile(r"a+?").match("aaa").span() == (0, 1)
    assert rurex.compile(r"(a|ab)(c|bcd)?").match("abcd").groups() == ("a", "bcd")


def test_match_on_str_subclass_and_surrogates():
    class S(str):
        pass

    assert rurex.compile(r"b").match(S("ab"), 1).span() == (1, 2)
    for pattern, pos in [(r"\w+", 0), (r".", 1), (r"[^a]", 1), (r"a.b", 0)]:
        same_match(
            rurex.compile(pattern).match("a\ud800b", pos),
            stdre.compile(pattern).match("a\ud800b", pos),
            (pattern, pos),
        )


# --- scanner.match ---------------------------------------------------------

SCANNER_CASES = [
    (r"a", "baa"),
    (r"a", "aba"),
    (r"\w+", "ab cd"),
    (r"\w+", "ab cd ef"),
    (r"a*", "baa"),
    (r"a*", "aab"),
    (r"a*", "aabaa"),
    (r"", "ab"),
    (r"x*|a", "ab"),
    (r"é+", "ééaé"),
    (r"\d", "12a3"),
]
CALLS = [
    ["match"] * 5,
    ["search", "match", "match", "search", "match"],
    ["match", "search", "search", "match", "search"],
    ["search", "search", "search", "match", "match"],
]


@pytest.mark.parametrize("pattern,text", SCANNER_CASES)
@pytest.mark.parametrize("calls", CALLS)
@pytest.mark.parametrize("as_bytes", [False, True])
def test_scanner_cursor_equals_re(pattern, text, calls, as_bytes):
    if as_bytes:
        if not text.isascii():
            pytest.skip("bytes needs ASCII text")
        pattern, text = pattern.encode(), text.encode()
    ours = rurex.compile(pattern).scanner(text)
    theirs = stdre.compile(pattern).scanner(text)
    for i, call in enumerate(calls):
        o, t = getattr(ours, call)(), getattr(theirs, call)()
        same_match(o, t, (pattern, text, calls, i))


def test_scanner_match_with_pos_endpos():
    ours = rurex.compile(r"\w").scanner("abcd", 1, 3)
    theirs = stdre.compile(r"\w").scanner("abcd", 1, 3)
    for _ in range(4):
        o, t = ours.match(), theirs.match()
        same_match(o, t, "window")


# --- cost scaling ----------------------------------------------------------


def _failing_haystacks():
    yield "ascii", rurex.compile(r"a+b"), lambda n: "x" + "a" * n
    yield "bytes", rurex.compile(rb"a+b"), lambda n: b"x" + b"a" * n
    yield (
        "non-ascii (CPython UTF-8 cache warm)",
        rurex.compile(r"a+b"),
        lambda n: warm_utf8_cache("é" + "a" * n),
    )
    yield pytest.param(
        "non-ascii (cold)",
        rurex.compile(r"a+b"),
        lambda n: "é" + "a" * n,
        marks=pytest.mark.xfail(
            strict=True,
            reason="a cold non-ASCII str is transcoded to UTF-8 whole on every "
            "call (ADR-0012), so the call costs O(len) before the engine runs; "
            "a later window-bounded transcode change owns this cost",
        ),
    )


@pytest.mark.parametrize("kind,pattern,make", list(_failing_haystacks()))
@pytest.mark.parametrize("method", ["match", "prefixmatch"])
def test_failed_match_cost_does_not_follow_haystack_length(kind, pattern, make, method):
    small, big = make(9), make(1_000_000)
    call = getattr(pattern, method)
    assert call(small) is None and call(big) is None
    t_small = best(lambda: call(small), 2000)
    t_big = best(lambda: call(big), 100)
    # A full scan of 1M characters takes hundreds of microseconds; the
    # bound leaves room for timer noise on a loaded machine.
    assert t_big < 10 * t_small + 20e-6, (kind, t_small, t_big)


def _lex_pass(tok, text, step):
    pos, n = 0, len(text)
    while pos < n:
        m = tok.match(text, pos)
        pos = m.end() if m and m.end() > pos else pos + step


@pytest.mark.parametrize("make_text", [str, lambda s: s.encode()], ids=["str", "bytes"])
def test_lexer_loop_scales_linearly(make_text):
    # Every position fails (the text has no digit), so a match that scans
    # on to the end of the text makes the loop quadratic.
    tok = rurex.compile(make_text(r"\d+"))
    step = 1
    small, big = make_text("ab -" * 2_000), make_text("ab -" * 20_000)
    t_small = best(lambda: _lex_pass(tok, small, step), 1, repeat=3)
    t_big = best(lambda: _lex_pass(tok, big, step), 1, repeat=3)
    # Linear growth is 10x for 10x the text and a scan to the end of the
    # text per miss is about 100x, so 30x separates them with room for a
    # debug build on a shared CI runner. The ticket's 12x target is a
    # release-build measurement (8.8x ASCII, 9.6x bytes; see the
    # start-anchored-match report).
    assert t_big < 30 * t_small, (t_small, t_big)


def test_lexer_loop_with_tokens_matches_re():
    tok = rurex.compile(r"(?P<num>\d+)|(?P<id>[A-Za-z_]\w*)|(?P<ws>\s+)|(?P<op>[-+*/=()])")
    ref = stdre.compile(tok.pattern)
    text = "let x1 = (42 + y_2) * 7 $ done é\n" * 50

    def run(rx):
        out, pos = [], 0
        while pos < len(text):
            m = rx.match(text, pos)
            if m is None:
                pos += 1
                continue
            out.append((m.lastgroup, m.span()))
            pos = m.end()
        return out

    assert run(tok) == run(ref)
