"""A `str` keeps `re` parity when the PEP 393 layout was not validated.

If the import-time layout detection fails (ADR-0012, ADR-0032), rurex
reads a `str` through CPython's C API one code point at a time and maps
lone surrogates like the transcoder does (ADR-0043). Before that, such a
build sent every `str` through CPython's strict UTF-8 encoder, and a lone
surrogate raised `UnicodeEncodeError` where `re` matches.

The `layout_off` fixture makes detection answer "failed" (a test hook of
the `counters` build). Every test of this module runs with it, and the
differential tests it imports run again that way: they compare each answer
with stdlib `re`, for an exact `str` and for subclasses.
"""

import re as stdre

import pytest

import rurex

# The differential tests, re-collected here so they run with the layout off.
# Tests that read work counters or the UTF-8 cache describe the layout path
# and are not imported.
from test_sub_surrogates import (  # noqa: F401
    test_adjacent_surrogates_are_not_merged,
    test_adjacent_surrogates_in_group_copies,
    test_callable_adjacent_surrogates,
    test_callable_non_str_result_raises_type_error,
    test_callable_result_with_surrogate_or_stand_in,
    test_finditer_and_scanner_keep_adjacent_surrogates,
    test_findall_keeps_adjacent_surrogates,
    test_group_copy_keeps_char_outside_the_block_in_mapped_haystack,
    test_group_copy_of_a_surrogate,
    test_large_haystack,
    test_large_haystack_callable,
    test_lone_surrogate_in_replacement,
    test_lone_surrogate_in_replacement_with_group_reference,
    test_match_accessors_keep_adjacent_surrogates,
    test_real_stand_in_char_in_unmapped_haystack_is_kept,
    test_split_keeps_adjacent_surrogates,
    test_stand_in_in_replacement_is_kept,
    test_stand_in_replacement_next_to_group_copy,
    test_template_error_position_counts_surrogates_as_characters,
    test_unmapped_haystack_is_unchanged,
)
from test_surrogate_stand_in_collision import (  # noqa: F401
    test_block_character_alone_matches_like_re,
    test_block_character_then_many_chunks_then_surrogate_raises,
    test_many_mapped_chunks_then_block_character_raises,
    test_opted_out_pattern_block_character_alone_matches,
    test_opted_out_pattern_with_both_keeps_raising,
    test_surrogate_alone_still_maps,
    test_surrogate_and_block_character_raise,
)
from test_surrogates import (  # noqa: F401
    test_findall_and_search_parity,
    test_iteration_parity,
    test_pattern_side_surrogates_still_rejected,
    test_prefilter_skip_stays_no_match,
    test_scanner_parity,
    test_split_sub_parity,
    test_stand_in_block_collision_raises,
    test_stand_in_property_patterns_keep_raising,
)
from test_str_subclass import (  # noqa: F401
    TestEveryMethodMatchesRe,
    test_a_stand_in_collision_in_a_reused_subclass_keeps_raising,
    test_a_surrogate_subclass_matches_like_re_on_every_call,
    test_overridden_methods_are_not_called,
    test_regex_set_matches_the_exact_str_answer,
    test_surrogate_group_text_is_restored,
    test_the_reported_case,
)
from test_window_transcode import (  # noqa: F401
    test_a_block_naming_pattern_sees_a_lone_surrogate_only_inside_the_window,
    test_collision_outside_the_window_is_not_seen,
    test_crlf_window_edges_equal_the_warm_answer,
    test_subclass_window_edges_equal_re,
    test_window_edges_equal_re,
)

pytestmark = pytest.mark.usefixtures("layout_off")


class Sub(str):
    pass


@pytest.mark.parametrize("make", [str, Sub], ids=["exact", "subclass"])
def test_a_lone_surrogate_matches_like_re(make):
    text = make("ab\ud800cd")
    ours = rurex.compile("c").search(text)
    theirs = stdre.compile("c").search(text)
    assert ours.span() == theirs.span() == (3, 4)
    assert rurex.compile(".").findall(text) == stdre.compile(".").findall(text)
    assert rurex.compile("b.c").search(text).group() == "b\ud800c"


def test_the_hook_sends_a_cold_str_down_the_fallback(counted):
    # The prefilter reads the layout's raw storage, so a `str` that holds no
    # '@' is answered without a transcode only when the layout is on. Under
    # `layout_off` the same call must read the code points, which the
    # `transcoded` counter shows; the rest of this module would still pass
    # if the hook did nothing.
    pattern = rurex.compile(r"@\w+")

    def search_cold():
        return pattern.search("اب" * 5000)

    assert counted(search_cold)["transcoded"] > 0
    rurex._layout_off(False)  # the fixture clears it again at teardown
    assert counted(search_cold)["transcoded"] == 0
