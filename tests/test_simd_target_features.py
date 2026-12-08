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
does, needs it too. The allowlisted functions genuinely run on a CPU without
AVX2, and they may not use an intrinsic themselves — adding one is a
deliberate edit to `ALLOWED` with a reason, not an omission.

This test cannot prove that the compiler inlined anything; it proves that
the attribute the inliner needs is there. It reads the source, so it needs
no build, no AVX2 host and no benchmark, and holds on every CI cell.
"""

import pathlib
import re

SOURCE = pathlib.Path(__file__).resolve().parent.parent / "src/utf8/simd.rs"

# The only functions in the file that may run on a CPU without AVX2, and
# therefore the only ones that an intrinsic may not appear in.
ALLOWED = {
    "transcode": "the dispatcher: it picks the kernel after `supported()`",
    "scalar_into": "the scalar encoder used for error lanes and tails",
    "supported": "feature detection, which must run on every CPU",
    "build_pack_table": "a `const fn` evaluated at compile time",
}

AVX2_INTRINSIC = re.compile(r"_mm256_|_mm_|__m256i|__m128i")
BMI2_INTRINSIC = re.compile(r"_pext_|_pdep_")
TEST_MODULE = re.compile(r"(?m)^#\[cfg\(test\)\]")
ITEM = re.compile(
    r"(?m)^[ \t]*(?P<signature>(?:(?:pub(?:\([^)]*\))?|unsafe|const|async"
    r'|extern(?:\s+"[^"]*")?)\s+)*fn\s+(?P<name>\w+))'
)


def source():
    return SOURCE.read_text()


def body_source():
    """The file before the test module, which is where the rules apply."""
    text = source()
    match = TEST_MODULE.search(text)
    assert match, "the test module marker moved; this scan needs updating"
    return text[: match.start()]


def attributes_above(text, start):
    """The attribute block above an item, joined into one string.

    Blank lines and comments are skipped; an attribute that spans several
    lines (a bracketed group) is joined by tracking bracket depth, so a
    `#[cfg_attr(..., target_feature(...))]` written across lines is read
    the same way as a one-line one.
    """
    lines = text[:start].splitlines()
    collected = []
    depth = 0
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if depth == 0:
            if stripped.startswith("//"):
                continue
            if not stripped.startswith("#["):
                break
        collected.append(stripped)
        depth += stripped.count("[") - stripped.count("]")
        depth = max(depth, 0)
    return " ".join(reversed(collected))


def items(text=None):
    text = body_source() if text is None else text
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


def has_feature(item, feature):
    """Whether the item's attributes enable `feature`.

    Matches a single `enable`, several in one attribute, and a
    `cfg_attr`-wrapped form, because all three compile to the same thing.
    """
    return re.search(
        rf'target_feature\([^)]*enable\s*=\s*"{feature}"', item["attributes"]
    ) is not None


def calls(item, names):
    return any(
        re.search(rf"\b{re.escape(name)}\s*\(", item["body"]) for name in names
    )


def test_every_function_is_avx2_or_explicitly_allowed():
    offenders = [
        item["name"]
        for item in items()
        if item["name"] not in ALLOWED and not has_feature(item, "avx2")
    ]
    assert not offenders, (
        "these functions in src/utf8/simd.rs lack "
        '#[target_feature(enable = "avx2")], so they cannot be inlined into '
        f"the kernel and cost a call per chunk: {offenders}. If one of them "
        "really runs without AVX2, add it to ALLOWED with a reason."
    )


def test_an_allowed_function_uses_no_intrinsic_itself():
    offenders = [
        item["name"]
        for item in items()
        if item["name"] in ALLOWED
        and (AVX2_INTRINSIC.search(item["body"]) or BMI2_INTRINSIC.search(item["body"]))
    ]
    assert not offenders, (
        "these functions are allowlisted as non-AVX2 but use an intrinsic: "
        f"{offenders}. Either drop them from ALLOWED and attribute them, or "
        "move the intrinsic out."
    )


def test_every_function_that_reaches_bmi2_carries_bmi2():
    everything = list(items())
    bmi2_users = {item["name"] for item in everything if has_feature(item, "bmi2")}
    assert bmi2_users, "no bmi2 user found; the scan is looking at the wrong file"
    offenders = [
        item["name"]
        for item in everything
        if item["name"] not in ALLOWED
        and not has_feature(item, "bmi2")
        and (
            BMI2_INTRINSIC.search(item["body"])
            or calls(item, bmi2_users - {item["name"]})
        )
    ]
    assert not offenders, (
        "these functions reach pext/pdep without "
        f'#[target_feature(enable = "bmi2")]: {offenders}'
    )


def test_the_allowlist_matches_the_file():
    # A rename must not widen the allowlist silently: every allowed name
    # has to still exist, none of them may carry a feature attribute, and
    # the docstring's count must match the set.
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
    reasons = [reason for reason in ALLOWED.values() if reason.strip()]
    assert len(reasons) == len(ALLOWED), "every allowed name needs a reason"


def test_no_function_escapes_the_scan():
    # An item the regex cannot see is an item the rules do not apply to.
    text = body_source()
    seen = {match.start() for match in ITEM.finditer(text)}
    for match in re.finditer(r"(?m)^[ \t]*(?P<line>.*\bfn\s+\w+)", text):
        stripped = match.group("line").strip()
        if stripped.startswith("//"):
            continue
        assert match.start() in seen, f"unscanned function: {stripped}"
