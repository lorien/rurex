"""A haystack with both a lone surrogate and a stand-in block character.

A lone surrogate in a `str` haystack is matched as a private-use
stand-in (U+F0000 + offset) and restored in results. A real character
from that block in the same haystack would be restored as a surrogate
too, so such a haystack raises `UnicodeEncodeError` whatever the order
or distance between the two (`utf8_of_filtered`, both kernels). A block
character without a surrogate is ordinary text. Strings are built with
`chr()` because newer Pythons merge literal surrogate pairs.
"""

import re as stdre

import pytest

import rurex

SURROGATE = chr(0xD800)
BLOCK_LOW = chr(0xF0000)
BLOCK_HIGH = chr(0xF07FF)

# Characters between the two, chosen to cross the 8-unit SIMD chunk, the
# 32-unit mark, and the 32 KiB GIL-release threshold (20000 UCS-4 units
# are 80000 bytes).
GAPS = [0, 1, 7, 8, 9, 31, 32, 33, 20_000]
LEADS = [0, 3]

APIS = {
    "search": lambda m, t: m.compile(".").search(t),
    "findall": lambda m, t: m.compile(".").findall(t),
    "finditer": lambda m, t: list(m.compile(".").finditer(t)),
    "sub": lambda m, t: m.compile(".").sub("y", t),
    "subn": lambda m, t: m.compile(".").subn("y", t),
    "split": lambda m, t: m.compile(".").split(t),
    "fullmatch": lambda m, t: m.compile(".*", stdre.S).fullmatch(t),
    "module findall": lambda m, t: m.findall(".", t),
    "module sub": lambda m, t: m.sub(".", "y", t),
}


def build(first, gap, second, lead):
    return "a" * lead + first + "a" * gap + second


@pytest.mark.parametrize("api", APIS)
@pytest.mark.parametrize("lead", LEADS)
@pytest.mark.parametrize("gap", GAPS)
@pytest.mark.parametrize("block", [BLOCK_LOW, BLOCK_HIGH])
@pytest.mark.parametrize("surrogate_first", [True, False])
def test_surrogate_and_block_character_raise(api, lead, gap, block, surrogate_first):
    pair = (SURROGATE, block) if surrogate_first else (block, SURROGATE)
    text = build(pair[0], gap, pair[1], lead)
    with pytest.raises(UnicodeEncodeError):
        APIS[api](rurex, text)


def test_many_mapped_chunks_then_block_character_raises():
    text = SURROGATE * 40 + "a" * 40 + BLOCK_LOW + "a" * 5
    with pytest.raises(UnicodeEncodeError):
        rurex.findall(".", text)


def test_block_character_then_many_chunks_then_surrogate_raises():
    text = BLOCK_LOW + "a" * 40 + SURROGATE * 40
    with pytest.raises(UnicodeEncodeError):
        rurex.findall(".", text)


@pytest.mark.parametrize("api", APIS)
@pytest.mark.parametrize("lead", LEADS)
@pytest.mark.parametrize("gap", GAPS)
def test_block_character_alone_matches_like_re(api, lead, gap):
    text = build(BLOCK_LOW, gap, BLOCK_HIGH, lead)
    ours = APIS[api](rurex, text)
    ref = APIS[api](stdre, text)
    if api == "finditer":
        ours = [(m.span(), m.group()) for m in ours]
        ref = [(m.span(), m.group()) for m in ref]
    elif api == "search" or api == "fullmatch":
        ours, ref = (ours.span(), ours.group()), (ref.span(), ref.group())
    assert ours == ref


@pytest.mark.parametrize("surrogate_first", [True, False])
def test_surrogate_alone_still_maps(surrogate_first):
    text = "ab" + SURROGATE + "cd" if surrogate_first else "x" + SURROGATE
    assert rurex.findall(".", text) == stdre.findall(".", text)
    assert rurex.sub(".", "y", text) == stdre.sub(".", "y", text)


# A pattern naming the block opts out of the stand-in mapping, so a
# surrogate raises on its own and a block character is ordinary text.
OPTED_OUT = [BLOCK_LOW, r"\p{Co}"]


@pytest.mark.parametrize("pattern", OPTED_OUT)
@pytest.mark.parametrize("gap", [0, 9, 33])
@pytest.mark.parametrize("surrogate_first", [True, False])
def test_opted_out_pattern_with_both_keeps_raising(pattern, gap, surrogate_first):
    pair = (SURROGATE, BLOCK_LOW) if surrogate_first else (BLOCK_LOW, SURROGATE)
    with pytest.raises(UnicodeEncodeError):
        rurex.findall(pattern, build(pair[0], gap, pair[1], 0))


@pytest.mark.parametrize("gap", [0, 9, 33])
def test_opted_out_pattern_block_character_alone_matches(gap):
    text = build(BLOCK_LOW, gap, BLOCK_LOW, 1)
    assert rurex.findall(BLOCK_LOW, text) == stdre.findall(BLOCK_LOW, text)
    assert rurex.sub(BLOCK_LOW, "y", text) == stdre.sub(BLOCK_LOW, "y", text)


def test_the_block_scan_is_counted_and_needs_a_surrogate(counted):
    """ADR-0033: the collision check is one scan, run only with a surrogate."""
    ucs4 = chr(0x1F600) + " " + "мир " * 400
    work = counted(lambda: rurex.search(".", ucs4))
    # `scanned == 0` only means something if the string was transcoded:
    # a warm UTF-8 cache would borrow and never reach the scan.
    assert work["transcoded"] > 0
    assert work["scanned"] == 0
    with_surrogate = ucs4 + SURROGATE
    assert counted(lambda: rurex.search(".", with_surrogate))["scanned"] == 1
    # Several surrogates still scan once.
    many = ucs4 + SURROGATE + "x" + SURROGATE
    assert counted(lambda: rurex.search(".", many))["scanned"] == 1
    # A collision scans once and raises.
    collision = ucs4 + SURROGATE + BLOCK_LOW

    def run():
        with pytest.raises(UnicodeEncodeError):
            rurex.search(".", collision)

    assert counted(run)["scanned"] == 1
