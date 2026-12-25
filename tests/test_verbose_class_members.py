"""Whitespace and `#` inside a class are members under `VERBOSE`, as in `re`.

`re` ignores whitespace and `#` comments only outside a character class.
The engine ignores them inside a class too, so `[a ]` lost its space and
`[a#]` was an unterminated class. rurex spells each such member as an escape
before the engine reads the pattern. The stdlib `re` is the oracle, so run
this file in its own process from the CPython conformance harness
(`tests/cpython` replaces `re` with rurex for the rest of the process;
`tests/re_guard.py` refuses a replaced `re`).
"""

import itertools
import re as stdre
import sys
import warnings

import pytest

import rurex

X = stdre.VERBOSE
A = stdre.ASCII
I = stdre.IGNORECASE  # noqa: E741

# Every character the engine's parser skips under VERBOSE, besides `#`
# (`char::is_whitespace`), and the characters `re` skips (" \t\n\r\v\f").
RE_SPACE = [" ", "\t", "\n", "\r", "\x0b", "\x0c"]
UNICODE_SPACE = ["\x85", "\xa0", "\u1680", "\u2000", "\u2003", "\u200a"]
UNICODE_SPACE += ["\u2028", "\u2029", "\u202f", "\u205f", "\u3000"]

HAYSTACKS = RE_SPACE + UNICODE_SPACE
HAYSTACKS += ["#", "-", "^", "]", "[", "\\", "a", "A", "b", "z", "\xe9", "\xc9"]
HAYSTACKS += ["\x1c", "\x1f", "\x00", "ab", " a", ""]
JOINED = "".join(HAYSTACKS)


def compiled(module, pattern, flags):
    """The compiled pattern, or `None` when `module` rejects it."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            return module.compile(pattern, flags)
        except module.error:
            return None


def error_of(module, pattern, flags):
    with pytest.raises(module.error) as caught:
        module.compile(pattern, flags)
    err = caught.value
    return err.msg, err.pos, err.lineno, err.colno


def agree(pattern, flags, haystacks=HAYSTACKS, joined=JOINED):
    """rurex gives `re`'s verdict, matches, spans and flags for `pattern`.

    Returns whether the pattern compiled, so that a caller can count.
    """
    want = compiled(stdre, pattern, flags)
    got = compiled(rurex, pattern, flags)
    assert (got is None) == (want is None), (pattern, flags)
    if want is None:
        return False
    for hay in haystacks:
        assert (got.fullmatch(hay) is None) == (want.fullmatch(hay) is None), (
            pattern,
            flags,
            hay,
        )
    assert [m.span() for m in got.finditer(joined)] == [
        m.span() for m in want.finditer(joined)
    ], (pattern, flags)
    assert got.pattern == pattern
    assert got.flags == want.flags
    assert got.groups == want.groups
    return True


# The rows of the report: (pattern, flags, haystack, whether `re` matches).
TABLE = [
    ("[a ]", X, " ", True),
    ("[a#]", X, "#", True),
    ("[a #b]", X, "b", True),
    ("[a #b]", X, "#", True),
    ("[a #b]", X, " ", True),
    ("[a #b]", X, "a", True),
    ("[\xe9 ]", X, " ", True),
    ("[\xe9 ]", A | X, " ", True),
    ("[\xe9 ]", A | X, "\xe9", True),
    ("[^a ]", A | X, " ", False),
    ("[^a ]", A | X, "b", True),
    ("[^a ]", X, " ", False),
]


@pytest.mark.parametrize(("pattern", "flags", "hay", "matches"), TABLE)
def test_table_row(pattern, flags, hay, matches):
    assert (stdre.fullmatch(pattern, hay, flags) is not None) == matches
    assert (rurex.fullmatch(pattern, hay, flags) is not None) == matches


@pytest.mark.parametrize(("pattern", "flags", "hay", "matches"), TABLE)
def test_table_row_in_a_scoped_group(pattern, flags, hay, matches):
    # The group turns verbose mode on, with or without the flag outside.
    scoped = f"(?x:{pattern})"
    for outer in (flags & ~X, flags | X):
        assert (stdre.fullmatch(scoped, hay, outer) is not None) == matches
        assert (rurex.fullmatch(scoped, hay, outer) is not None) == matches


@pytest.mark.parametrize(("pattern", "flags", "hay", "matches"), TABLE)
def test_table_row_around_a_group_that_turns_verbose_off(pattern, flags, hay, matches):
    # `(?-x:` turns verbose mode off inside the group, and the group's end
    # restores it for the class after it.
    inside = f"(?-x:(?x:{pattern}))"
    assert (rurex.fullmatch(inside, hay, flags | X) is not None) == matches
    after = f"(?-x:[b ]){pattern}"
    for text in (hay, " " + hay, "b" + hay):
        want = stdre.compile(after, flags | X).fullmatch(text)
        got = rurex.compile(after, flags | X).fullmatch(text)
        assert (got is None) == (want is None), (after, text)


@pytest.mark.parametrize(("pattern", "flags", "hay", "matches"), TABLE)
def test_table_row_with_an_inline_flag(pattern, flags, hay, matches):
    inline = "(?x)" + pattern
    assert (rurex.fullmatch(inline, hay, flags & ~X) is not None) == matches
    ascii_inline = "(?ax)" + pattern if flags & A else inline
    assert (rurex.fullmatch(ascii_inline, hay) is not None) == matches


# Ranges: whitespace and `#` are endpoints, a class escape beside them is
# not part of a range, and `re` reads no space around the dash.
RANGES = [
    "[ -#]",
    "[- #]",
    "[a - z]",
    "[a -z]",
    "[\\s -a]",
    "[A - \\s]",
    "[\\S -a]",
    "[\\s #c\n -a]",
    "[\\s\n-\na]",
    "[#-a]",
    "[ - ]",
    "[\t-\n]",
    "[ -]",
    "[ a-]",
    "[^ -#]",
    "[^\\s -a]",
    "[\xa0-\xa5]",
    "[\xa0 -\xa5]",
    "[\\u2028-\\u2029]",
    "[\u2028-\u2029]",
    "[ -\u3000]",
    "[\\x1f -\\x21]",
]


@pytest.mark.parametrize("pattern", RANGES)
@pytest.mark.parametrize("flags", [X, X | A, X | I, X | A | I])
def test_ranges_with_space_and_hash(pattern, flags):
    assert agree(pattern, flags), pattern


def test_ranges_with_a_space_compile_and_class_escape_ranges_do_not():
    # `[\s -a]` and `[A - \s]` are valid in `re` because the space is a
    # member: the first is `\s` and the range ` `-`a`, the second `A`, the
    # range ` `-` `, and `\s`.
    for pattern in ["[\\s -a]", "[A - \\s]", "[ -#]"]:
        assert stdre.compile(pattern, X)
        assert rurex.compile(pattern, X)
    # Errors stay errors: `re` takes the class escape as an endpoint.
    for pattern in ["[\\s- a]", "[a -\\s]", "[\\s-#]", "[ -\\s]"]:
        with pytest.raises(stdre.error):
            stdre.compile(pattern, X)
        with pytest.raises(rurex.error):
            rurex.compile(pattern, X)


# What follows a class that holds a member the engine would skip.
ESCAPES = [
    "[\\ ]",
    "[a\\ ]",
    "[\\#]",
    "[a\\#b]",
    "[\\ \\#]",
    "[^\\ \\#]",
    "[\\ #]",
    "[# \\#]",
    "[\\\n]",
    "[\\\t a]",
    "\\ [a ]\\#",
]


@pytest.mark.parametrize("pattern", ESCAPES)
@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_escaped_space_and_hash_keep_working(pattern, flags):
    assert agree(pattern, flags)


# Each whitespace character the engine skips, and `#`, as a member in
# every position of a class.
MEMBERS = RE_SPACE + UNICODE_SPACE + ["#"]


@pytest.mark.parametrize("member", MEMBERS, ids=ascii)
@pytest.mark.parametrize("flags", [X, X | A, X | I, X | A | I])
@pytest.mark.parametrize(
    "shape",
    [
        "[{}]",
        "[a{}]",
        "[{}a]",
        "[^{}]",
        "[^a{}]",
        "[a{}b]",
        "[{}{}]",
        "[\xe9{}]",
        "[{}\xe9]",
        "[^\xe9{}]",
        "[a-c{}]",
        "[{}-{}]",
        "[a{}-z]",
        "[\\w{}]",
        "[{}\\W]",
        "[{}\\S]",
        "[]{}]",
        "[^]{}]",
        "[{}^a]",
        "[^{}^a]",
        "[{}]b",
    ],
)
def test_every_skipped_character_is_a_member(member, flags, shape):
    pattern = shape.replace("{}", member)
    compiles = agree(pattern, flags)
    # `[a{}-z]` is a bad range for the characters above `z`.
    assert compiles or shape == "[a{}-z]", pattern


@pytest.mark.parametrize("space", RE_SPACE + ["#"], ids=ascii)
@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_the_same_character_outside_and_inside_a_class(space, flags):
    # Outside a class `re` and the engine both ignore the whitespace, and a
    # `#` starts a comment, which ends at the line feed; inside it is a member.
    assert agree(f"{space}[{space}]\n[a{space}]", flags)


@pytest.mark.parametrize("flags", [X, X | A])
def test_a_leading_space_before_the_caret_is_a_member(flags):
    # `[ ^a]` is the class of ` `, `^` and `a` in `re`; the engine skipped
    # the space and negated the class. Under `ASCII` that class was an
    # error that blamed the engine.
    rx = rurex.compile("[ ^a]", flags)
    for hay in [" ", "^", "a"]:
        assert rx.fullmatch(hay)
    for hay in ["b", "\xe9", "#"]:
        assert not rx.fullmatch(hay)
    assert agree("[ ^a]", flags)
    assert agree("[ ^]a]", flags)
    assert agree("[\t^a]", flags)


@pytest.mark.parametrize("pattern", ["[^ ]", "[^#]", "[^ #]", "[^ \xe9]", "[ ]", "[#]"])
@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_negation_and_lone_members(pattern, flags):
    assert agree(pattern, flags)


@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_text_around_a_class_keeps_the_verbose_rules(flags):
    # Whitespace and comments outside a class are still ignored, and a class
    # in a comment is not a class.
    for pattern in [
        "[a ] b",
        "[a#] # [ comment ]\n b",
        "a # [ ]\n[b ]",
        "[a ]  [ b]  [#]",
        "[a ]*[b #]+",
        "[a ] # trailing ]",
        "([a ])|([b#])",
        "(?P<n>[a ])",
        "[a ]{2}",
        "[a ] {2}",
        "[ ] # \\ \n [ ]",
    ]:
        assert agree(pattern, flags), pattern


def test_capture_groups_flags_and_pattern_are_unchanged():
    pattern = "([a ])(?P<n>[#] )(\\ )"
    for flags in (X, X | A):
        got = rurex.compile(pattern, flags)
        want = stdre.compile(pattern, flags)
        assert got.pattern == pattern
        assert got.flags == want.flags
        assert got.groups == want.groups == 3
        assert got.groupindex == want.groupindex
        text = "a# "
        assert got.search(text).groups() == want.search(text).groups()
        assert got.search(text).span("n") == want.search(text).span("n")
        assert got.fullmatch(text).regs == want.fullmatch(text).regs


def test_unicode_space_outside_a_class_is_still_ignored_by_the_engine():
    # The documented remaining difference: `re` ignores ASCII whitespace
    # outside a class, the engine Unicode whitespace.
    assert stdre.fullmatch("a\xa0b", "ab", X) is None
    assert rurex.fullmatch("a\xa0b", "ab", X) is not None
    assert stdre.fullmatch("a\xa0b", "a\xa0b", X) is not None
    assert rurex.fullmatch("a\xa0b", "a\xa0b", X) is None


# Classes that the engine reads differently from `re` for a reason other
# than verbose mode keep the engine's reading, whitespace and `#` included.
# `agree` does not apply: the table below pins what they do.
ENGINE_CLASSES = [
    # (pattern, flags, haystack, whether it matches)
    ("[a[b ]]", X, " ", False),
    ("[a[b ]]", X, "b", True),
    ("[a [b] ]", X, "b", True),
    ("[a [b] ]", X, " ", False),
    ("[a--b ]", X, " ", False),
    ("[a--b ]", X, "a", True),
]


@pytest.mark.parametrize(("pattern", "flags", "hay", "matches"), ENGINE_CLASSES)
@pytest.mark.parametrize("ascii_flag", [0, A])
def test_a_class_the_engine_reads_differently_keeps_the_engines_reading(
    pattern, flags, hay, matches, ascii_flag
):
    assert (rurex.fullmatch(pattern, hay, flags | ascii_flag) is not None) == matches


# The engine reads the whitespace in these as skipped, so a class escape next
# to a `-` is the end of a range, or not, for it; the rewrite of `\\s` keeps
# to that reading. These answers are the ones before verbose members were
# spelled (pattern, haystack, answer without and with `ASCII`); `None`: the
# pattern does not compile.
ENGINE_VERBOSE_READING = [
    ("[\\s -c[d]]", "\x1c", None, None),
    ("[ -\\s[d]]", "\x1c", True, False),
    ("[ -\\s[d]]", "d", True, True),
    ("[-- \\s]", "\x1c", False, False),
    ("[-- \\S]", "\x1c", True, None),
    ("[--\n\\s]", "\x1c", False, False),
    ("[a- \\s[b]]", " ", None, None),
]


@pytest.mark.parametrize(("pattern", "hay", "plain", "ascii_only"), ENGINE_VERBOSE_READING)
@pytest.mark.parametrize("ascii_flag", [0, A])
def test_an_engine_read_class_keeps_the_engines_verbose_reading(
    pattern, hay, plain, ascii_only, ascii_flag
):
    matches = ascii_only if ascii_flag else plain
    rx = compiled(rurex, pattern, X | ascii_flag)
    if matches is None:
        assert rx is None
    else:
        assert (rx.fullmatch(hay) is not None) == matches


@pytest.mark.parametrize("pattern", ["[a[b]] [c ]", "[a [b] ] [c ]", "[a--b] [c ]"])
@pytest.mark.parametrize("flags", [X, X | A])
def test_text_after_an_engine_class_is_still_rewritten(pattern, flags):
    # The scan resumes where the engine's class ends, so the class after it
    # reads as `re` reads it: the space is a member.
    rx = rurex.compile(pattern, flags)
    first = "a" if "--" in pattern else "b"
    assert rx.fullmatch(first + " ")
    assert rx.fullmatch(first + "c")
    assert not rx.fullmatch(first + "\t")


# The verdict and the matches over every short class body: the atoms
# below, one to four of them, in a class, for each flag combination.
ATOMS = [" ", "\t", "\n", "#", "-", "^", "]", "\\s", "\\#", "\\ ", "a", "\xe9"]
SMALL_HAYSTACKS = [" ", "\t", "\n", "#", "-", "^", "]", "a", "A", "\xe9"]
SMALL_HAYSTACKS += ["\xc9", "b", "\\", "\x1c", ""]
SMALL_JOINED = "".join(SMALL_HAYSTACKS)


LEADING_BRACKET_RANGE = stdre.compile(r"\^?\]-")


def engine_differs(body, suffix):
    """Whether the engine reads the class `[body]suffix` otherwise than `re`.

    Neither reason has to do with verbose mode, and none of the bodies
    below holds a `[`, `&&` or `~~`, which the engine reads as nesting and
    set operations too:

    - `--` is a set difference to the engine;
    - a `]` that opens the class is a member to both, but `re` reads `]-a`
      as a range, and the engine as `]`, `-` and `a`;
    - the body `^` makes `[^]` a class that holds the suffix up to its
      `]`, and the suffix holds a `[` that the engine nests.
    """
    return (
        "--" in body
        or bool(LEADING_BRACKET_RANGE.match(body))
        or (suffix != "" and body == "^")
    )


def short_bodies(longest):
    for length in range(1, longest + 1):
        for atoms in itertools.product(ATOMS, repeat=length):
            yield "".join(atoms)


@pytest.mark.parametrize("flags", [X, X | A, X | I, X | A | I])
@pytest.mark.parametrize("suffix", ["", " [ ] b # c\n"])
def test_every_short_class_body_agrees_with_re(flags, suffix):
    compared = rejected = skipped = 0
    for body in short_bodies(4 if suffix == "" else 3):
        if engine_differs(body, suffix):
            skipped += 1
            continue
        pattern = f"[{body}]{suffix}"
        if agree(pattern, flags, SMALL_HAYSTACKS, SMALL_JOINED):
            compared += 1
        else:
            rejected += 1
    # A floor, so that a change to the alphabet or to the rule cannot make
    # the comparison vanish. The counts were 20797 accepted, 1235 rejected
    # and 588 skipped without a suffix (bodies of up to four atoms), and
    # 1800, 46 and 38 with one (up to three atoms).
    floors = (20000, 1000, 500) if suffix == "" else (1700, 40, 30)
    accepted, refused, left_out = floors
    assert compared >= accepted, (compared, rejected, skipped)
    assert rejected >= refused, (compared, rejected, skipped)
    assert skipped >= left_out, (compared, rejected, skipped)


@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_every_short_class_body_agrees_in_a_scoped_group(flags):
    compared = 0
    for body in short_bodies(3):
        if engine_differs(body, ""):
            continue
        outer = flags & ~X
        pattern = f"(?x:[{body}])"
        want = compiled(stdre, pattern, outer)
        got = compiled(rurex, pattern, outer)
        assert (got is None) == (want is None), pattern
        if want is None:
            continue
        for hay in SMALL_HAYSTACKS:
            assert (got.fullmatch(hay) is None) == (want.fullmatch(hay) is None), (
                pattern,
                hay,
            )
        compared += 1
    assert compared >= 1700


# What `re` rejects for a reason of its own is rejected with its message and
# position, where the class holds a member that the engine would have
# skipped: the class is not blamed, and the pattern is not accepted.
ERRORS = [
    "[#](",
    "[ ](",
    "[a #b](",
    "[a ]**",
    "[#]**",
    "[a #]\\q",
    "[a ]\\",
    "[ ]) ",
    "[a #]{2,1}",
    "[ ](?P<1a>x)",
    "[a #](?P=nope)",
    "[ ] [",
    "[ ] [a",
    "[a #",
    "[ ",
    "[#",
    "[a-",
    "[ ]\\xg",
    "(?x: [a #] ",
    "(?x:[a #])(",
    "([#] ",
    "([#]) )",
    "[#]\n(",
    "a # [ ]\n[#](",
    "\xe9[ ](",
    "\xe9\xe9[ ]\\q",
]
if sys.version_info >= (3, 11):
    # Before possessive quantifiers, `re` reports the `+` and not the last `*`.
    ERRORS.append("[ ]*+*")


@pytest.mark.parametrize("pattern", ERRORS)
@pytest.mark.parametrize("flags", [X, X | A, X | I])
def test_errors_elsewhere_in_the_pattern_keep_their_message_and_position(
    pattern, flags
):
    want = error_of(stdre, pattern, flags)
    got = error_of(rurex, pattern, flags)
    assert got == want


@pytest.mark.parametrize("pattern", ERRORS)
def test_the_error_names_the_pattern_as_written(pattern):
    with pytest.raises(rurex.error) as caught:
        rurex.compile(pattern, X)
    assert caught.value.pattern == pattern
    with pytest.raises(rurex.error) as in_set:
        rurex.compile_set(["a", pattern], X)
    assert in_set.value.pattern == pattern


@pytest.mark.parametrize("pattern", ["[a ]\\xg", "[#]\\u12", "[ ]\\U1234567"])
def test_an_incomplete_escape_after_a_class_with_members(pattern):
    assert error_of(rurex, pattern, X) == error_of(stdre, pattern, X)


# A reversed range is `re`'s error: its message and its position.
BAD_RANGES = [
    # spaces as endpoints
    "[z- a]",
    "[a- z]",
    "[a- ]",
    "[\\s- a]",
    "[a -\\s]",
    "[ -\\s]",
    "[\\s -\\s]",
    # plain and negated, with members around the range
    "[z-a]",
    "[^z-a]",
    "[^z-a]x",
    "[\\s-a]",
    "[a-\\w]",
    "[xz-a]",
    "[ z-a ]",
    "[a-cz-a]",
    "[]z-a]",
    "[^]z-a]",
    "[-z-a]",
    "[z-a-]",
    # the first range `re` rejects, where the engine stops at another one
    "[]-Az-a]",
    "[a--z-a]",
    "[\\<-zz-a]",
    "[\\b-zz-a]",
    "[z-ay-b]",
    # a surrogate endpoint, which `re` accepts as a character
    "[\\<-z\\ud800-a]",
    "[\\b-z\\U0000DFFF-a]",
    # escape and hex endpoints
    "[z-\\.]",
    "[z-\\n]",
    "[z-\\b]",
    "[a-\\b]",
    "[z-\\<]",
    "[a-\\]]",
    "[\\x7a-a]",
    "[b-\\x20]",
    "[x\\x7a-\\x20q]",
    "[\\u007a-\\u0061]",
    "[\\U0001F600-a]",
    # non-ASCII
    "[\xe9-a]",
    "[a\xe9-\\x20]",
    "[\\s-\xe9]",
    "[\U0001f600-\xe9]",
    # an escaped `[` member
    "[\\[z-a]",
    "[x\\[-A]",
    # after other pattern text
    "abc[z-a]",
    "(a)[b]\\[[xz-a]",
    "\xe9\xe9[z-\\x20]",
    "a\n\xe9[xz-a]",
    "(?:[xz-a])",
    "(?x:[z- a])",
    "(?x:# [\n)[z-a]",
    # a backslash that ends the pattern right after the range
    "[z-a\\",
    "[xz-\\x41\\",
    "[\\d-a\\",
    "a # [ ]\n[xz-a]",
]


# `re` warns about `--`, which it may read as a set operator one day.
@pytest.mark.filterwarnings("ignore:Possible set:FutureWarning")
@pytest.mark.parametrize("pattern", BAD_RANGES)
@pytest.mark.parametrize("flags", [0, A, X, X | A])
def test_a_bad_range_has_the_message_and_position_of_re(pattern, flags):
    assert error_of(rurex, pattern, flags) == error_of(stdre, pattern, flags)


# `re` reads a bytes pattern byte by byte, so a non-ASCII endpoint is one of
# the bytes of its UTF-8 form.
BYTES_BAD_RANGES = [
    b"[z-a]",
    b"[^xz-a]",
    b"[z- a]",
    b"[z-a\\",
    b"[\xc3\xa9-a\\",
    b"[b-\\x20]",
    b"[\\xff-a]",
    b"ab\n[xz-a]",
    b"\xc3\xa9[z-a]",
    b"[\xc3\xa9z-a]",
    b"[z-a\xc3\xa9]",
    b"[\xc3\xa9-a]",
    b"[a\xc3\xa9-\\x20]",
    b"[\\s-\xc3\xa9]",
    b"[\xc3\xa9-\\s]",
    # U+00A0, which the engine skips under `VERBOSE`
    b"[z\xc2\xa0-a]",
    # the last byte of an upper endpoint starts the next range
    b"[z-\xc3\xa9-ab-a]",
    b"[]-\xc3\xa9-.b-a]",
]


@pytest.mark.parametrize("pattern", BYTES_BAD_RANGES)
@pytest.mark.parametrize("flags", [0, X])
def test_a_bad_range_in_bytes_has_the_message_and_position_of_re(pattern, flags):
    msg, *where = error_of(stdre, pattern, flags)
    if sys.version_info < (3, 11):
        # 3.10 `re` quotes a non-ASCII byte raw. rurex escapes it, like later `re`.
        msg = msg.encode("ascii", "backslashreplace").decode("ascii")
    assert error_of(rurex, pattern, flags) == (msg, *where)


@pytest.mark.parametrize("pattern", ["[xz-a]", "ab[^ -\\s]", b"[b-\\x20]"])
def test_a_bad_range_in_a_set_is_positioned_in_its_pattern(pattern):
    with pytest.raises(rurex.error) as caught:
        rurex.compile_set([pattern[:0], pattern], X)
    err = caught.value
    assert (err.msg, err.pos, err.lineno, err.colno) == error_of(stdre, pattern, X)
    assert err.pattern == pattern


# rurex rejects these, and `re` accepts them or rejects them for another
# reason, so rurex does not call them a bad range.
NOT_BAD_RANGES = [
    "[\\b-z]",
    "[\\<-z]",
    "[\\A-z]",
    "[z-\\A]",
    "[\\pL-z]",
    "[z-\\p{L}]",
    "[z-\\x{41}]",
    "[\\x{7a}-a]",
    "[\\x{41}-\\s]",
    "[\\p{L}z-a]",
    "[\\<-z\\U00110000-a]",
    "[\\b-z\\U00110000-a]",
    "[[a]z-a]",
    "[[:alpha:]z-a]",
    b"[z-\\u0041]",
    b"[\xc3\xaa-\xc3\xa9]",
]


@pytest.mark.parametrize("pattern", NOT_BAD_RANGES)
def test_a_range_re_does_not_call_bad_keeps_the_engine_wording(pattern):
    with pytest.raises(rurex.error) as caught:
        rurex.compile(pattern)
    assert not caught.value.msg.startswith("bad character range")


# bytes patterns read the members as `re` does too. Every byte is probed.
BYTES_PATTERNS = [
    b"[a ]",
    b"[a#]",
    b"[a #b]",
    b"[^a ]",
    b"[^ ]",
    b"[^#]",
    b"[ ]",
    b"[#]",
    b"[ ^a]",
    b"[ ^]a]",
    b"[ -#]",
    b"[\\s -a]",
    b"[A - \\s]",
    b"[\t\n\r\x0b\x0c]",
    b"[a\\ \\#]",
    b"[a ] b # c",
    b"(?x:[a ])",
    b"(?x)[a #]",
    b"(?-x:[a ])",
    b"[ \\xe9]",
    b"[^ \\xe9]",
    b"[ ]]",
]


@pytest.mark.parametrize("pattern", BYTES_PATTERNS)
@pytest.mark.parametrize("flags", [X, X | I])
def test_bytes_patterns_read_members_as_re_does(pattern, flags):
    want = compiled(stdre, pattern, flags)
    got = compiled(rurex, pattern, flags)
    assert (got is None) == (want is None), pattern
    if want is None:
        return
    for byte in range(256):
        data = bytes([byte])
        assert (got.fullmatch(data) is None) == (want.fullmatch(data) is None), (
            pattern,
            byte,
        )
    assert got.pattern == pattern
    assert got.flags == want.flags


@pytest.mark.parametrize("pattern", [b"[#](", b"[ ](", b"[a #b]**", b"[a ]\\q"])
def test_bytes_errors_keep_their_message_and_position(pattern):
    assert error_of(rurex, pattern, X) == error_of(stdre, pattern, X)


# A set reads each pattern as `Regex` does.
SET_PATTERNS = ["[a ]", "[a#]", "[a #b]", "[\xe9 ]", "[^a ]", "[ ^a]", "[ -#]"]


@pytest.mark.parametrize("flags", [X, X | A, X | I, X | A | I])
def test_a_set_reads_members_as_re_does(flags):
    patterns = SET_PATTERNS + ["(?x)[a ]", "(?x:[#])", "(?-x:[a ])"]
    rs = rurex.compile_set(patterns, flags)
    for hay in HAYSTACKS:
        want = [stdre.compile(p, flags).search(hay) is not None for p in patterns]
        assert rs.matches(hay) == want, ascii(hay)


@pytest.mark.parametrize("flags", [X, X | A])
def test_a_set_of_bytes_reads_members_as_re_does(flags):
    patterns = [b"[a ]", b"[a#]", b"[^a ]", b"[ ^a]"]
    rs = rurex.compile_set(patterns, flags)
    for byte in range(256):
        data = bytes([byte])
        want = [stdre.compile(p, flags & ~A).search(data) is not None for p in patterns]
        assert rs.matches(data) == want, byte


@pytest.mark.parametrize("pattern", ["[#](", "[a ]**", "[ ](", "[ ]\\q"])
@pytest.mark.parametrize("bad_first", [False, True])
def test_a_set_names_the_failing_pattern_after_members(pattern, bad_first):
    patterns = ["[a #b]", "(?x)[ ]", pattern, "[\xe9 ]"]
    if bad_first:
        patterns.insert(0, pattern)
        patterns.pop(3)
    with pytest.raises(rurex.error) as caught:
        rurex.compile_set(patterns, X)
    err = caught.value
    want = error_of(stdre, pattern, X)
    assert err.pattern == pattern
    assert (err.msg, err.pos, err.lineno, err.colno) == want


def test_methods_work_on_a_pattern_with_members():
    rx = rurex.compile("([a ]) ( [#]) # c", X)
    text = "x a #  # y"
    want = stdre.compile("([a ]) ( [#]) # c", X)
    assert rx.findall(text) == want.findall(text)
    assert rx.sub("<\\1>", text) == want.sub("<\\1>", text)
    assert rx.split(text) == want.split(text)
    assert [m.span() for m in rx.finditer(text)] == [
        m.span() for m in want.finditer(text)
    ]
    assert rx.search(text, 3).span() == want.search(text, 3).span()


@pytest.mark.parametrize(
    "pattern", [b"([a ]) ( [#])", b"[a #]*", b"[ ^a]?x", b"a|[#] # c"]
)
def test_bytes_methods_work_on_a_pattern_with_members(pattern):
    # A pattern that can match the empty string reads the engine's text for
    # that (`can_match_empty`), so it must be the text with the members
    # spelled, in a bytes pattern too.
    rx = rurex.compile(pattern, X)
    want = stdre.compile(pattern, X)
    data = b"x a #  # y^x"
    assert rx.findall(data) == want.findall(data)
    assert rx.sub(b"<>", data) == want.sub(b"<>", data)
    assert rx.split(data) == want.split(data)
    assert [m.span() for m in rx.finditer(data)] == [
        m.span() for m in want.finditer(data)
    ]
