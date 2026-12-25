"""Tests for the matching API: Match objects, search/prefixmatch/
fullmatch, findall/finditer, split, sub/subn — differentially compared
against the stdlib re where semantics are shared."""

import copy
import inspect
import pickle
import pydoc
import re as stdre
import subprocess
import sys

import pytest

import rurex


# --- search / prefixmatch / fullmatch / is_match -------------------------

def test_is_match():
    assert rurex.compile(r"\d+").is_match("abc123") is True
    assert rurex.compile(r"\d+").is_match("abcdef") is False


def test_search_match_re():
    for pattern, text in [
        (r"\w+", "hello world"),
        (r"(?P<a>\d+)-(\d+)", "x 12-34 y"),
        (r"a*", "baac"),
        (r"[a-z]+", "ABC def GHI"),
        (r"é+", "caféé"),
    ]:
        ours = rurex.compile(pattern).search(text)
        theirs = stdre.compile(pattern).search(text)
        assert (ours is None) == (theirs is None)
        assert ours.span() == theirs.span()
        assert ours.group() == theirs.group()


def test_prefixmatch_and_match_equivalence():
    for pattern, text in [
        (r"\d+", "123abc"),
        (r"\d+", "abc123"),
        (r"a|ab", "ab"),
        (r"ab|a", "a"),
        (r"^b", "ab"),
    ]:
        ours = rurex.compile(pattern).prefixmatch(text)
        theirs = stdre.compile(pattern).match(text)
        assert (ours is None) == (theirs is None)
        if theirs:
            assert ours.span() == theirs.span()


def test_fullmatch():
    assert rurex.compile(r"\d+").fullmatch("123").span() == (0, 3)
    assert rurex.compile(r"\d+").fullmatch("12a") is None
    # leftmost-first would give 'a'; the anchored variant finds 'aa'.
    assert rurex.compile("a|aa").fullmatch("aa").group() == "aa"
    assert stdre.compile("a|aa").fullmatch("aa").group() == "aa"


def test_pos_endpos_semantics():
    # ^ anchors at the real start (verified CPython behavior), so this
    # finds nothing exactly like re.search(r'^b', 'ab', 1).
    assert rurex.compile(r"^b").search("ab", 1) is None
    assert rurex.compile(r"b").search("ab", 1).span() == (1, 2)
    assert stdre.compile(r"^b").search("ab", 1) is None
    # endpos truncates the window.
    assert rurex.compile(r"\w+").search("abc def", 0, 3).span() == (0, 3)
    assert rurex.compile(r"\w+").search("abc def", 4).span() == (4, 7)
    # endpos = 0 is an empty window, not a missing one (the bounds walk
    # is skipped when neither index is beyond 0).
    assert rurex.compile(r"\w+").search("abc def", 0, 0) is None
    assert stdre.compile(r"\w+").search("abc def", 0, 0) is None
    assert list(rurex.compile(r"\w+").finditer("abc def", 0, 0)) == []
    assert list(stdre.compile(r"\w+").finditer("abc def", 0, 0)) == []
    assert rurex.compile(r"\w+").findall("abc def", 0, 0) == []
    assert rurex.compile(r"").search("abc", 0, 0).span() == (0, 0)
    assert stdre.compile(r"").search("abc", 0, 0).span() == (0, 0)
    # pos beyond the text: empty matches still found at the end (re).
    assert rurex.compile(r"").search("ab", 5).span() == (2, 2)
    # prefixmatch with pos anchors at pos.
    assert rurex.compile(r"b").prefixmatch("ab", 1).span() == (1, 2)
    assert rurex.compile(r"a").prefixmatch("ab", 1) is None


def test_zero_width_at_a_window_end_inside_multibyte_text():
    # A zero-width match at the last position of a window that ends in
    # the middle of multi-byte text: the iterate advance steps to the next
    # character of the whole string, which lies past the window. That used
    # to hand the engine a start past the haystack and panic.
    hay = "héllo wörld 造字"
    for pat in ("", r"\b", r"a*"):
        rx, srx = rurex.compile(pat), stdre.compile(pat)
        for end in range(0, len(hay) + 1):
            assert len(list(rx.finditer(hay, 0, end))) == len(
                list(srx.finditer(hay, 0, end))
            ), (pat, end)
            assert len(rx.findall(hay, 0, end)) == len(
                srx.findall(hay, 0, end)
            ), (pat, end)
    # And the whole-string case still terminates (no window edge).
    assert rurex.compile("").split(hay) == stdre.compile("").split(hay)


def test_match_pos_endpos_attributes():
    rx = rurex.compile(r"\w+")
    m = rx.search("abc def", 4)
    assert m.pos == 4
    assert m.endpos == 7
    m2 = rx.search("abc def", 0, 3)
    assert (m2.pos, m2.endpos) == (0, 3)


def test_endpos_default_counts_characters():
    # endpos=None reports the character length (not bytes).
    text = "héllo wörld 造字"
    m = rurex.compile(r"wö").search(text)
    assert m.endpos == len(text)
    assert m.span() == (6, 8)
    # The value is stable across reads.
    assert m.endpos == len(text)


# --- Match objects --------------------------------------------------------

def test_match_group_access():
    m = rurex.compile(r"(?P<year>\d{4})-(\d{2})").search("on 2024-10-07")
    assert m.group() == "2024-10"
    assert m.group(0) == "2024-10"
    assert m.group(1) == "2024"
    assert m.group("year") == "2024"
    assert m.group(1, 2) == ("2024", "10")
    assert m[0] == "2024-10"
    assert m["year"] == "2024"
    assert m.groups() == ("2024", "10")
    assert m.groupdict() == {"year": "2024"}
    assert m.start() == 3 and m.end() == 10
    assert m.span() == (3, 10)
    assert m.span(1) == (3, 7)
    assert m.start(2) == 8 and m.end(2) == 10
    assert m.re.pattern == r"(?P<year>\d{4})-(\d{2})"
    assert m.string == "on 2024-10-07"


def test_match_unmatched_groups():
    m = rurex.compile(r"(a)(b)?").search("a")
    assert m.group(2) is None
    assert m.groups() == ("a", None)
    assert m.groups(default="-") == ("a", "-")
    assert m.span(2) == (-1, -1)
    assert m.start(2) == m.end(2) == -1


def test_start_end_span_omitted_is_group_0_but_none_is_index_error():
    # re's signature is start(group=0): an omitted argument is group 0,
    # an explicit None is an invalid group.
    m = rurex.compile(r"(a)").search("a")
    ref = stdre.compile(r"(a)").search("a")
    for meth in ("start", "end", "span"):
        assert getattr(m, meth)() == getattr(ref, meth)()
        with pytest.raises(IndexError, match="no such group"):
            getattr(m, meth)(None)
    assert m.start(1) == 0 and m.span(1) == (0, 1)
    # Positional-only, like re: group= is not a keyword argument.
    for meth in ("start", "end", "span"):
        with pytest.raises(TypeError):
            getattr(m, meth)(group=1)
    # The same getter serves a bytes match.
    mb = rurex.compile(rb"(a)").search(b"a")
    assert mb.start() == 0 and mb.span() == (0, 1)
    with pytest.raises(IndexError, match="no such group"):
        mb.end(None)


def test_unhashable_group_argument_raises_type_error_like_re():
    # With named groups re resolves a non-int group in `groupindex` (a
    # dict), so an unhashable argument leaks its TypeError; a hashable
    # unknown one is IndexError.
    m = rurex.match("(?P<w>a)", "a")
    ref = stdre.match("(?P<w>a)", "a")
    for bad in ({}, [], bytearray(b"w")):
        for call in (
            lambda o: o.group(bad),
            lambda o: o.start(bad),
            lambda o: o.end(bad),
            lambda o: o.span(bad),
            lambda o: o[bad],
        ):
            with pytest.raises(TypeError) as ours:
                call(m)
            with pytest.raises(TypeError) as theirs:
                call(ref)
            assert str(ours.value) == str(theirs.value)
    # A hashable unknown argument stays IndexError, as in re.
    with pytest.raises(IndexError, match="no such group"):
        m.group(b"w")
    with pytest.raises(IndexError, match="no such group"):
        ref.group(b"w")
    # Without named groups re never hashes the argument.
    plain, plain_ref = rurex.match("(a)", "a"), stdre.match("(a)", "a")
    for bad in ({}, []):
        with pytest.raises(IndexError, match="no such group"):
            plain.group(bad)
        with pytest.raises(IndexError, match="no such group"):
            plain_ref.group(bad)


class Index:
    """An object that `operator.index` accepts, and that is not an `int`."""

    def __init__(self, value):
        self.value = value

    def __index__(self):
        return self.value

    def __repr__(self):
        return f"Index({self.value})"


def outcome(call):
    """What a call returned, or the type and message of what it raised."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - compared by the caller
        return type(exc), str(exc)


OFFSET_METHODS = ("start", "end", "span")
# The argument tuples of one call: first those that name a group, then those
# that raise.
GROUP_ARGUMENTS = [
    (), (0,), (1,), (2,), (True,), (False,), (Index(1),), (Index(2),), ("w",),
    (3,), (-1,), (2**70,), (-(2**70),), (Index(3),), (Index(-1),), (Index(2**70),),
    (None,), (1.0,), ("no",), ("\udc80",), (b"w",), ([],),
]


@pytest.mark.parametrize("args", GROUP_ARGUMENTS, ids=ascii)
@pytest.mark.parametrize("bytes_mode", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize("name", OFFSET_METHODS)
def test_offset_methods_take_the_groups_re_takes(name, bytes_mode, args):
    # Group 2 does not participate: its offsets are -1.
    pattern, text = (rb"(?P<w>e)(b)?", b"ae") if bytes_mode else (r"(?P<w>é)(b)?", "aé")
    ours, theirs = rurex.compile(pattern).search(text), stdre.compile(pattern).search(text)
    expected = outcome(lambda: getattr(theirs, name)(*args))
    assert outcome(lambda: getattr(ours, name)(*args)) == expected
    assert outcome(lambda: getattr(rurex.Match, name)(ours, *args)) == expected


@pytest.mark.parametrize("name", OFFSET_METHODS)
def test_offset_methods_refuse_other_argument_shapes(name):
    m = rurex.compile(r"(a)(b)?").search("a")
    method, unbound = getattr(m, name), getattr(rurex.Match, name)
    whole = method()
    too_many = f"Match.{name}() takes from 0 to 1 positional arguments but %d were given"
    keyword = f"Match.{name}() got some positional-only arguments passed as keyword arguments: 'group'"
    unexpected = f"Match.{name}() got an unexpected keyword argument 'x'"
    for call, message in [
        (lambda: method(1, 2), too_many % 2),
        (lambda: method(1, 2, 3), too_many % 3),
        (lambda: unbound(m, 1, 2), too_many % 2),
        (lambda: method(group=0), keyword),
        (lambda: method(1, group=0), keyword),
        (lambda: unbound(m, group=0), keyword),
        (lambda: method(x=0), unexpected),
        (lambda: method(1, x=0), unexpected),
    ]:
        assert outcome(call) == (TypeError, message)
    # An empty keyword dict is no argument at all.
    assert method(**{}) == whole


@pytest.mark.parametrize("name", OFFSET_METHODS)
def test_offset_methods_refuse_a_receiver_that_is_not_a_match(name):
    ours, theirs = getattr(rurex.Match, name), getattr(stdre.Match, name)
    foreign = stdre.match("a", "a")
    for args in [(), (5,), (5, 0), ("a",), (rurex.Match,)]:
        error, message = outcome(lambda: theirs(*args))
        assert outcome(lambda: ours(*args)) == (error, message.replace("re.Match", "rurex.Match"))
    assert outcome(lambda: ours(foreign))[0] is TypeError
    assert outcome(lambda: ours.__get__(foreign))[0] is TypeError


@pytest.mark.parametrize(
    ("name", "doc"),
    [
        ("start", "Start offset of a group (-1 if it did not participate)."),
        ("end", "End offset of a group (-1 if it did not participate)."),
        ("span", "(start, end) offsets of a group ((-1, -1) if it did not\nparticipate)."),
    ],
)
def test_offset_methods_describe_themselves(name, doc):
    m = rurex.search("a", "a")
    bound, unbound = getattr(m, name), getattr(rurex.Match, name)
    reference = getattr(stdre.Match, name)
    for method in (bound, unbound):
        assert method.__name__ == name
        assert method.__qualname__ == f"Match.{name}"
        assert method.__doc__ == doc
        assert method.__text_signature__ == "(group=0, /)"
        assert str(inspect.signature(method)) == "(group=0, /)"
    assert type(unbound) is type(reference)
    assert type(bound) is type(getattr(stdre.match("a", "a"), name))
    assert unbound.__objclass__ is rurex.Match
    assert bound.__self__ is m
    assert repr(unbound) == repr(reference).replace("re.Match", "rurex.Match")
    assert unbound is rurex.Match.__dict__[name]
    rendered = pydoc.render_doc(unbound, renderer=pydoc.plaintext)
    assert f"{name}(group=0, /)" in rendered
    assert doc.splitlines()[0] in rendered


REIMPORT = """
import sys
import rurex

match_type = rurex.Match
original = match_type.__dict__["end"]
{change}
for name in [name for name in sys.modules if name.partition(".")[0] == "rurex"]:
    del sys.modules[name]
import rurex

assert rurex.Match is match_type
m = rurex.search("(é)(b)?", "aé")
assert (m.start(), m.start(1), m.start(2)) == (1, 1, -1)
assert (original(m), original(m, 1), original(m, 2)) == (2, 2, -1)
{check}
"""


@pytest.mark.parametrize(
    ("change", "check"),
    [
        ("", "assert (m.end(), m.end(1)) == (2, 2)"),
        ("match_type.end = lambda self: 'patched'", "assert m.end() == 'patched'"),
        ("del match_type.end", "assert not hasattr(m, 'end')"),
    ],
    ids=["unchanged", "patched", "deleted"],
)
def test_a_second_import_leaves_the_match_type_as_it_is(change, check):
    # The type outlives the module, so the module's initialization runs again
    # on a type that a caller may have changed. In a subprocess, because the
    # change is process-wide.
    script = REIMPORT.format(change=change, check=check)
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_regs_is_a_tuple_of_pairs_like_re():
    # re.Match.regs is a tuple of (start, end) pairs, group 0 first,
    # (-1, -1) for a group that did not participate; it is hashable and
    # compares equal to re's.
    m = rurex.compile(r"(a)(b)?").search("a")
    assert m.regs == ((0, 1), (0, 1), (-1, -1))
    assert m.regs == stdre.compile(r"(a)(b)?").search("a").regs
    assert isinstance(m.regs, tuple)
    assert all(isinstance(pair, tuple) for pair in m.regs)
    assert hash(m.regs) == hash(((0, 1), (0, 1), (-1, -1)))
    # The same getter serves a bytes match.
    mb = rurex.compile(rb"(a)(b)?").search(b"a")
    assert mb.regs == ((0, 1), (0, 1), (-1, -1))
    assert mb.regs == stdre.compile(rb"(a)(b)?").search(b"a").regs


def test_match_lastindex_lastgroup():
    assert rurex.compile(r"(a)((b)?c)").prefixmatch("abc").lastindex == 2
    assert rurex.compile(r"(?:(a)|(b))").prefixmatch("b").lastindex == 2
    assert rurex.compile(r"(b)(a)?").prefixmatch("b").lastindex == 1
    m = rurex.compile(r"(?P<x>a)(b)").prefixmatch("ab")
    assert m.lastindex == 2
    assert m.lastgroup is None
    m = rurex.compile(r"(a)(?P<x>b)").prefixmatch("ab")
    assert m.lastindex == 2 and m.lastgroup == "x"


@pytest.mark.parametrize("method", ["search", "match", "fullmatch"])
@pytest.mark.parametrize(
    "pattern, text, args",
    [
        (r"\w+", "h\u00e9llo w\u00f6rld", ()),
        (r"\w+", "h\u00e9llo w\u00f6rld", (6,)),
        (r"\w+", "h\u00e9llo w\u00f6rld", (6, 9)),
        (rb"\w+", b"hello world", ()),
        (rb"\w+", b"hello world", (6,)),
        (rb"\w+", b"hello world", (6, 9)),
    ],
)
def test_a_match_without_groups_reports_the_whole_match_only(method, pattern, text, args):
    ours = getattr(rurex.compile(pattern), method)(text, *args)
    theirs = getattr(stdre.compile(pattern), method)(text, *args)
    assert (ours is None) == (theirs is None)
    if theirs is None:
        return
    assert ours.span() == theirs.span()
    assert ours.regs == theirs.regs
    assert ours.group() == theirs.group()
    assert ours.groups() == theirs.groups() == ()
    assert ours.groupdict() == theirs.groupdict() == {}
    assert ours.lastindex is None and ours.lastgroup is None
    assert (ours.pos, ours.endpos) == (theirs.pos, theirs.endpos)


def test_match_errors():
    m = rurex.compile(r"(a)").search("a")
    with pytest.raises(IndexError, match="no such group"):
        m.group(5)
    with pytest.raises(IndexError, match="no such group"):
        m["zz"]


def test_match_repr():
    m = rurex.compile(r"a+").search("caaaf")
    assert repr(m) == "<rurex.Match object; span=(1, 4), match='aaa'>"
    assert repr(rurex.compile("").search("")) == "<rurex.Match object; span=(0, 0), match=''>"


def test_unicode_offsets_match_re():
    text = "héllo wörld 造字"
    for pattern in [r"\w+", r"\S+", r"[a-zé]+", r".+?o"]:
        ours = rurex.compile(pattern).search(text)
        theirs = stdre.compile(pattern).search(text)
        assert ours.span() == theirs.span()
        assert ours.group() == theirs.group()


def test_expand():
    m = rurex.compile(r"(?P<x>\w+) (\w+)").search("hello world")
    assert m.expand(r"\2 \1") == "world hello"
    assert m.expand(r"\g<x>!") == "hello!"
    assert m.expand(r"\g<0>!") == "hello world!"
    assert m.expand("no refs\n\t\\") == "no refs\n\t\\"
    assert m.expand(r"\141") == "a"  # octal escape


# --- findall / finditer ---------------------------------------------------

def test_findall_match_re():
    cases = [
        (r"\d+", "a1b22c333"),
        (r"(\d)(\w)?", "1x 2"),
        (r"(a)(b)?", "a ab"),
        (r"a*", "baac"),
        (r"\b", "a b c"),
    ]
    for pattern, text in cases:
        assert rurex.compile(pattern).findall(text) == stdre.compile(pattern).findall(text)


def test_finditer_zero_width_match_re():
    ours = [m.span() for m in rurex.compile(r"a*").finditer("baac")]
    assert ours == [(0, 0), (1, 3), (3, 3), (4, 4)]
    assert ours == [m.span() for m in stdre.compile(r"a*").finditer("baac")]


def test_finditer_lazy():
    it = rurex.compile(r"\d+").finditer("a1b22c333")
    assert next(it).span() == (1, 2)
    assert next(it).span() == (3, 5)
    assert [m.span() for m in it] == [(6, 9)]
    with pytest.raises(StopIteration):
        next(it)


def test_finditer_match_objects_carry_string():
    it = rurex.compile(r"\w+").finditer("one two")
    m = next(it)
    assert m.string == "one two"
    assert m.re.pattern == r"\w+"


def test_finditer_pos_endpos():
    spans = [m.span() for m in rurex.compile(r"\w+").finditer("abc def", 4)]
    assert spans == [(4, 7)]


# --- split ----------------------------------------------------------------

def test_split_match_re():
    cases = [
        (r"[\s,]+", "a b,  c,,d", 0),
        (r"x*", "abc", 0),
        (r"(\d)", "a1b2c", 0),
        (r"(a)(b)?", "a ab", 0),
        (r",", "a,b,c,d", 2),
        (r"\b", "a b c", 0),
    ]
    for pattern, text, maxsplit in cases:
        assert rurex.compile(pattern).split(text, maxsplit) == stdre.compile(pattern).split(text, maxsplit)


# --- sub / subn -----------------------------------------------------------

def test_sub_match_re():
    cases = [
        (r"(\w+) (\w+)", r"\2 \1", "hello world"),
        (r"a*", "-", "baac"),
        (r"\d+", "N", "a1b22c333"),
        (r"x", r"\g<0>\g<0>", "oxo"),
        (r"(a)|(b)", r"[\1]", "ab"),
    ]
    for pattern, repl, text in cases:
        assert rurex.compile(pattern).sub(repl, text) == stdre.compile(pattern).sub(repl, text)


def test_sub_count_and_subn():
    rx = rurex.compile(r"a")
    assert rx.sub("b", "banana", 2) == "bbnbna"
    assert rx.subn("b", "banana") == ("bbnbnb", 3)
    assert rx.subn("b", "banana", 2) == ("bbnbna", 2)


def test_negative_maxsplit_and_count_do_nothing_like_re():
    # re reads a negative maxsplit/count as "no work", while 0 is
    # unlimited, for the module forms and the Pattern methods.
    for module in (rurex, stdre):
        assert module.split("b", "bab", maxsplit=-1) == ["bab"]
        assert module.split(b"b", b"bab", maxsplit=-1) == [b"bab"]
        assert module.sub("b", "-", "bab", count=-1) == "bab"
        assert module.subn(b"b", b"-", b"bab", count=-1) == (b"bab", 0)
        p = module.compile("b")
        assert p.split("bab", -1) == ["bab"]
        assert p.sub("-", "bab", -1) == "bab"
        assert p.subn("-", "bab", -1) == ("bab", 0)
        # 0 stays unlimited.
        assert p.split("bab", 0) == ["", "a", ""]
        assert p.sub("-", "bab", 0) == "-a-"


def test_sub_callable():
    rx = rurex.compile(r"\d+")
    assert rx.sub(lambda m: str(len(m[0])), "a123b7c") == "a3b1c"
    assert rx.subn(lambda m: m[0] * 2, "12 34") == ("1212 3434", 2)
    with pytest.raises(TypeError, match="expected str instance"):
        rx.sub(lambda m: 5, "a1")


def test_sub_callable_returning_none_drops_the_piece_like_re():
    # re joins the returned pieces, so None contributes nothing.
    for pattern, repl, text in [
        (r"(a)", lambda m: None, "a"),
        (r"a", lambda m: "X" if m.start() == 0 else None, "aa"),
        (rb"(a)", lambda m: None, b"a"),
        (rb"a", lambda m: b"Y" if m.start() else None, b"aa"),
    ]:
        assert rurex.sub(pattern, repl, text) == stdre.sub(pattern, repl, text)
        assert rurex.subn(pattern, repl, text) == stdre.subn(pattern, repl, text)


def test_sub_template_errors_match_re():
    with pytest.raises(rurex.error, match=r"bad escape \\q at position 0"):
        rurex.compile("x").sub(r"\q", "abc")  # eager, even with no match
    with pytest.raises(rurex.error, match="invalid group reference 1 at position 1"):
        rurex.compile("x").sub(r"\1", "x")
    # \g<N> is positioned at the first character inside '<', like re.
    with pytest.raises(rurex.error, match="invalid group reference 9 at position 3"):
        rurex.compile("(a)").sub(r"\g<9>", "a")
    with pytest.raises(rurex.error, match="invalid group reference 9 at position 4"):
        rurex.compile("(a)").sub(r"x\g<9>", "a")
    with pytest.raises(IndexError, match="unknown group name"):
        rurex.compile("(a)").sub(r"\g<z>", "a")
    with pytest.raises(rurex.error, match="missing >, unterminated name"):
        rurex.compile("(a)").sub(r"\g<1", "a")
    # An empty name is "missing group name", with or without '>'.
    for tpl in (rb"\g<", rb"\g<>"):
        with pytest.raises(rurex.error, match="missing group name at position 3"):
            rurex.match(rb"(a)", b"a").expand(tpl)
        with pytest.raises(stdre.error, match="missing group name at position 3"):
            stdre.match(rb"(a)", b"a").expand(tpl)


# --- Regex conveniences ---------------------------------------------------

def test_repr_and_flags_display():
    assert repr(rurex.compile("a+")) == "rurex.compile('a+')"
    assert repr(rurex.compile("a+", rurex.I)) == "rurex.compile('a+', rurex.IGNORECASE)"
    assert repr(rurex.compile("a+", rurex.I | rurex.M)) == (
        "rurex.compile('a+', rurex.IGNORECASE|rurex.MULTILINE)"
    )


def test_pickle_roundtrip():
    rx = rurex.compile(r"(?P<x>\d+)", rurex.I | rurex.X)
    clone = pickle.loads(pickle.dumps(rx))
    assert clone.pattern == rx.pattern
    assert clone.flags == rx.flags
    assert clone.search("X42").span() == (1, 3)


def test_copy():
    rx = rurex.compile("a+")
    assert copy.copy(rx).pattern == rx.pattern
    assert copy.deepcopy(rx).pattern == rx.pattern


# --- bytes mode -----------------------------------------------------------

def test_bytes_mode_match_re():
    for pattern, text in [
        (rb"\w+", b"foo bar"),
        (rb"(\w+)-(\w+)", b"foo-bar"),
        (rb"a*", b"baac"),
    ]:
        ours = rurex.compile(pattern).search(text)
        theirs = stdre.compile(pattern).search(text)
        assert ours.span() == theirs.span()
        assert ours.group() == theirs.group()
    assert rurex.compile(rb"\w+").findall(b"caf\xc3\xa9") == [b"caf"]
    # (?u:...) opts into UTF-8-aware matching (engine superset).
    assert rurex.compile(rb"(?u:\w+)").search(b"caf\xc3\xa9").group() == b"caf\xc3\xa9"
    assert rurex.compile(rb"\d+").sub(rb"[\0]", b"a1b") == b"a[\x00]b"
    assert rurex.compile(rb",").split(b"a,b,c") == [b"a", b"b", b"c"]


def test_mode_mismatch_type_errors():
    with pytest.raises(TypeError, match="cannot use a bytes pattern on a string-like object"):
        rurex.compile(rb"a").search("a")
    with pytest.raises(TypeError, match="cannot use a string pattern on a bytes-like object"):
        rurex.compile("a").search(b"a")


def test_match_bytes_repr_and_expand():
    m = rurex.compile(rb"(a)(b)").search(b"ab")
    assert repr(m) == "<rurex.Match object; span=(0, 2), match=b'ab'>"
    assert m.expand(rb"\2\1") == b"ba"
    with pytest.raises(TypeError):
        m.expand(r"\1")
    # A bytes-like template is read through its buffer, as `re` and
    # `sub` do.
    ref = stdre.compile(rb"(a)(b)").search(b"ab")
    for template in (bytearray(rb"<\2\1>"), memoryview(rb"<\2\1>")):
        assert m.expand(template) == ref.expand(template)


def test_match_not_picklable_like_re():
    import pickle

    m = rurex.compile(r"a").search("a")
    with pytest.raises(TypeError):
        pickle.dumps(m)
    with pytest.raises(TypeError):
        pickle.dumps(stdre.compile(r"a").search("a"))


def test_finditer_is_own_iterator():
    it = rurex.compile(r"\d").finditer("12")
    assert iter(it) is it


def test_expand_keeps_a_lone_surrogate_in_a_group_or_template():
    # Both the captured text and the template may hold a lone surrogate;
    # re joins the pieces, so the surrogate survives.
    cases = [
        ("(.*)", "\ud800", r"\1"),
        ("(.*)", "\ud800", "x\\1y"),
        ("(.*)", "\ud800", r"\g<0>"),
        ("(.*)", "a\ud800b", r"<\1>"),
        ("(.*)", "\ud800\udfff", r"\1"),
        ("(.)", "\ud800", r"\1\1"),
        ("(.*)", "a", "x\ud800"),
    ]
    for pat, hay, tpl in cases:
        got = rurex.match(pat, hay).expand(tpl)
        assert got == stdre.match(pat, hay).expand(tpl), (pat, hay, tpl)
        assert "\ufffd" not in got
    # Adjacent high and low surrogates stay two code points.
    got = rurex.match("(.*)", "\ud800\udfff").expand(r"\1")
    assert got == "\ud800\udfff" and len(got) == 2
    # A template error after a surrogate reports the character position,
    # as re does (a surrogate is one character, not three bytes).
    for tpl in ("\ud800\\g<9>", "a\ud800b\\q", "\ud800\udfff\\g<9>"):
        with pytest.raises(rurex.error) as ours:
            rurex.match("(a)", "a").expand(tpl)
        with pytest.raises(stdre.error) as theirs:
            stdre.match("(a)", "a").expand(tpl)
        assert str(ours.value) == str(theirs.value), tpl
        assert (ours.value.pos, ours.value.pattern) == (
            theirs.value.pos,
            theirs.value.pattern,
        ), tpl


@pytest.mark.parametrize("pattern", ["\\w+", b"\\w+"], ids=["str", "bytes"])
def test_match_releases_its_pattern_and_string(pattern):
    # A Match owns one reference to its pattern and one to the searched
    # string; freeing it must return both. The string is built at run
    # time: a compile-time constant can be immortal, with a fixed count.
    string = "a" * int("40")
    if isinstance(pattern, bytes):
        string = string.encode()
    pattern = rurex.compile(pattern)
    before = (sys.getrefcount(pattern), sys.getrefcount(string))
    matches = [pattern.search(string) for _ in range(3)]
    assert sys.getrefcount(pattern) == before[0] + 3
    assert sys.getrefcount(string) == before[1] + 3
    del matches
    assert (sys.getrefcount(pattern), sys.getrefcount(string)) == before
