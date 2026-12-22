"""`fullmatch` on a verbose pattern that ends in a comment equals `re`.

`fullmatch` runs on a variant of the pattern that must match the whole
window. Built from the pattern's text, a comment on the last line swallows
whatever follows it, so the variant failed to build and the call fell back
to a search with a span check, which answers with the leftmost-first match
(`a` for `a|ab # c`) and rejects text that `re` accepts. The variant is now
the parsed pattern between `\\A` and `\\z`, so the text never matters.

The stdlib `re` is the oracle, so run this file in its own process from the
CPython conformance harness (`tests/cpython` replaces `re` with rurex for
the rest of the process; `tests/re_guard.py` refuses a replaced `re`).
"""

import pathlib
import re as stdre
import sys

import pytest

import rurex
from support import same_match

sys.path.insert(0, str(pathlib.Path(__file__).parent / "rustregex"))
from corpus import IGNORECASE, load_cases, unescape_haystack  # noqa: E402

COMMENT = " # c"


def _both(pattern, flags=0):
    return rurex.compile(pattern, flags), stdre.compile(pattern, flags)


def _same_over_windows(pattern, flags, text):
    ours, theirs = _both(pattern, flags)
    n = len(text)
    for pos, endpos in [(0, n), (0, sys.maxsize), (1, n), (0, n - 1), (1, n + 3)]:
        same_match(
            ours.fullmatch(text, pos, endpos),
            theirs.fullmatch(text, pos, endpos),
            (pattern, flags, text, pos, endpos),
        )


# (pattern, flags, texts): `re` accepts each, and verbose mode is on at the
# end of the pattern in every one that ends in a comment.
CASES = [
    # the reported case, three ways to turn verbose mode on
    (r"a|ab # c", rurex.X, ["ab", "a", "abc", "", "ab # c"]),
    (r"(?x)a|ab # c", 0, ["ab", "a", "abc", "", "ab # c"]),
    (r"(?ix)A|aB # c", 0, ["ab", "A", "abc"]),
    # a comment with no text, and one right after the last token
    (r"a|ab #", rurex.X, ["ab", "a"]),
    (r"a|ab# c", rurex.X, ["ab", "a"]),
    # the capture groups of the winning branch
    (r"(a)|(ab) # c", rurex.X, ["ab", "a"]),
    (r"(?P<x>a|ab)(?P<y>b?) # c", rurex.X, ["ab", "abb", "a"]),
    # a comment in the middle as well as at the end
    ("a|ab # one\n | abc # two", rurex.X, ["ab", "abc", "a"]),
    # a lazy and an empty alternative
    (r"a*?|b # c", rurex.X, ["", "a", "aa", "b"]),
    (r"(?:|a) # c", rurex.X, ["", "a"]),
    # verbose mode off at the end: the `#` is a literal, as for `re`
    (r"a|ab # c", 0, ["ab", "a", "ab # c"]),
    (r"a|ab # c", rurex.I, ["AB # C", "ab"]),
    # an escaped `#` is not a comment
    (r"a|ab\# c", rurex.X, ["ab#", "ab# c", "a"]),
]


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize("pattern, flags, texts", CASES)
def test_fullmatch_equals_re(pattern, flags, texts, as_bytes):
    for text in texts:
        if as_bytes:
            _same_over_windows(pattern.encode(), flags, text.encode())
        else:
            _same_over_windows(pattern, flags, text)


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
def test_the_reported_case_and_its_module_function(as_bytes):
    pattern, text = (b"a|ab # c", b"ab") if as_bytes else ("a|ab # c", "ab")
    match = rurex.compile(pattern, rurex.X).fullmatch(text)
    assert match is not None and match.span() == (0, 2)
    assert rurex.fullmatch(pattern, text, rurex.X).span() == (0, 2)
    assert rurex.compile(b"(?x)" + pattern if as_bytes else "(?x)" + pattern).fullmatch(
        text
    ).span() == (0, 2)


def test_a_non_verbose_pattern_ending_in_a_hash_keeps_the_hash():
    rx = rurex.compile("a|ab # c")
    assert rx.fullmatch("ab") is None
    assert rx.fullmatch("ab # c").span() == (0, 6)


def test_verbose_mode_switched_off_before_the_end_keeps_the_hash():
    # `re` rejects `(?-x)` outside a scoped group, so there is no oracle:
    # the expected answers are the ones a non-verbose `#` gives.
    rx = rurex.compile("(?x)a|ab(?-x) # c")
    assert rx.fullmatch("ab") is None
    assert rx.fullmatch("ab # c").span() == (0, 6)
    assert rx.fullmatch("a").span() == (0, 1)


def _corpus_inputs(case):
    """The (pattern, haystack) pairs a case supports: bytes for an
    `unescape` case, `str` otherwise, plus `bytes` when both are ASCII."""
    pattern = case.patterns[0]
    if case.unescape:
        yield pattern.encode(), unescape_haystack(case.haystack)
        return
    yield pattern, case.haystack
    if pattern.isascii() and case.haystack.isascii():
        yield pattern.encode(), case.haystack.encode()


def _modes(pattern, comment):
    """`(pattern text, flags)` for the three ways a trailing comment is
    written, and the one way it is not a comment."""
    verbose = rurex.X
    inline = b"(?x)" if isinstance(pattern, bytes) else "(?x)"
    return [
        (pattern + comment, verbose),
        (inline + pattern + comment, 0),
        (pattern + comment, 0),
    ]


def _regs(match):
    return None if match is None else tuple(match.regs)


def _haystacks(case_haystack, theirs):
    """The corpus haystack, and the text each `re` match covers, so
    that a pattern that matches somewhere is also asked about exactly
    that text."""
    seen = [case_haystack]
    for m in theirs.finditer(case_haystack):
        if m.group() not in seen:
            seen.append(m.group())
    return seen


@pytest.mark.filterwarnings("ignore:Possible nested set:FutureWarning")
def test_fullmatch_equals_re_over_the_corpus_with_a_trailing_comment():
    compared = 0
    matched = 0
    skipped = {"compile": 0, "baseline": 0}
    for case in (c for c in load_cases() if not c.multi):
        base = IGNORECASE if case.opt("case-insensitive") else 0
        for pattern, haystack in _corpus_inputs(case):
            comment = COMMENT.encode() if isinstance(pattern, bytes) else COMMENT
            for text, flags in _modes(pattern, comment):
                flags |= base
                try:
                    ours = rurex.compile(text, flags)
                    theirs = stdre.compile(text, flags)
                except (rurex.error, stdre.error, RecursionError, OverflowError):
                    # The compile verdict is the parity layer's business
                    # (`tests/rustregex/vendored_corpus_parity.py`).
                    skipped["compile"] += 1
                    continue
                # Where rurex and `re` already differ on the pattern without
                # the comment, that difference is by design (see
                # `tests/rustregex/EXPECTED.md`), not what this test is about.
                plain = text[: -len(comment)]
                try:
                    plain_ours = rurex.compile(plain, flags)
                    plain_theirs = stdre.compile(plain, flags)
                except (rurex.error, stdre.error, RecursionError, OverflowError):
                    skipped["baseline"] += 1
                    continue
                for hay in _haystacks(haystack, theirs):
                    if _regs(plain_ours.fullmatch(hay)) != _regs(
                        plain_theirs.fullmatch(hay)
                    ):
                        skipped["baseline"] += 1
                        continue
                    compared += 1
                    got, want = ours.fullmatch(hay), theirs.fullmatch(hay)
                    matched += want is not None
                    same_match(got, want, (case.case_id, text, flags, hay))
    assert compared > 3000, (compared, skipped)
    assert matched > 1000, (matched, skipped)


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
def test_fullmatch_works_for_a_pattern_at_the_size_limit(as_bytes):
    """A pattern just under the engine's size limit compiles, and
    `fullmatch` must work on it: the whole-window engine is `\\A` and `\\z`
    larger, but the main engine has already passed the limit for this
    pattern, so the wrap is not held to it again. For the largest N for
    which `a{N}` and a Unicode letter class compile, and the three below
    it, the full text matches and no other text does. Only a Unicode
    class reaches the edge (a bytes pattern needs `(?u:`); the ASCII tails
    tried leave more room under the limit than the wrap needs.
    """
    if as_bytes:
        template, letter, digit = b"a{%d}(?u:\\pL)", b"b", b"1"
    else:
        template, letter, digit = r"a{%d}\pL", "b", "1"
    lo, hi = 1, 400_000
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        try:
            rurex.compile(template % mid)
            lo = mid
        except rurex.error:
            hi = mid
    a = b"a" if as_bytes else "a"
    for n in range(lo - 3, lo + 1):
        rx = rurex.compile(template % n)
        text = a * n + letter
        assert rx.fullmatch(text).span() == (0, n + 1)
        assert rx.fullmatch(text + letter) is None
        assert rx.fullmatch(a * n + digit) is None
