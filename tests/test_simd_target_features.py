"""Every AVX2 helper carries the target feature (ADR-0033).

``#[target_feature(enable = "avx2")]`` is not decoration: LLVM refuses to
inline a function compiled with a target feature into a caller that lacks
it, so a helper without the attribute becomes a real *call* — once per
chunk, with the register spilling that implies. The stand-in scan in
`src/utf8/simd.rs` lost 6x its cost that way (+24% of a cold UCS-4 call
instead of +4%), and nothing in the source showed it.

This test reads the source, so it needs no build, no AVX2 host and no
benchmark run, and it holds on every CI cell.
"""

import pathlib
import re

SOURCE = pathlib.Path(__file__).resolve().parent.parent / "src/utf8/simd.rs"

# AVX2 intrinsics and vector types; `bmi2` covers the bit-extract pair.
AVX2 = re.compile(r"_mm256_|_mm_|__m256i|__m128i")
BMI2 = re.compile(r"_pext_|_pdep_")

FN = re.compile(r"^(?:pub(?:\(crate\))? )?(?:unsafe )?fn (\w+)", re.MULTILINE)


def items(text):
    """Every function item outside the test module: attributes, signature, body."""
    body_end = text.find("#[cfg(test)]")
    assert body_end != -1, "the test module moved; this scan needs updating"
    text = text[:body_end]
    starts = [match.start() for match in FN.finditer(text)]
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else len(text)
        item = text[start:end]
        # Attributes sit on the lines immediately above the `fn` line.
        head = text[:start].rstrip("\n").splitlines()
        attributes = []
        while head and head[-1].lstrip().startswith("#["):
            attributes.append(head.pop())
        brace = item.find("{")
        assert brace != -1, item.splitlines()[0]
        yield FN.match(text, start).group(1), attributes, item[:brace], item[brace:]


def test_every_helper_that_uses_avx2_carries_the_target_feature():
    offenders = []
    for name, attributes, signature, body in items(SOURCE.read_text()):
        code = signature + body
        if not AVX2.search(code):
            continue
        if not any("avx2" in attribute for attribute in attributes):
            offenders.append(name)
    assert not offenders, (
        "these functions use AVX2 intrinsics without "
        '#[target_feature(enable = "avx2")], so they cannot be inlined and '
        f"cost a call per chunk: {offenders}"
    )


def test_every_helper_that_extracts_bits_carries_bmi2():
    offenders = []
    for name, attributes, signature, body in items(SOURCE.read_text()):
        if not BMI2.search(signature + body):
            continue
        if not any("bmi2" in attribute for attribute in attributes):
            offenders.append(name)
    assert not offenders, (
        "these functions use pext/pdep without "
        f'#[target_feature(enable = "bmi2")]: {offenders}'
    )


def test_the_scan_reads_a_whole_function_item():
    # A guard is only worth having if it sees the items it claims to: the
    # kernel, a compare helper and the deferred scan must all be found.
    names = {name for name, _, _, _ in items(SOURCE.read_text())}
    assert {"transcode_avx2", "has_stand_in_block", "has_stand_in"} <= names
