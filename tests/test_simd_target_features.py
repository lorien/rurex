"""Every function in the AVX2 transcoder carries the target features (ADR-0033).

``#[target_feature(enable = "avx2")]`` is not decoration: LLVM refuses to
inline a function compiled with a target feature into a caller that lacks
it, so a helper without the attribute becomes a real *call* — once per
chunk, with the register spilling that implies. The deferred stand-in scan
lost six times its cost that way (+24% of a cold UCS-4 call instead of
+4.1%), and nothing in the source showed it.

The rule is inverted from "does this function look like it uses AVX2" to
"every function here is AVX2 unless it is on the allowlist": a helper can
reach an intrinsic through another helper, so no text search can tell
whether the attribute is needed. `bmi2` works the same way, one level
down: a function that uses `pext`/`pdep` directly, or that calls one that
does, needs it too — for allowlisted functions as well, since reaching
`bmi2` from code that must run without AVX2 is a contradiction.

What a source test cannot see: whether the compiler actually inlined,
items produced by a macro, and intrinsics behind an FFI call. It proves
that the attribute the inliner needs is present, on the items it can
parse, and it fails loudly rather than silently when it cannot parse one
(attributes must stay on a single line, and `test_no_function_escapes_the_scan`
catches a `fn` the item regex misses).
"""

import pathlib
import re

SOURCE = pathlib.Path(__file__).resolve().parent.parent / "src/utf8/simd.rs"

# The only functions in the file that may run on a CPU without AVX2, and
# therefore the only ones an intrinsic may not appear in. Each needs a
# reason: the allowlist is the one place where the rule is suspended.
ALLOWED = {
    "transcode": "the dispatcher: it picks the kernel after `supported()`",
    "scalar_into": "the scalar encoder used for error lanes and tails",
    "supported": "feature detection, which must run on every CPU",
    "build_pack_table": "a `const fn` evaluated at compile time",
}

AVX2_INTRINSIC = re.compile(r"_mm256_|_mm_|__m256i|__m128i")
BMI2_INTRINSIC = re.compile(r"_pext_|_pdep_")
# The module boundary is the pair, not the attribute alone: `#[cfg(test)]`
# may legitimately appear on an item earlier in the file, or inside a
# comment, and neither means the scan should stop there.
TEST_MODULE = re.compile(r"(?m)^#\[cfg\(test\)\]\s*\n\s*mod\s+tests\b")
ITEM = re.compile(
    r"(?m)^[ \t]*(?P<signature>(?:(?:pub(?:\([^)]*\))?|unsafe|const|async"
    r'|extern(?:\s+"[^"]*")?)\s+)*fn\s+(?P<name>\w+))'
)


def body_source(text=None):
    """The file (or the given text) before the test module."""
    text = SOURCE.read_text() if text is None else text
    match = TEST_MODULE.search(text)
    assert match, "the test module marker moved; this scan needs updating"
    return text[: match.start()]


def items(text=None):
    text = body_source(text)
    matches = list(ITEM.finditer(text))
    for index, match in enumerate(matches):
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        brace = text.find("{", match.end(), stop)
        assert brace != -1, match.group("name")
        yield {
            "name": match.group("name"),
            "attributes": attributes_above(text, match.start()),
            "body": text[brace:stop],
        }


def attributes_above(text, start):
    """The single-line attribute block above an item, joined.

    Only lines that start with `#[` are collected, so no comment can ever
    satisfy a feature check; blank lines and comments between attributes
    are skipped. Multi-line attributes are refused by
    `multiline_attribute_offenders` rather than half-read here.
    """
    collected = []
    for line in reversed(text[:start].splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        if not stripped.startswith("#["):
            break
        collected.append(stripped)
    return " ".join(reversed(collected))


def multiline_attribute_offenders(text=None):
    """Attribute lines that do not open and close on the same line."""
    offenders = []
    for number, line in enumerate(body_source(text).splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#[") and stripped.count("[") != stripped.count("]"):
            offenders.append((number, stripped))
    return offenders


def code_only(body):
    """The body with comments removed, so prose cannot trip or satisfy a rule."""
    body = re.sub(r"/\*.*?\*/", " ", body, flags=re.S)
    return re.sub(r"//[^\n]*", "", body)


def has_feature(item, feature):
    """Whether the item's attributes enable `feature`.

    Matches one `enable`, several in one attribute, and a
    `cfg_attr`-wrapped form, because all three compile to the same thing.
    """
    return re.search(
        rf'target_feature\([^)]*enable\s*=\s*"{feature}"', item["attributes"]
    ) is not None


def calls(item, names):
    """Whether the item's body calls one of `names`, turbofish included."""
    body = code_only(item["body"])
    return any(
        re.search(rf"\b{re.escape(name)}\s*(::<[^;()]*>)?\s*\(", body)
        for name in names
    )


def avx2_offenders(text=None):
    return [
        item["name"]
        for item in items(text)
        if item["name"] not in ALLOWED and not has_feature(item, "avx2")
    ]


def intrinsic_in_allowed(text=None):
    return [
        item["name"]
        for item in items(text)
        if item["name"] in ALLOWED
        and (
            AVX2_INTRINSIC.search(code_only(item["body"]))
            or BMI2_INTRINSIC.search(code_only(item["body"]))
        )
    ]


def bmi2_offenders(text=None):
    """Functions that must carry `bmi2` but do not.

    An allowlisted function is exempt from the *call* half on purpose:
    `transcode` calls the kernel exactly to hand it the work, after
    `supported()`, and that one un-inlined call per call is the design.
    An allowlisted function may still not use `pext`/`pdep` itself —
    `intrinsic_in_allowed` holds that half.
    """
    everything = list(items(text))
    bmi2_users = {item["name"] for item in everything if has_feature(item, "bmi2")}
    return [
        item["name"]
        for item in everything
        if not has_feature(item, "bmi2")
        and (
            BMI2_INTRINSIC.search(code_only(item["body"]))
            or (
                item["name"] not in ALLOWED
                and calls(item, bmi2_users - {item["name"]})
            )
        )
    ]


def test_every_function_is_avx2_or_explicitly_allowed():
    offenders = avx2_offenders()
    assert not offenders, (
        "these functions in src/utf8/simd.rs lack "
        '#[target_feature(enable = "avx2")], so they cannot be inlined into '
        f"the kernel and cost a call per chunk: {offenders}. If one of them "
        "really runs without AVX2, add it to ALLOWED with a reason."
    )


def test_an_allowed_function_uses_no_intrinsic_itself():
    offenders = intrinsic_in_allowed()
    assert not offenders, (
        "these functions are allowlisted as non-AVX2 but use an intrinsic: "
        f"{offenders}. Either drop them from ALLOWED and attribute them, or "
        "move the intrinsic out."
    )


def test_every_function_that_reaches_bmi2_carries_bmi2():
    assert any(has_feature(item, "bmi2") for item in items()), (
        "no bmi2 user found; the scan is looking at the wrong file"
    )
    offenders = bmi2_offenders()
    assert not offenders, (
        "these functions reach pext/pdep without "
        f'#[target_feature(enable = "bmi2")]: {offenders}'
    )


def test_attributes_stay_on_one_line():
    offenders = multiline_attribute_offenders()
    assert not offenders, (
        "attributes must open and close on one line so this guard can read "
        f"them: {offenders}"
    )


def test_the_allowlist_matches_the_file():
    # A rename must not widen the allowlist silently: every allowed name
    # has to still exist, none may carry a feature attribute, and each
    # needs a reason.
    by_name = {item["name"]: item for item in items()}
    missing = sorted(set(ALLOWED) - set(by_name))
    assert not missing, f"ALLOWED names that no longer exist: {missing}"
    attributed = sorted(
        name for name in ALLOWED
        if has_feature(by_name[name], "avx2") or has_feature(by_name[name], "bmi2")
    )
    assert not attributed, (
        f"these are in ALLOWED but carry a feature attribute anyway: {attributed}"
    )
    assert all(reason.strip() for reason in ALLOWED.values()), (
        "every allowlisted name needs a reason"
    )


def test_no_function_escapes_the_scan():
    # An item the regex cannot see is an item the rules do not apply to.
    text = body_source()
    seen = {match.start() for match in ITEM.finditer(text)}
    for match in re.finditer(r"(?m)^[ \t]*(?P<line>.*\bfn\s+\w+)", text):
        stripped = match.group("line").strip()
        if stripped.startswith("//"):
            continue
        assert match.start() in seen, f"unscanned function: {stripped}"


# --- self-tests: the rules fire on the mutations they exist for --------

def with_test_module(source):
    return source + "\n#[cfg(test)]\nmod tests {\n}\n"


def test_a_new_helper_without_the_attribute_is_flagged():
    assert avx2_offenders(with_test_module(
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]


def test_a_caller_of_a_feature_helper_is_flagged():
    # No intrinsic in the caller's own text: the old heuristic missed this.
    assert avx2_offenders(with_test_module(
        '#[target_feature(enable = "avx2")]\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
        "unsafe fn caller(v: u32) -> u32 { helper(v) }\n"
    )) == ["caller"]


def test_a_comment_cannot_satisfy_a_feature_check():
    assert avx2_offenders(with_test_module(
        '// a note: #[target_feature(enable = "avx2")] is needed here\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]


def test_a_multi_line_attribute_is_reported_instead_of_half_read():
    text = with_test_module(
        "#[target_feature(\n"
        '    enable = "avx2"\n'
        ")]\n"
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )
    assert [line for line, _ in multiline_attribute_offenders(text)]
    # And the false failure it would otherwise cause is this rule's job to
    # report, not to leave a mystery.
    assert "helper" in avx2_offenders(text)


def test_a_generic_call_still_counts_as_reaching_the_helper():
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn caller(v: u32) -> u32 { bits::<u32>(v) }\n"
    )) == ["caller"]


def test_an_allowlisted_function_may_not_use_pext_itself():
    assert intrinsic_in_allowed(with_test_module(
        "unsafe fn scalar_into(v: u32) -> u32 { unsafe { _pext_u32(v, 1) } }\n"
    )) == ["scalar_into"]


def test_an_allowlisted_caller_is_exempt_but_a_plain_caller_is_not():
    # The dispatcher calls the kernel once per call, by design; anything
    # else reaching a bmi2 helper must carry the attribute.
    text = with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn transcode(v: u32) -> u32 { bits(v) }\n"
        "unsafe fn caller(v: u32) -> u32 { bits(v) }\n"
    )
    assert bmi2_offenders(text) == ["caller"]


def test_a_comment_mentioning_a_helper_is_not_a_call():
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn transcode(v: u32) -> u32 {\n"
        "    // the kernel is called once per chunk(x) elsewhere\n"
        "    v\n"
        "}\n"
    )) == []


def test_a_comment_holding_the_module_marker_does_not_truncate_the_scan():
    text = (
        "/*\n#[cfg(test)]\n*/\n"
        "unsafe fn helper(v: u32) -> u32 { v }\n"
        "#[cfg(test)]\nmod tests {\n}\n"
    )
    assert "helper" in {item["name"] for item in items(text)}
