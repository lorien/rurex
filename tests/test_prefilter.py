"""Cold non-ASCII str haystacks and the required-first-byte prefilter.

The prefilter is an internal optimization, so these tests only assert
the user-visible contract: skipping a transcode must never change the
answer compared with stdlib `re`, for every query method.
"""

import re as stdre

import pytest

import rurex

PATTERN = r"@[a-zA-Z][a-zA-Z0-9_]{4,31}"


def cold_arabic():
    # A non-ASCII string with no '@'. This literal is encoded to UTF-8
    # the first time it is used, but each operation below must still
    # produce the same answer whether the cache is cold or warm.
    return "مرحبا بالعالم، كيف حالك؟"


def test_absent_required_literal_matches_re():
    text = cold_arabic()
    ours = rurex.compile(PATTERN)
    ref = stdre.compile(PATTERN)

    assert ours.findall(text) == ref.findall(text) == []
    assert list(ours.finditer(text)) == list(ref.finditer(text)) == []
    assert ours.search(text) is None
    assert ours.match(text) is None
    assert ours.fullmatch(text) is None
    assert ours.is_match(text) is False


def test_present_required_literal_still_matches():
    text = "قناة @telegram_channel هنا"
    ours = rurex.compile(PATTERN)
    ref = stdre.compile(PATTERN)

    assert ours.findall(text) == ref.findall(text) == ["@telegram_channel"]


def test_alignment_false_positive_is_harmless():
    # U+0640 (Arabic tatweel) stores as 0x0640; on little-endian its
    # low byte is 0x40, the ASCII '@' byte the prefilter searches for.
    # The unit-alignment check must reject it. The visible answer must
    # still equal re's, whichever path the prefilter chose.
    text = "\u0640" * 32
    assert rurex.compile(PATTERN).findall(text) == stdre.findall(PATTERN, text) == []


def test_lone_surrogate_without_the_required_byte_is_no_match():
    # The skipped transcode is what re does implicitly: it never
    # encodes, so a lone surrogate is just another code unit. When the
    # required byte is present the transcode still raises; full
    # surrogate parity is tracked in plan.md.
    text = "abc\ud800xyz"
    assert rurex.compile(PATTERN).findall(text) == stdre.findall(PATTERN, text) == []


def test_case_folded_ascii_prefix():
    text = "رابط HTTPS://example.com هنا"
    ours = rurex.compile(r"(?i)https?://")
    ref = stdre.compile(r"(?i)https?://")

    assert ours.findall(text) == ref.findall(text) == ["HTTPS://"]


def test_non_ascii_prefix_disables_the_prefilter():
    # The first character can be non-ASCII, so the prefilter must not
    # skip the transcode. This is a behavior test: the answer is still
    # re's.
    text = "٠١٢٣ test"
    ours = rurex.compile(r"\d+")
    ref = stdre.compile(r"\d+")

    assert ours.findall(text) == ref.findall(text)


def test_groups_and_windows_after_prefilter():
    text = "مقدمة @alpha_1 ثم @beta_22 نهاية"
    ours = rurex.compile(r"@([a-z_]+)(\d+)")
    ref = stdre.compile(r"@([a-z_]+)(\d+)")

    assert ours.findall(text) == ref.findall(text)
    for pos, endpos in [(0, len(text)), (1, len(text)), (0, len(text) - 3),
                        (5, len(text) - 5)]:
        got = ours.findall(text, pos, endpos)
        want = ref.findall(text, pos, endpos)
        assert got == want


class Text(str):
    pass


class Blob(bytes):
    pass


# Cold non-ASCII haystacks that hold no '@'. The last one is the
# observable seam for "the transcode never ran": the stand-in block
# collision makes the transcoder raise UnicodeEncodeError (see
# test_surrogates.py), so a clean `re`-identical answer proves the
# prefilter answered before any transcode. A `str` subclass is not a
# compact string, so it never reaches the prefilter; it is here for
# result-type parity only.
NO_REQUIRED_BYTE = [
    pytest.param(cold_arabic, id="arabic"),
    pytest.param(lambda: Text(cold_arabic()), id="str-subclass"),
    pytest.param(lambda: "\U000f0000\ud800", id="transcode-would-raise"),
]
SPLIT_SUB_PATTERN = r"@(\w+)"


def same_result(ours, theirs):
    """Equal values of the exact same types, containers included."""
    assert type(ours) is type(theirs)
    assert ours == theirs
    if isinstance(theirs, (list, tuple)):
        assert [type(x) for x in ours] == [type(x) for x in theirs]


@pytest.mark.parametrize("make", NO_REQUIRED_BYTE)
@pytest.mark.parametrize("maxsplit", [0, 1])
def test_split_without_required_byte_matches_re(make, maxsplit):
    text = make()
    ours = rurex.compile(SPLIT_SUB_PATTERN).split(text, maxsplit)
    theirs = stdre.compile(SPLIT_SUB_PATTERN).split(text, maxsplit)
    same_result(ours, theirs)
    assert ours == [text]
    assert rurex.split(SPLIT_SUB_PATTERN, text, maxsplit=maxsplit) == theirs


@pytest.mark.parametrize("make", NO_REQUIRED_BYTE)
@pytest.mark.parametrize("repl", ["-", r"<\1>", r"\g<0>"])
@pytest.mark.parametrize("count", [0, 1])
def test_sub_and_subn_without_required_byte_match_re(make, repl, count):
    text = make()
    ours = rurex.compile(SPLIT_SUB_PATTERN)
    theirs = stdre.compile(SPLIT_SUB_PATTERN)
    same_result(ours.sub(repl, text, count), theirs.sub(repl, text, count))
    same_result(ours.subn(repl, text, count), theirs.subn(repl, text, count))
    assert ours.subn(repl, text, count) == (text, 0)
    same_result(rurex.sub(SPLIT_SUB_PATTERN, repl, text, count=count),
                stdre.sub(SPLIT_SUB_PATTERN, repl, text, count=count))
    same_result(rurex.subn(SPLIT_SUB_PATTERN, repl, text, count=count),
                stdre.subn(SPLIT_SUB_PATTERN, repl, text, count=count))


@pytest.mark.parametrize("make", NO_REQUIRED_BYTE)
def test_callable_repl_is_never_called_without_the_required_byte(make):
    text = make()

    def boom(match):
        raise AssertionError("no match, so the callable must not run")

    same_result(rurex.compile(SPLIT_SUB_PATTERN).sub(boom, text),
                stdre.compile(SPLIT_SUB_PATTERN).sub(boom, text))
    assert rurex.compile(SPLIT_SUB_PATTERN).subn(boom, text) == (text, 0)


@pytest.mark.parametrize("make", NO_REQUIRED_BYTE)
@pytest.mark.parametrize("method", ["sub", "subn"])
def test_invalid_template_still_raises_without_the_required_byte(make, method):
    # `re` parses the template even when nothing matches.
    text = make()
    with pytest.raises(stdre.error):
        getattr(stdre.compile(SPLIT_SUB_PATTERN), method)(r"\2", text)
    with pytest.raises(rurex.error):
        getattr(rurex.compile(SPLIT_SUB_PATTERN), method)(r"\2", text)


def test_split_sub_still_match_when_the_required_byte_is_present():
    text = "مقدمة @alpha ثم @beta نهاية"
    ours = rurex.compile(SPLIT_SUB_PATTERN)
    theirs = stdre.compile(SPLIT_SUB_PATTERN)

    same_result(ours.split(text), theirs.split(text))
    same_result(ours.split(Text(text), 1), theirs.split(Text(text), 1))
    for repl in ["-", r"<\1>", lambda m: m[1].upper()]:
        for count in (0, 1):
            same_result(ours.sub(repl, text, count), theirs.sub(repl, text, count))
            same_result(ours.subn(repl, text, count), theirs.subn(repl, text, count))


def test_split_sub_alignment_false_positive_is_harmless():
    # U+0640's low byte is the '@' the prefilter looks for; the scan
    # rejects it, and the answer is still `re`'s.
    text = "ـ" * 32
    ours = rurex.compile(SPLIT_SUB_PATTERN)
    theirs = stdre.compile(SPLIT_SUB_PATTERN)
    same_result(ours.split(text), theirs.split(text))
    same_result(ours.subn("-", text), theirs.subn("-", text))


@pytest.mark.parametrize("make", [
    pytest.param(lambda: b"\xd9\x85 no marker", id="bytes"),
    pytest.param(lambda: Blob(b"\xd9\x85 no marker"), id="bytes-subclass"),
    pytest.param(lambda: bytearray(b"\xd9\x85 no marker"), id="bytearray"),
])
def test_bytes_without_the_required_byte_match_re(make):
    data = make()
    ours = rurex.compile(rb"@(\w+)")
    theirs = stdre.compile(rb"@(\w+)")
    same_result(ours.split(data), theirs.split(data))
    same_result(ours.sub(b"-", data), theirs.sub(b"-", data))
    same_result(ours.subn(b"-", data, 1), theirs.subn(b"-", data, 1))
    same_result(ours.sub(lambda m: b"", data), theirs.sub(lambda m: b"", data))


def test_empty_matching_pattern_is_not_prefiltered():
    # `@*` matches the empty string, so no byte is required and the
    # prefilter must stay out of the way: `sub`/`split` insert or split
    # at every position, as in `re`.
    text = cold_arabic()
    ours = rurex.compile("@*")
    theirs = stdre.compile("@*")
    same_result(ours.sub("-", text), theirs.sub("-", text))
    same_result(ours.subn("-", text), theirs.subn("-", text))
    same_result(ours.split(text), theirs.split(text))
    assert ours.subn("-", text)[1] == len(text) + 1


@pytest.mark.parametrize("make", NO_REQUIRED_BYTE)
@pytest.mark.parametrize("method", ["sub", "subn"])
def test_wrong_type_repl_still_raises_without_the_required_byte(make, method):
    # `re` rejects a repl that is neither str, bytes-like nor callable
    # even when nothing matches. (A bytes repl on a str pattern is a
    # different case: `re` only notices it on a match, rurex always
    # rejects it; that divergence predates the prefilter.)
    text = make()
    with pytest.raises(TypeError):
        getattr(stdre.compile(SPLIT_SUB_PATTERN), method)(5, text)
    with pytest.raises(TypeError):
        getattr(rurex.compile(SPLIT_SUB_PATTERN), method)(5, text)
