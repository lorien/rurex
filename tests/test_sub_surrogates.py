"""`sub`/`subn` and result building with lone surrogates, against `re`.

A `str` haystack with lone surrogates is matched through private-use
stand-ins (U+F0000..U+F07FF) and the surrogates are restored in the
result. Three things must hold, all compared with stdlib `re`:

- Only text copied from the haystack is restored. A replacement that
  itself holds a stand-in character keeps it.
- A lone surrogate in a replacement string, or in a callable's result,
  is an ordinary character.
- Adjacent lone high and low surrogates stay two code points; they are
  never merged into one astral character.

Source literals such as `"\\ud800\\udfff"` are fine, but the compiler
merges a source-level pair on newer Pythons, so adjacent pairs are
built with `chr()`.
"""

import re as stdre

import pytest

import rurex

HI = chr(0xD800)
LO = chr(0xDFFF)
STAND_IN = chr(0xF0000)  # what U+D800 maps to while matching
STAND_IN_TOP = chr(0xF07FF)
OUTSIDE_BLOCK = chr(0xF0800)  # shares the stand-in's UTF-8 prefix

# Each pattern must reach the code path named by its id (see
# `substitute`): the literal fast path needs a pattern that cannot match
# empty and a template with no group reference.
LITERAL = r"\s+"  # literal fast path
EMPTY = r"\s*"  # general path: can match empty
GROUP = r"(\s+)"  # general path: pattern has a group
PATTERNS = [LITERAL, EMPTY, GROUP]

RAISED = "raised"


def _call(module, pattern, repl, text, count):
    try:
        return module.compile(pattern).subn(repl, text, count)
    except Exception as e:
        return (
            RAISED,
            type(e).__name__,
            getattr(e, "msg", str(e)),
            getattr(e, "pos", None),
            getattr(e, "lineno", None),
            getattr(e, "colno", None),
        )


def assert_parity(pattern, repl, text, count=0):
    ours = _call(rurex, pattern, repl, text, count)
    ref = _call(stdre, pattern, repl, text, count)
    assert ours == ref, (ascii(ours), ascii(ref))
    if ref[0] != RAISED:
        # `==` is code-point exact; `ascii` makes a failure legible.
        assert ascii(ours[0]) == ascii(ref[0])
        assert rurex.compile(pattern).sub(repl, text, count) == ref[0]
    # The same replacement through a callable.
    if not isinstance(repl, str) or "\\" in repl:
        return
    ours = _call(rurex, pattern, lambda m: repl, text, count)
    ref = _call(stdre, pattern, lambda m: repl, text, count)
    assert ours == ref, (ascii(ours), ascii(ref))


COUNTS = [0, 1, 2]

SURROGATE_TEXTS = [
    "a" + HI + " b",
    HI + " " + LO,
    "a" + HI + " " + LO + "b  c",
    "café " + HI + " 中 ",
    "a" + HI + " b\U0001f600 c",  # UCS-4 storage
    HI + " " + OUTSIDE_BLOCK + "  " + OUTSIDE_BLOCK,  # shares the stand-in's prefix
]
PLAIN_TEXTS = ["a b  c", "", "abc", "café  中"]


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize("text", SURROGATE_TEXTS)
@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize(
    "repl",
    [
        STAND_IN,
        STAND_IN_TOP,
        OUTSIDE_BLOCK,
        "x" + STAND_IN + "y",
        STAND_IN + STAND_IN_TOP,
    ],
)
def test_stand_in_in_replacement_is_kept(repl, pattern, text, count):
    assert_parity(pattern, repl, text, count)


@pytest.mark.parametrize("pattern", [r"(\S+)", r"(\S*)"])
@pytest.mark.parametrize("count", COUNTS)
def test_stand_in_replacement_next_to_group_copy(pattern, count):
    text = HI + " x" + LO
    assert_parity(pattern, STAND_IN + r"\1" + OUTSIDE_BLOCK + r"\g<0>", text, count)


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize("text", SURROGATE_TEXTS + PLAIN_TEXTS)
@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize(
    "repl",
    [
        HI,
        LO,
        "x" + HI + "y",
        HI + LO,  # adjacent in the replacement: stays two code points
        LO + HI,
    ],
)
def test_lone_surrogate_in_replacement(repl, pattern, text, count):
    assert_parity(pattern, repl, text, count)


@pytest.mark.parametrize("text", SURROGATE_TEXTS + PLAIN_TEXTS)
def test_lone_surrogate_in_replacement_with_group_reference(text):
    assert_parity(GROUP, HI + r"\1" + LO, text)
    assert_parity(r"(\S+)", r"\1" + HI, text)


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize("pattern", PATTERNS)
def test_callable_result_with_surrogate_or_stand_in(pattern, count):
    text = "a" + HI + " b  c"
    for result in [HI, LO, HI + LO, STAND_IN, "x" + HI + STAND_IN + LO]:
        ours = rurex.compile(pattern).subn(lambda m: result, text, count)
        ref = stdre.compile(pattern).subn(lambda m: result, text, count)
        assert ours == ref, (ascii(ours), ascii(ref))


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize("result", [b"x", 1])
def test_callable_non_str_result_raises_type_error(pattern, result, count):
    # The messages differ (`re` reports it from a join), the type does not.
    for module in (rurex, stdre):
        with pytest.raises(TypeError):
            module.compile(pattern).subn(lambda m: result, "a b", count)


@pytest.mark.parametrize("count", COUNTS)
@pytest.mark.parametrize("repl", ["", "-"])
@pytest.mark.parametrize("pattern", PATTERNS)
def test_adjacent_surrogates_are_not_merged(pattern, repl, count):
    # Removing the text between a high and a low surrogate makes them
    # neighbours; `re` keeps two code points.
    assert_parity(pattern, repl, "a" + HI + " " + LO + "b  c", count)
    assert_parity(pattern, repl, HI + " " + LO, count)
    assert_parity(pattern, repl, LO + " " + HI, count)


@pytest.mark.parametrize("count", COUNTS)
def test_adjacent_surrogates_in_group_copies(count):
    # A group copy followed by another copy, or by a literal surrogate.
    text = HI + "  " + LO
    assert_parity(r"(\S+)\s*", r"\1", text, count)
    assert_parity(r"(\S+)\s*", r"\1" + LO, text, count)
    assert_parity(r"(\S+)\s*", r"\g<0>", text, count)


def test_callable_adjacent_surrogates():
    text = "a" + HI + " " + LO + "b"
    ours = rurex.compile(r"\s+").sub(lambda m: "", text)
    ref = stdre.compile(r"\s+").sub(lambda m: "", text)
    assert ours == ref
    assert [ord(c) for c in ours] == [ord(c) for c in ref]


@pytest.mark.parametrize("pattern", [r"(\S)\s*", r"(\S+)", r"(\S)|\s"])
def test_group_copy_of_a_surrogate(pattern):
    text = "a" + HI + " " + LO + HI
    assert_parity(pattern, r"[\1]", text)
    assert_parity(pattern, r"\g<0>.", text)


def test_unmapped_haystack_is_unchanged():
    assert_parity(LITERAL, STAND_IN, "a b")
    assert_parity(GROUP, r"\1" + STAND_IN, "a b\U0001f600 c")


@pytest.mark.parametrize(
    "repl",
    [
        HI + r"\2",  # invalid group reference
        "x" + HI + LO + HI + r"\q",  # bad escape
        "\u00e9" + HI + "\n" + HI + r"\g<1",  # unterminated name, after a newline
        HI + r"\g<name>",  # unknown group name (IndexError)
        HI * 3 + r"\1\2",
    ],
)
def test_template_error_position_counts_surrogates_as_characters(repl):
    ours = _call(rurex, r"(a)", repl, "a", 0)
    ref = _call(stdre, r"(a)", repl, "a", 0)
    assert ref[0] == RAISED
    assert ours == ref


def _template_error(call):
    try:
        return call()
    except Exception as e:
        return (getattr(e, "msg", str(e)), getattr(e, "pos", None))


@pytest.mark.parametrize("repl", ["\\g<" + HI + ">", "\\g<a" + HI + ">"])
def test_malformed_group_name_with_surrogate(repl):
    # A lone surrogate in a malformed name is shown by its Python repr,
    # not as U+FFFD, through sub, subn and Match.expand.
    for attr in ("sub", "subn"):
        ours = _template_error(lambda: getattr(rurex, attr)("(a)", repl, "a"))
        ref = _template_error(lambda: getattr(stdre, attr)("(a)", repl, "a"))
        assert ours == ref
        assert "\\ud800" in ours[0] and ours[1] == 3
    ours = _template_error(lambda: rurex.match("(a)", "a").expand(repl))
    ref = _template_error(lambda: stdre.match("(a)", "a").expand(repl))
    assert ours == ref
    assert "\\ud800" in ours[0] and ours[1] == 3


def _hay():
    return "a" + HI + LO + "b" + HI + LO


def test_findall_keeps_adjacent_surrogates():
    for pattern in [r".+", r"(.)(.)", r"[^b]+", r"\S+"]:
        assert rurex.findall(pattern, _hay()) == stdre.findall(pattern, _hay())


def test_split_keeps_adjacent_surrogates():
    for pattern in [r"b", r"(b)", r"a"]:
        ours = rurex.compile(pattern).split(_hay())
        assert ours == stdre.compile(pattern).split(_hay())
        assert [len(p) for p in ours] == [len(p) for p in stdre.split(pattern, _hay())]


def test_match_accessors_keep_adjacent_surrogates():
    pattern = r"(?P<x>.)(.)(?:b)?"
    ours = rurex.search(pattern, _hay())
    ref = stdre.search(pattern, _hay())
    assert ours.group() == ref.group()
    assert ours.group(1, 2) == ref.group(1, 2)
    assert ours.groups() == ref.groups()
    assert ours.groupdict() == ref.groupdict()
    assert ours[0] == ref[0]
    big = rurex.search(r".+", _hay())
    assert big.group() == _hay()
    assert len(big.group()) == len(_hay())


def test_finditer_and_scanner_keep_adjacent_surrogates():
    ours = [m.group() for m in rurex.finditer(r"[^b]+", _hay())]
    ref = [m.group() for m in stdre.finditer(r"[^b]+", _hay())]
    assert ours == ref


@pytest.mark.parametrize("pattern", PATTERNS)
@pytest.mark.parametrize("repl", ["-", STAND_IN, HI])
def test_real_stand_in_char_in_unmapped_haystack_is_kept(pattern, repl):
    # No lone surrogate, so nothing is mapped and nothing may be restored.
    for text in [
        STAND_IN + " " + STAND_IN,
        "a" + STAND_IN_TOP + "  " + STAND_IN + "b",
    ]:
        assert_parity(pattern, repl, text)
        assert_parity(pattern, repl, text, 1)
    assert_parity(r"(\S+)", r"\1\1", STAND_IN + " " + STAND_IN)


def test_group_copy_keeps_char_outside_the_block_in_mapped_haystack():
    text = HI + " " + OUTSIDE_BLOCK + " " + LO
    assert_parity(r"(\S+)", r"[\1]", text)
    assert_parity(r"(\S+)", r"\g<0>" + OUTSIDE_BLOCK, text)


# Past 32 KiB the literal path releases the GIL around the engine.
LARGE = ("a" + HI + " bb\u00e9  " + LO + "c\t" + OUTSIDE_BLOCK + "  ") * 6000


@pytest.mark.parametrize("count", [0, 5000])
@pytest.mark.parametrize(
    ("pattern", "repl"),
    [
        (LITERAL, ""),
        (LITERAL, "-" + HI),
        (LITERAL, STAND_IN),
        (EMPTY, "-"),
        (GROUP, r"\1\1" + HI),
        (r"(\S+)", STAND_IN + r"[\1]"),
    ],
)
def test_large_haystack(pattern, repl, count):
    assert len(LARGE) > 32 * 1024
    assert_parity(pattern, repl, LARGE, count)


@pytest.mark.parametrize("pattern", [LITERAL, EMPTY, GROUP])
def test_large_haystack_callable(pattern):
    ours = rurex.compile(pattern).subn(lambda m: "-" + HI + STAND_IN, LARGE)
    ref = stdre.compile(pattern).subn(lambda m: "-" + HI + STAND_IN, LARGE)
    assert ours == ref
