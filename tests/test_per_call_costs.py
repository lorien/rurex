"""Fixed per-call costs: RegexSet GIL release, module-cache hits, templates."""

import re

import pytest

import rurex

# Past the 4 KB threshold above which a scan releases the GIL.
LONG = "ab " * 4000

SETS = {
    "str": (rurex.compile_set([r"\d+", r"zz", r"b"]), "ab 12"),
    "bytes": (rurex.compile_set([rb"\d+", rb"zz", rb"b"]), b"ab 12"),
}


@pytest.mark.parametrize("method", ["is_match", "matches"])
@pytest.mark.parametrize("kind", ["str", "bytes"])
def test_regex_set_scan_of_a_short_haystack_keeps_the_gil(counted, kind, method):
    rs, hay = SETS[kind]
    work = counted(lambda: getattr(rs, method)(hay))
    assert work["detached"] == 0


@pytest.mark.parametrize("method", ["is_match", "matches"])
def test_regex_set_scan_of_a_long_haystack_releases_the_gil(counted, method):
    # See also `test_gil_handling_of_a_regex_set_scan` in
    # `tests/test_one_shot_bytes_like.py`.
    rs, _ = SETS["str"]
    work = counted(lambda: getattr(rs, method)(LONG))
    assert work["detached"] == 1


# A window of a large haystack


# `fullmatch` on a VERBOSE pattern that ends in a comment: the anchored
# `\A(?:...)\z` build fails, so it takes the plain-search
# fallback. The last case reaches that branch for as long as that bug stands.
WINDOW_CALLS = {
    "search": (r"\S+", 0, "search"),
    "fullmatch": (r"\S+", 0, "fullmatch"),
    "fullmatch-fallback": (r"\S+ # c", rurex.X, "fullmatch"),
}


@pytest.mark.parametrize("window, detached", [((0, None), 1), ((len(LONG) - 3, None), 0)])
@pytest.mark.parametrize("kind", ["str", "bytes"])
@pytest.mark.parametrize("call", list(WINDOW_CALLS))
def test_a_scan_releases_the_gil_for_the_window_it_scans(counted, call, kind, window, detached):
    # The gate is the scanned window's size, not the length of the text
    # before it: a three-character window of a 12,000-character string
    # keeps the GIL, whose handoff would cost more than the scan.
    pattern, flags, method = WINDOW_CALLS[call]
    text = LONG if kind == "str" else LONG.encode()
    p = rurex.compile(pattern if kind == "str" else pattern.encode(), flags)
    pos, endpos = window
    work = counted(lambda: getattr(p, method)(text, pos, endpos))
    assert work["detached"] == detached


# Replacement templates

BAD_TEMPLATES = [
    r"\q",
    r"\2",
    r"\g<x>",
    r"\g<1",
    r"\g",
    r"\g<100>",
    r"\777",
    "line one\n\\q",
    "é\\q",
]


def _failure(call):
    """The exception a call raises, as a comparable tuple (`re.error` and
    `rurex.error` are different classes, so the class is reduced to a kind)."""
    with pytest.raises(Exception) as info:
        call()
    exc = info.value
    return (
        IndexError if isinstance(exc, IndexError) else "pattern error",
        getattr(exc, "msg", None) or str(exc),
        getattr(exc, "pos", None),
        getattr(exc, "lineno", None),
        getattr(exc, "colno", None),
    )


@pytest.mark.parametrize("template", BAD_TEMPLATES)
@pytest.mark.parametrize("method", ["sub", "subn", "expand"])
def test_template_errors_match_re_on_every_call(method, template):
    # A failing template is never cached: the second call raises the same
    # error as the first, and both are the error `re` raises.
    def call(module, tpl):
        if method == "expand":
            return module.search(r"(a)", "xa").expand(tpl)
        return getattr(module, method)(r"(a)", tpl, "xa")

    expected = _failure(lambda: call(re, template))
    ours = _failure(lambda: call(rurex, template))
    assert ours == expected
    assert _failure(lambda: call(rurex, template)) == ours


@pytest.mark.parametrize("template", [rb"\q", rb"\2", rb"\g<x>", rb"\777"])
@pytest.mark.parametrize("method", ["sub", "expand"])
def test_bytes_template_errors_match_re(method, template):
    def call(module):
        if method == "expand":
            return module.search(rb"(a)", b"xa").expand(template)
        return module.sub(rb"(a)", template, b"xa")

    expected = _failure(lambda: call(re))
    ours = _failure(lambda: call(rurex))
    assert ours == expected
    assert _failure(lambda: call(rurex)) == ours


def test_repeated_templates_give_the_same_result_as_re():
    text = "ab12 cd34 ef56"
    pattern = r"(?P<w>[a-z]+)(\d+)"
    templates = [r"\2\g<w>", r"[\g<0>]", r"\1-\2", "plain", r"\n\t\\", r"\141\0"]
    for _ in range(3):
        for tpl in templates:
            assert rurex.sub(pattern, tpl, text) == re.sub(pattern, tpl, text)
            assert rurex.subn(pattern, tpl, text) == re.subn(pattern, tpl, text)
            m, n = rurex.search(pattern, text), re.search(pattern, text)
            assert m.expand(tpl) == n.expand(tpl)


def test_many_distinct_templates_stay_correct_past_the_cache_bound():
    pattern = rurex.compile(r"(\d)")
    for i in range(200):
        tpl = f"<{i}:\\1>"
        assert rurex.sub(pattern, tpl, "a1") == f"a<{i}:1>"
    # The oldest templates were evicted; they parse and expand again.
    assert rurex.sub(pattern, "<0:\\1>", "a1") == "a<0:1>"


def test_templates_are_resolved_per_pattern():
    # The same template text means different things for two patterns.
    assert rurex.sub(r"(?P<a>x)", r"\g<a>!", "x") == "x!"
    with pytest.raises(IndexError):
        rurex.sub(r"(?P<b>x)", r"\g<a>!", "x")
    assert rurex.sub(r"(x)(y)", r"\2\1", "xy") == "yx"
    with pytest.raises(rurex.error, match="invalid group reference 2"):
        rurex.sub(r"(x)", r"\2\1", "xy")
