"""A legacy `str` that was never readied is read by code point (ADR-0043).

Before CPython 3.12 a `str` could exist in the old wchar_t layout, with no
PEP 393 storage yet (`PyUnicode_FromUnicode(NULL, n)` makes one, and so
did extension modules written against the pre-3.3 API). Its UCS data
pointer is null, so `inspect` answers `Stored::Unknown` and the call reads
the string through `PyUnicode_ReadChar`, which readies it. Every other
interpreter CI runs has no such string, so this module runs on 3.10 and
3.11 only. The layout is on throughout, unlike `test_no_layout.py`.

A legacy string is readied by the first call that needs its length, so
each use gets a fresh one and the tests never call `len` on it.
"""

import ctypes
import re as stdre
import sys

import pytest

import rurex

pytestmark = [
    pytest.mark.skipif(
        not (3, 10) <= sys.version_info < (3, 12),
        reason="a not-ready legacy str exists only before CPython 3.12 (PEP 623)",
    ),
    # `PyUnicode_FromUnicode(NULL, n)` is deprecated, and warns on 3.10.
    pytest.mark.filterwarnings("ignore::DeprecationWarning"),
]

TEXTS = [
    "abc",
    "h\u00e9llo wor\u00e5ld",
    "\u0627\u0628" * 20,
    "ab\ud800cd",
    "\ud800\udc00 c",
]


def legacy_str(text):
    """A `str` holding `text` in the pre-PEP 393 wchar_t layout, not ready."""
    api = ctypes.pythonapi
    api.PyUnicode_FromUnicode.restype = ctypes.py_object
    api.PyUnicode_FromUnicode.argtypes = [ctypes.c_void_p, ctypes.c_ssize_t]
    api.PyUnicode_AsUnicode.restype = ctypes.POINTER(ctypes.c_wchar)
    api.PyUnicode_AsUnicode.argtypes = [ctypes.py_object]
    legacy = api.PyUnicode_FromUnicode(None, len(text))
    buffer = api.PyUnicode_AsUnicode(legacy)
    for i, char in enumerate(text):
        buffer[i] = char
    return legacy


@pytest.mark.parametrize("text", TEXTS)
def test_a_legacy_string_matches_like_re(text):
    for pattern in [".", "c", "b.c"]:
        ours = rurex.compile(pattern)
        theirs = stdre.compile(pattern)
        assert ours.findall(legacy_str(text)) == theirs.findall(legacy_str(text))
        found, expected = ours.search(legacy_str(text)), theirs.search(legacy_str(text))
        assert (found and found.span()) == (expected and expected.span())


def test_a_legacy_string_is_read_by_code_point(counted):
    # A ready non-ASCII `str` that lacks the pattern's required byte is
    # answered by the prefilter without a transcode. A legacy one has no
    # layout to read, so the whole string is transcoded from its code
    # points, and the prefilter does not apply.
    text = "\u0627\u0628" * 20
    pattern = rurex.compile(r"@\w+")
    assert counted(lambda: pattern.search(text))["transcoded"] == 0
    assert counted(lambda: pattern.search(legacy_str(text)))["transcoded"] == len(text)


@pytest.mark.skipif(ctypes.sizeof(ctypes.c_wchar) != 4, reason="needs a 4-byte wchar_t")
@pytest.mark.parametrize("method", ["search", "findall"])
def test_a_legacy_string_that_cannot_be_readied_raises_like_re(method):
    # A wchar_t above U+10FFFF makes readying fail with ValueError. The
    # length read of the code-point path (which readies the string)
    # returns -1, and that error must surface as `re`'s.
    def unreadable():
        legacy = legacy_str("aaa")
        units = ctypes.cast(
            ctypes.pythonapi.PyUnicode_AsUnicode(legacy),
            ctypes.POINTER(ctypes.c_uint32),
        )
        units[1] = 0x110000
        return legacy

    with pytest.raises(ValueError) as theirs:
        getattr(stdre.compile("a"), method)(unreadable())
    with pytest.raises(ValueError) as ours:
        getattr(rurex.compile("a"), method)(unreadable())
    assert str(ours.value) == str(theirs.value)
