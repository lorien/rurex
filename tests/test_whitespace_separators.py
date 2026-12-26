"""`\\s` and `\\S` agree with `re` on U+001C-U+001F.

In a Unicode `str` pattern `re` defines `\\s` as `str.isspace()`, which
includes the four information separators; the engine's `\\s` is the
Unicode `White_Space` property, which does not. rurex rewrites `\\s` and
`\\S` at compile time to close the gap. The stdlib `re` is the oracle.
"""

import re as stdre
import sys

import pytest

import rurex

SEPARATORS = ["\x1c", "\x1d", "\x1e", "\x1f"]
# Characters on either side of the separators, and a few that the
# engine's `\s` already covers.
PROBES = SEPARATORS + [
    "\x1b",
    "\x20",
    " ",
    "\t",
    "\n",
    "\x85",
    "\xa0",
    "\u2028",
    "a",
    "A",
    "\xe9",
    "\u20ac",
    "_",
    "-",
    "]",
    "\\",
]


def outcomes(mod, pattern, flags=0):
    """Per-probe result of `fullmatch` and of a search on a longer text."""
    rx = mod.compile(pattern, flags)
    return [
        (
            rx.fullmatch(ch) is not None,
            [m.span() for m in rx.finditer("x" + ch + ch + "y")],
        )
        for ch in PROBES
    ]


@pytest.mark.parametrize("sep", SEPARATORS)
@pytest.mark.parametrize(
    "pattern, expected",
    [
        (r"\s", True),
        (r"[\s]", True),
        (r"\S", False),
        (r"[^\s]", False),
        (r"[\S]", False),
        (r"[^\S]", True),
    ],
)
def test_separator_is_whitespace(sep, pattern, expected):
    # The oracle first, so a change in `re` shows up here.
    assert (stdre.compile(pattern).fullmatch(sep) is not None) is expected
    assert (rurex.compile(pattern).fullmatch(sep) is not None) is expected


CLASS_PATTERNS = [
    r"\s+",
    r"\S+",
    r"a\sb",
    r"a\Sb",
    r"[a\s]",
    r"[^a\s]",
    r"[a\S]",
    r"[^a\S]",
    r"[\sa]",
    r"[\S\s]",
    r"[^\s\S]",
    r"[\s\S]",
    r"[\w\s-]",
    r"[-\s]",
    r"[a-z-\s]",
    r"[]\s]",
    r"[^]\s]",
    r"[\s\]]",
    r"[\\\s]",
    r"[\s\\]",
    r"[\s-]",
    r"[\S-]",
    r"[^\s-]",
    r"\s*?x",
    r"(\s)(\S)",
    r"\s{2}",
    r"(?:\s|a)",
    r"\\s",
    r"\\\s",
    r"[\\s]",
    r"\\S",
    r"\\\\s",
    "\xe9\\s\u20ac",
    "[\xe9\\s\u20ac]",
    "[^\xe9\\S]",
    "(?x) \xe9 \\s # \u20ac \\s (",
    r"(?x) \s  # a \s comment with ( and [ in it",
    r"(?x) [\s] \S # (",
]


@pytest.mark.parametrize("pattern", CLASS_PATTERNS)
@pytest.mark.parametrize("flags", [0, stdre.IGNORECASE, stdre.DOTALL | stdre.MULTILINE])
def test_forms_agree_with_re(pattern, flags):
    assert outcomes(rurex, pattern, flags) == outcomes(stdre, pattern, flags)


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)\s",
        r"(?i)\S",
        r"(?i)[\s]",
        r"(?i)[^\s]",
        r"(?i:\s)",
        r"(?i:[^a\s])",
        r"(?s:\s)",
    ],
)
def test_inline_ignorecase_and_flag_groups_agree(pattern):
    assert outcomes(rurex, pattern) == outcomes(stdre, pattern)


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?u:\s)",
        r"(?u:\S)",
        r"(?u:[\s])",
        r"(?u:[^\s])",
        r"(?a:\s)(?u:\s)",
        r"(?u:\s)(?a:\s)",
        r"(?a:(?u:\s))",
        r"(?u:(?a:\s)\s)",
        r"(?u:(?a:\s))\s",
        r"(?a:\s)\s",
        r"(?a:[\s])",
        r"(?a:\s)",
        r"(?:(?a:\s))\s",
    ],
)
@pytest.mark.parametrize("flags", [0, stdre.ASCII])
def test_scoped_flag_groups_agree(pattern, flags):
    # `fullmatch` only: with ASCII on, `re` itself disagrees between
    # `fullmatch` and `finditer` for a `(?u:\s)` group.
    rx_got = rurex.compile(pattern, flags)
    rx_want = stdre.compile(pattern, flags)
    for ch in PROBES:
        assert (rx_got.fullmatch(ch) is not None) == (
            rx_want.fullmatch(ch) is not None
        ), ch
    if not flags:
        assert outcomes(rurex, pattern) == outcomes(stdre, pattern)


@pytest.mark.parametrize(
    "pattern, selects_whitespace",
    [
        (r"\s", True),
        (r"[\s]", True),
        (r"[a\s]", True),
        (r"(?i)\s", True),
        (r"(?a)\s", True),
        (r"\s+", True),
        (r"\S", False),
        (r"[^\s]", False),
        (r"[\S]", False),
        (r"[^\S]", True),
        (r"[a\S]", False),
        (r"(?i)\S", False),
        (r"(?a)\S", False),
        (r"\S+", False),
    ],
)
def test_ascii_flag_keeps_separators_out_of_whitespace(pattern, selects_whitespace):
    assert outcomes(rurex, pattern, stdre.ASCII) == outcomes(stdre, pattern, stdre.ASCII)
    for sep in SEPARATORS:
        match = rurex.compile(pattern, stdre.ASCII).fullmatch(sep)
        assert (match is not None) is (not selects_whitespace)


@pytest.mark.parametrize(
    "pattern",
    [rb"\s", rb"\S", rb"[\s]", rb"[^\s]", rb"[a\s]", rb"(?i)\s", rb"\s+"],
)
def test_bytes_patterns_unchanged(pattern):
    rx_got = rurex.compile(pattern)
    rx_want = stdre.compile(pattern)
    for byte in range(256):
        data = bytes([byte])
        assert (rx_got.fullmatch(data) is not None) == (
            rx_want.fullmatch(data) is not None
        )
    assert rurex.compile(rb"\s").fullmatch(b"\x1c") is None


def code_points(first, last):
    return "".join(map(chr, range(first, last + 1)))


# Every code point, in two texts: a lone surrogate and a character of the
# private-use block that stands in for it (U+F0000-U+F07FF) cannot share a
# haystack, so one text holds everything but the block and the other the
# block. One scan per single-character pattern is equivalent to a
# `fullmatch` per code point, without 1.1 million calls.
EVERY_CODE_POINT = [
    code_points(0, 0xEFFFF) + code_points(0xF0800, sys.maxunicode),
    code_points(0xF0000, 0xF07FF),
]

# What a rewrite of `\s` can get wrong: Latin-1, every character that
# `str.isspace()` (the oracle's definition of `\s`) accepts with its two
# neighbours, and the ends of the surrogates and the planes. Every other
# code point is not whitespace and has no neighbour that is, so a pattern
# reads it as it reads its neighbours.
SPACE_AND_NEIGHBOURS = {
    c + d
    for c in range(sys.maxunicode + 1)
    if chr(c).isspace()
    for d in (-1, 0, 1)
} | set(range(0x100))
EDGES = {0xD7FF, 0xD800, 0xDBFF, 0xDC00, 0xDFFF, 0xE000, 0xFFFF, 0x10000}
SAMPLES = [
    "".join(chr(c) for c in sorted(SPACE_AND_NEIGHBOURS | EDGES | {sys.maxunicode})),
    code_points(0xF0000, 0xF0001) + code_points(0xF07FE, 0xF07FF),
]


@pytest.mark.parametrize("pattern", [r"\s", r"\S", r"[\s]", r"[^\s]"])
def test_sampled_code_points_agree(pattern):
    for text in SAMPLES:
        want = [m.start() for m in stdre.finditer(pattern, text)]
        got = [m.start() for m in rurex.compile(pattern).finditer(text)]
        assert got == want, pattern


@pytest.mark.parametrize("pattern", [r"\s", r"[\s]"])
def test_every_code_point_agrees(pattern):
    # The sample above leaves out the code points that no rewrite of `\s`
    # can reach, on the reasoning that they are not whitespace. This scans
    # all of them for the two patterns that select whitespace; their
    # negations are the same rewrite, and a scan of the 1.1 million code
    # points that they select takes a second in a debug build.
    for text in EVERY_CODE_POINT:
        want = [m.start() for m in stdre.finditer(pattern, text)]
        got = [m.start() for m in rurex.compile(pattern).finditer(text)]
        assert got == want


@pytest.mark.parametrize("flags", [0, stdre.IGNORECASE])
def test_findall_split_sub_across_separators(flags):
    text = "a\x1cb\x1dc\x1ed\x1fe f\u2003g"
    for fn in ("findall", "split", "sub", "subn"):
        args = (r"\s+", "-", text) if fn in ("sub", "subn") else (r"\s+", text)
        want = getattr(stdre, fn)(*args, flags=flags)
        got = getattr(rurex, fn)(*args, flags=flags)
        assert got == want
    assert rurex.findall(r"\S+", text, flags) == stdre.findall(r"\S+", text, flags)


@pytest.mark.parametrize(
    "pattern",
    [r"\s", r"\S", r"[a\s]", r"[^\s]", r"(?u:\s)", r"(?x) \s # \s"],
)
def test_pattern_attribute_is_the_original(pattern):
    rx = rurex.compile(pattern)
    assert rx.pattern == pattern


def test_set_agrees_with_re():
    rs = rurex.compile_set([r"\s", r"[^\S]", r"\S", r"^a$"])
    assert rs.matches("\x1c") == [True, True, False, False]
    assert rs.matches("a") == [False, False, True, True]
    assert rurex.compile_set([r"\s"], stdre.ASCII).matches("\x1c") == [False]


# Pattern errors keep the message, position and `pattern` attribute they
# had before the rewrite, whatever `\s`/`\S` precedes the error.
ERROR_PATTERNS = [
    r"\s(",
    r"\s)",
    r"\s*+*",
    r"\s**",
    r"\s[",
    r"[\s",
    r"[\s-a]",
    r"[a-\s]",
    r"[\s-\s]",
    r"[\S-a]",
    r"\s(?P<1a>x)",
    r"\s\x",
    r"\s\p{foo}",
    r"\s(?P=nope)",
    r"(?u:\s)(",
    r"(?u:\s",
    r"\s(?",
    "é\\s(",
    "é\\s[b-a]",
    r"\s\sx{1,2}{3}",
    r"\s(?x) a",
    r"(?i)\s(",
    r"(?a:\s)\s)",
]


# `re` 3.10 has no possessive quantifiers, so it reads `\s*+*` as a repeat
# of a repeat at a different position, and it accepts a global flag in the
# middle of a pattern (a DeprecationWarning). rurex keeps 3.13's answers on
# every interpreter (spec/docs/api.md). On 3.10 these patterns are
# compared with their `\w` twin, which the rewrite never touches, as the
# verbose-range test below does.
OLD_RE_DIFFERS = [r"\s*+*", r"\s(?x) a"]


@pytest.mark.parametrize("pattern", ERROR_PATTERNS)
def test_error_message_and_position_unchanged(pattern):
    if sys.version_info < (3, 11) and pattern in OLD_RE_DIFFERS:
        with pytest.raises(rurex.error) as want:
            rurex.compile(pattern.replace("\\s", "\\w"))
    else:
        with pytest.raises(stdre.error) as want:
            stdre.compile(pattern)
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern)
    assert got.value.pattern == pattern
    assert got.value.msg == want.value.msg
    assert got.value.pos == want.value.pos
    assert got.value.lineno == want.value.lineno
    assert got.value.colno == want.value.colno


# Under VERBOSE `re` reads whitespace and `#` inside a class as members, so
# `[\s -a]` is `\s` and the range ` `-`a`, and `[A - \s]` is `A`, the range
# ` `-` ` and `\s`. The engine skips them and sees a class escape as the end
# of a range, an error; rurex spells them out (tests/test_verbose_class_members.py)
# and the separators stay in `\s`.
VERBOSE_MEMBERS = [
    "[\\s -a]",
    "[A - \\s]",
    "[\\S -a]",
    "[A - \\S]",
    "[\\s #c\n -a]",
    "[A -#c\n \\s]",
    "[\\s\n-\na]",
    "[a-z \\s - \\s]",
]


@pytest.mark.parametrize("pattern", VERBOSE_MEMBERS)
def test_verbose_class_with_a_class_escape_and_a_space_is_read_as_re_reads_it(pattern):
    want = stdre.compile(pattern, stdre.VERBOSE)
    got = rurex.compile(pattern, rurex.VERBOSE)
    texts = SEPARATORS + [" ", "#", "c", "a", "A", "-", "b", "\n", "\t", "\xa0"]
    for text in texts:
        assert (got.fullmatch(text) is None) == (want.fullmatch(text) is None), text
    assert rurex.compile_set([pattern], rurex.VERBOSE).matches("\x1c") == [
        want.search("\x1c") is not None
    ]
    assert (rurex.fullmatch("(?x)" + pattern, " ") is None) == (
        want.fullmatch(" ") is None
    )


# A class escape is still an endpoint that `re` rejects when no whitespace
# comes between it and the dash.
VERBOSE_RANGES = [
    "[\\s- a]",
    "[a -\\s]",
    "[\\S-a]",
    "[A - \\S-b]",
    "[\\s-\n]",
    "[#\\s-a]",
]


@pytest.mark.parametrize("pattern", VERBOSE_RANGES)
def test_verbose_class_range_with_a_class_escape_stays_an_error(pattern):
    # `\w` is never rewritten, so its twin gives the unrewritten error.
    twin = pattern.replace("\\s", "\\w").replace("\\S", "\\W")
    with pytest.raises(stdre.error):
        stdre.compile(pattern, stdre.VERBOSE)
    with pytest.raises(rurex.error) as want:
        rurex.compile(twin, rurex.VERBOSE)
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern, rurex.VERBOSE)
    assert got.value.msg.replace("\\s", "\\w").replace("\\S", "\\W") == want.value.msg
    assert got.value.pos == want.value.pos
    with pytest.raises(rurex.error):
        rurex.compile_set([pattern], rurex.VERBOSE)
    with pytest.raises(rurex.error):
        rurex.compile("(?x)" + pattern)


@pytest.mark.parametrize(
    "pattern",
    ["[a \\s]", "[a #c \\s]", "[\\s -]", "[a \\s\n-]", "[ ^ \\s ]", "[A-Z \\s]"],
)
def test_verbose_classes_still_get_the_separators(pattern):
    for sep in SEPARATORS:
        assert rurex.compile(pattern, rurex.VERBOSE).fullmatch(sep) is not None
        assert rurex.compile_set([pattern], rurex.VERBOSE).matches(sep) == [True]


@pytest.mark.parametrize(
    "pattern",
    ["[a\u212a\\s]", "[\\sa\u00e9]", "[a\u212a\u00e9-\u00ff\\s]"],
)
def test_verbose_class_followed_by_a_non_ascii_character(pattern):
    # The scan looked for a range `-` one byte past the item, inside a
    # multi-byte character, and panicked.
    rx = rurex.compile(pattern, rurex.VERBOSE)
    assert rx.fullmatch("\x1c")
    assert rx.fullmatch("a")
