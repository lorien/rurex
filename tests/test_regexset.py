"""Tests for rurex.RegexSet: single-pass multi-pattern membership."""

import pytest

import rurex


def test_membership_and_ordering():
    s = rurex.compile_set([r"\d+", r"[a-z]+", r"foo"])
    assert s.is_match("abc 12") is True
    assert s.matches("abc 12") == [True, True, False]
    assert s.matches("---") == [False, False, False]
    assert s.is_match("---") is False


def test_overlapping_hits():
    s = rurex.compile_set([r"a", r"ab", r"b", r"abc"])
    assert s.matches("xabcy") == [True, True, True, True]


def test_empty_set():
    s = rurex.compile_set([])
    assert s.is_match("anything") is False
    assert s.matches("anything") == []


def test_empty_set_matches_nothing_on_a_stand_in_collision_haystack():
    # A surrogate plus a stand-in-block character cannot be transcoded,
    # but an empty set has nothing to match, so it never reads it.
    h = "\ud800\U000f0000"
    s = rurex.compile_set([])
    assert s.is_match(h) is False
    assert s.matches(h) == []
    # The haystack is still validated: the same TypeErrors as a
    # non-empty set (api.md, "RegexSet objects").
    for bad in (42, None, b"x"):
        with pytest.raises(TypeError):
            s.is_match(bad)
        with pytest.raises(TypeError):
            s.matches(bad)


def test_flags_apply_to_all_patterns():
    s = rurex.compile_set([r"foo", r"bar"], rurex.IGNORECASE)
    assert s.matches("FOO BaR") == [True, True]


def test_generator_input():
    s = rurex.compile_set(p for p in [r"x", r"y"])
    assert s.matches("y") == [False, True]


def test_bytes_mode():
    s = rurex.compile_set([rb"\w+", rb"\d+"])
    assert s.matches(b"foo123") == [True, True]
    assert s.is_match(b" ") is False


def test_flag_errors_mirror_compile():
    with pytest.raises(ValueError, match="cannot use UNICODE flag with a bytes pattern"):
        rurex.compile_set([rb"a"], rurex.U)
    with pytest.raises(ValueError, match="ASCII and UNICODE flags are incompatible"):
        rurex.compile_set(["a"], rurex.A | rurex.U)


def test_syntax_error_attributes_point_at_failing_pattern():
    with pytest.raises(rurex.error) as excinfo:
        rurex.compile_set(["ok", "(a"])
    err = excinfo.value
    assert err.pattern == "(a"
    assert err.msg == "missing ), unterminated subpattern"
    assert err.pos == 0


def test_type_errors():
    with pytest.raises(TypeError, match="patterns must be all str or all bytes"):
        rurex.compile_set(["a", b"b"])
    with pytest.raises(TypeError, match="patterns must be an iterable"):
        rurex.compile_set(42)
    with pytest.raises(TypeError, match="patterns must be str or bytes"):
        rurex.compile_set(["a", 3])
    with pytest.raises(TypeError, match="cannot use a string pattern on a bytes-like object"):
        rurex.compile_set(["a"]).is_match(b"a")
    with pytest.raises(TypeError, match="cannot use a bytes pattern on a string-like object"):
        rurex.compile_set([rb"a"]).matches("a")


def test_non_utf8_bytes_pattern():
    with pytest.raises(rurex.error, match="not valid UTF-8"):
        rurex.compile_set([b"a\xffb"])
    # \xNN escapes produce raw-byte matching under the ASCII default.
    assert rurex.compile_set([rb"a\xffb"]).is_match(b"a\xffb") is True
    assert rurex.compile_set([rb"\xff"]).is_match(b"\xff") is True


# Twenty patterns that compile alone but exceed the engine's size limit
# together.
TOO_BIG_TOGETHER = [("abcdefghij" * 5000) + str(i) for i in range(20)]


@pytest.mark.parametrize("make", [list, tuple, iter])
@pytest.mark.parametrize("as_bytes", [False, True])
def test_set_level_error_names_no_pattern(make, as_bytes):
    # The engine rejects the set as a whole, so no single pattern is at
    # fault: `pattern` is None, as `re.error.pattern` is text or None and
    # never the container, and there is no position.
    patterns = [p.encode() if as_bytes else p for p in TOO_BIG_TOGETHER]
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set(make(patterns))
    assert str(raised.value) == "Compiled regex exceeds size limit of 10485760 bytes."
    assert raised.value.msg == str(raised.value)
    assert raised.value.pattern is None
    assert (raised.value.pos, raised.value.lineno, raised.value.colno) == (None, None, None)


@pytest.mark.parametrize("make", [list, tuple, iter])
def test_pattern_level_error_still_names_its_pattern(make):
    with pytest.raises(rurex.PatternError) as raised:
        rurex.compile_set(make(["a", "(", "b"]))
    assert raised.value.pattern == "("
    assert raised.value.pos == 0
