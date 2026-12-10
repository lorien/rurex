"""The stacked-quantifier scan reads a pattern the way `re` does
(ADR-0040): `VERBOSE` space, braced escapes, counted quantifiers and
flag groups. `compile_set` runs the same scan on each pattern."""

import re as stdre
import sys

import pytest

import rurex

# `re` reads `*+` as possessive from Python 3.11; before that it is
# `multiple repeat`, so a comparison with `re` has no answer to compare.
POSSESSIVE_IN_RE = sys.version_info >= (3, 11)

# Some patterns here are possessive; `test_possessive_warning.py` tests the
# warning, so these tests do not fail under an error filter.
pytestmark = pytest.mark.filterwarnings("ignore::rurex.PossessiveQuantifierWarning")


@pytest.mark.parametrize(
    ("pattern", "flags", "position"),
    [
        ("a* +", rurex.VERBOSE, 3),
        ("a* ?", rurex.VERBOSE, 3),
        ("a+ +", rurex.VERBOSE, 3),
        ("a{2} +", rurex.VERBOSE, 5),
        ("a*   # comment\n +  b", rurex.VERBOSE, 16),
        ("(?x)a* +", 0, 3),
        ("(?x:a* +)", 0, 7),
        ("(?x)(?:a* +)", 0, 6),
    ],
)
def test_verbose_space_before_a_modifier_is_a_second_repeat(pattern, flags, position):
    # `re` reads the `+` or `?` modifier only as the character right after
    # the quantifier; whitespace or a comment in between makes it another
    # repeat. The position is the one `multiple repeat` always reports.
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile(pattern, flags)
    assert raised.value.msg == "multiple repeat"
    assert raised.value.pos == position
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern, int(flags))
    assert theirs.value.msg == "multiple repeat"


def test_verbose_skips_whitespace_and_comments_elsewhere():
    rurex.compile("a   # comment\n *+  b", rurex.VERBOSE)


@pytest.mark.parametrize("pattern", ["a* *", "a* # note\n *"])
def test_verbose_flag_rejects_stacked_quantifiers_like_re(pattern):
    # The VERBOSE argument reaches the repeat scan, as inline `(?x)` did.
    for text, flags in [(pattern, rurex.VERBOSE), ("(?x)" + pattern, 0)]:
        with pytest.raises(rurex.PatternError, match="multiple repeat"):
            rurex.compile(text, flags)
        with pytest.raises(stdre.error, match="multiple repeat"):
            stdre.compile(text, int(flags))


@pytest.mark.parametrize(
    ("pattern", "outcome"),
    [
        ("(?x:a *+)", "compiles"),
        ("(?x)(?-x:a* +)", "compiles"),
        ("(?x)(?-x:a* *)", "compiles"),
        ("(?x)a(?-x:b* +)", "compiles"),
        ("(?x)(?-x:a)* +", "multiple repeat"),
        ("(?x:a)* +", "compiles"),
        ("(?x:a)(?-x:b* +)", "compiles"),
        ("(?x:a* *)", "multiple repeat"),
    ],
)
def test_scoped_verbose_decides_whether_a_space_is_ignored(pattern, outcome):
    if outcome == "multiple repeat":
        with pytest.raises(rurex.PatternError, match="multiple repeat"):
            rurex.compile(pattern)
    else:
        rurex.compile(pattern)


def test_vertical_tab_is_verbose_space():
    rurex.compile("a\x0b*+", rurex.VERBOSE)
    for pattern in ["a*\x0b+", "a*\x0b?", "a*\x0b*"]:
        with pytest.raises(rurex.PatternError, match="multiple repeat"):
            rurex.compile(pattern, rurex.VERBOSE)
    with pytest.raises(rurex.PatternError, match="multiple repeat"):
        rurex.compile("(?x)a*\x0b*")
    # `re` ignores it before a leading global flag group too.
    assert rurex.compile("\x0b(?i)a", rurex.VERBOSE).flags & rurex.IGNORECASE


@pytest.mark.parametrize("pattern", [r"\x{41}+", r"\u{2603}+", r"\U{1F600}+", r"\x{41}*", r"\x{41}{2}"])
def test_braced_escape_is_not_a_quantifier(pattern):
    # The engine's `\x{..}` escape is one atom, so its braces are no
    # counted repetition and no false `multiple repeat`.
    rurex.compile(pattern)


@pytest.mark.parametrize("pattern", ["a{2}1+", "a{2}}+", "a{2}1*", "a{2}}*", "a{2,3}1+"])
def test_counted_quantifier_ends_at_its_first_brace(pattern):
    # `re` reads the text after `}` as ordinary characters.
    rurex.compile(pattern)
    stdre.compile(pattern)


@pytest.mark.parametrize(
    "pattern",
    ["(?:**)", "(?P<n>**)", "(?i:**)", "(?x:**)", "(?:*)", "(?P<n>?)", "(?i:*)", "(?:+*)"],
)
def test_repeat_after_a_group_opener_is_nothing_to_repeat(pattern):
    # An opener holds nothing yet, so the first operator has nothing to
    # repeat and is no second repeat. The error is `re`'s, position
    # included: the pattern has no leading flag group to move offsets.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern)
    assert theirs.value.msg == "nothing to repeat"
    with pytest.raises(rurex.PatternError) as ours:
        rurex.compile(pattern)
    assert str(ours.value) == str(theirs.value)


@pytest.mark.parametrize("pattern", ["(?=**)", "(?!**)", "(?<=**)", "(?<!**)"])
def test_repeat_after_a_look_around_opener_gets_the_engines_rejection(pattern):
    # The engine has no look-around, and the scan no longer calls the
    # operators after the opener a second repeat.
    with pytest.raises(rurex.PatternError, match="look-around"):
        rurex.compile(pattern)


@pytest.mark.parametrize(
    "pattern", ["a*{,3}", "a*{,}", "a+{,3}", "a{,3}{2}", "a{,}*", "a{1,2}{,3}", "a*?{,3}"]
)
def test_counted_quantifier_may_omit_its_minimum(pattern):
    # `re` reads `{,n}` as `{0,n}`, so a quantifier after it is a second
    # repeat. A lone `a{,3}` is not tested: the engine reads that `{`
    # differently from `re` and answers with its own error.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern)
    assert theirs.value.msg == "multiple repeat"
    with pytest.raises(rurex.PatternError) as ours:
        rurex.compile(pattern)
    assert str(ours.value) == str(theirs.value)


@pytest.mark.parametrize("flags", [0, rurex.VERBOSE])
@pytest.mark.parametrize(
    "pattern",
    ["a{2,3*", "a*{2,3", "a*{2,", "a*{2", "a*{", "a*{ 2}", "a*{2 }", "a*{2, 3}", "a*{x}"],
)
def test_brace_that_re_reads_as_text_is_no_quantifier(pattern, flags):
    # `re` reads `{` as a quantifier only up to a closing `}` of digits and
    # a comma, with no space even under `VERBOSE`. Anything else is a
    # literal `{`, so the scan finds no second repeat. What the engine
    # says about such a brace is its own answer.
    stdre.compile(pattern, int(flags))
    try:
        rurex.compile(pattern, flags)
    except rurex.PatternError as raised:
        assert raised.msg != "multiple repeat"


def test_unterminated_brace_does_not_hide_a_later_repeat():
    # `{2,3` is text, so the `*` after it is the first repeat and `{1}` is
    # the second.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile("a{2,3*{1}")
    with pytest.raises(rurex.PatternError) as ours:
        rurex.compile("a{2,3*{1}")
    assert theirs.value.msg == "multiple repeat"
    assert str(ours.value) == str(theirs.value)


@pytest.mark.parametrize(
    ("pattern", "ours", "theirs"),
    [
        ("?[a]{2,3}{2}", ("multiple repeat", 9), ("nothing to repeat", 0)),
        (")[a]**", ("multiple repeat", 5), ("unbalanced parenthesis", 0)),
        ("\\x[a]**", ("multiple repeat", 6), ("incomplete escape \\x", 0)),
    ],
)
def test_a_later_repeat_hides_the_first_error(pattern, ours, theirs):
    # The scan runs before the engine and the validator (ADR-0040), so it
    # reports the later stacked quantifier when `re` reports an earlier
    # error. These pin the order for `compile` and for a pattern of a set.
    with pytest.raises(rurex.PatternError) as single:
        rurex.compile(pattern)
    assert (single.value.msg, single.value.pos) == ours
    assert single.value.pattern == pattern
    with pytest.raises(rurex.PatternError) as in_set:
        rurex.compile_set([pattern])
    assert (in_set.value.msg, in_set.value.pos) == ours
    assert in_set.value.pattern == pattern
    with pytest.raises(stdre.error) as re_raised:
        stdre.compile(pattern)
    assert (re_raised.value.msg, re_raised.value.pos) == theirs


@pytest.mark.skipif(
    sys.version_info < (3, 11), reason="re before 3.11 only warns about mid-pattern global flags"
)
@pytest.mark.parametrize("flags", [0, rurex.VERBOSE])
@pytest.mark.parametrize(
    "pattern",
    [
        "( (?i)a)",
        "(\x0b(?i)a)",
        "(?x)( (?i)a)",
        "(?x)(\x0b(?i)a)",
        "# c\n( (?i)a)",
        "((?i)a)",
        "(?:(?i)foo)",
        "a|((?i)b)",
    ],
)
def test_global_flags_after_a_bare_paren_are_not_at_the_start(pattern, flags):
    # A `(` starts a group, so `re` rejects a global flag group after it,
    # whatever verbose space lies between them, and in a plain group, a
    # non-capturing group or an alternative.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern, int(flags))
    for text in (pattern, pattern.encode()):
        with pytest.raises(rurex.PatternError) as ours:
            rurex.compile(text, flags)
        assert (ours.value.msg, ours.value.pos, ours.value.lineno, ours.value.colno) == (
            theirs.value.msg,
            theirs.value.pos,
            theirs.value.lineno,
            theirs.value.colno,
        )


@pytest.mark.parametrize(
    "pattern",
    ["(?i)(?x)a", " (?i)(?x)a", "\x0b(?i)a", "# c\n(?i)a", "(?x) (?i)a", "(?i) (?x)a"],
)
def test_leading_global_flags_still_fold(pattern):
    for text in (pattern, pattern.encode()):
        ours = rurex.compile(text, rurex.VERBOSE)
        assert ours.flags == stdre.compile(text, stdre.VERBOSE).flags


@pytest.mark.parametrize("pattern", ["(?i)**", "(?x)**", "(?u)**"])
def test_repeat_after_a_self_closed_flag_group_is_nothing_to_repeat(pattern):
    # `(?flags)` is no atom, so the first operator has nothing to repeat
    # and `re` does not call it a second repeat.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern)
    assert theirs.value.msg == "nothing to repeat"
    with pytest.raises(rurex.PatternError) as single:
        rurex.compile(pattern)
    assert single.value.msg == "nothing to repeat"


@pytest.mark.parametrize(
    ("patterns", "flags"),
    [
        (["b", "a**"], 0),
        (["a*{1,2}"], 0),
        ([b"a**"], 0),
        (["a* *"], rurex.VERBOSE),
        (["(?x:a* +)"], 0),
        (["(?:a|b)*{2}"], 0),
    ],
)
def test_compile_set_rejects_stacked_quantifiers_like_compile(patterns, flags):
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set(patterns, flags)
    with pytest.raises(rurex.PatternError) as single:
        rurex.compile(patterns[-1], flags)
    assert str(raised.value).startswith("multiple repeat")
    assert str(raised.value) == str(single.value)


def test_compile_set_verbose_follows_the_flag_and_scoped_groups():
    rurex.compile_set(["a *+"], rurex.VERBOSE)
    rurex.compile_set(["(?x:a *+)"])
    rurex.compile_set(["(?x)(?-x:a* *)"])


@pytest.mark.parametrize(
    ("pattern", "outcome"),
    [
        ("(?x)a *+", "compiles possessive"),
        ("(?x)a # *+ note\n b", "compiles"),
        ("(?x)a* *", "multiple repeat"),
    ],
)
def test_compile_set_leading_inline_verbose_is_read_like_re(pattern, outcome):
    # A leading `(?x)` turns verbose mode on for the scan: it skips the
    # space and the comment, and reads `* *` as a second repeat.
    if outcome == "multiple repeat":
        with pytest.raises(rurex.PatternError) as ours:
            rurex.compile_set([pattern])
        with pytest.raises(stdre.error) as theirs:
            stdre.compile(pattern)
        assert str(ours.value) == str(theirs.value)
        return
    rurex.compile_set([pattern])
    if outcome == "compiles" or POSSESSIVE_IN_RE:
        stdre.compile(pattern)


def test_compile_set_multiple_repeat_error_names_the_stacked_pattern():
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set(["a", "b**", "c"])
    assert raised.value.msg == "multiple repeat"
    assert raised.value.pattern == "b**"
    assert raised.value.pos == 2
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set([b"a", b"b**"])
    assert raised.value.pattern == b"b**"


def test_compile_set_error_position_is_in_the_pattern_as_written():
    # A set does not strip `(?i)`, so the position is in the text given, as
    # `re` reports it. `compile` reports a position in the stripped text.
    with pytest.raises(rurex.PatternError) as ours:
        rurex.compile_set(["(?i)a**"])
    with pytest.raises(stdre.error) as theirs:
        stdre.compile("(?i)a**")
    assert ours.value.pos == theirs.value.pos == 6


@pytest.mark.parametrize(
    ("patterns", "pattern", "message"),
    [
        (["(", "a**"], "(", "missing ), unterminated subpattern"),
        (["a**", "("], "a**", "multiple repeat"),
        (["ok", "(?>b)", "a**"], "(?>b)", "unknown extension ?>"),
        (["a", "b**", "(c", "d**"], "b**", "multiple repeat"),
        ([b"(", b"a**"], b"(", "missing ), unterminated subpattern"),
    ],
)
def test_compile_set_reports_the_earliest_invalid_pattern(patterns, pattern, message):
    # The engine and the scan each reject some patterns; the error is the
    # one of the first invalid pattern whichever of them finds it.
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set(patterns)
    assert raised.value.msg == message
    assert raised.value.pattern == pattern


@pytest.mark.parametrize("pattern", ["(?i)**", "(?x)**", "(?u)**"])
def test_compile_set_repeat_after_a_self_closed_flag_group_is_nothing_to_repeat(pattern):
    # The set explains the error from the text as written, so its position
    # is `re`'s.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern)
    with pytest.raises(rurex.PatternError) as in_set:
        rurex.compile_set([pattern])
    assert in_set.value.msg == "nothing to repeat"
    assert str(in_set.value) == str(theirs.value)


@pytest.mark.parametrize(
    "pattern",
    ["(?:**)", "(?P<n>**)", "(?i:**)", "a*{,3}", "a{,}*", "a{2,3*{1}", "a*{2}*"],
)
def test_compile_set_reads_openers_and_braces_like_re(pattern):
    # The set runs the scan `compile` runs, so a group opener is no atom
    # and a `{` is a quantifier only where `re` reads one. None of these
    # patterns has a leading flag group, so the positions agree.
    with pytest.raises(stdre.error) as theirs:
        stdre.compile(pattern)
    with pytest.raises(rurex.PatternError) as in_set:
        rurex.compile_set([pattern])
    assert str(in_set.value) == str(theirs.value)
