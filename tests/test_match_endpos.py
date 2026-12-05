"""`Match.endpos` equals what stdlib `re` reports.

With no `endpos` given it is the haystack's length, read from the object
in O(1): the same for every haystack type (including a `str` with a lone
surrogate and bytes-like objects, measured in bytes), no characters
counted, and no UTF-8 cache filled as a side effect. An explicit `endpos`
is reported as given when in range and clamped like `re` otherwise (past
the end is the length, negative is 0, an int beyond `Py_ssize_t` raises
`OverflowError`). The value is fixed when the match is built, so resizing
or releasing a bytes-like haystack afterwards does not change it.
"""

import array
import re as stdre
import sys

import pytest

import rurex
from support import best

TEXTS = [
    "",
    "abc",
    "héllo wörld c",
    "\U0001f600 c \U0001f600",
    "ab\ud800cd",
    "\ud800c",
]


class StrSub(str):
    pass


class LyingLen(str):
    def __len__(self):
        return 0


class BytesSub(bytes):
    pass


def _haystacks():
    for text in TEXTS:
        yield text
        # A subclass holding a lone surrogate cannot be searched at all
        # (a separate, pre-existing `UnicodeEncodeError`).
        if not any("\ud800" <= ch <= "\udfff" for ch in text):
            yield StrSub(text)
    yield LyingLen("abc")


@pytest.mark.parametrize("text", list(_haystacks()), ids=repr)
def test_str_endpos_is_the_string_length(text):
    ours = rurex.compile("c|").search(text)
    theirs = stdre.compile("c|").search(text)
    assert ours.endpos == theirs.endpos
    assert ours.endpos == (len(text) if type(text) is not LyingLen else 3)


def test_lone_surrogate_endpos_regression():
    # The count went through a UTF-8 view that cannot hold a lone
    # surrogate, so it reported 0.
    assert rurex.compile("c").search("ab\ud800cd").endpos == 5
    assert stdre.compile("c").search("ab\ud800cd").endpos == 5


BYTES_HAYSTACKS = [
    b"abcd",
    BytesSub(b"abcd"),
    bytearray(b"abcd"),
    memoryview(b"abcd"),
    memoryview(bytearray(b"abcd"))[1:3],
    array.array("H", [99, 100, 99, 100]),
    memoryview(array.array("H", [99, 100, 99, 100])),
]


@pytest.mark.parametrize("hay", BYTES_HAYSTACKS, ids=lambda h: type(h).__name__)
def test_bytes_endpos_is_the_buffer_length_in_bytes(hay):
    ours = rurex.compile(b"c|").search(hay)
    theirs = stdre.compile(b"c|").search(hay)
    assert ours.endpos == theirs.endpos


@pytest.mark.parametrize(
    "call",
    [
        lambda p, s: p.search(s),
        lambda p, s: p.match(s),
        lambda p, s: p.fullmatch(s),
        lambda p, s: next(p.finditer(s)),
        lambda p, s: p.scanner(s).search(),
        lambda p, s: p.scanner(s).match(),
    ],
    ids=["search", "match", "fullmatch", "finditer", "scanner-search", "scanner-match"],
)
@pytest.mark.parametrize("text", ["abc", "héllo", "a\ud800b"], ids=repr)
def test_every_match_producer_reports_the_length(call, text):
    pattern = ".*"
    assert call(rurex.compile(pattern), text).endpos == len(text)
    assert call(stdre.compile(pattern), text).endpos == len(text)


def test_sub_callback_match_reports_the_length():
    seen = []
    rurex.compile("c").sub(lambda m: seen.append(m.endpos) or "", "ab\ud800cd")
    assert seen == [5]


ENDPOSES = [
    0, 2, 3, 4, 5, 100, 2**31, 2**63 - 1,  # in range, at the end, past it
    -1, -5, -(2**63),  # negative reads as 0
    2**63, 2**64, -(2**63) - 1,  # beyond Py_ssize_t
]
ENDPOS_HAYSTACKS = ["abcd", "héllo", "ab\ud800cd", b"abcd", bytearray(b"abcd"), memoryview(b"abcd")]


def _endpos_or_error(pattern, hay, endpos, method):
    try:
        return getattr(pattern, method)(hay, 0, endpos)
    except Exception as exc:
        return type(exc)


def _reported(result):
    if isinstance(result, type):
        return result
    if hasattr(result, "endpos"):
        return result.endpos
    return next(iter(result)).endpos


@pytest.mark.parametrize("hay", ENDPOS_HAYSTACKS, ids=lambda h: type(h).__name__ + str(len(h)))
@pytest.mark.parametrize("endpos", ENDPOSES)
@pytest.mark.parametrize("method", ["search", "match", "fullmatch", "finditer"])
def test_explicit_endpos_is_clamped_like_re(hay, endpos, method):
    # In range it is reported as given, past the end it is the text
    # length, a negative one is 0, and an int `re` cannot convert to a
    # `Py_ssize_t` raises `OverflowError` in both.
    pattern = b".*" if isinstance(hay, (bytes, bytearray, memoryview)) else ".*"
    ours = _endpos_or_error(rurex.compile(pattern), hay, endpos, method)
    theirs = _endpos_or_error(stdre.compile(pattern), hay, endpos, method)
    assert _reported(ours) == _reported(theirs)


POSES = [
    0, 1, 2, 4, 5, 9, 2**63 - 1,  # in range, at the end, past it
    -1, -5, -(2**63),  # negative reads as 0
    2**63, 2**64, -(2**63) - 1,  # beyond Py_ssize_t
]
WINDOW_ENDPOSES = [None, 0, 1, 3, 100, -1]
WINDOW_PATTERNS = ["", "b+", ".*"]
WINDOW_METHODS = ["search", "match", "fullmatch", "finditer", "findall", "count", "scanner"]


def _window_outcome(pattern, method, hay, pos, endpos):
    """What the call reports (or the exception type), comparable across modules."""
    # `re` does not take `endpos=None`; leaving it out means "no endpos".
    window = (pos,) if endpos is None else (pos, endpos)
    try:
        if method == "count":
            # `count` is a rurex addition; `re` defines it as this length.
            if hasattr(pattern, "count"):
                return pattern.count(hay, *window)
            return len(list(pattern.finditer(hay, *window)))
        if method == "scanner":
            scanner = pattern.scanner(hay, *window)
            return [_seen(scanner.search()), _seen(scanner.match())]
        result = getattr(pattern, method)(hay, *window)
        if method == "findall":
            return result
        if method == "finditer":
            return [_seen(m) for m in result]
        return _seen(result)
    except Exception as exc:
        return type(exc)


def _seen(m):
    return m and (m.pos, m.endpos, m.span())


def _window_is_inverted(hay, pos, endpos):
    if endpos is None or not (-(2**63) <= pos < 2**63):
        return False
    clamp = lambda n: min(max(n, 0), len(hay))  # noqa: E731
    return clamp(endpos) < clamp(pos)


@pytest.mark.parametrize("hay", ENDPOS_HAYSTACKS, ids=lambda h: type(h).__name__ + str(len(h)))
@pytest.mark.parametrize("method", WINDOW_METHODS)
def test_pos_and_endpos_window_matches_re(hay, method):
    # `pos` and `endpos` are both clamped into the text (a negative one
    # reads as 0, an int beyond `Py_ssize_t` raises `OverflowError`);
    # `Match.pos` and `Match.endpos` report the clamped values; an
    # `endpos` below `pos` finds nothing.
    is_bytes = isinstance(hay, (bytes, bytearray, memoryview))
    for source in WINDOW_PATTERNS:
        source = source.encode() if is_bytes else source
        ours, theirs = rurex.compile(source), stdre.compile(source)
        for pos in POSES:
            for endpos in WINDOW_ENDPOSES:
                context = (source, method, pos, endpos)
                if method in ("match", "scanner") and _window_is_inverted(hay, pos, endpos):
                    # The re docs say no match is found when `endpos < pos`.
                    # CPython's `match` breaks that for some patterns (see
                    # `test_inverted_window_match_finds_nothing`); rurex
                    # deliberately finds nothing, so `re` is not the oracle.
                    expected = None if method == "match" else [None, None]
                    assert _window_outcome(ours, method, hay, pos, endpos) == expected, context
                    continue
                assert _window_outcome(ours, method, hay, pos, endpos) == _window_outcome(
                    theirs, method, hay, pos, endpos
                ), context


@pytest.mark.parametrize("pattern", ["", r"\b", "x*"])
def test_inverted_window_match_finds_nothing(pattern):
    # `re` documents that no match is found when `endpos < pos`, but its
    # `match` and scanner `match()` still succeed for some patterns on an
    # empty inverted window (`compile("").match("abcd", 1, 0)` and `\b`
    # match at (1, 1); `x*` does not). That is a CPython quirk, not
    # reproduced: rurex finds nothing for every pattern.
    p = rurex.compile(pattern)
    assert p.match("abcd", 1, 0) is None
    assert p.prefixmatch("abcd", 1, 0) is None
    assert p.scanner("abcd", 1, 0).match() is None


def test_pos_past_the_end_is_the_length():
    # Only an empty-matching pattern can match there, and `Match.pos` is
    # the clamped value.
    assert rurex.compile("").search("abcd", 9).pos == 4
    assert stdre.compile("").search("abcd", 9).pos == 4
    assert rurex.compile("").search("abcd", -5).pos == 0
    assert rurex.compile("c").search("abcd", 2).pos == 2


def test_endpos_past_the_end_is_the_length():
    assert rurex.compile("c").search("abcd", 0, 100).endpos == 4
    assert rurex.compile("c").search("abcd", 0, 3).endpos == 3


def test_bytearray_resized_after_the_match_keeps_the_match_time_endpos():
    for module in (rurex, stdre):
        hay = bytearray(b"abcd")
        m = module.compile(b"c").search(hay)
        hay += b"xx"
        assert m.endpos == 4


def test_released_memoryview_still_reports_its_endpos():
    for module in (rurex, stdre):
        view = memoryview(bytearray(b"abcd"))
        m = module.compile(b"c").search(view)
        view.release()
        assert m.endpos == 4


def test_bytes_sub_callback_match_reports_the_length():
    seen = []
    for hay in (b"abcd", bytearray(b"abcd")):
        rurex.compile(b"c").sub(lambda m: seen.append(m.endpos) or b"", hay)
    assert seen == [4, 4]


@pytest.mark.parametrize("hay", [b"abcabc", bytearray(b"abcabc"), memoryview(b"abcabc")], ids=type)
def test_finditer_and_scanner_over_a_bytes_like_report_the_length(hay):
    p, ref = rurex.compile(b"c"), stdre.compile(b"c")
    assert [m.endpos for m in p.finditer(hay)] == [m.endpos for m in ref.finditer(hay)] == [6, 6]
    scanner = p.scanner(hay)
    assert [scanner.search().endpos, scanner.search().endpos] == [6, 6]
    assert [p.scanner(hay, 0, 4).search().endpos] == [4]


def test_reading_endpos_does_not_fill_the_utf8_cache():
    # `sys.getsizeof` of a compact non-ASCII `str` includes the cached
    # UTF-8 copy once one exists, so a growing size means a cache fill.
    text = "é" * 10_000 + "b"
    m = rurex.compile("b").search(text)
    before = sys.getsizeof(text)
    assert m.endpos == len(text)
    assert sys.getsizeof(text) == before


def _endpos_per_match(p, text):
    return [m.endpos for m in p.finditer(text)]


def test_endpos_per_finditer_match_scales_linearly():
    # Counting the characters per match is quadratic: about 100x for
    # 10x the matches. Linear growth is 10x; 30x leaves room for a debug
    # build on a shared runner.
    p = rurex.compile("b")
    small, big = "ab" * 2_000, "ab" * 20_000
    assert len(_endpos_per_match(p, big)) == 20_000
    t_small = best(lambda: _endpos_per_match(p, small), 1, repeat=3)
    t_big = best(lambda: _endpos_per_match(p, big), 1, repeat=3)
    assert t_big < 30 * t_small, (t_small, t_big)
