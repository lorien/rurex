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
whether the attribute is needed.

`bmi2` is a split rule, and the split is deliberate. The *use* half binds
every function, allowlist included: using `pext`/`pdep` itself requires the
attribute. The *call* half exempts allowlisted functions: `transcode` hands
the work to the kernel exactly once per call, after `supported()`, and that
one un-inlined call is what the dispatcher exists to make.

Comments are removed before any rule reads the text, so prose cannot
satisfy or trip a check; an attribute counts only when it is a
`#[target_feature(...)]` line of its own (a `cfg_attr`-wrapped one does not
enable the feature on this target), and it must open and close on one line.

What a source test cannot see: whether the compiler actually inlined,
items produced by a macro, and intrinsics behind an FFI call. It proves
that the attribute the inliner needs is present, on the items it can
parse, and it fails loudly rather than silently when it cannot parse one.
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
ENABLE = re.compile(r'enable\s*=\s*"([^"]*)"')
TEST_MODULE = re.compile(r"(?m)^#\[cfg\(test\)\]\s*\n\s*mod\s+tests\b")
ITEM = re.compile(
    r"(?m)^[ \t]*(?P<signature>(?:(?:pub(?:\([^)]*\))?|unsafe|const|async"
    r'|extern(?:\s+"[^"]*")?)\s+)*fn\s+(?P<name>\w+))'
)


def strip_comments(text):
    """The text with `//` and `/* */` comments blanked, newlines kept.

    Every rule reads this, so a comment can never satisfy or trip one, and
    a commented-out `#[cfg(test)]` cannot end the scan.
    """
    out = []
    i = 0
    while i < len(text):
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            end = len(text) if end == -1 else end + 2
            out.append("".join("\n" if ch == "\n" else " " for ch in text[i:end]))
            i = end
        elif text.startswith("//", i):
            end = text.find("\n", i)
            end = len(text) if end == -1 else end
            out.append(" " * (end - i))
            i = end
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def body_source(text=None):
    """The file (or the given text) before the test module, comment-free."""
    text = strip_comments(SOURCE.read_text() if text is None else text)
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
    """The single-line attribute lines directly above an item.

    Returns them as a list: a `cfg_attr`-wrapped attribute is a different
    attribute and must not be mistaken for the feature one, which is why
    `has_feature` looks at each line separately.
    """
    collected = []
    for line in reversed(text[:start].splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        if not stripped.startswith("#["):
            break
        collected.append(stripped)
    return list(reversed(collected))


def multiline_attribute_offenders(text=None):
    """Attribute lines that do not open and close on the same line."""
    return [
        (number, stripped)
        for number, line in enumerate(body_source(text).splitlines(), 1)
        for stripped in (line.strip(),)
        if stripped.startswith("#[") and stripped.count("[") != stripped.count("]")
    ]


def has_feature(item, feature):
    """Whether a `#[target_feature(...)]` line of this item enables `feature`.

    One `enable` per line, several `enable` keys in one attribute, and a
    comma-separated list inside one string (`"avx2,bmi2"`) all count, since
    rustc accepts all three. A `cfg_attr`-wrapped attribute does not.
    """
    for attribute in item["attributes"]:
        if not attribute.startswith("#[target_feature("):
            continue
        for names in ENABLE.findall(attribute):
            if feature in {name.strip() for name in names.split(",")}:
                return True
    return False


def wrapped_target_feature_offenders(text=None):
    """Items whose AVX2 attribute is hidden inside a `cfg_attr`.

    A text guard cannot evaluate a condition, so it does not guess: a
    `cfg_attr(..., target_feature(enable = "avx2"))` may or may not apply,
    and the supported form is the attribute written directly. Reporting it
    keeps that a decision rather than a silent pass or a mystery failure.
    """
    return [
        item["name"]
        for item in items(text)
        if any(
            "cfg_attr(" in attribute and "target_feature(" in attribute
            for attribute in item["attributes"]
        )
    ]


def calls(item, names):
    """Whether the item's body calls one of `names`, turbofish included."""
    return any(
        re.search(rf"\b{re.escape(name)}\s*(::<[^;()]*>)?\s*\(", item["body"])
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
        and (AVX2_INTRINSIC.search(item["body"]) or BMI2_INTRINSIC.search(item["body"]))
    ]


def bmi2_offenders(text=None):
    """Functions that must carry `bmi2` but do not.

    The *use* half applies to everyone, allowlist included. The *call*
    half exempts allowlisted functions: an un-inlined call from the
    dispatcher is its purpose, not an accident.
    """
    everything = list(items(text))
    bmi2_users = {item["name"] for item in everything if has_feature(item, "bmi2")}
    return [
        item["name"]
        for item in everything
        if not has_feature(item, "bmi2")
        and (
            BMI2_INTRINSIC.search(item["body"])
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


def test_no_avx2_attribute_hides_inside_cfg_attr():
    offenders = wrapped_target_feature_offenders()
    assert not offenders, (
        "these functions hide their target feature inside a cfg_attr: "
        f"{offenders}. A text guard cannot evaluate the condition, so write "
        '#[target_feature(enable = "avx2")] directly.'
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


def escaped_functions(text=None):
    """Names of items the rule reader cannot see.

    Every `fn` in the text is checked, not every line start, so a second
    item on one line cannot hide either.
    """
    text = body_source(text)
    spans = [match.span("signature") for match in ITEM.finditer(text)]
    return [
        match.group(1)
        for match in re.finditer(r"\bfn\s+(\w+)", text)
        if not any(start <= match.start() < stop for start, stop in spans)
    ]


def test_no_function_escapes_the_scan():
    # An item the regex cannot see is an item the rules do not apply to.
    escaped = escaped_functions()
    assert not escaped, f"functions the scan cannot see: {escaped}"


# --- self-tests: the rules fire on the mutations they exist for --------

def with_test_module(source):
    return source + "\n#[cfg(test)]\nmod tests {\n}\n"


def test_a_new_helper_without_the_attribute_is_flagged():
    assert avx2_offenders(with_test_module(
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]


def test_an_indented_item_is_seen():
    assert avx2_offenders(with_test_module(
        "mod inner {\n    unsafe fn helper(v: u32) -> u32 { v }\n}\n"
    )) == ["helper"]


def test_a_second_item_on_one_line_is_reported():
    text = with_test_module(
        "unsafe fn first(v: u32) -> u32 { v } unsafe fn second() {}\n"
    )
    assert escaped_functions(text) == ["second"]


def test_a_comment_cannot_satisfy_a_feature_check():
    assert avx2_offenders(with_test_module(
        '// a note: #[target_feature(enable = "avx2")] is needed here\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]
    # The same line inside a block comment, which the old walk collected.
    assert avx2_offenders(with_test_module(
        '/*\n#[target_feature(enable = "avx2")] */\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]


def test_a_cfg_attr_wrapped_attribute_does_not_count():
    assert avx2_offenders(with_test_module(
        '#[cfg_attr(target_arch = "wasm32", '
        'target_feature(enable = "avx2"))]\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == ["helper"]


def test_another_feature_name_does_not_satisfy_avx2():
    # A guard that accepted any `enable` would pass every other test.
    assert avx2_offenders(with_test_module(
        '#[target_feature(enable = "sse2")]\n'
        "unsafe fn helper(v: u32) -> u32 { unsafe { "
        "_mm256_loadu_si256(v as *const _) as u32 } }\n"
    )) == ["helper"]


def test_another_feature_name_does_not_satisfy_bmi2():
    # The same strictness as the avx2 test above, for the sibling rule: a
    # check that accepted any `enable` left every other bmi2 test passing.
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "sse2")]\n'
        "unsafe fn bits(v: u32) -> u32 { unsafe { _pext_u32(v, 1) } }\n"
    )) == ["bits"]
    # The call half too: a caller credited with the wrong feature is still
    # missing bmi2 when it reaches a bmi2 helper.
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        '#[target_feature(enable = "sse2")]\n'
        "unsafe fn caller(v: u32) -> u32 { bits(v) }\n"
    )) == ["caller"]


def test_a_comma_separated_enable_list_counts():
    # rustc accepts `enable = "avx2,bmi2"` and enables both.
    assert avx2_offenders(with_test_module(
        '#[target_feature(enable = "avx2,bmi2")]\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )) == []
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "avx2,bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn caller(v: u32) -> u32 { bits(v) }\n"
    )) == ["caller"]


def test_a_multi_line_attribute_is_reported_instead_of_half_read():
    text = with_test_module(
        "#[target_feature(\n"
        '    enable = "avx2"\n'
        ")]\n"
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )
    assert multiline_attribute_offenders(text)
    # And the false failure it would otherwise cause is reported here.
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
    text = with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn transcode(v: u32) -> u32 { bits(v) }\n"
        "unsafe fn caller(v: u32) -> u32 { bits(v) }\n"
    )
    assert bmi2_offenders(text) == ["caller"]


def test_a_comment_mentioning_the_helper_is_not_a_call():
    # The caller is *not* allowlisted, so the call rule applies to it; the
    # comment names the helper the rule looks for. Disabling comment
    # stripping (or making `calls` always true) makes `caller` an offender
    # and this test fail.
    assert bmi2_offenders(with_test_module(
        '#[target_feature(enable = "bmi2")]\n'
        "unsafe fn bits(v: u32) -> u32 { v }\n"
        "unsafe fn caller(v: u32) -> u32 {\n"
        "    // bits(v) is called once per chunk(i) elsewhere\n"
        "    v\n"
        "}\n"
    )) == []


def test_a_wrapped_attribute_is_reported_rather_than_assumed():
    text = with_test_module(
        '#[cfg_attr(target_arch = "x86_64", '
        'target_feature(enable = "avx2"))]\n'
        "unsafe fn helper(v: u32) -> u32 { v }\n"
    )
    assert wrapped_target_feature_offenders(text) == ["helper"]
    # It is also a missing attribute, since the guard will not guess.
    assert avx2_offenders(text) == ["helper"]


def test_a_block_comment_holding_the_marker_does_not_truncate_the_scan():
    text = (
        "/*\n#[cfg(test)]\nmod tests {\n}\n*/\n"
        "unsafe fn helper(v: u32) -> u32 { v }\n"
        "#[cfg(test)]\nmod tests {\n}\n"
    )
    assert "helper" in {item["name"] for item in items(text)}
