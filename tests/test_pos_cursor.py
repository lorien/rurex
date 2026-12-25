"""The per-thread `pos` cursor on large warm non-ASCII strings.

A call on a warm non-ASCII `str` finds the byte offset of `pos` by counting
UCS units from the nearer of the text start and the thread's cursor. The
cursor holds a strong reference to the string it points into, so its
address cannot name another string. These tests check that the answers
equal `re`'s wherever the cursor stands, and that the reference is held
and released as described.
"""

import gc
import random
import re as stdre
import threading
import weakref

import pytest

import rurex
from support import same_match, warm_utf8_cache

# The cursor's threshold in units, and a size well above it.
THRESHOLD = 1 << 14
BIG = 70_000

UNITS = {
    "ucs1": "é",
    "ucs2": "日",
    "ucs4": "\U0001f600",
}
# One word character of each storage width (an emoji is not one).
LETTERS = {"ucs1": "é", "ucs2": "日", "ucs4": "\U00020000"}


class Text(str):
    """A `str` subclass: it takes the same path and supports weak references."""


def big_text(unit, cls=str, salt="b"):
    # Mixed widths of UTF-8 (1 to 4 bytes) in one string of the kind `unit`
    # forces, with a distinct pattern per salt.
    text = (unit + "a" + salt + " ") * (BIG // 4 + 1)
    return warm_utf8_cache(cls(text.encode().decode()))


def other_big_text():
    return big_text("é", salt="c")


def shifted_text(unit, odd):
    """Same length and storage width for both layouts, different byte offsets.

    `unit` sits at index 0 mod 4 in one layout and at index 1 mod 4 in the
    other, so a byte offset taken from one string and applied to the other
    at an index that is 1 mod 4 is off by `w - 1` bytes, where `w` is the
    UTF-8 width of `unit` (1, 2 or 3 bytes).
    """
    block = "a" + unit + "b " if odd else unit + "ab "
    return warm_utf8_cache((block * (BIG // 4 + 1)).encode().decode())


def spans_equal_re(pattern, reference, text, positions):
    for pos in positions:
        theirs, ours = reference.search(text, pos), pattern.search(text, pos)
        assert (ours is None) == (theirs is None), pos
        if theirs:
            assert ours.span() == theirs.span(), pos


@pytest.mark.parametrize("unit", list(UNITS.values()), ids=list(UNITS))
def test_positions_around_the_cursor_equal_re(unit):
    text = big_text(unit)
    ours, theirs = rurex.compile("b"), stdre.compile("b")
    rng = random.Random(unit)
    # Forwards, backwards, repeated and jumping positions, with `endpos`
    # before, inside and past the text.
    positions = [0, 1, 7, 7, 8, 5, BIG - 3, 3, len(text) - 1, len(text), len(text) + 5]
    positions += [rng.randrange(len(text)) for _ in range(300)]
    for pos in positions:
        for endpos in (None, pos, pos + 9, len(text) // 2, len(text) + 3):
            if endpos is None:
                a, b = ours.search(text, pos), theirs.search(text, pos)
            else:
                a, b = ours.search(text, pos, endpos), theirs.search(text, pos, endpos)
            assert (a is None) == (b is None), (pos, endpos)
            if b:
                assert a.span() == b.span(), (pos, endpos)


@pytest.mark.parametrize("unit", list(LETTERS.values()), ids=list(LETTERS))
def test_match_calls_around_the_end_of_a_long_match_equal_re(unit):
    # `match` leaves the cursor at the end of its match, so the next call
    # counts from there: on to a later `pos`, or back into the match and
    # before it. The other calls here match nothing, match empty text or end
    # at an `endpos` inside the word.
    word = (unit + "ab") * 2_000
    text = warm_utf8_cache((word + " ") * 6)
    source = r"(?:(\w)\w*)?"
    ours, theirs = rurex.compile(source), stdre.compile(source)
    miss = rurex.compile("!")
    start = 2 * (len(word) + 1)
    end = start + len(word)
    around = [end, end + 1, end - 1, end - 5, start + 1, start, start - 2, 1, len(text) - 2, len(text)]
    for pos in around:
        for endpos in (len(text), end - 7, end + 9):
            if endpos < pos:
                continue  # finds nothing here; `re` differs (test_match_endpos.py)
            assert ours.match(text, start).span() == (start, end)
            a, b = ours.match(text, pos, endpos), theirs.match(text, pos, endpos)
            same_match(a, b, (pos, endpos))
            assert (a and (a.pos, a.endpos)) == (b and (b.pos, b.endpos)), (pos, endpos)
            # The other methods read the position a `match` left, also after a miss.
            same_match(ours.search(text, pos, endpos), theirs.search(text, pos, endpos), (pos, endpos))
            assert miss.match(text, end - 3) is None
            same_match(ours.search(text, pos, endpos), theirs.search(text, pos, endpos), (pos, endpos))
            window = (text, pos, endpos)
            assert ours.match(text, start).end() == end
            same_match(ours.fullmatch(*window), theirs.fullmatch(*window), (pos, endpos))
            assert ours.match(text, start).end() == end
            assert ours.findall(*window) == theirs.findall(*window), (pos, endpos)
            expected = [m.regs for m in theirs.finditer(*window)]
            assert ours.match(text, start).end() == end
            assert [m.regs for m in ours.finditer(*window)] == expected, (pos, endpos)
            assert ours.match(text, start).end() == end
            assert ours.count(*window) == len(expected), (pos, endpos)


@pytest.mark.parametrize("same_string", [True, False], ids=["same-string", "other-string"])
@pytest.mark.parametrize("unit", list(LETTERS.values()), ids=list(LETTERS))
def test_a_match_at_zero_leaves_an_older_cursor_that_the_next_call_reads(unit, same_string):
    # `match(s, 0)` does not move the cursor, so the call at its end finds
    # the position an earlier call left, in this string or in another one.
    text = warm_utf8_cache(((unit + "ab") * 2_000 + " ") * 6)
    older = text if same_string else other_big_text()
    ours, theirs = rurex.compile(r"\w+|."), stdre.compile(r"\w+|.")
    for pos in (1, 6_005, len(text) - 7):
        same_match(ours.match(older, pos), theirs.match(older, pos), pos)
        first = ours.match(text, 0)
        same_match(first, theirs.match(text, 0), pos)
        assert first.end() == 6_000
        for _ in range(3):
            end = first.end()
            first = ours.match(text, end)
            same_match(first, theirs.match(text, end), (pos, end))


def test_two_large_strings_in_turn_each_get_their_own_offsets():
    first, second = big_text("é"), big_text("日", salt="c")
    pairs = [(rurex.compile("b"), stdre.compile("b"), first), (rurex.compile("c"), stdre.compile("c"), second)]
    for pos in range(0, BIG, 997):
        for ours, theirs, text in pairs:
            assert ours.search(text, pos).span() == theirs.search(text, pos).span()


def test_cursor_keeps_its_string_alive_until_the_next_large_string():
    pattern = rurex.compile("b")
    text = big_text("é", cls=Text)
    ref = weakref.ref(text)
    assert pattern.search(text, BIG // 2) is not None
    del text
    gc.collect()
    assert ref() is not None  # the cursor holds it
    assert pattern.search(other_big_text(), BIG // 2, BIG // 2 + 8) is None
    gc.collect()
    assert ref() is None  # replaced, so released


@pytest.mark.parametrize(
    ("units", "held"), [(THRESHOLD - 1, False), (THRESHOLD, True)], ids=["below", "at"]
)
def test_only_strings_of_the_threshold_size_are_held(units, held):
    pattern = rurex.compile("b")
    text = warm_utf8_cache(Text("é" * (units - 1) + "b"))
    ref = weakref.ref(text)
    assert pattern.search(text, units // 2) is not None
    del text
    gc.collect()
    assert (ref() is not None) is held


# Ends at a shallow index so the next string's first call, which is deep,
# is nearer the stale anchor than the text start.
POSITIONS = (BIG // 2 + 1, BIG - 7, 1, 5)


@pytest.mark.parametrize("unit", list(UNITS.values()), ids=list(UNITS))
def test_strings_of_one_length_and_other_layouts_are_read_with_their_own_offsets(unit):
    pattern, reference = rurex.compile("b"), stdre.compile("b")
    text = shifted_text(unit, odd=False)
    address = id(text)
    spans_equal_re(pattern, reference, text, POSITIONS)  # the cursor points here
    del text
    # The cursor keeps the string alive, so nothing can be allocated at its
    # address however much is allocated (no call on these replaces it yet).
    held = [shifted_text(unit, odd=bool(k % 2)) for k in range(60)]
    assert all(id(candidate) != address for candidate in held)
    # The first call below replaces the entry, which frees the first string.
    # These candidates already exist, so none can take its address; that can
    # happen only to the strings allocated after the loop. The entry always
    # comes from the previous string, which has another layout, so an offset
    # kept across strings would be off by `w - 1` bytes here (every index in
    # POSITIONS is 1 mod 4).
    for candidate in held:
        spans_equal_re(pattern, reference, candidate, POSITIONS)
    del held, candidate
    gc.collect()
    for k in range(100):
        spans_equal_re(pattern, reference, shifted_text(unit, odd=bool(k % 2)), POSITIONS)


def test_a_thread_that_exits_leaves_no_held_string():
    pattern = rurex.compile("b")
    made = []

    def work():
        text = big_text("é", cls=Text)
        made.append(weakref.ref(text))
        assert pattern.search(text, BIG // 2) is not None

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    # The exiting thread's cursor drops its reference while detached; the
    # release is deferred to the next call that attaches (any rurex call).
    pattern.search("b")
    gc.collect()
    assert made[0]() is None


def test_a_finalizer_that_calls_back_in_runs_after_the_cursor_is_replaced():
    # Releasing the old entry runs this subclass's `__del__`, which reads a
    # large string itself and so takes the cursor's cell while it is released.
    pattern, reference = rurex.compile("b"), stdre.compile("b")
    other = shifted_text("é", odd=True)
    nested = []

    class Noisy(Text):
        def __del__(self):
            nested.append(pattern.search(other, BIG // 2 + 1).span())

    text = warm_utf8_cache(Noisy(shifted_text("é", odd=False)))
    assert pattern.search(text, BIG // 2) is not None
    del text
    assert not nested  # still held
    pattern.search(other_big_text(), BIG // 2)  # replaces the entry, releasing `text`
    expected = reference.search(other, BIG // 2 + 1).span()
    assert nested == [expected]
    assert pattern.search(other, BIG // 2 + 1).span() == expected


def test_a_finalizer_that_calls_back_in_runs_after_match_moves_the_cursor():
    # As above through `match`, which moves the cursor after the scan, to
    # the end of its match.
    pattern, reference = rurex.compile(r"\w+"), stdre.compile(r"\w+")
    other, third = shifted_text("é", odd=True), other_big_text()
    pos = BIG // 2 + 1
    nested = []

    class Noisy(Text):
        def __del__(self):
            nested.append(pattern.match(other, pos).span())

    text = warm_utf8_cache(Noisy(shifted_text("é", odd=False)))
    assert pattern.match(text, pos) is not None
    del text
    assert not nested  # still held
    assert pattern.match(third, pos).span() == reference.match(third, pos).span()
    expected = reference.match(other, pos).span()
    assert nested == [expected]
    for text in (third, other):
        assert pattern.match(text, pos + 4).span() == reference.match(text, pos + 4).span()


def test_threads_sharing_one_string_each_keep_their_own_cursor():
    text = big_text("日")
    pattern, reference = rurex.compile("b"), stdre.compile("b")
    expected = {pos: (m.span() if (m := reference.search(text, pos)) else None) for pos in range(0, BIG, 13)}
    errors = []

    def work(offset):
        try:
            for pos in sorted(expected, key=lambda p: (p * 7 + offset) % BIG):
                m = pattern.search(text, pos)
                assert (m.span() if m else None) == expected[pos], pos
        except BaseException as exc:  # noqa: BLE001 - reported to the main thread
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(k,)) for k in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors


@pytest.mark.parametrize("unit", ["é", "日"], ids=["ucs1", "ucs2"])
def test_a_shallow_call_after_a_deep_one_counts_from_the_text_start(counted, unit):
    # The cursor stands near the end of a 1M-unit string; a call at `pos` 5
    # is nearer the text start, so it must not count back over the whole
    # string.
    pattern = rurex.compile("b")
    text = warm_utf8_cache((unit + "ab ") * 250_000)
    deep, shallow = len(text) - 7, 5
    pattern.search(text, deep)
    counts = counted(lambda: pattern.match(text, shallow))
    assert counts["walked"] <= shallow, "guards: counted from the text start, not the cursor"


@pytest.mark.parametrize("unit", list(LETTERS.values()), ids=list(LETTERS))
def test_match_at_the_previous_end_does_not_count_the_previous_match_again(counted, unit):
    # The lexer loop: `m.end()` is the next `pos`. The first match is 30,000
    # characters long; the next call starts at its end, where the cursor
    # stands, and matches one character.
    pattern = rurex.compile(r"\w+|.")
    text = warm_utf8_cache((unit + "ab") * 10_000 + " " + unit * 10)
    end = pattern.match(text, 1).end()
    assert end == 30_000
    counts = counted(lambda: pattern.match(text, end))
    assert counts["walked"] <= 2, "guards: the next `pos` is found at the cursor"
