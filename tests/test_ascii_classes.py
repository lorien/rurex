"""Negated classes, `.` and non-ASCII escapes compile under `ASCII`.

In a `str` pattern `re.ASCII` only restricts `\\w`, `\\d`, `\\s`, `\\b` and
case folding; a negated class, `.` and `\\xe9` still mean what they mean
in Unicode mode. The engine's non-Unicode mode, which `ASCII` selects,
refuses them because they can match invalid UTF-8, so rurex rewrites
them for the engine at compile time. The stdlib `re` is the oracle.
"""

import functools
import os
import re as stdre
import sys

import pytest

import rurex


def without_collision(text):
    """Two texts that together hold what `text` holds.

    A lone surrogate and a character of the private-use block that stands
    in for it (U+F0000-U+F07FF) cannot share a haystack, so one text drops
    the surrogates and the other drops the block.
    """
    return (
        "".join(c for c in text if not "\ud800" <= c <= "\udfff"),
        "".join(c for c in text if not "\U000f0000" <= c <= "\U000f07ff"),
    )


def code_points(first, last):
    """The characters U+`first` to U+`last`, both included."""
    return "".join(map(chr, range(first, last + 1)))


# Every code point, lone surrogates included, as one text that holds all of
# them but the private-use block that stands in for a lone surrogate
# (U+F0000-U+F07FF), and one text that holds the block: the two cannot share
# a haystack. One scan per single-character pattern is equivalent to a
# `fullmatch` per code point. Only the test of the main patterns scans them:
# a debug build (`make build-debug`) takes about a second per dense pattern.
EVERY_CODE_POINT = (
    code_points(0, 0xEFFFF) + code_points(0xF0800, sys.maxunicode),
    code_points(0xF0000, 0xF07FF),
)

# The code points the patterns below tell apart: ASCII punctuation,
# digits, letters of both cases, the ASCII whitespace, and the non-ASCII
# characters whose Unicode folding or class membership differs.
PROBES = (
    [chr(c) for c in range(128)]
    + ["\x85", "\xa0", "\xb5", "\xc9", "\xe9", "\xff", "\u0130", "\u0131"]
    + ["\u017f", "\u0660", "\u2003", "\u212a", "\u212b", "\u20ac", "\U0001d7ce"]
    + ["\ud800", "\U000f0000"]
)


def behaviour(ch):
    """What the classes and folding rules below can tell a code point by."""
    return (
        ch.isalnum(),
        ch.isspace(),
        ch.isdecimal(),
        ch.upper() != ch or ch.casefold() != ch,
    )


def run_edges():
    """The first and last code point of every run that `behaviour` does not split."""
    edges = {0, sys.maxunicode}
    before = behaviour("\0")
    for code in range(1, sys.maxunicode + 1):
        now = behaviour(chr(code))
        if now != before:
            edges |= {code - 1, code}
        before = now
    return edges


# The code points that every scan covers: Latin-1, each probe and its two
# neighbours, the ends of the surrogates, of every plane and of the block of
# the stand-in for lone surrogates (U+F0000-U+F07FF).
CORE = (
    set(range(0x100))
    | {ord(ch) + d for ch in PROBES for d in (-1, 0, 1)}
    | {0xD7FF, 0xD800, 0xD801, 0xDBFF, 0xDC00, 0xDFFE, 0xDFFF, 0xE000}
    | {(plane << 16) + end for plane in range(17) for end in (0, 0xFFFF)}
    | {0xF0000, 0xF0001, 0xF03FF, 0xF0400, 0xF07FE, 0xF07FF, 0xF0800}
) - {-1}
RUN_EDGES = run_edges()


def text_of(points):
    return "".join(map(chr, sorted(points)))


def in_block(point):
    return 0xF0000 <= point <= 0xF07FF


# What every pattern is scanned over instead of every code point. The
# patterns tell code points apart only by being ASCII or Latin-1, by the
# probes and their neighbours, and by whether a Unicode class or case folding
# would take them: `behaviour` is that last part, and a rule that reads one
# code point of a run it does not split wrongly reads the first and the last
# too, which are scanned. A range that a rewrite gets wrong ends at a code
# point that is scanned, or inside a run of one kind that the main patterns'
# scan of every code point covers. The texts are Latin-1 (the one-byte
# layout of a haystack), the BMP (two bytes), the rest (four) and the stand-in
# block, which cannot share a haystack with a lone surrogate.
SAMPLE = CORE | RUN_EDGES
SWEEP = (
    text_of(range(0x100)),
    text_of(p for p in SAMPLE if p <= 0xFFFF),
    text_of(p for p in SAMPLE if p > 0xFFFF and not in_block(p)),
    text_of(p for p in SAMPLE if in_block(p)),
)

# The tests that scan one pattern under many scoped wrappers get the core
# alone: what they compare is the handling of the wrapper, and the code
# points that tell classes and folding apart are in it. The scans of the
# patterns without a wrapper cover the runs.
SLICES = without_collision(text_of(CORE))

ASCII = stdre.ASCII
IGNORECASE = stdre.IGNORECASE

# `re` before 3.14 finds no `\B` in an empty string; the engine, and `re`
# from 3.14, find one at 0. That is by design (tests/rustregex/EXPECTED.md,
# word-boundary/nb9) and rurex does not change with the
# interpreter, so on older interpreters the oracle's answer for that one
# case is the 3.14 one. `tests/oracle_drift.py` rewrites the rows of an
# EXPECTED ledger; this file compares against the live `re` and has no
# ledger, so the gate is local.
EMPTY_B_DRIFT = sys.version_info < (3, 14)
EMPTY_B_PATTERNS = [r"\B", r"(?a:\B)"]


def re_answers(pattern, flags, text):
    """Spans, `findall`, `sub` and `split` of the stdlib `re`."""
    if EMPTY_B_DRIFT and text == "" and pattern in EMPTY_B_PATTERNS:
        return [(0, 0)], [""], "<>", ["", ""]
    rx = stdre.compile(pattern, flags)
    return (
        [m.span() for m in rx.finditer(text)],
        rx.findall(text),
        rx.sub("<>", text),
        rx.split(text),
    )


def agree_on_texts(got, want, texts, what):
    """`got` marks the same matches as `want` in every text.

    `sub` marks each match with `<>` in one C-level call, so a text of 1.1
    million code points costs no Match object. Every match is replaced,
    an empty one included, so the marked texts are equal when the spans
    are. Different spans give different texts unless a match is exactly a
    `<>` that the text already holds, and none of these texts does: they
    list code points in order, and `=` comes between `<` and `>`.
    """
    for text in texts:
        marked, expected = got.sub("<>", text), want.sub("<>", text)
        if marked != expected:
            at = len(os.path.commonprefix([marked, expected]))
            pytest.fail(
                f"{what}: marked text differs at {at}: "
                f"got {ascii(marked[max(0, at - 8) : at + 8])}, "
                f"want {ascii(expected[max(0, at - 8) : at + 8])}"
            )


@functools.cache
def agree_on_every_code_point(pattern, flags):
    # Cached: a pattern that several tests sweep under the same flags is
    # scanned once. A failure raises, so it is not cached.
    agree_on_texts(
        rurex.compile(pattern, flags),
        stdre.compile(pattern, flags),
        SWEEP,
        (pattern, flags),
    )


def agree_on_probes(pattern, flags):
    rx_want = stdre.compile(pattern, flags)
    rx_got = rurex.compile(pattern, flags)
    for ch in PROBES:
        assert (rx_got.fullmatch(ch) is not None) == (
            rx_want.fullmatch(ch) is not None
        ), (pattern, flags, ascii(ch))
        text = "x" + ch + ch + "y"
        assert [m.span() for m in rx_got.finditer(text)] == [
            m.span() for m in rx_want.finditer(text)
        ], (pattern, flags, ascii(ch))


# The ticket's list, then the other constructs the engine refuses in its
# non-Unicode mode, each written so that it matches one character.
NEGATED = [
    r"\S",
    r"\W",
    r"\D",
    r"[^\s]",
    r"[^\w]",
    r"[^\d]",
    r"[^a]",
    r"[^a-z]",
    r"[^A-Z0-9_]",
    r"[\S]",
    r"[\W]",
    r"[\D]",
    r"[^\S]",
    r"[^\W]",
    r"[^\D]",
    r"[a\S]",
    r"[\Sa]",
    r"[\W\d]",
    r"[\w\D]",
    r"[^\W\d]",
    r"[^\S\d]",
    r"[a-c\W]",
    r"[\Wa-c]",
    r"[\W\s]",
    r"[\S\s]",
    r"[^\s\S]",
    r"[\S-]",
    r"[-\W]",
    r"[]\S]",
    r"[^]a]",
    r"[^-]",
    r"[^\]]",
    r"[^\\]",
    r"[^\-a]",
    r"[^\n]",
    r"[^\x00-\x7f]",
    r"[\x80-\xff]",
    r"[\xe9]",
    r"[^\xe9]",
    r"\xe9",
    r"\xff",
    r"\x80",
    r"[\u00e9]",
    r"[\u20ac]",
    r"[^\u20ac]",
    "[\xe9]",
    "[^\xe9]",
    "[a\xe9]",
    "[\xe9-\xff]",
    "[^\xe9-\xff]",
    "[\u20ac\\W]",
    r"\u00e9",
    r"\U000000e9",
    r"[\U000000e9]",
    r".",
    r"(?s:.)",
    r"(?s).",
    r"(?m).",
    r"(?x) \S # a comment ] with ( and [",
    r"(?x)\S",
    r"(?x)[^a]",
    r"(?x)\W\D",
    # An escaped ASCII character that is not a letter or a digit is that
    # character, whatever it is: a space, a tab, a line feed.
    r"[^\ ]",
    r"[\ \S]",
    r"[\ \xe9]",
    r"(?x)[^\ \#]",
    r"(?x)[\ \#\W]",
    "[^\\\t]",
    "[^\\\n]",
    "[\\\t\\\n\xe9]",
    r"[^\<]",
    r"[^\_]",
]


@pytest.mark.parametrize("pattern", NEGATED)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_ascii_flag_agrees_on_every_code_point(pattern, flags):
    agree_on_every_code_point(pattern, flags)


# A scoped group inside a pattern is the same as the flag on the whole
# pattern when the group is all of it: (wrapper, flags, equivalent flags).
# `re` is only trustworthy as the oracle for the equivalent form, because
# its `finditer` ignores a scoped `(?a:` when it picks start positions.
SCOPED = [
    ("(?a:{})", 0, ASCII),
    ("(?a:{})", IGNORECASE, ASCII | IGNORECASE),
    ("(?a:{})", ASCII, ASCII),
    ("(?a:{})", ASCII | IGNORECASE, ASCII | IGNORECASE),
    ("(?i:(?a:{}))", 0, ASCII | IGNORECASE),
    ("(?a:(?i:{}))", 0, ASCII | IGNORECASE),
    ("(?i:(?a:{}))", ASCII, ASCII | IGNORECASE),
    ("(?a:(?i:{}))", ASCII, ASCII | IGNORECASE),
    ("(?:(?a:{}))", 0, ASCII),
    ("(?:(?a:{}))", IGNORECASE, ASCII | IGNORECASE),
    ("(?a:(?-i:{}))", IGNORECASE, ASCII),
    ("(?a:(?-i:{}))", ASCII | IGNORECASE, ASCII),
    ("(?-i:(?a:{}))", IGNORECASE, ASCII),
]


def agree_when_scoped(pattern):
    for wrapper, flags, equivalent in SCOPED:
        agree_on_texts(
            rurex.compile(wrapper.format(pattern), flags),
            stdre.compile(pattern, equivalent),
            SLICES,
            (wrapper, flags),
        )


@pytest.mark.parametrize(
    "pattern", [p for p in NEGATED if not p.startswith("(?")]
)
def test_scoped_ascii_group_agrees_on_every_code_point(pattern):
    agree_when_scoped(pattern)


@pytest.mark.parametrize("pattern", NEGATED)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_ascii_flag_agrees_on_probes(pattern, flags):
    agree_on_probes(pattern, flags)


# The patterns scanned over every code point. A wrong range edge in the
# rewrite of a negation shows in any dense one; these are the ticket's
# `\W`, a negated range that ends at a folded letter, and the ASCII `\w`
# that must take no non-ASCII letter. `SWEEP` covers every other
# pattern.
MAIN_PATTERNS = [
    (r"[^\x00-\u212a]", ASCII | IGNORECASE),
    (r"\W", ASCII),
    (r"\w", ASCII | IGNORECASE),
]


@pytest.mark.parametrize("pattern, flags", MAIN_PATTERNS)
def test_every_code_point_agrees_for_the_main_patterns(pattern, flags):
    agree_on_texts(
        rurex.compile(pattern, flags),
        stdre.compile(pattern, flags),
        EVERY_CODE_POINT,
        (pattern, flags),
    )


@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_ascii_flag_reads_non_ascii_characters_as_what_they_are(flags):
    # The cases from the ticket, spelled out.
    assert rurex.compile(r"\S", flags).fullmatch("\xe9")
    assert rurex.compile(r"\W", flags).fullmatch("\xe9")
    assert rurex.compile(r"\D", flags).fullmatch("\u0660")
    assert rurex.compile(r"[^\s]", flags).fullmatch("\xa0")
    assert rurex.compile(r"[^a]", flags).fullmatch("\u20ac")
    assert rurex.compile(r"\S", flags).fullmatch("\x1c")
    assert not rurex.compile(r"\S", flags).fullmatch(" ")
    assert not rurex.compile(r"\W", flags).fullmatch("_")
    assert rurex.compile(r"\w+", flags).findall("a\xe9b") == ["a", "b"]


# `\w`, `\d`, `\s`, `\b`, `\B` and case folding keep their ASCII-only
# meaning, in and out of classes and flag groups.
ASCII_MEANING = [
    r"\w",
    r"\d",
    r"\s",
    r"[\w]",
    r"[\d]",
    r"[\s]",
    r"[\w-]",
    r"[a\s]",
    r"[\d\s]",
    r"[^\w\s]",
    r"[^\d\s]",
    r"[^\w\d]",
    r"\b.",
    r".\b",
    r"\B.",
    r".\B",
    r"\b",
    r"\B",
    r"\w\b",
    r"\b\w",
    r"\W\b",
    r"\b\W",
    r"\S\B",
    r"\B\S",
    r"\w\B\W",
    r"[^a]\b",
    r"\b[^a]",
    r"\B[^\d]",
    r"(?:\b|\S)",
]


@pytest.mark.parametrize("pattern", ASCII_MEANING)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_ascii_meaning_of_classes_and_boundaries(pattern, flags):
    agree_on_every_code_point(pattern, flags)
    agree_on_probes(pattern, flags)


TEXTS = [
    "",
    "abc",
    " abc ",
    "\xe9abc",
    "abc\xe9",
    "a\xe9b",
    "\xe9 \xe9",
    "ab_12 cd",
    "\u0660a\u0661",
    "a\u212ab",
    "\u017fk s",
    "k\u212a K s\u017f S",
    "caf\xe9 \u00c9COLE",
    "\ud800a\ud800",
    "x\U000f0000y",
]


@pytest.mark.parametrize(
    "pattern",
    [
        r"\b",
        r"\B",
        r"\bx",
        r"\b\w+\b",
        r"\B\w",
        r"\b\S+",
        r"\S+\b",
        r"[^\s]+",
        r"\W+",
        r"\D+",
        r"[^a-z]+",
        r"\w+\B",
        r"(?:\b|\W)+",
        r"(\S)(\W)?",
        r".+",
        r".*?b",
        r"\S*?c",
    ],
)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
@pytest.mark.parametrize("text", TEXTS)
def test_search_and_findall_on_text(pattern, flags, text):
    spans, found, marked, pieces = re_answers(pattern, flags, text)
    rx = rurex.compile(pattern, flags)
    assert [m.span() for m in rx.finditer(text)] == spans
    assert rx.findall(text) == found
    assert rurex.sub(pattern, "<>", text, flags=flags) == marked
    assert rurex.split(pattern, text, flags=flags) == pieces


# ASCII-only folding: Unicode folding would add U+212A and U+017F to `k`
# and `s`, and fold every non-ASCII letter with its other case.
FOLDING = [
    r"k",
    r"K",
    r"s",
    r"S",
    r"\x6b",
    r"\u006b",
    r"[k]",
    r"[K]",
    r"[ks]",
    r"[a-z]",
    r"[A-Z]",
    r"[a-k]",
    r"[k-s]",
    r"[j-l]",
    r"[Z-b]",
    r"[A-z]",
    r"[0-z]",
    r"[\x20-\x7e]",
    r"[^k]",
    r"[^K]",
    r"[^s]",
    r"[^ks]",
    r"[^a-z]",
    r"[^A-Z]",
    r"[^a-k]",
    r"[^k-s]",
    r"[^j-l]",
    r"[^Z-b]",
    r"[^A-z]",
    r"[^0-z]",
    r"[^\x6b]",
    r"[^\x4b]",
    r"[^\u006b]",
    r"[^\U0000004b]",
    r"[^\x40-\x5f]",
    r"[^\x60-\x7f]",
    r"[^\x41-\x5a]",
    r"[^k\W]",
    r"[^k\d]",
    r"[k\W]",
    r"[a-z\W]",
    r"[a-z\D]",
    r"[\Wk]",
    r"[^\w]",
    r"[^\W]",
    r"\W",
    r"\S",
    r"\D",
    "\xe9",
    "\xc9",
    "[\xe9]",
    "[\xc9]",
    "[^\xe9]",
    "[^\xc9]",
    "[^\xe9\\W]",
    "[\xe9-\xff]",
    "[\xc0-\xde]",
    "[^\xc0-\xde]",
    "\u212a",
    "[\u212a]",
    "[^\u212a]",
    "\u017f",
    "[^\u017f]",
    r"[^\xe9k]",
    r"[^\u212a]",
    r"[^\u017f]",
    r"[\u212a\W]",
    r"[a-\u212a]",
    r"[^a-\u212a]",
    r"[a-\xff]",
    r"[^a-\xff]",
    r"[\x00-\u212a]",
    r"[^\x00-\u212a]",
]


@pytest.mark.parametrize("pattern", FOLDING)
def test_ignorecase_folds_only_ascii_letters(pattern):
    agree_on_every_code_point(pattern, ASCII | IGNORECASE)
    agree_on_every_code_point(pattern, ASCII)
    agree_on_probes(pattern, ASCII | IGNORECASE)


@pytest.mark.parametrize("pattern", FOLDING)
def test_ignorecase_in_scoped_groups(pattern):
    agree_when_scoped(pattern)


@pytest.mark.parametrize("pattern", [r"(?i)[^k]", r"(?ia)[^k]", r"(?ai)k", r"(?ai)[^a-z]"])
def test_leading_inline_flags(pattern):
    agree_on_every_code_point(pattern, 0)
    agree_on_every_code_point(pattern, ASCII)


@pytest.mark.parametrize(
    "pattern",
    [
        r"(?i)(?a:k)",
        r"(?i)(?a:[^k])",
        r"(?i)(?a:\S)",
        r"(?i)(?u:k)",
        r"(?i)(?u:[^k])",
        r"(?i)(?u:\S)",
        r"(?i:(?u:k))",
        r"(?i:(?u:[^k]))",
        r"(?i:(?u:\S))",
        r"(?i:(?a:(?u:[^k])))",
        r"(?i:(?u:(?a:[^k])))",
        r"(?i:(?u:(?a:k)))",
        r"(?i:(?u:(?a:k)k))",
        r"(?a:(?i:(?u:k)k)k)",
        r"(?a:(?i:(?u:[^k])[^k])[^k])",
        r"(?a:(?u:\S)\S)",
        r"(?a:(?u:\S)\S)(?u:\S)",
        r"(?a:(?u:\w)\w)(?u:\w)",
        r"(?a:(?u:\d)\d)(?u:\d)",
        r"(?a:(?u:\s)\s)(?u:\s)",
        r"(?a:(?u:\W)\W)(?u:\W)",
        r"(?a:(?u:.)[^a])(?u:.)",
        r"(?a:(?u:é)é)(?u:é)",
        r"(?u:(?a:\W)\W)\W",
        r"(?u:(?a:\w)\w)\w",
    ],
)
@pytest.mark.parametrize("flags", [0, ASCII, IGNORECASE, ASCII | IGNORECASE])
def test_unicode_groups_inside_ascii_patterns(pattern, flags):
    # Where `fullmatch` and `finditer` agree on a one-character window.
    rx_got = rurex.compile(pattern, flags)
    rx_want = stdre.compile(pattern, flags)
    for ch in PROBES:
        for text in (ch, ch + ch):
            assert (rx_got.fullmatch(text) is not None) == (
                rx_want.fullmatch(text) is not None
            ), (pattern, flags, ascii(text))


@pytest.mark.parametrize(
    "pattern",
    [r"(?a:\b)", r"(?a:\B)", r"(?a:\w\b)", r"(?a:\b\W)", r"(?u:\b)", r"(?u:\w\b)"],
)
@pytest.mark.parametrize("text", TEXTS)
def test_boundaries_in_scoped_groups(pattern, text):
    # No `ASCII` flag: under it `re` itself disagrees between `fullmatch`
    # and `finditer` for a `(?u:` group (see test_whitespace_separators).
    want = re_answers(pattern, 0, text)[0]
    assert [m.span() for m in rurex.compile(pattern).finditer(text)] == want


@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_group_references_and_names_survive(flags):
    pattern = r"(?P<w>[^a])(?P<x>\S)\W?"
    want = stdre.compile(pattern, flags).search("\xe9\u20ac!")
    got = rurex.compile(pattern, flags).search("\xe9\u20ac!")
    assert got.groups() == want.groups()
    assert got.groupdict() == want.groupdict()
    assert got.span() == want.span()
    assert got.lastgroup == want.lastgroup


def test_pattern_attribute_and_flags_are_the_users():
    for pattern in [r"\S", r"[^a]", r"(?a:\W)", r".", "\xe9", r"(?x) [^a] # c"]:
        rx = rurex.compile(pattern, ASCII)
        assert rx.pattern == pattern
        assert rx.flags == stdre.compile(pattern, ASCII).flags
        assert rx == rurex.compile(pattern, ASCII)


def test_set_agrees_with_re():
    patterns = [r"\S", r"[^a]", r"\W", r"\xe9", r"."]
    for flags in (ASCII, ASCII | IGNORECASE):
        rs = rurex.compile_set(patterns, flags)
        for ch in PROBES:
            got = rs.matches(ch)
            # A set reports an unanchored match; compare through `search`.
            want = [stdre.compile(p, flags).search(ch) is not None for p in patterns]
            assert got == want, ascii(ch)


@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_a_match_inside_a_lone_surrogate_haystack(flags):
    text = "a\ud800b\udfffc"
    for pattern in [r"\S", r"[^a]", r"\W", r".", r"\W+", r"[^b]+"]:
        want = [m.span() for m in stdre.compile(pattern, flags).finditer(text)]
        got = [m.span() for m in rurex.compile(pattern, flags).finditer(text)]
        assert got == want, pattern


# Pattern errors keep the message and position `re` gives them, whatever
# the rewrite changes before the error.
ERROR_PATTERNS = [
    r"\S(",
    r"\S)",
    r"[^a](",
    r"[^a])",
    r"\W[",
    r"[^a",
    r"[^\w",
    r".(",
    r".*+*",
    r"\S**",
    r"[^a]**",
    r"[^a-",
    r"[z-a]",
    r"[^z-a]",
    r"[^a][z-a]",
    r"\S[z-a]",
    r"\W[b-a]\S",
    r"[^\w-a]",
    r"[\w-a]",
    r"[a-\w]",
    r"[^a-\d]",
    r"[\S-a]",
    r"[a-\S]",
    r"[\W-\S]",
    r"\S(?P<1a>x)",
    r"\S(?P=nope)",
    r"[^a]\x",
    r"\S\xg",
    r"\S(?",
    r"(?a:\S",
    r"(?a:\S)(",
    r"(?a:[^a)",
    r"(?u:\S)(?a:[^a]",
    r"[^a]\1",
    r"\S(?P<n>a)(?P<n>b)",
    r"\Wx{1,2}{3}",
    r"[^a]x**",
    "\xe9\\S(",
    "\xe9[^a][z-a]",
    r"\S\sx*+*",
    r"\S(?x) a",
    r"[^a](?i)b",
    r"(?x) \S ( # c",
    r"(?i)\S(",
    r"(?a:\S)[^a](",
]


@pytest.mark.parametrize("pattern", ERROR_PATTERNS)
@pytest.mark.parametrize("flags", [0, IGNORECASE])
def test_error_message_and_position(pattern, flags):
    # An `ASCII` pattern reports the error the same pattern gets without
    # the flag, which is `re`'s except where rurex differs from `re`
    # whatever the flags (`[^z-a]`, `[^a]\\1`).
    with pytest.raises(rurex.error) as want:
        rurex.compile(pattern, flags)
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern, flags | ASCII)
    assert got.value.pattern == pattern
    assert got.value.msg == want.value.msg, pattern
    assert got.value.pos == want.value.pos
    assert got.value.lineno == want.value.lineno
    assert got.value.colno == want.value.colno


@pytest.mark.parametrize(
    "pattern",
    [r"\S(", r"[^a](", r"\W[", r"[^a", r".(", r"[z-a]", r"[^a][z-a]", r"\S[z-a]"]
    + [r"[\w-a]", r"\S**", r"[^a]\x", r"\S(?P<1a>x)", "\xe9[^a][z-a]", r"[\S-a]"]
    + [r"(?i)\S(", r"(?a:\S)[^a]("],
)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_error_message_and_position_agree_with_re(pattern, flags):
    with pytest.raises(stdre.error) as want:
        stdre.compile(pattern, flags)
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern, flags)
    assert (got.value.msg, got.value.pos, got.value.lineno, got.value.colno) == (
        want.value.msg,
        want.value.pos,
        want.value.lineno,
        want.value.colno,
    )


@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_set_error_names_the_failing_pattern(flags):
    # The earlier patterns compile only after the rewrite; the error is the
    # third pattern's, as `re` would give it.
    with pytest.raises(rurex.error) as got:
        rurex.compile_set([r"[^a]", r"\S", r"[z-a]", r"\W"], flags)
    assert got.value.pattern == r"[z-a]"
    assert got.value.msg == "bad character range z-a"
    assert got.value.pos == 1


# What `re` rejects stays rejected under ASCII: the rewrite must not turn
# an error into a pattern that compiles.
REJECTED = [
    r"\p{L}",
    r"\pL",
    r"[\p{L}]",
    r"[^\p{L}]",
    r"[^\p{L}a]",
    r"[a-\W]",
    r"[\w-\W]",
    r"[^\w-]\p{L}",
    r"\S\p{L}",
    r"[^a]\N{x}",
    r"[^\N{x}]",
    r"[^\b]",
    r"[^\B]",
    r"[^\A]",
    r"[^\Z]",
    r"[^\g]",
    r"[^\k<n>]",
    r"[^\1]",
    r"[^\101]",
]


@pytest.mark.parametrize("pattern", REJECTED)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_what_re_rejects_stays_rejected(pattern, flags):
    # `re` accepts `[^\b]` (a backspace) and a few others; check `re` first
    # so that this test only pins what is an error there.
    try:
        stdre.compile(pattern, flags)
    except stdre.error:
        pass
    else:
        pytest.skip("accepted by re")
    with pytest.raises(rurex.error):
        rurex.compile(pattern, flags)


@pytest.mark.parametrize(
    "pattern",
    [rb"\S", rb"\W", rb"\D", rb"[^a]", rb"[^\s]", rb"[^a-z]", rb".", rb"(?a:\S)"]
    + [rb"[\S]", rb"[^\W]", rb"(?i)[^k]", rb"\xe9", rb"[\xe9]", rb"[^\xe9]"],
)
@pytest.mark.parametrize("flags", [0, IGNORECASE, ASCII])
def test_bytes_patterns_unchanged(pattern, flags):
    # A bytes pattern keeps the engine's byte-oriented mode: every byte
    # value, as `re` reads it.
    rx_got = rurex.compile(pattern, flags)
    rx_want = stdre.compile(pattern, flags)
    for byte in range(256):
        data = bytes([byte])
        assert (rx_got.fullmatch(data) is not None) == (
            rx_want.fullmatch(data) is not None
        ), (pattern, byte)
    assert rx_got.pattern == pattern


# Classes that the engine reads differently from `re`: it nests `[` and
# reads `&&`, `--` and `~~` as set operators. The rewrite cannot model that,
# so it leaves them as written. (The whitespace before a `^` under
# `VERBOSE` was one of these: `(?x)[ ^a]` is now read as `re` reads it, see
# tests/test_verbose_class_members.py.)
ENGINE_CLASSES = [r"[[a]\S]", r"[^a--b]", r"[a[^b]]", r"[^a&&b]", r"[^a~~b]"]


@pytest.mark.parametrize("pattern", ENGINE_CLASSES)
@pytest.mark.parametrize("flags", [ASCII, ASCII | IGNORECASE])
def test_engine_classes_fail_as_written(pattern, flags):
    # The error is the positioned one for the text the user wrote, not the
    # engine's message about the rewritten text.
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern, flags)
    err = got.value
    assert err.pattern == pattern
    assert err.pos is not None
    assert err.lineno is not None
    assert err.colno is not None
    assert "(?u" not in err.msg
    assert "\\x09" not in err.msg
    assert "regex parse error" not in err.msg


@pytest.mark.parametrize("pattern", ENGINE_CLASSES[:1])
def test_set_with_an_engine_class_fails_as_written(pattern):
    with pytest.raises(rurex.error) as got:
        rurex.compile_set([r"a", pattern], ASCII)
    assert got.value.pos is not None
    assert "(?u" not in got.value.msg
    assert "regex parse error" not in got.value.msg


@pytest.mark.parametrize("pattern", [r"[[a].]", r"[a&&.]", r"[a--.]"])
def test_dot_in_an_engine_class_stays_a_member(pattern):
    # `.` inside a class is a character of the class, not a wildcard.
    got = rurex.compile(pattern, ASCII)
    plain = rurex.compile(pattern)
    for ch in PROBES + ["ab", "a.", "u"]:
        assert (got.fullmatch(ch) is None) == (plain.fullmatch(ch) is None), ascii(ch)


# A pattern the engine refuses for its size, not its syntax: the error is
# the engine's, without a position, whatever the rewrite did to the text.
TOO_BIG = [r"(?:\S{1000}){1000}", r"(?:.{1000}){1000}", r"(?:[^a]{1000}){1000}"]


@pytest.mark.parametrize("pattern", TOO_BIG)
def test_size_limit_error_is_the_engines(pattern):
    with pytest.raises(rurex.error) as got:
        rurex.compile(pattern, ASCII)
    assert "size limit" in got.value.msg
    assert got.value.pos is None


@pytest.mark.parametrize("pattern", TOO_BIG)
def test_set_size_limit_error_is_the_engines(pattern):
    with pytest.raises(rurex.error) as got:
        rurex.compile_set(["a", pattern], ASCII)
    assert "size limit" in got.value.msg
    assert got.value.pos is None


@pytest.mark.parametrize("flags", [0, ASCII])
@pytest.mark.parametrize("too_big", TOO_BIG)
@pytest.mark.parametrize("bad_first", [False, True])
def test_set_reports_a_syntax_error_behind_a_size_limit(flags, too_big, bad_first):
    # A syntax error is reported in preference to a size limit, wherever
    # the two patterns sit in the set, as it was before the set was built
    # first.
    patterns = [too_big, r"[z-a]"]
    if bad_first:
        patterns.reverse()
    with pytest.raises(rurex.error) as got:
        rurex.compile_set(patterns, flags)
    assert got.value.pattern == r"[z-a]"
    assert got.value.msg == "bad character range z-a"
    assert got.value.pos == 1


@pytest.mark.parametrize("pattern", [r".", r"\xFF", r"[^a]", r"\S", r"\w", r"[\xe9a]"])
def test_a_written_non_unicode_group_reads_like_a_scoped_ascii_group(pattern):
    # The scan cannot tell a `(?-u:` that the user wrote from the one
    # `inline_adjust` writes for `(?a:`, so both are non-Unicode regions.
    # `re` rejects `(?-u:`; its `(?a:` twin is the oracle.
    got = rurex.compile(f"(?-u:{pattern})")
    want = stdre.compile(f"(?a:{pattern})")
    for ch in PROBES + ["\n"]:
        assert (got.fullmatch(ch) is None) == (want.fullmatch(ch) is None), ascii(ch)


def test_a_written_non_unicode_dot_and_high_escape_are_characters():
    assert rurex.compile(r"(?-u:.)").fullmatch("\u20ac")
    assert rurex.compile(r"(?-u:\xFF)").fullmatch("\u00ff")
    assert not rurex.compile(r"(?-u:\xFF)").fullmatch("\u00fe")
