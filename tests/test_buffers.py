"""Bytes-like haystacks and repls: bytearray, memoryview, array,
bytes subclasses — differentially compared against stdlib `re`
(CPython accepts any buffer where a bytes pattern scans)."""

import array
import re as stdre

import pytest

import rurex
from support import borrows_bytes_like


class B(bytes):
    pass


HAYSTACKS = [
    b"abc abc",
    bytearray(b"abc abc"),
    memoryview(b"abc abc"),
    array.array("b", b"abc abc"),
    B(b"abc abc"),
]


@pytest.mark.parametrize("h", HAYSTACKS, ids=lambda h: type(h).__name__)
def test_search_family(h):
    rx, rre = rurex.compile(b"b"), stdre.compile(b"b")
    m, t = rx.search(h), rre.search(h)
    assert m.span() == t.span() == (1, 2)
    assert m.group() == t.group() == b"b"
    assert m.string is h  # the original object, like re
    prx, prre = rurex.compile(b"ab"), stdre.compile(b"ab")
    assert prx.prefixmatch(h).span() == prre.match(h).span() == (0, 2)
    assert rurex.compile(b"abc").fullmatch(h) is None


@pytest.mark.parametrize("h", HAYSTACKS, ids=lambda h: type(h).__name__)
def test_findall_split_sub(h):
    rx, rre = rurex.compile(rb"a| "), stdre.compile(rb"a| ")
    assert rurex.findall(rb"a", h) == stdre.findall(rb"a", h) == [b"a", b"a"]
    assert rurex.split(b" ", h) == stdre.split(b" ", h) == [b"abc", b"abc"]
    got = rurex.sub(b"a", b"X", h)
    assert got == stdre.sub(b"a", b"X", bytes(h)) == b"Xbc Xbc"


def test_bytes_like_repl():
    h = bytearray(b"xyz")
    # bytearray repl on bytes pattern, and bytes repl on bytearray text.
    assert rurex.sub(b"y", bytearray(b"a"), h) == b"xaz"
    assert stdre.sub(b"y", bytearray(b"a"), h) == b"xaz"
    assert rurex.subn(b"y", memoryview(b"a"), b"xy") == (b"xa", 1)


def test_callable_returning_bytes_like():
    out = rurex.sub(b"y", lambda m: bytearray(b"!"), b"xy")
    assert out == b"x!"


def test_group_on_array_haystack_is_bytes():
    a = array.array("h", [0x6261, 0x6463])  # 'ab', 'cd' (little-endian)
    m = rurex.search(b"ab", a)
    t = stdre.search(b"ab", a)
    assert m.span() == t.span()
    assert m.group() == t.group() == b"ab"
    assert m.string is a


@pytest.mark.filterwarnings("ignore:.*'u' type code:DeprecationWarning")
@pytest.mark.parametrize("typecode", "bBuhHiIlLfd")
def test_empty_array_haystack(typecode):
    # SF bug 1647541, as in CPython's test_empty_array (which also loops
    # over typecode 'w', absent before Python 3.13). 'u' is deprecated
    # since 3.3 and gone in 3.16.
    try:
        a = array.array(typecode)
    except ValueError:
        pytest.skip(f"array typecode {typecode!r} unavailable")
    assert rurex.compile(b"bla").match(a) is None
    assert rurex.compile(b"").match(a).groups() == ()


def test_iteration_snapshots_bytes_like():
    # A bytes-like input is copied once: mutation during iteration is
    # invisible (re raises BufferError instead — documented deviation).
    ba = bytearray(b"ab cd")
    it = rurex.compile(rb"\w+").finditer(ba)
    first = next(it)
    assert first.string is ba
    ba.extend(b"  ef")
    assert [m.span() for m in it] == [(3, 5)]
    sc = rurex.compile(rb"\w+").scanner(bytearray(b"ab cd"))
    assert [sc.search().group() for _ in range(2)] == [b"ab", b"cd"]


def test_error_parity_unchanged():
    with pytest.raises(TypeError, match="cannot use a bytes pattern"):
        rurex.search(b"a", "s")
    with pytest.raises(TypeError) as theirs:
        stdre.search(b"a", 5)
    with pytest.raises(TypeError) as ours:
        rurex.search(b"a", 5)
    # `re` names the type ("got 'int'") from 3.11 on, not on 3.10.
    assert str(ours.value) == str(theirs.value)
    with pytest.raises(TypeError, match="repl must be bytes or callable"):
        rurex.sub(b"a", "x", b"a")


needs_pep688 = pytest.mark.skipif(
    not hasattr(memoryview, "__buffer__"), reason="needs PEP 688 (Python 3.12+)"
)
# The abi3 build copies a bytes-like haystack, so nothing is held for the call.
needs_borrow = pytest.mark.skipif(
    not borrows_bytes_like(), reason="abi3 build copies bytes-like haystacks"
)


class Exported(bytes):
    """A `bytes` subclass whose exporter returns other bytes.

    Its internal storage is what `bytes(obj)` returns; the buffer is what
    `re` scans, so the two differ on purpose (issue 13).
    """

    exported = b""

    def __buffer__(self, flags):
        self.calls += 1
        return memoryview(bytearray(self.exported))

    calls = 0


def _exported(storage=b"abc", exported=b"xyz"):
    obj = Exported(storage)
    obj.exported = exported
    return obj


@needs_pep688
def test_bytes_subclass_scans_its_buffer():
    h = _exported()
    for name in ("search", "match", "fullmatch"):
        ours = getattr(rurex, name)(rb"xyz", h)
        theirs = getattr(stdre, name)(rb"xyz", h)
        assert ours is not None, name
        assert ours.span() == theirs.span() == (0, 3)
        assert ours.group() == theirs.group() == b"xyz"
        assert ours.string is h
        # The internal storage is not what `re` reads.
        assert getattr(rurex, name)(rb"abc", h) is None

    assert rurex.findall(rb"xyz", h) == stdre.findall(rb"xyz", h) == [b"xyz"]
    assert rurex.split(rb"xyz", h) == stdre.split(rb"xyz", h) == [b"", b""]
    assert rurex.sub(rb"xyz", b"-", h) == stdre.sub(rb"xyz", b"-", h) == b"-"
    assert rurex.compile(rb"xyz").count(h) == len(stdre.findall(rb"xyz", h))
    assert rurex.compile(rb"xyz").split(h) == [b"", b""]
    assert rurex.compile_set([rb"xyz", rb"abc"]).matches(h) == [True, False]
    assert rurex.compile_set([rb"xyz"]).is_match(h)


@needs_pep688
def test_bytes_subclass_finditer_snapshots_its_buffer():
    h = _exported()
    assert [m.span() for m in rurex.finditer(rb"xyz", h)] == [(0, 3)]
    h.exported = b"abc"
    assert [m.span() for m in rurex.finditer(rb"xyz", h)] == []


@needs_pep688
def test_bytes_subclass_group_reads_the_current_export():
    h = _exported()
    m = rurex.compile(rb"(?P<w>xyz)").search(h)
    t = stdre.compile(rb"(?P<w>xyz)").search(h)
    assert m.group() == t.group() == b"xyz"
    assert m.group("w") == t.group("w") == b"xyz"
    assert m.groups() == t.groups() == (b"xyz",)
    assert m.groupdict() == t.groupdict() == {"w": b"xyz"}
    assert m[0] == t[0] == b"xyz"
    assert m.string is h

    # `re` exports again for each read and clamps to the current length.
    h.exported = b"Q"
    assert m.group() == t.group() == b"Q"
    h.exported = b"xyzxyz"
    assert m.group() == t.group() == b"xyz"


@needs_pep688
def test_bytes_subclass_repl_reads_its_buffer():
    h = _exported(storage=b"abc", exported=b"xyz")
    # A template subclass: `re` reads the export, not the storage.
    assert rurex.sub(rb"a", h, b"abc") == stdre.sub(rb"a", h, b"abc") == b"xyzbc"
    # A callable returning a subclass does the same.
    got = rurex.sub(rb"a", lambda m: h, b"abc")
    assert got == stdre.sub(rb"a", lambda m: h, b"abc") == b"xyzbc"


@needs_borrow
@needs_pep688
def test_bytes_subclass_export_is_held_for_the_call():
    class Resizable(bytes):
        def __buffer__(self, flags):
            return memoryview(self.buf)

    h = Resizable(b"a" * 64)
    h.buf = bytearray(b"a" * 64)

    def repl(m):
        h.buf.extend(b"x")
        return b"-"

    with pytest.raises(BufferError):
        rurex.sub(rb"a{32}", repl, h)
    with pytest.raises(BufferError):
        stdre.sub(rb"a{32}", repl, h)
    assert h.buf == bytearray(b"a" * 64)  # the resize was refused
    # The export is dropped when the call returns, so a plain resize works.
    h.buf.extend(b"x")


@needs_pep688
def test_a_plain_bytes_subclass_still_works():
    # No `__buffer__` override: the export and the storage are the same
    # bytes, and the subclass instance takes the export path.
    class Plain(bytes):
        pass

    h = Plain(b"abc abc")
    assert rurex.compile(rb"b").search(h).span() == (1, 2)
    assert [m.span() for m in rurex.finditer(rb"\w+", h)] == [(0, 3), (4, 7)]
    assert rurex.compile(rb"(b)").search(h).group(1) == b"b"
    assert rurex.sub(rb" ", b"-", h) == stdre.sub(rb" ", b"-", h) == b"abc-abc"
