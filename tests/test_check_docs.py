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


# --- links ---------------------------------------------------------------


def test_link_findings_sees_a_missing_target(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "there.md").write_text("x\n")
    (tmp_path / "docs" / "here.md").write_text(
        "[ok](there.md) [bad](../nowhere.md) [web](https://example.com)\n"
    )
    findings = check_docs.link_findings(tmp_path, ["docs/here.md"])
    assert findings == ["docs/here.md: link target does not exist: ../nowhere.md"]


# --- ADRs ----------------------------------------------------------------


def adr_text(number, status="accepted", body=""):
    return f"# ADR {number}\n\nDate: 2026-12-09\nStatus: {status}\n\n## Context\n\n{body}\n"


def index(*names):
    return " ".join(f"[a](adr/{name})" for name in names)


def test_adr_findings_wants_every_record_in_the_index():
    records = [(0, "0000-a.md", adr_text(0)), (1, "0001-b.md", adr_text(1))]
    findings = check_docs.adr_findings(index("0000-a.md"), records)
    assert findings == ["spec/docs/adr/0001-b.md: not listed in spec/docs/index.md"]


def test_adr_findings_wants_contiguous_numbering():
    records = [(0, "0000-a.md", adr_text(0)), (2, "0002-c.md", adr_text(2))]
    findings = check_docs.adr_findings(index("0000-a.md", "0002-c.md"), records)
    assert findings == ["spec/docs/adr: numbering gap at ADR-0001"]


def test_adr_findings_rejects_duplicate_numbers():
    records = [
        (0, "0000-a.md", adr_text(0)),
        (1, "0001-b.md", adr_text(1)),
        (1, "0001-c.md", adr_text(1)),
    ]
    findings = check_docs.adr_findings(
        index("0000-a.md", "0001-b.md", "0001-c.md"), records
    )
    assert findings == [
        "spec/docs/adr: ADR-0001 is used by 0001-b.md, 0001-c.md; "
        "numbers must be unique"
    ]


def test_adr_findings_rejects_a_duplicate_index_entry():
    records = [(0, "0000-a.md", adr_text(0))]
    text = "[a](./adr/0000-a.md) [a](./adr/0000-a.md)"
    assert check_docs.adr_findings(text, records) == [
        "spec/docs/index.md: adr/0000-a.md listed 2 times"
    ]


def test_adr_findings_requires_a_linked_index_entry():
    records = [(0, "0000-a.md", adr_text(0))]
    assert check_docs.adr_findings("see 0000-a.md", records) == [
        "spec/docs/adr/0000-a.md: not listed in spec/docs/index.md"
    ]


def test_adr_findings_does_not_add_revision_findings_for_duplicates():
    records = [
        (0, "0000-a.md", adr_text(0)),
        (1, "0001-b.md", adr_text(1)),
        (
            1,
            "0001-c.md",
            adr_text(1, body="This record supersedes ADR-0000."),
        ),
    ]
    findings = check_docs.adr_findings(
        index("0000-a.md", "0001-b.md", "0001-c.md"), records
    )
    assert findings == [
        "spec/docs/adr: ADR-0001 is used by 0001-b.md, 0001-c.md; "
        "numbers must be unique"
    ]


def test_adr_findings_wants_the_old_status_annotated():
    records = [
        (0, "0000-a.md", adr_text(0)),
        (1, "0001-b.md", adr_text(1)),
        (2, "0002-c.md", adr_text(2, body="This record supersedes ADR-0001.")),
    ]
    findings = check_docs.adr_findings(
        index("0000-a.md", "0001-b.md", "0002-c.md"), records
    )
    assert findings == [
        "spec/docs/adr: ADR-0002 revises or supersedes ADR-0001, whose "
        "Status: paragraph does not name it"
    ]


def test_adr_findings_accepts_a_wrapped_status_paragraph():
    records = [
        (0, "0000-a.md", adr_text(0)),
        (1, "0001-b.md", adr_text(1, status="accepted (superseded by\nADR-0002)")),
        (2, "0002-c.md", adr_text(2, body="This record supersedes ADR-0001.")),
    ]
    assert (
        check_docs.adr_findings(
            index("0000-a.md", "0001-b.md", "0002-c.md"), records
        )
        == []
    )


def test_adr_findings_reads_both_directions():
    records = [
        (0, "0000-a.md", adr_text(0)),
        (1, "0001-b.md", adr_text(1, body="Its timing was revised by ADR-0002.")),
        (2, "0002-c.md", adr_text(2)),
    ]
    findings = check_docs.adr_findings(
        index("0000-a.md", "0001-b.md", "0002-c.md"), records
    )
    assert findings == [
        "spec/docs/adr: ADR-0001 says it was revised by ADR-0002 but its "
        "Status: paragraph does not say so"
    ]


# --- counts --------------------------------------------------------------


RELEASE = """
  wheels:
    strategy:
      matrix:
        include:
          - { py: "3.10" }
          - { py: "3.11" }
  sdist:
    runs-on: ubuntu-latest
"""


def test_count_findings_matches_wheels_plus_sdist():
    assert check_docs.count_findings(RELEASE, "builds 3 artifacts") == []
    assert check_docs.count_findings(RELEASE, "builds 4 artifacts") == [
        "spec/docs/dev.md: claims 4 artifacts, release.yml builds 2 wheel(s) "
        "+ 1 sdist(s) = 3"
    ]
    assert check_docs.count_findings(RELEASE, "no count here") == [
        "spec/docs/dev.md: no 'builds N artifacts' sentence to check"
    ]


# --- report --------------------------------------------------------------


def test_report_findings_ignores_a_change_that_leaves_spec_docs_alone(tmp_path):
    assert check_docs.report_findings(["src/lib.rs"], tmp_path, set()) == []


def test_report_findings_wants_a_report_when_spec_docs_change(tmp_path):
    findings = check_docs.report_findings(["spec/docs/api.md"], tmp_path, set())
    assert findings == [
        "spec/docs/ changed, but the change adds no report under "
        "spec/report/: add one with a 'Docs checked' section (doc_sync.md)"
    ]


def test_report_findings_wants_the_docs_checked_section(tmp_path):
    report = tmp_path / "spec/report/2026/12/09/report-1-x.md"
    report.parent.mkdir(parents=True)
    report.write_text("## Report on task: x\n\n### Done\n\n- y\n")
    changed = ["spec/docs/api.md", "spec/report/2026/12/09/report-1-x.md"]
    assert check_docs.report_findings(changed, tmp_path, set(changed)) == [
        "spec/report/2026/12/09/report-1-x.md: no 'Docs checked' section (doc_sync.md)"
    ]
    report.write_text("## Report on task: x\n\n### Docs checked\n\n- api.md:12 — y — read\n")
    assert check_docs.report_findings(changed, tmp_path, set(changed)) == []


def test_report_findings_wants_a_new_report_not_an_edited_one(tmp_path):
    report = tmp_path / "spec/report/2026/12/08/old.md"
    report.parent.mkdir(parents=True)
    report.write_text("## Report on task: old\n\n### Docs checked\n\n- x\n")
    changed = ["spec/docs/api.md", "spec/report/2026/12/08/old.md"]
    assert check_docs.report_findings(changed, tmp_path, set()) == [
        "spec/docs/ changed, but the change adds no report under "
        "spec/report/: add one with a 'Docs checked' section (doc_sync.md)"
    ]


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_report_findings_ignores_a_heading_inside_a_fence(tmp_path, fence):
    report = tmp_path / "spec/report/2026/12/09/report-1-x.md"
    report.parent.mkdir(parents=True)
    report.write_text(
        f"## Report on task: x\n\n{fence}\n### Docs checked\n{fence}\n"
    )
    changed = ["spec/docs/api.md", "spec/report/2026/12/09/report-1-x.md"]
    assert check_docs.report_findings(changed, tmp_path, set(changed)) == [
        "spec/report/2026/12/09/report-1-x.md: no 'Docs checked' section (doc_sync.md)"
    ]


def test_check_adrs_reports_a_file_that_is_not_a_record(tmp_path):
    adr_dir = tmp_path / "adr"
    adr_dir.mkdir()
    (adr_dir / "0000-format.md").write_text(adr_text(0))
    (adr_dir / "README.md").write_text("# notes\n")
    index_path = tmp_path / "index.md"
    index_path.write_text(index("0000-format.md") + "\n")
    findings = check_docs.check_adrs(adr_dir, index_path)
    assert findings == ["README.md: not an ADR record (expected NNNN-name.md)"]


# --- the tree ------------------------------------------------------------
#
# The tree-wide run is deliberately not a pytest test: every interpreter cell
# runs `pytest tests/`, so a document with a long line would fail eight cells
# and report the same finding nine times. `make docs-check` runs it locally
# and the CI `docs` job runs it once.
