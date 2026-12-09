"""Unit tests for `tools/check_docs.py` (the markdown line-width rule).

The rule is stated in `spec/docs/conventions.md`. Each test pins one
exemption, so a later edit to the checker cannot quietly widen or narrow
the rule without a test changing too.
"""

import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "tools"))

import check_docs  # noqa: E402

LONG = "word " * 20  # 100 columns, breakable


def flagged(text):
    return [number for number, _, _ in check_docs.violations(text)]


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


def test_table_rows_headings_and_status_lines_are_exempt():
    table = "| a | " + "b" * 90 + " |"
    heading = "# " + "h" * 90
    status = "Status: accepted (" + "note " * 30 + ")"
    assert flagged(table) == []
    assert flagged(heading) == []
    assert flagged(status) == []


def test_indented_lines_are_exempt():
    # File trees and shell commands are indented code blocks.
    assert flagged("    " + "word " * 30) == []
    assert flagged("\t" + "word " * 30) == []


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_fenced_code_is_exempt(fence):
    text = f"intro\n{fence}\n{LONG}\n{fence}\noutro\n"
    assert flagged(text) == []
    # The closing fence must end the exemption.
    assert flagged(f"{fence}\ncode\n{fence}\n{LONG}") == [4]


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


def test_report_and_vendored_markdown_is_out_of_scope():
    assert check_docs.is_excluded("spec/report/2026/12/08/report-1-x.md")
    assert check_docs.is_excluded("benchmarks/vendor/lib/README.md")
    assert not check_docs.is_excluded("spec/docs/architecture.md")
    assert not check_docs.is_excluded("tools/README.md")


def test_markdown_files_skips_out_of_scope_paths():
    names = {str(path) for path in check_docs.markdown_files()}
    assert "spec/report/2026/11/27/report-1795773985-str-subclass-same-path.md" not in names


def test_the_repository_passes_its_own_rule():
    """The check runs against the tree, so the tree must be clean."""
    failures = []
    for path in check_docs.markdown_files():
        for number, width, _ in check_docs.violations(
            path.read_text(encoding="utf-8")
        ):
            failures.append(f"{path}:{number} ({width} columns)")
    assert not failures, "\n".join(failures)
