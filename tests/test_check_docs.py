"""Unit tests for `tools/check_docs.py` (the markdown line-width rule).

The rule is stated in `spec/docs/conventions.md`. Each test pins one
exemption or one piece of markdown parsing, so a later edit to the checker
cannot quietly widen or narrow the rule without a test changing too.
"""

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "tools"))

import check_docs  # noqa: E402

LONG = "word " * 20  # 100 columns, breakable


def flagged(text, adr=False):
    return [number for number, _, _ in check_docs.violations(text, adr=adr)]


# --- width ---------------------------------------------------------------


def test_breakable_prose_over_the_limit_is_flagged():
    assert flagged(LONG.strip()) == [1]
    assert flagged("short line\n" + LONG.strip() + "\nanother") == [2]


def test_a_line_at_the_limit_is_allowed():
    line = "x" * 76 + " end"  # exactly 80
    assert check_docs.measured_width(line) == 80
    assert flagged(line) == []
    assert flagged("y" * 71 + " " + "z" * 9) == [1]  # 81 columns


def test_an_unbreakable_token_is_allowed():
    assert flagged("x" * 200) == []
    assert flagged("https://example.com/" + "a" * 200) == []


def test_a_long_link_target_does_not_count():
    line = 'See [the guide](https://example.com/' + "a" * 90 + ") and wrap this."
    assert len(line) > 80
    assert flagged(line) == []


def test_link_text_still_counts():
    line = 'See [' + "text " * 20 + '](https://example.com/x)'
    assert flagged(line) == [1]


def test_autolinks_and_bare_urls_do_not_count():
    assert flagged("Read <https://example.com/" + "a" * 90 + "> now") == []
    assert flagged("Read https://example.com/" + "a" * 90 + " now") == []


# --- fenced code ---------------------------------------------------------


@pytest.mark.parametrize("fence", ["```", "~~~", "````"])
def test_fenced_code_is_exempt(fence):
    text = f"intro\n{fence}\n{LONG}\n{fence}\noutro\n"
    assert flagged(text) == []
    # The closing fence must end the exemption.
    assert flagged(f"{fence}\ncode\n{fence}\n{LONG}") == [4]


def test_an_indented_fence_is_code_not_a_fence():
    """Four spaces make it an indented code block, so prose after it is prose."""
    text = "    ```\n" + LONG + "\n"
    assert flagged(text) == [2]


def test_an_info_string_inside_a_fence_does_not_close_it():
    text = "```\nsome code\n```python\n" + LONG + "\n```\n"
    assert flagged(text) == []


def test_a_closing_fence_must_be_at_least_as_long_as_the_opener():
    # The three-backtick line does not close a four-backtick block, so the
    # long line after it is still code; the four-backtick line closes, and
    # the long line after that is prose again.
    shorter = "````\ncode\n```\n" + LONG + "\n````\n" + LONG + "\n"
    assert flagged(shorter) == [6]
    # A longer run does close.
    assert flagged("```\ncode\n`````\n" + LONG) == [4]


def test_a_tilde_fence_does_not_close_a_backtick_one():
    text = "```\ncode\n~~~\n" + LONG + "\n```\n"
    assert flagged(text) == []


def test_a_backtick_fence_cannot_carry_a_backtick_in_its_info_string():
    assert flagged("```a`b\n" + LONG + "\n```\n") == [2]


# --- indented code -------------------------------------------------------


def test_an_indented_block_after_a_blank_line_is_exempt():
    assert flagged("intro\n\n    " + LONG + "\n") == []


def test_an_indented_block_after_a_fence_or_heading_is_code():
    """A fence or heading ends a block, so code may follow it directly."""
    assert flagged("```\ncode\n```\n    " + LONG + "\n") == []
    assert flagged("# Title\n    " + LONG + "\n") == []


def test_an_indented_line_directly_after_prose_is_checked():
    """CommonMark needs a blank line before an indented code block."""
    assert flagged("a paragraph\n    " + LONG) == [2]


def test_an_indented_block_ends_at_the_first_unindented_line():
    text = "intro\n\n    code " + LONG + "\n" + LONG + "\n"
    assert flagged(text) == [4]


# --- headings, tables, status lines -------------------------------------


def test_a_real_heading_is_exempt():
    assert flagged("# " + LONG) == []
    assert flagged("###### " + LONG) == []
    assert flagged("#\t" + LONG) == []  # a tab is a heading boundary too


def test_a_hash_without_a_space_is_not_a_heading():
    assert flagged("#" + LONG) == [1]
    assert flagged("####### " + LONG) == [1]


def test_a_table_row_is_exempt():
    assert flagged("| a | " + LONG + " |") == []


def test_a_single_pipe_is_not_a_table_row():
    assert flagged("|" + LONG) == [1]


def test_status_is_exempt_only_in_adr_files():
    line = "Status: accepted (" + "note " * 30 + ")"
    assert flagged(line, adr=True) == []
    assert flagged(line) == [1]


# --- scope ---------------------------------------------------------------


def test_report_and_vendored_markdown_is_out_of_scope():
    assert check_docs.is_excluded("spec/report/2026/12/08/report-1-x.md")
    assert check_docs.is_excluded("benchmarks/vendor/lib/README.md")
    assert not check_docs.is_excluded("spec/docs/architecture.md")
    assert not check_docs.is_excluded("tools/README.md")


def test_markdown_files_skips_out_of_scope_paths():
    names = {str(path) for path in check_docs.markdown_files()}
    assert (
        "spec/report/2026/11/27/report-1795773985-str-subclass-same-path.md"
        not in names
    )


def test_the_repository_passes_its_own_rule():
    """The check runs against the tree, so the tree must be clean."""
    failures = []
    for path in check_docs.markdown_files():
        adr = path.parent.name == "adr"
        text = path.read_text(encoding="utf-8")
        for number, width, _ in check_docs.violations(text, adr=adr):
            failures.append(f"{path}:{number} ({width} columns)")
    assert not failures, "\n".join(failures)
