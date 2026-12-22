"""`finditer` and the scanner's `search` scan ahead of the caller.

A pull searches for the match asked for and holds the GIL until the scan
has covered 4 KB. After that a refill releases the GIL and finds the next
few matches too, keeping them, so a long scan releases the GIL once per
batch instead of never. The answers must not change: every result equals
`re`'s, a pull that stops early searches only for what it needs, and a call
that breaks the search sequence (the scanner's `match`) throws the buffer
away and goes on from where the caller is.
"""

import os
import random
import re as stdre
import subprocess
import sys
import threading

import pytest

import rurex

# 8 bytes a match: 513 pulls cover the 4 KiB gate, and the refill after
# them detaches and buffers matches.
GATE_PULLS = 600
DENSE = "abcdefg " * 20_000
DENSE_BYTES = DENSE.encode()
# 60 matches in 8 KB-spaced filler: every fill covers more than the gate.
SPARSE = ("lorem ipsum dolor sit amet " * 300 + " zxqab 2026 ") * 60
# Characters of every UTF-8 width, so the offset conversion runs.
WIDE = ("é日本🎉 ab cd  " * 700) + "tail"


def _view(m):
    return (m.span(), m.groups(), m.lastindex)


def _items(it):
    return [_view(m) for m in it]


CASES = [
    (r"\w+", DENSE),
    (r"(\w)(\w)?", DENSE),
    (r"\w+", WIDE),
    (r"[^\W\d_]+", WIDE),
    (r"[a-z]{5}\s+(\d+)", SPARSE),
    # Zero-width matches arm the must-advance retry between batches.
    (r"x*", DENSE),
    (r"\b", DENSE),
    (r"\B", WIDE),
    (r"(?m)^", ("ab\n" * 3000)),
    (r"a*?", ("aab" * 2000)),
    (r"(a)|b*", ("aab" * 2000)),
    (r"", "é" * 3000),
]


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize(("pattern", "text"), CASES)
def test_finditer_equals_re(pattern, text, as_bytes):
    if as_bytes:
        pattern, text = pattern.encode(), text.encode()
    assert _items(rurex.compile(pattern).finditer(text)) == _items(
        stdre.compile(pattern).finditer(text)
    )


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize(
    ("pos", "endpos"),
    [(0, sys.maxsize), (5, sys.maxsize), (1500, 90_000), (0, 4000), (123, 123), (700, 100), (-3, 40_000)],
)
@pytest.mark.parametrize("pattern", [r"\w+", r"x*", r"\b"])
def test_finditer_window_equals_re(pattern, pos, endpos, as_bytes):
    text = DENSE
    if as_bytes:
        pattern, text = pattern.encode(), text.encode()
    ours = rurex.compile(pattern).finditer(text, pos, endpos)
    theirs = stdre.compile(pattern).finditer(text, pos, endpos)
    assert _items(ours) == _items(theirs)


@pytest.mark.parametrize("make", [bytes, bytearray, memoryview])
def test_finditer_equals_re_on_every_bytes_like(make):
    pattern = rb"\w+"
    ours = rurex.compile(pattern).finditer(make(DENSE_BYTES))
    theirs = stdre.compile(pattern).finditer(DENSE_BYTES)
    assert _items(ours) == _items(theirs)


def test_a_partly_drained_iterator_yields_the_rest_in_order():
    ours = rurex.compile(r"\w+").finditer(WIDE)
    theirs = stdre.compile(r"\w+").finditer(WIDE)
    for pulled in (1, 2, 3, 10, 1, 500, 1, 1000):
        for _ in range(pulled):
            assert _view(next(ours)) == _view(next(theirs))
    assert _items(ours) == _items(theirs)
    assert next(ours, None) is None


def test_snapshot_is_not_disturbed_by_a_scan_that_ran_ahead():
    buf = bytearray(DENSE_BYTES)
    it = rurex.compile(rb"\w+").finditer(buf)
    first = [next(it).span() for _ in range(GATE_PULLS)]
    # The batch holding the next matches is already scanned.
    buf[:] = b"zz " * 10
    rest = [m.span() for m in it]
    expected = [m.span() for m in stdre.compile(rb"\w+").finditer(DENSE_BYTES)]
    assert first + rest == expected


def test_scanner_snapshot_is_not_disturbed_by_a_scan_that_ran_ahead():
    buf = bytearray(DENSE_BYTES)
    sc = rurex.compile(rb"\w+").scanner(buf)
    first = [sc.search().span() for _ in range(GATE_PULLS)]
    # The batch holding the next matches is already scanned.
    buf[:] = b"zz " * 10
    rest = []
    while (m := sc.search()) is not None:
        rest.append(m.span())
    expected = [m.span() for m in stdre.compile(rb"\w+").finditer(DENSE_BYTES)]
    assert first + rest == expected


# --- the scanner -----------------------------------------------------------


def _drain(sc):
    out = []
    while (m := sc.search()) is not None:
        out.append(_view(m))
    return out


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize(("pattern", "text"), CASES)
def test_scanner_search_equals_re(pattern, text, as_bytes):
    if as_bytes:
        pattern, text = pattern.encode(), text.encode()
    ours = rurex.compile(pattern).scanner(text)
    theirs = stdre.compile(pattern).scanner(text)
    assert _drain(ours) == _drain(theirs)
    assert ours.search() is None and ours.match() is None


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize(("pos", "endpos"), [(0, sys.maxsize), (7, 5000), (3000, sys.maxsize), (9, 9)])
def test_scanner_window_equals_re(pos, endpos, as_bytes):
    pattern, text = r"\w*", WIDE
    if as_bytes:
        pattern, text = pattern.encode(), text.encode()
    ours = rurex.compile(pattern).scanner(text, pos, endpos)
    theirs = stdre.compile(pattern).scanner(text, pos, endpos)
    assert _drain(ours) == _drain(theirs)


SEQUENCE_PATTERNS = [r"\w+", r"\w*", r"[a-z]", r"x*", r"\s|\w{2}", r"(\w)?"]


@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
@pytest.mark.parametrize("pattern", SEQUENCE_PATTERNS)
@pytest.mark.parametrize("seed", range(6))
def test_interleaved_scanner_search_and_match_equal_re(pattern, seed, as_bytes):
    rng = random.Random(seed)
    text = "ab cd  é日 ef12 gh\n" * 400
    if as_bytes:
        pattern, text = pattern.encode(), text.encode()
    ours = rurex.compile(pattern).scanner(text)
    theirs = stdre.compile(pattern).scanner(text)
    # Runs of one call, so a buffer builds up before each break.
    calls = []
    for _ in range(80):
        calls += [rng.choice(["search", "match"])] * rng.choice([1, 1, 2, 5, 40])
    for call in calls:
        a, b = getattr(ours, call)(), getattr(theirs, call)()
        assert (a and _view(a)) == (b and _view(b)), call


def test_match_after_buffered_searches_continues_from_the_last_pulled_match():
    ours = rurex.compile(r"\w+").scanner(DENSE)
    theirs = stdre.compile(r"\w+").scanner(DENSE)
    for _ in range(GATE_PULLS):
        assert ours.search().span() == theirs.search().span()
    # The words after the last one pulled are buffered; the cursor is after
    # it, on a space, so `match` fails and ends the scanner.
    assert ours.match() is None
    assert theirs.match() is None
    assert ours.search() is None
    assert theirs.search() is None


def test_match_at_the_cursor_after_buffered_searches():
    ours = rurex.compile(r"\w+|\s").scanner(DENSE)
    theirs = stdre.compile(r"\w+|\s").scanner(DENSE)
    # Words and spaces alternate: 1,100 pulls cover the gate and leave
    # matches buffered.
    for _ in range(1_100):
        assert ours.search().span() == theirs.search().span()
    # `match` reads from the cursor what is also buffered.
    for call in ["match", "search", "match", "match", "search", "search"]:
        assert _view(getattr(ours, call)()) == _view(getattr(theirs, call)())


# --- the work it does ------------------------------------------------------


def _loop_it(p, h):
    return sum(1 for _ in p.finditer(h))


def _loop_sc(p, h):
    sc = p.scanner(h)
    n = 0
    while sc.search() is not None:
        n += 1
    return n


LOOPS = [pytest.param(_loop_it, id="finditer"), pytest.param(_loop_sc, id="scanner")]


@pytest.mark.parametrize("loop", LOOPS)
@pytest.mark.parametrize("data", [DENSE, DENSE_BYTES], ids=["str", "bytes"])
def test_a_long_loop_releases_the_gil_once_per_batch(counted, loop, data):
    matches = len(data) // 8
    p = rurex.compile(r"\w+" if isinstance(data, str) else rb"\w+")
    work = counted(lambda: loop(p, data))
    # 20,000 matches of 8 bytes: the first 513 pulls search for one match each
    # with the GIL held and cover the 4 KB gate. The 514th takes 513 matches,
    # 18 more take 1024 and the last takes the remaining 542, one release
    # each.
    assert work["detached"] == 20
    assert work["searched"] == matches + 1


@pytest.mark.parametrize("loop", LOOPS)
def test_sparse_matches_release_the_gil_once_per_batch(counted, loop):
    p = rurex.compile(rb"[a-z]{5}\s+\d+")
    data = SPARSE.encode()
    work = counted(lambda: loop(p, data))
    # 60 matches 8,112 bytes apart. The first refill holds the GIL and takes
    # one match; it covered more than 4 KB, so every later one releases it.
    # Their sizes are 1, 2, 4 and 8 (the matches found so far), then 9 for
    # four refills (the far probes cover the scan up to 4 or 8 KiB before the
    # mark, and the batch ends once the scan passes that: the first plus
    # eight, the last of them found by a search that starts before it), then
    # the last 8: ten refills, nine of them detached.
    assert work["searched"] == 61
    assert work["detached"] == 9


def test_short_haystacks_never_release_the_gil(counted):
    p = rurex.compile(rb"\w+")
    data = b"abcdefg " * 400  # 3.2 KB, under the gate
    assert counted(lambda: _loop_it(p, data))["detached"] == 0
    assert counted(lambda: _loop_sc(p, data))["detached"] == 0


@pytest.mark.parametrize("data", [DENSE, DENSE_BYTES], ids=["str", "bytes"])
def test_the_first_match_costs_one_search_and_no_release(counted, data):
    p = rurex.compile(r"\w+" if isinstance(data, str) else rb"\w+")
    work = counted(lambda: next(p.finditer(data)))
    assert work["detached"] == 0
    assert work["searched"] == 1
    sc = p.scanner(data)
    work = counted(lambda: sc.search())
    assert work["detached"] == 0
    assert work["searched"] == 1


def test_pulls_hold_the_gil_and_search_once_until_the_gate_opens(counted):
    it = rurex.compile(rb"\w+").finditer(DENSE_BYTES)
    # The first match covers 7 bytes and each later one 8, so the 513th pull
    # is the first to reach the 4 KB gate. Until then a pull runs one search
    # and holds the GIL: no search is for a match nobody asked for.
    for _ in range(513):
        work = counted(lambda: next(it))
        assert (work["searched"], work["detached"]) == (1, 0)
    # The next refill releases the GIL and looks ahead as far as the matches
    # found so far, so a caller that stops pays for at most twice what it
    # took; the pulls of the buffered matches run no search.
    work = counted(lambda: next(it))
    assert (work["searched"], work["detached"]) == (513, 1)
    assert counted(lambda: next(it))["searched"] == 0


@pytest.mark.parametrize("loop", LOOPS)
@pytest.mark.parametrize("pattern", [rb"(?m)^", rb"(?m)$"])
def test_sparse_zero_width_matches_release_the_gil_and_stop_at_the_probe(
    counted, loop, pattern
):
    # 40 lines of 100,000 bytes: a zero-width match at each line start (or
    # end), 100 KB apart. An empty match does not move the scan position, so
    # the cap and the 4 KB gate must read the progress of the scan instead:
    # the matches are 100 KB apart, so the probe after a refill's first match
    # finds none within 64 KiB and no refill buffers a second.
    data = (b"x" * 100_000 + b"\n") * 40
    p = rurex.compile(pattern)
    work = counted(lambda: loop(p, data))
    matches = len(list(p.finditer(data)))
    assert matches == 41
    # `^` matches at 0, covering nothing, so the first two pulls hold the GIL
    # (the second covers the gate); `$` matches at 100,000, so the first
    # alone does. Each later refill releases the GIL for one match, except
    # the last of `$`, which has a byte left to scan: 39 refills for both.
    assert work["searched"] == matches
    assert work["detached"] == 39


@pytest.mark.parametrize("make", ["finditer", "scanner"])
def test_two_pulls_over_sparse_text_run_two_searches_and_no_release(counted, make):
    # Matches at 0 and 1, then 8 MB of filler. The second pull takes the
    # second match; looking ahead for a third would scan the 8 MB with the
    # GIL held, for a match nobody asked for.
    p = rurex.compile(rb"a")
    data = b"aa" + b"x" * 8_000_000
    if make == "finditer":
        pull = p.finditer(data).__next__
    else:
        pull = p.scanner(data).search
    work = counted(lambda: (pull(), pull()))
    assert work["searched"] == 2
    assert work["detached"] == 0


@pytest.mark.parametrize("make", ["finditer", "scanner"])
def test_a_stop_before_the_last_match_does_not_search_the_suffix(counted, make):
    # 2,100 matches 2 bytes apart, then 8 MiB with no match. A pull that
    # holds the GIL adds its match's end minus where it began, so the gate
    # opens after 2,049 pulls (4,097 bytes) and the refill after it takes the
    # last 51 matches.
    # Searching on for a 2,101st would scan the suffix with the GIL released,
    # for a match the caller who stops at the 2,100th did not ask for. A probe
    # of the next 64 KiB finds no match and ends the batch instead, so every
    # search found a match.
    p = rurex.compile(rb"a")
    data = b"a " * 2_100 + b"x" * (8 * 1024 * 1024)
    if make == "finditer":
        pull = p.finditer(data).__next__
    else:
        pull = p.scanner(data).search
    work = counted(lambda: [pull() for _ in range(2_100)])
    assert work["searched"] == 2_100
    assert work["detached"] == 1
    # The scan did not end: the next pull searches the suffix.
    def last():
        try:
            pull()
        except StopIteration:
            pass

    work = counted(last)
    assert work["searched"] == 1
    # The probe showed the search reads on for 64 KiB at least, so the refill
    # for it releases the GIL like any capped one.
    assert work["detached"] == 1


# A pull that holds the GIL adds its match's end minus where it began, so
# 2,049 matches of "a " cover 4,097 bytes and open the 4 KiB gate. The refill
# after them takes the 2,050th match first; it ends at 4,099, so its
# look-ahead mark is MARK. Filler with no match follows, then tokens packed
# through the bytes around the mark, 7 apart, so that one lies across it
# whatever its exact place is. A leading `é` shifts every match by 2 bytes
# and the gate opens one pull earlier, which leaves the first match of the
# refill ending at 4,099 too. The refill takes 1,024 matches, enough to reach
# the mark.
HEAD = "a " * 2_050
MARK = 4_099 + 64 * 1024


@pytest.mark.parametrize("variant", ["ascii", "bytes", "wide"])
# The tokens lie across the mark, or before it where the far probes end: the
# probe of the last 4 KiB (and of 8, 16 and 32 KiB after a miss) sees them at
# its end, at its start, inside it, or not at all (40,000 bytes before the
# mark, which leaves the per-search probes).
@pytest.mark.parametrize(
    "shift",
    [-3, -2, -1, 0, 1, 2, 3]
    + [-4_096, -8_192, -10_000, -16_384, -30_000, -32_768, -40_000],
)
@pytest.mark.parametrize(
    ("pattern", "token", "filler"),
    [
        # A search cut at the mark would take the shorter alternative.
        (r"abc|a", "abc", "x"),
        (r"a(?:bc)?|b", "abc", "x"),
        # Look-around at the mark reads what lies past it.
        (r"a|\bz\b", " z ", "x"),
        (r"a|\Bz\B", "xzx", "-"),
        (r"(?m)a|z$", "z\n", "x"),
        (r"(?m)a|^z", "\nz", "x"),
        # Zero-width matches, which the retry steps over.
        (r"\b", " z ", "x"),
        (r"(?m)^", "\n", "x"),
        (r"(?m)$", "\n", "x"),
        (r"", "zz", "x"),
        (r"x*", "zz", "-"),
    ],
)
def test_matches_around_the_lookahead_mark_equal_re(pattern, token, filler, shift, variant):
    sep = "日" if variant == "wide" else "-"
    zone = "".join(token if i % 7 == 0 else sep for i in range(80))
    text = HEAD + filler * (MARK - len(HEAD) - 40 + shift) + zone + filler * (20_000 - shift) + "a"
    if variant == "wide":
        text = "é" + text
    if variant == "bytes":
        pattern, text = pattern.encode(), text.encode()
    expected = _items(stdre.compile(pattern).finditer(text))
    assert _items(rurex.compile(pattern).finditer(text)) == expected
    assert _drain(rurex.compile(pattern).scanner(text)) == expected


@pytest.mark.parametrize("delta", range(-2, 3))
@pytest.mark.parametrize("pattern", [rb"a|x$", rb"a|\bz\b", rb"(?m)a|x$", rb"abc|a"])
def test_a_window_ending_near_the_lookahead_mark_equals_re(pattern, delta):
    # `endpos` ends the haystack: both forms of `$` match there, and the probe is
    # skipped when the window ends before the mark.
    text = (HEAD + "x" * (MARK - len(HEAD) - 80) + " z abc " * 40 + "x" * 1_000).encode()
    endpos = MARK + delta
    ours = rurex.compile(pattern).finditer(text, 0, endpos)
    theirs = stdre.compile(pattern).finditer(text, 0, endpos)
    assert _items(ours) == _items(theirs)
    ours = rurex.compile(pattern).scanner(text, 0, endpos)
    theirs = stdre.compile(pattern).scanner(text, 0, endpos)
    assert _drain(ours) == _drain(theirs)


@pytest.mark.parametrize("data", [DENSE, DENSE_BYTES], ids=["str", "bytes"])
def test_a_match_call_discards_what_was_scanned_ahead(counted, data):
    pattern = r"\w+|\s" if isinstance(data, str) else rb"\w+|\s"
    ours = rurex.compile(pattern).scanner(data)
    theirs = stdre.compile(pattern).scanner(data)
    # Words and spaces alternate, so 1,100 pulls cover the 4 KB gate (the
    # first 1,024 hold the GIL); the refill after them buffers 1,024 matches.
    for _ in range(1_100):
        assert ours.search().span() == theirs.search().span()
    # This pull comes from the buffer: no search runs.
    assert counted(lambda: ours.search())["searched"] == 0
    theirs.search()
    # `match` runs from the cursor whatever is buffered and drops the buffer:
    # the `search` after it runs one search of its own, and the pulls that
    # follow equal `re`'s, which a stale buffer would not give.
    got = []
    work = counted(lambda: got.extend([ours.match(), ours.search()]))
    assert work["anchored"] == 1
    assert work["searched"] == 1
    assert [_view(m) for m in got] == [_view(theirs.match()), _view(theirs.search())]
    for _ in range(20):
        assert _view(ours.search()) == _view(theirs.search())


# --- one iterator pulled from several threads ------------------------------

# `re`'s scanner is marked as executing while it scans and raises this for a
# second caller. Its scan holds the GIL, so that happens between threads only
# when the interpreter runs without one; with a GIL the second caller waits.
BUSY = "regular expression scanner already executing"


def _gil_enabled():
    return getattr(sys, "_is_gil_enabled", lambda: True)()


def _share(step, workers=4):
    """Pull `step` (a callable returning a match or None) in `workers`
    threads until it is exhausted. A pull that raises BUSY is retried and
    counted; any other exception is returned. Returns the spans taken, the
    number of BUSY errors, the number of times a pull waited (read from the
    counters of a counting build, else 0) and the other errors."""
    spans, errors = [], []
    busy = [0] * workers
    waited = [0] * workers
    start = threading.Barrier(workers)

    def work(i):
        start.wait()
        while True:
            try:
                m = step()
            except ValueError as exc:
                if str(exc) != BUSY:
                    errors.append(exc)
                    return
                busy[i] += 1
                continue
            except BaseException as exc:  # noqa: BLE001 - the test reports it
                errors.append(exc)
                return
            if m is None:
                break
            spans.append(m.span())
        if hasattr(rurex, "_counters"):
            waited[i] = rurex._counters()["waited"]

    threads = [threading.Thread(target=work, args=(i,)) for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return spans, sum(busy), sum(waited), errors


def _run_shared(shared, kind):
    """One shared iterator or scanner over a haystack large enough that it
    reaches refills that release the GIL: the spans taken (sorted), the
    BUSY count, the waits, the other errors and the spans `re` finds."""
    data = DENSE * 8
    pattern = r"\w+"
    if kind == "bytes":
        data, pattern = data.encode(), pattern.encode()
    p = rurex.compile(pattern)
    if shared == "finditer":
        it = p.finditer(data)
        step = lambda: next(it, None)  # noqa: E731
    else:
        step = p.scanner(data).search
    spans, busy, waited, errors = _share(step)
    expected = [m.span() for m in stdre.compile(pattern).finditer(data)]
    return sorted(spans), busy, waited, errors, expected


@pytest.mark.parametrize("kind", ["str", "bytes"])
@pytest.mark.parametrize("shared", ["finditer", "scanner"])
def test_threads_sharing_one_iterator_get_each_match_once(kind, shared):
    # Each match goes to exactly one caller on every build. With a GIL the
    # threads take turns and none raises; without one the second caller
    # raises BUSY, as `re` does, and the test retries it. Contention is
    # near certain with four threads on 160,000 matches; the loop only
    # keeps a lucky run from failing the free-threaded check.
    busy_total = waited_total = 0
    counting = hasattr(rurex, "_counters")
    for _ in range(20):
        spans, busy, waited, errors, expected = _run_shared(shared, kind)
        assert errors == []
        assert spans == expected
        busy_total += busy
        waited_total += waited
        if busy_total or (_gil_enabled() and (waited_total or not counting)):
            break
    if _gil_enabled():
        assert busy_total == 0
        if counting:
            assert waited_total > 0, "no pull ever waited for another"
    else:
        assert busy_total > 0, "no thread ever found the scanner executing"


def test_reading_pattern_never_makes_a_scan_raise():
    # `re`'s scanner exposes `pattern` as a plain attribute, so reading it
    # while another thread scans must neither raise nor make the scan raise.
    p = rurex.compile(rb"\w+")
    for _ in range(20):
        sc = p.scanner(DENSE_BYTES * 8)
        errors, taken = [], []
        stop = threading.Event()
        start = threading.Barrier(3)

        def read():
            start.wait()
            while not stop.is_set():
                try:
                    assert sc.pattern is p
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)
                    return

        def scan():
            start.wait()
            while True:
                try:
                    m = sc.search()
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)
                    return
                if m is None:
                    return
                taken.append(m)

        readers = [threading.Thread(target=read) for _ in range(2)]
        scanner = threading.Thread(target=scan)
        for t in [*readers, scanner]:
            t.start()
        scanner.join()
        stop.set()
        for t in readers:
            t.join()
        assert errors == []
        assert len(taken) == len(DENSE_BYTES.split()) * 8


@pytest.mark.skipif(
    _gil_enabled(), reason="needs a free-threaded build to turn the GIL back on"
)
def test_a_free_threaded_build_with_the_gil_enabled_serializes():
    # `re` raises BUSY only without a GIL, so with PYTHON_GIL=1 it waits.
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "import test_scan_ahead as t;"
        "assert t._gil_enabled();"
        "r = [t._run_shared(s, 'bytes') for s in ('finditer', 'scanner')];"
        "print([(x[0] == x[4], x[1], x[3]) for x in r])"
    )
    run = subprocess.run(
        [sys.executable, "-c", script, os.path.dirname(__file__)],
        env={**os.environ, "PYTHON_GIL": "1"},
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.strip() == "[(True, 0, []), (True, 0, [])]", run.stderr
