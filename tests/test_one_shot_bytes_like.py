"""One-shot calls read a bytes-like haystack in place, for the duration of the call.

`search`, `match`, `fullmatch`, `findall`, `split`, `sub`, `subn`, `count`
and `is_match` (and the module-level forms) export the buffer of a
bytearray, memoryview, array, mmap or other bytes-like object instead of
copying it, as `re` does. Results equal `re`'s; the export is held until
the call returns, so another thread cannot resize the object under a scan
that runs with the GIL released. `finditer` and the scanners keep a
snapshot (see `test_buffers.py`).
"""

import array
import mmap
import re as stdre
import sys
import threading
import tempfile
import time

import pytest

import rurex
from support import borrows_bytes_like, gil_enabled

# The abi3 build copies a bytes-like haystack (ADR-0031): nothing is held.
needs_borrow = pytest.mark.skipif(
    not borrows_bytes_like(), reason="abi3 build copies bytes-like haystacks"
)

PATTERN = rb"(?P<word>[a-z]+)(?P<digits>\d+)?"
WORDS = b"..abc123.. zz ..q.. end 42 " * 3
LONG = WORDS * 400  # past the 4 KB threshold where a scan releases the GIL


class BytesSub(bytes):
    pass


def _kinds(text):
    pad = (-len(text)) % 4
    wide = text + b"\0" * pad
    arr_h = array.array("h")
    arr_h.frombytes(wide[: len(wide) // 2 * 2])
    arr_i = array.array("i")
    arr_i.frombytes(wide)
    shared = mmap.mmap(-1, len(text))
    shared.write(text)
    # (name, factory); a factory returns a fresh object per call.
    return [
        ("bytes", lambda: text),
        ("bytes subclass", lambda: BytesSub(text)),
        ("bytearray", lambda: bytearray(text)),
        ("memoryview of bytes", lambda: memoryview(text)),
        ("memoryview of bytearray", lambda: memoryview(bytearray(text))),
        ("memoryview slice", lambda: memoryview(b"JUNK" + text + b"JUNK")[4:-4]),
        ("array b", lambda: array.array("b", text)),
        ("array B", lambda: array.array("B", text)),
        ("array h", lambda: arr_h),
        ("array i", lambda: arr_i),
        ("memoryview cast h", lambda: memoryview(wide).cast("h")),
        ("memoryview 2-D", lambda: memoryview(wide).cast("B", (len(wide) // 4, 4))),
        ("mmap", lambda: shared),
    ]


def _ids(kinds):
    return [name for name, _ in kinds]


SHORT_KINDS = _kinds(WORDS)
LONG_KINDS = _kinds(LONG)


def _bytes_of(hay):
    return bytes(hay)


def _outcome(call):
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 - parity includes the error type
        return type(exc), str(exc)


def _view(m):
    if m is None:
        return None
    return (m.span(), m.group(), m.groups(), m.groupdict(), m.pos, m.endpos)


def _template_haystack(module, hay):
    # Before 3.12 `re` expands a group template in Python
    # (`match.string[:0].join`), which a memoryview or an array lacks, so the
    # oracle substitutes over a `bytes` copy; the result is the same.
    if module is stdre and sys.version_info < (3, 12):
        return bytes(hay)
    return hay


def _methods(module, hay):
    p = module.compile(PATTERN)
    n = len(_bytes_of(hay))
    windows = [(), (3,), (3, n - 3), (n,), (0, 0)]
    out = {}
    for window in windows:
        out["search", window] = _view(p.search(hay, *window))
        out["match", window] = _view(p.match(hay, *window))
        out["fullmatch", window] = _view(p.fullmatch(hay, *window))
        out["findall", window] = p.findall(hay, *window)
    out["split"] = p.split(hay)
    out["split max"] = p.split(hay, 2)
    out["sub"] = p.sub(b"<\\g<word>>", _template_haystack(module, hay))
    out["sub callable"] = p.sub(lambda m: m.group(1).upper(), hay, 3)
    out["subn"] = p.subn(b"-", hay)
    out["module search"] = _view(module.search(PATTERN, hay))
    out["module match"] = _view(module.match(PATTERN, hay))
    out["module fullmatch"] = _view(module.fullmatch(PATTERN, hay))
    out["module findall"] = module.findall(PATTERN, hay)
    out["module split"] = module.split(PATTERN, hay)
    out["module sub"] = module.sub(PATTERN, b"-", hay)
    out["module subn"] = module.subn(PATTERN, b"-", hay)
    return out


@pytest.mark.parametrize("make", [f for _, f in LONG_KINDS], ids=_ids(LONG_KINDS))
def test_long_haystack_equals_re(make):
    # Long enough that `search`/`findall`/`count` release the GIL.
    hay = make()
    assert _methods(rurex, hay) == _methods(stdre, make())


@pytest.mark.parametrize("make", [f for _, f in SHORT_KINDS], ids=_ids(SHORT_KINDS))
def test_short_haystack_equals_re(make):
    assert _methods(rurex, make()) == _methods(stdre, make())


@pytest.mark.parametrize("make", [f for _, f in LONG_KINDS], ids=_ids(LONG_KINDS))
def test_count_and_is_match_equal_re(make):
    hay = make()
    p, ref = rurex.compile(PATTERN), stdre.compile(PATTERN)
    ref_hits = len(ref.findall(hay))
    assert p.count(hay) == ref_hits
    assert p.is_match(hay) is True
    assert rurex.compile(rb"nope\d+").is_match(hay) is False
    assert p.count(hay, 5, len(_bytes_of(hay)) - 5) == len(ref.findall(hay, 5, len(_bytes_of(hay)) - 5))


@pytest.mark.parametrize("make", [f for _, f in SHORT_KINDS], ids=_ids(SHORT_KINDS))
def test_match_string_is_the_original_object_and_groups_are_bytes(make):
    hay = make()
    m = rurex.compile(PATTERN).search(hay)
    assert m.string is hay
    assert type(m.group()) is bytes
    assert type(m.group("word")) is bytes


def test_set_methods_read_bytes_like():
    s = rurex.compile_set([rb"zz", rb"nope"])
    hay = bytearray(LONG)
    assert s.is_match(hay) is True
    assert s.matches(hay) == [True, False]


def test_non_contiguous_memoryview_is_read_as_its_logical_bytes():
    # `re` rejects a non-contiguous buffer; rurex has always accepted it
    # (a copy is the only way to read it) and still does.
    base = bytes(range(97, 123)) * 400
    view = memoryview(base)[::2]
    with pytest.raises(TypeError):
        stdre.search(rb"b.d", view)
    logical = bytes(view)
    p = rurex.compile(rb"([a-z])[a-z]?")
    assert p.findall(view) == p.findall(logical)
    assert _view(p.search(view, 5)) == _view(p.search(logical, 5))
    assert p.sub(b"-", view) == p.sub(b"-", logical)


@pytest.mark.parametrize(
    "bad",
    [1, None, "text", [b"abc"], object()],
    ids=["int", "None", "str", "list", "object"],
)
def test_non_bytes_like_haystack_raises_like_re(bad):
    p, ref = rurex.compile(rb"a"), stdre.compile(rb"a")
    for name in ("search", "match", "fullmatch", "findall", "split"):
        ours = _outcome(lambda: getattr(p, name)(bad))
        theirs = _outcome(lambda: getattr(ref, name)(bad))
        assert ours[0] is theirs[0] is TypeError, name
        assert ours[1] == theirs[1], name


def test_released_memoryview_raises_like_re():
    view = memoryview(bytearray(b"abc"))
    view.release()
    ours = _outcome(lambda: rurex.search(rb"a", view))
    theirs = _outcome(lambda: stdre.search(rb"a", view))
    assert ours == theirs


# -- AC1: a match loop over a bytearray is linear ---------------------------


def _match_at_each_step(p, buf, steps):
    pos = 0
    for _ in range(steps):
        pos = p.match(buf, pos).end()
    return pos


STEPS = 1_500


@pytest.mark.parametrize("size", [27_000, 270_000], ids=["81KB", "810KB"])
def test_match_loop_over_a_bytearray_copies_the_buffer_only_without_borrowing(counted, size):
    # `match(buf, pos)` copying the whole buffer per call costs the size of
    # the buffer per step. Reading in place copies nothing, at any size;
    # the abi3 build copies the buffer on every call.
    p = rurex.compile(rb"\w+\s")
    buf = bytearray(b"ab " * size)
    work = counted(lambda: _match_at_each_step(p, buf, STEPS))
    assert _match_at_each_step(p, buf, STEPS) == 3 * STEPS
    assert work["copied"] == (0 if borrows_bytes_like() else STEPS * len(buf))


@needs_borrow
def test_iterators_take_one_snapshot_whatever_the_number_of_matches(counted):
    p = rurex.compile(rb"\w+")
    buf = bytearray(b"ab " * 1_000)
    work = counted(lambda: sum(1 for _ in p.finditer(buf)))
    assert work["copied"] == len(buf)


# -- AC3: the buffer is held for the whole call -----------------------------

RESIZE = [
    pytest.param(lambda b: b.append(0), id="append"),
    pytest.param(lambda b: b.clear(), id="clear"),
    pytest.param(lambda b: b.extend(bytes(1 << 20)), id="extend"),
]


def _resizing_repl(buf, resize, seen):
    def repl(m):
        try:
            resize(buf)
        except BufferError as exc:
            seen.append(exc)
            raise
        return b"-"

    return repl


@needs_borrow
@pytest.mark.parametrize("resize", RESIZE)
def test_resizing_inside_a_callable_repl_raises_buffererror_like_re(resize):
    # The haystack stays exported while `sub` runs a Python callback, so a
    # resize there fails and cannot leave the scan on freed memory.
    for module in (rurex, stdre):
        buf = bytearray(LONG)
        seen = []
        with pytest.raises(BufferError):
            module.sub(rb"zz", _resizing_repl(buf, resize, seen), buf)
        assert len(seen) == 1
        assert bytes(buf) == LONG  # still intact and the export is gone
        buf.append(0)


def _every_one_shot(p, buf):
    yield "search", lambda: p.search(buf)
    yield "match", lambda: p.match(buf)
    yield "fullmatch", lambda: p.fullmatch(buf)
    yield "findall", lambda: p.findall(buf)
    yield "split", lambda: p.split(buf)
    yield "sub", lambda: p.sub(b"-", buf)
    yield "subn", lambda: p.subn(b"-", buf)
    yield "count", lambda: p.count(buf)
    yield "is_match", lambda: p.is_match(buf)
    yield "module search", lambda: rurex.search(PATTERN, buf)
    yield "module sub", lambda: rurex.sub(PATTERN, b"-", buf)


@pytest.mark.parametrize("haystack_len", [32, 32 * 1024], ids=["short", "long"])
def test_one_shot_calls_leave_the_buffer_resizable(haystack_len):
    # A leaked export would make the next resize raise BufferError.
    p = rurex.compile(PATTERN)
    buf = bytearray((WORDS * 2000)[:haystack_len])
    for name, call in _every_one_shot(p, buf):
        call()
        try:
            buf.append(0)
        except BufferError:
            pytest.fail(f"{name} left the buffer exported")
        buf.pop()


@needs_borrow
def test_one_shot_failure_leaves_the_buffer_resizable():
    buf = bytearray(LONG)
    with pytest.raises(BufferError):
        rurex.sub(rb"zz", _resizing_repl(buf, lambda b: b.append(0), []), buf)
    buf.append(0)
    with pytest.raises(TypeError):
        rurex.compile("str pattern").search(buf)
    buf.append(0)
    with pytest.raises(rurex.error):
        rurex.compile(b"(").search(buf)
    buf.append(0)


def test_memoryview_haystack_keeps_its_own_export():
    backing = bytearray(LONG)
    view = memoryview(backing)
    rurex.compile(PATTERN).search(view)
    with pytest.raises(BufferError):
        backing.append(0)  # the view still holds the bytearray
    view.release()
    backing.append(0)


# Every byte is a match and the haystack is far past the 4 KB threshold
# where a scan may release the GIL.
SCAN_LEN = 8_000_000
SCAN_COUNT = 16_384
COUNT_P = rurex.compile(rb"a")


class Exporter:
    """Exports `data` as a read-only view and counts live exports (PEP 688)."""

    def __init__(self, data):
        self.data = data
        self.live = 0

    def __buffer__(self, flags):
        self.live += 1
        return memoryview(self.data).toreadonly()

    def __release_buffer__(self, view):
        self.live -= 1
        view.release()


needs_pep688 = pytest.mark.skipif(
    not hasattr(memoryview, "__buffer__"), reason="needs PEP 688 (Python 3.12+)"
)


def _readonly_mmap(data):
    with tempfile.TemporaryFile() as f:
        f.write(data)
        f.flush()
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


def _haystacks_by_mutability(size):
    # Only `bytes` data lets a scan release the GIL. Everything else is
    # writable, or read-only over memory another thread may write.
    data = b"a" * size
    yield "bytes", False, lambda: data
    yield "memoryview of bytes", False, lambda: memoryview(data)
    yield "bytearray", True, lambda: bytearray(data)
    yield "memoryview of bytearray", True, lambda: memoryview(bytearray(data))
    yield "read-only view of bytearray", True, lambda: memoryview(bytearray(data)).toreadonly()
    yield "array B", True, lambda: array.array("B", data)
    yield "read-only mmap", True, lambda: _readonly_mmap(data)
    if hasattr(memoryview, "__buffer__"):
        yield "exporter of a read-only view", True, lambda: Exporter(bytearray(data))


@needs_borrow
@pytest.mark.parametrize(
    "writable, make",
    [pytest.param(w, f, id=n) for n, w, f in _haystacks_by_mutability(SCAN_COUNT)],
)
def test_gil_is_released_only_while_scanning_bytes_data(counted, writable, make):
    # A GIL-free scan over memory another thread can write is a data race,
    # so only `bytes` data (a `bytes` or a memoryview of one) releases it.
    hay = make()
    work = counted(lambda: COUNT_P.count(hay))
    assert work["detached"] == (0 if writable else 1)


@needs_borrow
@pytest.mark.parametrize("kind", ["bytes", "bytearray"])
def test_gil_handling_of_a_regex_set_scan(counted, kind):
    # `RegexSet` scans from the 4 KB gate up follow the same rule (the
    # gate itself is ADR-0036's).
    data = b"a" * 8192
    hay = data if kind == "bytes" else bytearray(data)
    rs = rurex.compile_set([rb"a", rb"zz"])
    work = counted(lambda: rs.matches(hay))
    assert work["detached"] == (0 if kind == "bytearray" else 1)


class ExporterError(Exception):
    pass


class FailingExporter:
    """A PEP 688 exporter whose `__buffer__` can be made to raise."""

    def __init__(self, data):
        self.data = data
        self.calls = 0
        self.fail = None

    def __buffer__(self, flags):
        self.calls += 1
        if self.fail is not None:
            raise self.fail("no export today")
        return memoryview(self.data).toreadonly()

    def __release_buffer__(self, view):
        view.release()


def _failing(exc):
    exporter = FailingExporter(b"abc")
    exporter.fail = exc
    return exporter


# An export failure on a haystack is `re`'s TypeError with `re`'s message,
# whether the exporter raised a built-in type or its own exception (issue
# 14). The exporter is asked once: a structural refusal (no buffer, a
# strided view, a released view) takes the copy route, an exporter's own
# failure does not.
@needs_pep688
@pytest.mark.parametrize("exc", [ValueError, TypeError, BufferError, ExporterError])
def test_a_haystack_exporter_failure_is_res_type_error_once(exc):
    exporter = _failing(exc)
    with pytest.raises(TypeError) as ours:
        rurex.search(rb"a", exporter)
    with pytest.raises(TypeError) as theirs:
        stdre.search(rb"a", _failing(exc))
    assert str(ours.value) == str(theirs.value)
    assert exporter.calls == 1


@needs_pep688
def test_a_finditer_exporter_failure_is_res_type_error_once():
    exporter = _failing(ValueError)
    with pytest.raises(TypeError):
        list(rurex.finditer(rb"a", exporter))
    assert exporter.calls == 1


@needs_borrow
@needs_pep688
@pytest.mark.parametrize("exc", [ValueError, TypeError, BufferError])
def test_a_group_read_exporter_failure_is_res_type_error_once(exc):
    exporter = FailingExporter(b"abc")
    m = rurex.compile(rb"b").search(exporter)
    t = stdre.compile(rb"b").search(exporter)
    assert m.group() == t.group() == b"b"
    exporter.calls, exporter.fail = 0, exc
    with pytest.raises(TypeError) as ours:
        m.group()
    assert exporter.calls == 1
    with pytest.raises(TypeError) as theirs:
        t.group()
    assert str(ours.value) == str(theirs.value)


# A `repl` keeps the exporter's own exception, type and message, as
# `re.sub` does; a structural refusal keeps the `repl` message.
@needs_pep688
@pytest.mark.parametrize("exc", [ValueError, TypeError, BufferError])
def test_a_repl_exporter_failure_propagates_like_re(exc):
    with pytest.raises(exc) as ours:
        rurex.sub(rb"a", _failing(exc), b"abc")
    with pytest.raises(exc) as theirs:
        stdre.sub(rb"a", _failing(exc), b"abc")
    assert str(ours.value) == str(theirs.value)


def test_a_closed_mmap_is_a_structural_refusal():
    # CPython raises the ValueError from C, without a Python traceback, so
    # it stays a copy fallback (and `re`'s TypeError) rather than being
    # mistaken for an exporter's own ValueError.
    m = mmap.mmap(-1, 4)
    m.close()
    with pytest.raises(TypeError):
        rurex.search(rb"a", m)


@needs_pep688
def test_a_once_failing_exporter_is_not_retried():
    # The old copying fallback re-invoked the exporter, so an exporter that
    # failed once and then succeeded was scanned; `re` rejects it.
    class Flaky:
        calls = 0

        def __buffer__(self, flags):
            type(self).calls += 1
            if type(self).calls == 1:
                raise ValueError("first time")
            return memoryview(b"abc")

    with pytest.raises(TypeError):
        rurex.search(rb"abc", Flaky())
    assert Flaky.calls == 1


@needs_borrow
@needs_pep688
def test_export_is_held_while_a_callable_repl_runs():
    exporter = Exporter(bytearray(b"a" * 64))
    seen = []

    def repl(m):
        seen.append(exporter.live)
        return b"-"

    rurex.compile(rb"a{32}").sub(repl, exporter)
    assert seen == [1, 1]
    assert exporter.live == 0  # released when the call returned


ATTEMPTS = 20


@needs_borrow
def test_export_is_held_across_a_scan_that_releases_the_gil():
    # The memoryview's export count is the probe: `release()` refuses
    # (BufferError) while the scan holds the view's buffer. A release that
    # succeeds came before the scan took its export (the scan then fails
    # on the released view), and a scan that ended first leaves nothing to
    # probe; each is a missed window, not a failure, so the probe runs on
    # a fresh view until it lands inside a scan.
    for _ in range(ATTEMPTS):
        view = memoryview(b"a" * SCAN_LEN)
        started = threading.Event()
        result = []

        def scan():
            started.set()
            try:
                result.append(COUNT_P.count(view))
            except Exception as exc:  # noqa: BLE001 - a missed window, retried
                result.append(exc)

        worker = threading.Thread(target=scan)
        worker.start()
        started.wait()
        refused = False
        while worker.is_alive():
            try:
                view.release()
            except BufferError:
                refused = True
                break
            else:
                break  # released before the scan took its export
        worker.join()
        if refused:
            assert result == [SCAN_LEN]
            view.release()  # the export is gone once the call returned
            return
    pytest.fail(f"{ATTEMPTS} attempts, none released the view inside a scan")


@needs_borrow
@pytest.mark.skipif(gil_enabled(), reason="with the GIL, no thread runs during the scan")
def test_resize_from_another_thread_during_a_scan_is_refused():
    # Free-threaded build: the scan runs while this thread appends to the
    # bytearray. The export must refuse it (BufferError) rather than let
    # the scan read freed memory. Every append the export did not refuse
    # came before the scan took it, and the scan counts exactly the bytes
    # the buffer held then, so an append that slipped through after the
    # export would show up as a count that is too small. A scan that ended
    # before the first refusal is a missed window, so the probe is retried.
    for _ in range(ATTEMPTS):
        buf = bytearray(b"a" * SCAN_LEN)
        done = threading.Event()
        result = []

        def scan():
            result.append(COUNT_P.count(buf))
            done.set()

        worker = threading.Thread(target=scan)
        refused = 0
        appended_before_the_first_refusal = 0
        worker.start()
        try:
            while not done.is_set():
                try:
                    buf.append(97)
                except BufferError:
                    refused += 1
                else:
                    if not refused:
                        appended_before_the_first_refusal += 1
        finally:
            worker.join()
        if refused:
            assert result == [SCAN_LEN + appended_before_the_first_refusal]
            buf.append(97)  # export released when the call returned
            return
    pytest.fail(f"{ATTEMPTS} attempts, no append was refused during a scan")
