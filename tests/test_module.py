"""Scaffold smoke tests for the rurex extension module."""

import pickle
import re
import sys
import types

import pytest

import rurex


def test_version():
    assert isinstance(rurex.__version__, str)
    assert re.fullmatch(r"\d+\.\d+\.\d+", rurex.__version__)


def test_escape():
    assert rurex.escape("a.b*c") == r"a\.b\*c"
    assert rurex.escape("plain") == "plain"
    assert rurex.escape("(a|b)") == r"\(a\|b\)"


def test_error_subclasses_exception():
    assert issubclass(rurex.error, Exception)


def test_patternerror_is_the_class_error_the_alias():
    # One exception class under both module attributes, like re 3.13+.
    assert rurex.error is rurex.PatternError


def test_error_class_name_follows_stdlib_re():
    # `re` names the class `error` before 3.13 and `PatternError` from
    # 3.13; rurex follows the running interpreter.
    expected = re.error.__name__
    assert expected == ("PatternError" if sys.version_info >= (3, 13) else "error")
    assert rurex.error.__name__ == expected
    assert rurex.error.__qualname__ == expected
    assert rurex.error.__module__ == "rurex"
    # Pickles by reference (`rurex.<qualname>`), so the name must resolve.
    assert pickle.loads(pickle.dumps(rurex.error)) is rurex.error
    with pytest.raises(rurex.error) as ei:
        rurex.compile("(")
    assert repr(ei.value).startswith(expected + "(")


def test_public_surface():
    allowed = (
        [
            "__version__",
            "compile",
            "compile_set",
            "escape",
            "purge",
            "search",
            "prefixmatch",
            "match",
            "fullmatch",
            "findall",
            "finditer",
            "split",
            "sub",
            "subn",
            "Pattern",
            "Scanner",
            "RegexSet",
            "Match",
            "FindIter",
            "error",
            "PatternError",
            "PossessiveQuantifierWarning",
            "RegexFlag",
        ]
        + ["I", "IGNORECASE", "M", "MULTILINE", "S", "DOTALL"]
        + ["U", "UNICODE", "X", "VERBOSE", "A", "ASCII"]
        + ["L", "LOCALE", "DEBUG", "NOFLAG"]
    )
    # PyO3 maintains __all__ on the extension module; maturin's package
    # shim re-exports the public names through it. The `counters` build
    # (ADR-0028) adds the private `_counters` and `_layout_off` (ADR-0043),
    # which are not public surface.
    private = {"_counters", "_layout_off"}
    assert sorted(n for n in rurex.__all__ if n not in private) == sorted(allowed)
    public = {name for name in dir(rurex) if not name.startswith("_")}
    # `maturin develop` installs an editable shim package whose
    # `from .rurex import *` leaks the submodule name into dir(); a real
    # wheel install does not. Ignore exactly that artifact.
    if isinstance(getattr(rurex, "rurex", None), types.ModuleType):
        public.discard("rurex")
    assert public == set(allowed) - {"__version__"}


def test_escape_differential():
    import string

    chars = string.punctuation + string.whitespace + "é造ß"
    for ch in chars:
        assert rurex.escape(ch) == re.escape(ch), ch
    for s in ["a.b*c", "", "plain", "(a|b) [x] {1,2}", "a\\b"]:
        assert rurex.escape(s) == re.escape(s)


def test_escape_bytes_differential():
    for b in [b".", b"a\xff", b"\xc3\xa9", b" \t", b"*+?[](){}^$&-#~", b""]:
        assert rurex.escape(b) == re.escape(b), b


def test_escape_type_error():
    # Same wording and type as re:escape.
    with pytest.raises(TypeError, match="need a bytes-like object"):
        rurex.escape(42)


def test_escape_keyword_is_pattern_like_re():
    # re.escape names its parameter `pattern`; a keyword call ports over.
    assert rurex.escape(pattern="a.b") == re.escape(pattern="a.b")
    with pytest.raises(TypeError):
        rurex.escape(string="a.b")


def test_regexflag_enum():
    # Mirrors re (3.11+): an IntFlag with stdlib values, short names
    # as aliases, module-prefixed str/repr, bidirectional interop with
    # plain ints and stdlib re flags.
    import enum
    import re as stdre

    assert isinstance(rurex.I, enum.IntFlag)
    assert rurex.I is rurex.IGNORECASE
    assert rurex.I.value == stdre.I.value == 2
    assert str(rurex.I) == "rurex.IGNORECASE"
    assert str(rurex.I | rurex.M) == "rurex.IGNORECASE|rurex.MULTILINE"
    assert rurex.RegexFlag.__module__ == "rurex"
    # NOFLAG is the explicit zero value, like `re.NOFLAG` (3.11+). From
    # 3.11 `IntFlag` iteration skips zero-valued members; 3.10 yields it
    # last, so the iteration check below drops zero members.
    assert rurex.NOFLAG == 0
    assert rurex.RegexFlag.NOFLAG is rurex.NOFLAG
    assert str(rurex.NOFLAG) == "rurex.NOFLAG"
    assert repr(rurex.RegexFlag(0)) == "rurex.NOFLAG"
    if hasattr(stdre, "NOFLAG"):
        assert rurex.NOFLAG == stdre.NOFLAG
        assert repr(stdre.NOFLAG) == "re.NOFLAG"
    assert [f.name for f in rurex.RegexFlag if f] == [
        "ASCII", "IGNORECASE", "LOCALE", "UNICODE",
        "MULTILINE", "DOTALL", "VERBOSE", "DEBUG",
    ]
    # Deprecated-but-present constants, rejected on use like ours do.
    assert str(rurex.LOCALE) == "rurex.LOCALE"
    # Unnamed bits in a composite render as hex, like re. Before 3.13
    # re.RegexFlag still has TEMPLATE = 1, which it names instead.
    if sys.version_info >= (3, 13):
        for value in (3, 509):
            assert str(rurex.RegexFlag(value)) == str(
                stdre.RegexFlag(value)
            ).replace("re.", "rurex.")
    # IntFlag members work wherever ints do, both directions.
    assert rurex.compile("a", rurex.I).flags == 34
    assert rurex.compile("a", stdre.IGNORECASE).flags == 34
    assert stdre.compile("a", rurex.I).flags == 34


def test_escape_keeps_a_lone_surrogate_and_reads_bytes_like():
    # re.escape is a per-character translate, so a lone surrogate stays
    # as its code point (no replacement character anywhere).
    for text in (
        "a.b\ud800", "a\ud800b", "\ud800", "x\ud800.y",
        "\ud800\udfff", ".\udfff\ud800.",
    ):
        got = rurex.escape(text)
        assert got == re.escape(text)
        assert "\ufffd" not in got
        assert len(got) == len(text) + sum(
            text.count(c) for c in "()[]{}?*+-|^$\\.&~# \t\n\r\x0b\x0c"
        )
    # Adjacent high and low surrogates stay two code points.
    pair = "\ud800\udfff"
    assert rurex.escape(pair) == pair and len(rurex.escape(pair)) == 2
    # A bytes-like argument is read as bytes, as re does; a non-contiguous
    # view is refused like re.
    import array

    for obj in (bytearray(b"a.b"), memoryview(b"a.b"), array.array("B", b"a.b")):
        assert rurex.escape(obj) == re.escape(obj) == b"a\\.b"
    for bad in (42, None, memoryview(b"abcdef")[::2]):
        with pytest.raises(TypeError) as ours:
            rurex.escape(bad)
        with pytest.raises(TypeError) as theirs:
            re.escape(bad)
        assert str(ours.value) == str(theirs.value)
