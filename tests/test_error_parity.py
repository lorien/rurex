"""Error-message and position parity: rurex targets the Python
3.13+ `re` wording on EVERY interpreter version (that is the
documented contract; see api.md). The EXPECTED tables below are
recorded from Python 3.13 and validated live against 3.13/3.14/3.15
in CI. On 3.13+ the local stdlib is additionally compared live, as a
cross-check of the tables themselves.

The historic `re.error` name is used for stdlib exceptions: it exists
on every supported Python (pre-3.13 has no `re.PatternError`)."""

import re as stdre
import sys

import pytest

import rurex

EXPECTED = {
    '[': ('unterminated character set', 0),
    '[^': ('unterminated character set', 0),
    '[a': ('unterminated character set', 0),
    '[a-': ('unterminated character set', 0),
    '[\\w-b]': ('bad character range \\w-b', 1),
    '[a-\\w]': ('bad character range a-\\w', 1),
    '[b-a]': ('bad character range b-a', 1),
    '[a-\\]]': ('bad character range a-\\]', 1),
    '*': ('nothing to repeat', 0),
    '+': ('nothing to repeat', 0),
    '?': ('nothing to repeat', 0),
    '{1,2}': ('nothing to repeat', 0),
    '*?': ('nothing to repeat', 0),
    '(?:*)': ('nothing to repeat', 3),
    '(?:+)': ('nothing to repeat', 3),
    '(?:(?{1,2}))': ('unknown extension ?{', 4),
    '\\': ('bad escape (end of pattern)', 0),
    '\\x': ('incomplete escape \\x', 0),
    '\\p{foo}': ('bad escape \\p', 0),
    '(': ('missing ), unterminated subpattern', 0),
    '(a': ('missing ), unterminated subpattern', 0),
    '(?': ('unexpected end of pattern', 2),
    'a)': ('unbalanced parenthesis', 1),
    '(a))': ('unbalanced parenthesis', 3),
    '(a)))': ('unbalanced parenthesis', 3),
    'a**': ('multiple repeat', 2),
    'a*{1,2}': ('multiple repeat', 2),
    '(a)**': ('multiple repeat', 4),
    'a{1,2}{3,4}': ('multiple repeat', 6),
    'a+*': ('multiple repeat', 2),
    '[a]**': ('multiple repeat', 4),
    'a{2}{3}': ('multiple repeat', 4),
    'a(?i)b': ('global flags not at the start of the expression', 1),
    '(?i)a(?m)b': ('global flags not at the start of the expression', 5),
    'b(?s)': ('global flags not at the start of the expression', 1),
    'a(?x)b': ('global flags not at the start of the expression', 1),
    '(?P<foo': ('missing >, unterminated name', 4),
    '(?P<': ('missing group name', 4),
    '(?P<foo>': ('missing ), unterminated subpattern', 0),
    '(?P<>x)': ('missing group name', 4),
    '(?P<1>x)': ("bad character in group name '1'", 4),
    '(?P<a.>x)': ("bad character in group name 'a.'", 4),
    '(?P=<foo>)': ("bad character in group name '<foo>'", 4),
    '(?P<?foo>)': ("bad character in group name '?foo'", 4),
    '(?P<a x>x)': ("bad character in group name 'a x'", 4),
    '(?P=': ('missing group name', 4),
    '(?P=)': ('missing group name', 4),
    '(?P=1)': ("bad character in group name '1'", 4),
    '(?P=a)': ("unknown group name 'a'", 4),
    '(?P=a1)': ("unknown group name 'a1'", 4),
    '(?P=a.)': ("bad character in group name 'a.'", 4),
    '(?Pxy)': ('unknown extension ?Px', 1),
    '(?Z)': ('unknown extension ?Z', 1),
    '(?y)': ('unknown extension ?y', 1),
    '(?<(a)': ('unknown extension ?<(', 1),
    '(?#comment': ('missing ), unterminated comment', 0),
    'a(?Z)': ('unknown extension ?Z', 2),
    '(?P<foo>x)(?P<foo>y)': ("redefinition of group name 'foo' as group 2; was group 1", 14),
    '(a)(?P<x>b)(?P<x>c)': ("redefinition of group name 'x' as group 3; was group 2", 15),
    '(?P<a>)(?P=a': ('missing ), unterminated name', 11),
    '(?P<a>(?P=a))': ('cannot refer to an open group', 10),
}

TEMPLATE_EXPECTED = {
    '\\400': ('octal escape value \\400 outside of range 0-0o377', 0),
    '\\777': ('octal escape value \\777 outside of range 0-0o377', 0),
    '\\123': None,
    '\\0': None,
    '\\g<1073741823>': ('invalid group reference 1073741823', 3),
    '\\g<1a>': ("bad character in group name '1a'", 3),
    '\\g<-1>': ("bad character in group name '-1'", 3),
    '\\g<>': ('missing group name', 3),
    '\\g<1.5>': ("bad character in group name '1.5'", 3),
    '\\g< 1>': ("bad character in group name ' 1'", 3),
    '\\g<+1>': ("bad character in group name '+1'", 3),
    '\\g<1 >': ("bad character in group name '1 '", 3),
    '\\g<a-b>': ("bad character in group name 'a-b'", 3),
    '\\g<0x1>': ("bad character in group name '0x1'", 3),
    '\\g<x>': ("unknown group name 'x'", None),
    '\\g<é>': ("unknown group name 'é'", None),
}

def _live(pattern):
    try:
        stdre.compile(pattern)
        return None
    except stdre.error as e:
        return (e.msg, e.pos)


@pytest.mark.parametrize("pat", list(EXPECTED))
def test_error_parity(pat):
    try:
        rurex.compile(pat)
        ours = None
    except rurex.PatternError as e:
        ours = (e.msg, e.pos)
    assert ours == EXPECTED[pat], (pat, ours, EXPECTED[pat])
    if sys.version_info >= (3, 13):
        assert _live(pat) == EXPECTED[pat], (
            pat,
            "recorded table drifted from this interpreter's re",
            _live(pat),
            EXPECTED[pat],
        )


def _live_sub(repl):
    try:
        stdre.sub("x", repl, "x")
        return None
    except (stdre.error, IndexError) as e:
        return (getattr(e, "msg", str(e)), getattr(e, "pos", None))


@pytest.mark.parametrize("repl", list(TEMPLATE_EXPECTED))
def test_template_error_parity(repl):
    try:
        rurex.sub("x", repl, "x")
        ours = None
    except (rurex.PatternError, IndexError) as e:
        ours = (getattr(e, "msg", str(e)), getattr(e, "pos", None))
    assert ours == TEMPLATE_EXPECTED[repl], (repl, ours, TEMPLATE_EXPECTED[repl])
    if sys.version_info >= (3, 13):
        assert _live_sub(repl) == TEMPLATE_EXPECTED[repl], (
            repl,
            "recorded table drifted from this interpreter's re",
            _live_sub(repl),
            TEMPLATE_EXPECTED[repl],
        )


def test_template_malformed_names_cover_expand_sub_and_bytes():
    m = rurex.match(r"(a)", "a")
    with pytest.raises(rurex.PatternError) as ours:
        m.expand(r"\g<1a>")
    assert (ours.value.msg, ours.value.pos) == (
        "bad character in group name '1a'", 3)
    with pytest.raises(stdre.error) as theirs:
        stdre.match(r"(a)", "a").expand(r"\g<1a>")
    assert str(ours.value) == str(theirs.value)
    # sub and subn share the template parser.
    for call in (
        lambda: rurex.sub("(a)", r"\g<1a>", "a"),
        lambda: rurex.subn("(a)", r"\g<1a>", "a"),
    ):
        with pytest.raises(rurex.PatternError) as raised:
            call()
        assert raised.value.msg == "bad character in group name '1a'"
    # A bytes template reports a non-ASCII name as escaped bytes.
    mb = rurex.match(b"(a)", b"a")
    with pytest.raises(rurex.PatternError) as ours:
        mb.expand(b"\\g<\xc3\xa9>")
    assert (ours.value.msg, ours.value.pos) == (
        "bad character in group name '\\xc3\\xa9'", 3)
    # Python 3.10 renders a bytes group name as latin-1 text instead of
    # escaped bytes, so compare against the live `re` only where it has
    # the 3.11+ wording (see test_bytes_group_names_are_ascii_identifiers_like_re).
    if sys.version_info >= (3, 11):
        with pytest.raises(stdre.error) as theirs:
            stdre.match(b"(a)", b"a").expand(b"\\g<\xc3\xa9>")
        assert (ours.value.msg, ours.value.pos) == (
            theirs.value.msg, theirs.value.pos)
    with pytest.raises(rurex.PatternError) as ours:
        mb.expand(b"\\g<1a>")
    assert ours.value.msg == "bad character in group name '1a'"
    # Valid unicode identifiers and valid unknown names stay IndexError.
    for tpl in ("\\g<é>", r"\g<x>"):
        with pytest.raises(IndexError, match="unknown group name"):
            m.expand(tpl)


@pytest.mark.filterwarnings("ignore::rurex.PossessiveQuantifierWarning")
def test_still_valid_patterns():
    # Guard against the rejections over-reaching.
    for pat in [
        "a*+", "a*?", "a+?", "a??", "a{1,2}?", "a{1,2}+",
        "(?i)a", "(?im)a", "(?i:a)b", "a(?i:b)", "(?a:\\w)x",
        "(?x) a", "(?x)#c\n a", "a\\*", "a\\+", "[+*]",
        r"\x41", "(a)*", "(?:a){1,2}", "x(?i:a)y",
    ]:
        rurex.compile(pat)


def test_bytes_group_names_are_ascii_identifiers_like_re():
    # A bytes pattern's group name is a bytes identifier: ASCII only.
    # The expected text is the 3.13 wording rurex targets on every
    # version; the local `re` is compared live only where it has it
    # (3.10 renders the name as latin-1 text).
    cases = {
        b"(?P<\xc3\xa9>a)": "bad character in group name '\\xc3\\xa9' at position 4",
        b"(?P<\xe6\x97\xa5>a)": "bad character in group name '\\xe6\\x97\\xa5' at position 4",
        b"(?P<1a>a)": "bad character in group name '1a' at position 4",
        b"(?P< >a)": "bad character in group name ' ' at position 4",
        b"(?P<a.>a)": "bad character in group name 'a.' at position 4",
        b"(?P<a'>a)": "bad character in group name \"a'\" at position 4",
        b"(?P<a\tb>a)": "bad character in group name 'a\\tb' at position 4",
    }
    for pat, expected in cases.items():
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        assert str(ours.value) == expected
        if sys.version_info >= (3, 13):
            with pytest.raises(stdre.error) as theirs:
                stdre.compile(pat)
            assert str(theirs.value) == expected
    # A str pattern still accepts a non-ASCII identifier.
    assert rurex.compile("(?P<é>a)").match("a").group("é") == "a"


def test_group_names_follow_isidentifier_like_re():
    # The name rule is exactly str.isidentifier(), so names re rejects are
    # rejected here with its message...
    for name in ("a\u00b2", "a\u00bd", "\u0345a", "1a", "a b", "a\tb"):
        pat = f"(?P<{name}>x)"
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value)
    # ...but the engine's capture-name characters are narrower than
    # isidentifier(): marks and join controls are rejected, though re
    # accepts them (api.md, "Semantic differences from re").
    for name in ("a\u0301", "a\u200c", "\u65e5\u200c\u200d"):
        with pytest.raises(rurex.error, match="bad character in group name"):
            rurex.compile(f"(?P<{name}>x)")


def test_multiline_error_puts_line_column_after_the_position():
    # CPython: "{msg} at position {pos} (line L, column C)".
    for pat in ("a\n(", "a\n[", "a\nb?*"):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value)
        assert (ours.value.lineno, ours.value.colno) == (
            theirs.value.lineno,
            theirs.value.colno,
        )
    # The same formatting for a template error.
    with pytest.raises(rurex.error) as ours:
        rurex.sub("(a)", "a\n\\q", "a")
    with pytest.raises(stdre.error) as theirs:
        stdre.sub("(a)", "a\n\\q", "a")
    assert str(ours.value) == str(theirs.value)


def test_min_repeat_greater_than_max_repeat_matches_re():
    for pat in (
        "a{2,1}",
        "a{2,1}?",
        "a{1000000000,1}",
        "xa{2,1}b",
        "(?P<x>a{2,1})",
        "{2,1}",
        "{2,1}?",
        "*{2,1}",
        "é{2,1}",
        b"a{2,1}",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value)
        assert (ours.value.pos, ours.value.lineno, ours.value.colno) == (
            theirs.value.pos,
            theirs.value.lineno,
            theirs.value.colno,
        )


WINDOW_METHODS = (
    "search",
    "match",
    "prefixmatch",
    "fullmatch",
    "findall",
    "finditer",
    "scanner",
    "count",
)


def test_pos_endpos_overflow_uses_cpython_ssize_message():
    # re converts pos/endpos with PyNumber_Index + PyLong_AsSsize_t, so the
    # message says ssize_t, on every windowed method and either bound.
    for name in WINDOW_METHODS:
        method = getattr(rurex.compile("a"), name)
        for args in ((2**63,), (-(2**63) - 1,), (0, 2**63)):
            with pytest.raises(OverflowError) as ours:
                method("a", *args)
            assert "C ssize_t" in str(ours.value), (name, args)
    with pytest.raises(OverflowError) as theirs:
        stdre.compile("a").search("a", 2**63)
    with pytest.raises(OverflowError) as ours:
        rurex.compile("a").search("a", 2**63)
    assert str(ours.value) == str(theirs.value)


def test_pos_endpos_keeps_the_index_protocol_errors():
    # An object whose __index__ raises keeps its own error, as in re; the
    # conversion is CPython's, not PyO3's long conversion.
    class Boom:
        def __index__(self):
            raise OverflowError("mine")

    class Nope:
        def __index__(self):
            raise ValueError("nope")

    # `prefixmatch` and `count` are rurex additions; compare only where
    # the interpreter's `re` has the method.
    shared = tuple(
        name for name in WINDOW_METHODS if hasattr(stdre.Pattern, name)
    )
    for bad in (Boom(), Nope(), 1.0, "x", None):
        for name in shared:
            # An explicit `endpos=None` is rurex's documented acceptance
            # difference (report-1797129385), so only `pos` takes it.
            windows = ((bad,),) if bad is None else ((bad,), (0, bad))
            for args in windows:
                for module in (rurex, stdre):
                    try:
                        getattr(module.compile("a"), name)("a", *args)
                    except Exception as exc:  # noqa: BLE001 - compared below
                        seen = (type(exc).__name__, str(exc))
                    else:
                        seen = ("ok",)
                    if module is rurex:
                        ours = seen
                    else:
                        theirs = seen
                assert ours == theirs, (name, args, bad, ours, theirs)
    # An in-range window, a bool and an int subclass still work.
    assert rurex.compile("b").search("abc", 0, 99).span() == (1, 2)
    assert rurex.compile("b").search("abc", True).span() == (1, 2)
    assert rurex.compile("b").search("abc", type("I", (int,), {})(1)).span() == (1, 2)


def test_window_signatures_still_show_their_defaults():
    # The pos/endpos arguments are extracted through a custom type whose
    # default is not a literal, so the text signature is written out; it
    # must keep PyO3's shape (the $self that becomes positional-only).
    import inspect

    for name in WINDOW_METHODS:
        method = rurex.Pattern.__dict__[name]
        assert method.__text_signature__ == (
            "($self, string, pos=0, endpos=None)"
        ), name
        assert str(inspect.signature(method)) == (
            "(self, /, string, pos=0, endpos=None)"
        ), name
        bound = inspect.signature(getattr(rurex.compile("a"), name))
        assert str(bound) == "(string, pos=0, endpos=None)", (name, bound)


def test_unknown_escapes_report_bad_escape_like_re():
    # CPython quotes the escape as written, at the backslash.
    for pat in (
        r"\q", r"a\q", r"[\q]", r"a[\q]b", r"\e", r"\h", r"\j", r"\y",
        r"\c", r"\E", r"\Q", r"\K", r"\G", r"\R", r"\X", b"\\q", b"[\\q]",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value)
        assert (ours.value.pos, ours.value.pattern) == (
            theirs.value.pos,
            theirs.value.pattern,
        )


def test_incomplete_hex_escape_quotes_the_escape_written():
    # CPython quotes the escape as written, at the backslash: too few
    # digits is "incomplete escape", a complete but invalid code point is
    # "bad escape". A bytes pattern only has \x, so \u/\U/\N are unknown.
    for pat in (
        r"[\x1]", r"[\u12]", r"[\U1234567]", r"[\xzz]", r"[\x]", r"[\u]",
        r"[\U]", r"[\xF]", r"a[\x1]b", r"\xzz", r"[[\x1]]",
        b"[\\x1]", b"[\\u12]", b"[\\U1234]", b"[\\N{x}]",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value), pat
        assert (ours.value.msg, ours.value.pos, ours.value.pattern) == (
            theirs.value.msg,
            theirs.value.pos,
            theirs.value.pattern,
        ), pat
    # A complete but invalid code point is "bad escape". Before 3.13 the
    # stdlib leaks an OverflowError here instead, so the expected text is
    # pinned and `re` is compared only where it has the 3.13 wording.
    invalid = {
        r"\U00110000": "bad escape \\U00110000 at position 0",
        r"[\U00110000]": "bad escape \\U00110000 at position 1",
        r"\UaBaBaBaB": "bad escape \\UaBaBaBaB at position 0",
        r"[\UaBaBaBaB]": "bad escape \\UaBaBaBaB at position 1",
    }
    for pat, expected in invalid.items():
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        assert str(ours.value) == expected, pat
        if sys.version_info >= (3, 13):
            with pytest.raises(stdre.error) as theirs:
                stdre.compile(pat)
            assert str(theirs.value) == expected, pat
    # A surrogate escape is a pattern rurex rejects by design, but the
    # message names the escape rather than calling it incomplete.
    with pytest.raises(rurex.error, match=r"bad escape \\uD800 at position 0"):
        rurex.compile("\\uD800")


def test_incomplete_escape_at_end_of_pattern_matches_re():
    # Too few hex digits at the end of the pattern is "incomplete escape
    # \X…" at the backslash; \p and \p{ are simply unknown.
    for pat in (
        r"\x1", r"\u12", r"\U1234567", r"\x", r"\u", r"\U", r"a\x1",
        r"\p", r"\p{", b"\\x1", b"\\u12", b"\\p",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value), pat
    # A dangling final backslash that immediately follows the escape is
    # reported instead of that escape's own error.
    for pat in (
        "\\x1\\", "\\q\\", "\\p\\", "\\x\\", "a\\", "a\n\\",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value), pat
        assert (ours.value.msg, ours.value.pos) == (
            theirs.value.msg,
            theirs.value.pos,
        ), pat
    # An earlier error with content before the dangling backslash still
    # wins, as in re: the tokenizer reaches it first.
    for pat in (
        "[z-a]\\", "a**bc\\", "a{2,1}bc\\", "\\qbc\\", "\\x1bc\\",
    ):
        with pytest.raises(rurex.error) as ours:
            rurex.compile(pat)
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pat)
        assert str(ours.value) == str(theirs.value), pat
    # An escaped backslash at the end is not dangling.
    assert rurex.compile("a\\\\").match("a\\")
    # The set path keeps its earliest-invalid-pattern order.
    with pytest.raises(rurex.error, match=r"missing \), unterminated subpattern"):
        rurex.compile_set(["(", "\\"])
    with pytest.raises(rurex.error, match="multiple repeat"):
        rurex.compile_set(["a**", "\\"])


# The compile step strips leading global flag groups (and the verbose
# space and comments around them) and lengthens `(?a:` to `(?-u:` before
# it reads the pattern. The validator also spells the whitespace and `#`
# members of a verbose class as longer escapes. Positions count in the
# pattern as written.


def _raised(compile_, pattern, flags=0):
    with pytest.raises((stdre.error, rurex.error)) as caught:
        compile_(pattern, flags)
    e = caught.value
    return (str(e), e.msg, e.pos, e.lineno, e.colno, e.pattern)


@pytest.mark.parametrize("encode", [str, str.encode], ids=["str", "bytes"])
@pytest.mark.parametrize(
    "pattern, pos",
    [
        ("(?i)ab(", 6),
        ("(?i)a)", 5),
        ("(?i)[a", 4),
        ("(?a:a)(", 6),
        ("(?a:a))", 6),
        ("ab(", 2),
    ],
)
def test_position_after_a_moved_offset(pattern, pos, encode):
    ours = _raised(rurex.compile, encode(pattern))
    assert ours == _raised(stdre.compile, encode(pattern))
    assert ours[2:] == (pos, 1, pos + 1, encode(pattern))


# What goes in front of the error, with the `flags` argument.
SHIFTS = [
    ("(?i)", 0),
    ("(?ms)", 0),
    ("(?a)", 0),
    ("(?i)(?m)", 0),
    ("(?x)  # note\n  ", 0),
    ("(?i)(?x)\n# one\n\n(?s) ", 0),
    ("  ", stdre.VERBOSE),
    ("\n # note\n (?i)\t(?m)\n", stdre.VERBOSE),
    ("(?a:a)", 0),
    ("(?a:a)(?a:b)(?a:c)", 0),
    ("(?a:a(?a:b\n))\n", 0),
    ("(?i)(?a:a)\n(?a:b)", 0),
    # Class members before the error, which the validator spells.
    ("(?x) ", 0),
    ("(?x)[ # ](?a:[\t#])\n", 0),
    ("# note\n[ # ](?a:[ ])", stdre.VERBOSE),
]

# One error for each place that reports a position: the global-flags
# check, the group-name, stacked-quantifier and conditional scans, then the
# `regex-syntax` pass over a pattern the engine rejected.
ERRORS = [
    "(?P<1>x)",
    "x**",
    "x\n  y*{2}",
    "(?(0)x)",
    "(x)(?(1)a|b|c)",
    "ab(",
    "a\nb)",
    "[a",
    "[b-a]",
    "x{2,1}",
    "|*",
    "\\q",
    "a\\",
    "(?Z)",
    "(?",
    "(?P<n>a)(?P<n>b)",
    "(?a:*)",
    "(?a:x",
    # Bad ranges and other errors in or after a class with members.
    "[xz-a]",
    "[xz- a]",
    "  [a -\\s]",
    "(?a:[ ][z-a])",
    "[ #]\n[ ](",
    "[a #]\\q",
    "[z-a\\",
    "[ #]a\\",
    # The engine stops before two `(?a:` that the spelled members would
    # reach past if the two maps were undone in the wrong order.
    "[    ][z-a](?a:a)(?a:b)",
    "é漢[ #](?a:é)[z- a]",
    # Non-ASCII text before the error: a `str` pattern counts characters,
    # a `bytes` pattern counts bytes.
    "é**",
    "é\n漢(?P<1>x)",
    "é(?(0)x)",
    "é\n(x)(?(1)a|b|c)",
    "é\né(",
    # `re` before 3.11 only warns about a global flag that does not lead.
    pytest.param(
        "é\né(?i)",
        marks=pytest.mark.skipif(sys.version_info < (3, 11), reason="3.11+ rule"),
    ),
]


@pytest.mark.parametrize("encode", [str, str.encode], ids=["str", "bytes"])
@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("prefix, flags", SHIFTS)
def test_position_of_each_error_source_after_a_moved_offset(
    prefix, flags, error, encode
):
    pattern = encode(prefix + error)
    assert _raised(rurex.compile, pattern, flags) == _raised(stdre.compile, pattern, flags)


# Character positions, not byte positions, for a `str` pattern.
@pytest.mark.parametrize(
    "pattern",
    [
        "(?i)é漢(?P<1>x)",
        "(?i)é漢**",
        "(?i)é漢(?(0)x)",
        "(?i)é\n漢(",
        "(?a:é)(?a:漢)\né)",
        "(?x) # é漢\n (?a:é)[",
    ],
)
def test_position_counts_characters_after_a_moved_offset(pattern):
    assert _raised(rurex.compile, pattern) == _raised(stdre.compile, pattern)


# Byte offsets for a `bytes` pattern, from the scans and the engine's path.
@pytest.mark.parametrize(
    "pattern, pos",
    [("é**", 3), ("(?i)é**", 7), ("(?i)é(", 6), ("(?a:é)\né[", 10)],
)
def test_position_counts_bytes_in_a_bytes_pattern(pattern, pos):
    pattern = pattern.encode()
    ours = _raised(rurex.compile, pattern)
    assert ours == _raised(stdre.compile, pattern)
    assert ours[2] == pos


@pytest.mark.parametrize("pattern", ["é**", "é\né**", "é\né["])
def test_compile_set_counts_bytes_in_a_bytes_pattern(pattern):
    pattern = pattern.encode()
    ours = _raised(rurex.compile_set, [pattern])
    assert ours[:5] == _raised(stdre.compile, pattern)[:5]
    assert ours[5] == pattern


@pytest.mark.parametrize("pattern", ["(?i)(?m)ab", "(?x) # c\n(?a:a)", b"(?a:a)"])
def test_compiled_pattern_keeps_the_text_as_written(pattern):
    assert rurex.compile(pattern).pattern == pattern
