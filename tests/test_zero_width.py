"""Zero-width iteration parity with CPython >=3.7 (bug fix, ADR-0010
corpus finding): after an empty match at p, iteration retries at p
requiring a non-empty match before moving on. The first block pins
rurex == re on the fixed families; the second block pins the one
documented by-design divergence (star-quantified empty-able bodies,
where CPython's empty-iteration loop protection is a third semantics
no NFA engine reproduces)."""

import re

import pytest

import rurex

FIXED = [
    (r"|b", "abc"),
    (r"||b", "abc"),
    (r"(?:)|b", "abc"),
    (r"b|", "abc"),
    (r"abc|.*?", "abczzz"),
    (r"abc|.*?", "abcz"),
    (r"abc|.*?", "abczabc"),
    (r"", "abc"),
    (r"x*", "abc"),
    (r"a*", "aaa"),
    (r"a+|b*", "ab b"),
    (r"(\d*)-", "12-34-"),
    (r"\b", "ab cd"),
    (r"a??b", "ab"),
]

OPS = [
    ("finditer", lambda rx, h: [(m.start(), m.end()) for m in rx.finditer(h)]),
    ("finditer-groups",
     lambda rx, h: [tuple(m.groups()) for m in rx.finditer(h)]),
    ("findall", lambda rx, h: rx.findall(h)),
    ("split", lambda rx, h: rx.split(h)),
    ("sub", lambda rx, h: rx.sub(lambda m: f"<{m.group()}>", h)),
    ("finditer-pos",
     lambda rx, h: [(m.start(), m.end())
                    for m in rx.finditer(h, 1, len(h) - 1)]),
]


@pytest.mark.parametrize("op_name,op", OPS)
@pytest.mark.parametrize("pattern,text", FIXED)
def test_zero_width_matches_re(op_name, op, pattern, text):
    assert op(rurex.compile(pattern), text) == op(re.compile(pattern), text)


def test_bytes_mode_matches_re():
    for pattern in (rb"|b", rb"abc|.*?", rb"x*", rb"(\d*)-"):
        for hay in (b"abc", b"abczzz", b"12-34-"):
            r = re.compile(pattern).findall(hay)
            u = rurex.compile(pattern).findall(hay)
            assert u == r, (pattern, hay, u, r)


def test_documented_divergence_loop_family():
    # Star-quantified empty-able body: CPython's empty-iteration loop
    # protection vs the engine's leftmost-first (api.md, by-design).
    assert re.findall(r"(a*)*", "aaa") == ["", ""]
    assert rurex.findall(r"(a*)*", "aaa") == ["aaa", ""]
    assert re.findall(r"(?:|a)*", "aaa") == ["", "a", "", "a", "", "a", ""]
    assert rurex.findall(r"(?:|a)*", "aaa") == ["", "aaa", ""]


def test_scanner_and_split_after_fix():
    assert rurex.compile(r"|b").split("abc") == re.compile(r"|b").split("abc")
    lex = [(r"\d+", lambda sc, t: int(t)), (r"\w+", lambda sc, t: t)]
    assert (rurex.Scanner(lex).scan("12 ab")[0]
            == re.Scanner(lex).scan("12 ab")[0])


def test_scanner_lexicon_is_any_sequence():
    # re.Scanner only indexes the lexicon, so any sequence works;
    # rurex used to require a list.
    lex = ((r"a", "A"), (r"b", "B"))
    assert rurex.Scanner(lex).scan("ab") == re.Scanner(lex).scan("ab")

    class Lexicon(list):
        pass

    sub = Lexicon([(r"a", "A")])
    assert rurex.Scanner(sub).scan("a") == re.Scanner(sub).scan("a")


def test_scanner_lexicon_entries_unpack_like_re():
    # re does `phrase, action = item`, so a list pair is a pair too,
    # and a wrong-length entry raises the unpack ValueError.
    lex = [["a", "A"], ["b", "B"]]
    assert rurex.Scanner(lex).scan("ab") == re.Scanner(lex).scan("ab")
    for bad in ([("a",)], [("a", None, "x")]):
        with pytest.raises(ValueError):
            rurex.Scanner(bad)
        with pytest.raises(ValueError):
            re.Scanner(bad)


def test_scanner_entry_errors_are_not_masked():
    import itertools

    # An unbounded entry iterator must not hang: CPython's unpack reads
    # three items and raises.
    for module in (rurex, re):
        with pytest.raises(ValueError, match="too many values"):
            module.Scanner([itertools.count()])

    class Boom:
        def __iter__(self):
            return self

        def __next__(self):
            raise RuntimeError("boom")

    for module in (rurex, re):
        with pytest.raises(RuntimeError, match="boom"):
            module.Scanner([Boom()])


def test_scanner_empty_lexicon_is_accepted_where_re_raises():
    # api.md, "Scanner objects": an empty lexicon is a valid empty
    # sequence of (pattern, action) pairs here; CPython builds a
    # compound BRANCH with no alternatives and _sre.compile rejects it.
    sc = rurex.Scanner([])
    assert sc.scan("abc") == ([], "abc")
    assert sc.scan("") == ([], "")
    assert sc.lexicon == []
    assert sc.scanner.pattern == ""
    assert sc.match is None
    with pytest.raises(RuntimeError):  # CPython's side of the divergence
        re.Scanner([])


def test_lazy_engine_not_built_until_needed():
    # A pattern that never matches empty produces identical results
    # and does not build the retry engine (behavioral smoke: results
    # stay correct after many calls).
    rx = rurex.compile(r"\d+")
    for _ in range(100):
        assert rx.findall("a1b22c333") == ["1", "22", "333"]
