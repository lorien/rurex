"""Every function in the AVX2 transcoder carries the target feature (ADR-0033).

``#[target_feature(enable = "avx2")]`` is not decoration: LLVM refuses to
inline a function compiled with a target feature into a caller that lacks
it, so a helper without the attribute becomes a real *call* — once per
chunk, with the register spilling that implies. The deferred stand-in scan
lost six times its cost that way (+24% of a cold UCS-4 call instead of
+4.1%), and nothing in the source showed it.

The rule is therefore inverted from "does this function look like it uses
AVX2" to "every function here is AVX2 unless it is on the allowlist": a
helper can reach an intrinsic through another helper, so no text search
can tell whether the attribute is needed. Two functions genuinely are not
AVX2 — the dispatcher and the scalar encoder — and adding a third is a
deliberate edit to `ALLOWED`, not an omission.

This test cannot prove that the compiler inlined anything; it proves that
the attribute the inliner needs is there. It reads the source, so it needs
no build, no AVX2 host and no benchmark, and holds on every CI cell.
"""

import pathlib
import re

SOURCE = pathlib.Path(__file__).resolve().parent.parent / "src/utf8/simd.rs"

# The only functions in the file that may run on a CPU without AVX2.
ALLOWED = {
    "transcode": "the dispatcher: it picks the kernel after `supported()`",
    "scalar_into": "the scalar encoder used for error lanes and tails",
    "supported": "feature detection, which must run on every CPU",
    "build_pack_table": "a `const fn` evaluated at compile time",
}

ITEM = re.compile(
    r"^(?P<signature>(?:(?:pub(?:\([^)]*\))?|unsafe|const|async|extern"
    r'(?:\s+"[^"]*")?)\s+)*fn\s+(?P<name>\w+))',
    re.MULTILINE,
)
ATTRIBUTE = re.compile(r'^(?P<attribute>#\[[^\n]*\])')


def items(text):
    """Function items before the test module: name, attributes, body."""
    end = text.find("#[cfg(test)]")
    assert end != -1, "the test module moved; this scan needs updating"
    text = text[:end]
    matches = list(ITEM.finditer(text))
    for index, match in enumerate(matches):
        stop = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body_start = text.find("{", match.end(), stop)
        assert body_start != -1, match.group("name")
        yield {
            "name": match.group("name"),
            "attributes": attributes_above(text, match.start()),
            "body": text[body_start:stop],
        }


def attributes_above(text, start):
    """Attribute lines above an item, skipping doc and ordinary comments."""
    found = []
    for line in reversed(text[:start].rstrip("\n").splitlines()):
        stripped = line.strip()
        if not stripped or stripped.startswith("//"):
            continue
        match = ATTRIBUTE.match(stripped)
        if match is None:
            break
        found.append(match.group("attribute"))
    return found


def uses_feature(attributes, feature):
    return any(
        re.search(rf'#\[target_feature\(enable\s*=\s*"{feature}"\)\]', attribute)
        for attribute in attributes
    )


def test_every_function_is_avx2_or_explicitly_allowed():
    offenders = [
        item["name"]
        for item in items(SOURCE.read_text())
        if item["name"] not in ALLOWED and not uses_feature(item["attributes"], "avx2")
    ]
    assert not offenders, (
        "these functions in src/utf8/simd.rs lack "
        '#[target_feature(enable = "avx2")], so they cannot be inlined into '
        f"the kernel and cost a call per chunk: {offenders}. If one of them "
        "really runs without AVX2, add it to ALLOWED with a reason."
    )


def test_every_function_that_extracts_bits_carries_bmi2():
    offenders = [
        item["name"]
        for item in items(SOURCE.read_text())
        if re.search(r"_pext_|_pdep_", item["body"])
        and not uses_feature(item["attributes"], "bmi2")
    ]
    assert not offenders, (
        f'these functions use pext/pdep without bmi2: {offenders}'
    )


def test_the_allowlist_matches_the_file():
    # A rename must not widen the allowlist silently: every allowed name
    # has to still exist, and nothing allowed may also be attributed.
    items_by_name = {item["name"]: item for item in items(SOURCE.read_text())}
    missing = sorted(set(ALLOWED) - set(items_by_name))
    assert not missing, f"ALLOWED names that no longer exist: {missing}"
    attributed = [
        name
        for name in ALLOWED
        if uses_feature(items_by_name[name]["attributes"], "avx2")
    ]
    assert not attributed, (
        f"these are in ALLOWED but carry the attribute anyway: {attributed}"
    )


def test_the_scan_sees_the_kernel_and_its_helpers():
    names = {item["name"] for item in items(SOURCE.read_text())}
    assert {"transcode_avx2", "has_stand_in_block", "has_stand_in"} <= names
