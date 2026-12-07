"""Unit tests for the benchmark harness's encoding-regime axis (ADR-0025).

`benchmarks/run.py` and `benchmarks/suite.py` publish numbers, so a
mistake in the regime construction silently produces a wrong page. These
tests cover the pure parts: what each regime builds, that the storage
kinds are the ones the page claims, that rows differ only in encoding,
and that the regime list and the tests agree.
"""

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "benchmarks"))

import suite  # noqa: E402


def storage_kind(text):
    """The PEP 393 storage kind a `str` gets, from its widest code point."""
    top = max(map(ord, text))
    if top < 0x80:
        return "ascii"
    if top < 0x100:
        return "latin1"
    if top < 0x10000:
        return "ucs2"
    return "ucs4"


def test_regime_list_covers_every_storage_and_both_cache_states():
    assert suite.REGIMES == (
        "ascii",
        "latin1-cold",
        "latin1-warm",
        "ucs2-cold",
        "ucs2-warm",
        "ucs4-cold",
        "ucs4-warm",
        "bytes",
    )
    assert len(suite.REGIMES) == 8
    assert len(set(suite.REGIMES)) == 8


@pytest.mark.parametrize("regime", suite.REGIMES)
def test_regime_builds_the_storage_kind_it_names(regime):
    text = suite.regime_text(regime)
    if regime == "bytes":
        assert isinstance(text, bytes)
        # The bytes row is the UTF-8 of the UCS-2 row, so the two are
        # comparable character for character.
        assert text == suite.regime_text("ucs2-cold").encode()
        return
    assert isinstance(text, str)
    assert storage_kind(text) == suite.regime_kind(regime)


def test_units_have_equal_length():
    """The construction depends on it: equal units mean equal unit
    counts, so equal character counts, word counts and marker counts."""
    assert len(set(map(len, suite._UNITS.values()))) == 1


@pytest.mark.parametrize("regime", suite.REGIMES)
def test_rows_differ_only_in_encoding(regime):
    text = suite.regime_text(regime)
    if regime == "bytes":
        # The bytes row is the UTF-8 of the UCS-2 row.
        assert text == suite.regime_text("ucs2-cold").encode()
        return
    assert len(text) == suite.REGIME_CHARS
    assert storage_kind(text) == suite.regime_kind(regime)


def test_word_and_space_counts_are_equal_within_two_percent():
    """Match density must not depend on the script.

    The marker token is longer than the word it replaces, so the number
    of complete units that survive the tail cut can differ by a few; a
    percent is the tolerance that keeps the row comparable.
    """
    kinds = ("ascii", "latin1-cold", "ucs2-cold", "ucs4-cold")
    for measure in ("\n", " "):
        counts = [suite.regime_text(k).count(measure) for k in kinds]
        assert max(counts) / min(counts) < 1.02, (measure, counts)


def test_marker_count_is_equal_within_two_percent():
    token = "user42@host"
    counts = {
        regime: suite.regime_text(regime, token=token).count(token)
        for regime in ("ascii", "latin1-cold", "ucs2-cold", "ucs4-cold")
    }
    values = list(counts.values())
    assert max(values) / min(values) < 1.02, counts
    assert min(values) > 1000


def test_every_encoding_test_sweeps_every_regime():
    regime_tests = [t for t in suite.TESTS if t.get("regime_axis")]
    assert len(regime_tests) == 10
    for test in regime_tests:
        sweep = test["sweeps"][0]
        assert sweep["values"] == list(suite.REGIMES)
        assert sweep["param"] == "regime"
        assert test["op"] in ("search", "findall", "split", "sub")
        if test["op"] == "sub":
            assert test["repl"] is not None


def test_encoding_tests_are_the_tail_of_the_suite():
    """The page's tables are positional: the new tests must be last."""
    names = [t["name"] for t in suite.TESTS]
    assert names[:9] == [
        "scan_size",
        "scan_position",
        "extract_size",
        "extract_density",
        "pathological",
        "threads_gil",
        "threads_free",
        "threads_pos_gil",
        "threads_pos_free",
    ]
    assert all(name.startswith("enc_") for name in names[9:])


def test_size_and_density_tests_carry_both_forms():
    """Tests 1-4 are measured on ASCII `str` and on UTF-8 `bytes`."""
    for name in ("scan_size", "scan_position", "extract_size", "extract_density"):
        test = [t for t in suite.TESTS if t["name"] == name][0]
        sweeps = test["sweeps"]
        assert [s["form"] for s in sweeps] == ["str", "bytes"], name
        str_text = sweeps[0]["make"](sweeps[0]["values"][0])
        bytes_text = sweeps[1]["make"](sweeps[1]["values"][0])
        assert isinstance(str_text, str) and isinstance(bytes_text, bytes)
        assert str_text.encode("utf-8") == bytes_text


def test_other_tests_stay_single_form():
    """Threaded and pathological sweeps keep one form (ADR-0025)."""
    for name in ("pathological", "threads_gil", "threads_free",
                 "threads_pos_gil", "threads_pos_free"):
        test = [t for t in suite.TESTS if t["name"] == name][0]
        assert all(s.get("form") is None for s in test["sweeps"]), name


def test_table_generator_refuses_a_row_wider_than_its_header():
    """A generator change and a hand-edited header must not disagree.

    Regression test for the form-column republish: paired sweeps without
    the matching header wrote seven-cell rows under a three-cell header,
    and --check agreed with the output because it regenerates the same
    rows.
    """
    import textwrap

    import bench_tables

    page = textwrap.dedent(
        """\
        ## Test 1 — synthetic

        | Size | `re` | rurex |
        |---|---:|---:|
        | 64 KB | 1 us | 2 us |
        """
    )
    points = [{"value": 64, "re_s": 1e-6, "rurex_s": 2e-6}]
    sweep = {
        "param": "data_size",
        "unit": "KB",
        "label": "x",
        "form": "str",
        "points": points,
    }
    tests = {
        "scan_size": {
            "sweeps": [sweep, dict(sweep, form="bytes")],
        }
    }
    with pytest.raises(SystemExit, match="header has 3 columns, generated row has 7"):
        bench_tables.rewrite(page, tests)


# --- the synthetic single-call workloads and the checksum rule --------

SYNTHETIC_FORMS = (
    "literal-str",
    "literal-bytes",
    "group-str",
    "group-nonascii",
    "zero-width",
    "mapped-sub",
    "cold-ucs4",
)


def test_synthetic_is_registered_as_one_form_per_scenario():
    import ab
    import synthetic

    assert ab.SCRIPTS["synthetic"].name == "synthetic.py"
    assert tuple(synthetic.FORMS) == SYNTHETIC_FORMS


def test_the_driver_default_forms_name_every_synthetic_form():
    import ab
    import synthetic

    assert ab.FORMS_DEFAULTS["synthetic"] == ",".join(synthetic.FORMS)


@pytest.mark.parametrize("name", SYNTHETIC_FORMS)
def test_a_form_document_is_the_shape_it_declares(name):
    import synthetic

    form = synthetic.FORMS[name]
    doc = synthetic.make_document(form)
    if form.storage == "bytes":
        assert isinstance(doc, bytes)
        assert doc == suite.regime_text(
            "bytes", synthetic.DOC_CHARS, token=form.token
        )
        return
    assert isinstance(doc, str)
    assert len(doc) == synthetic.DOC_CHARS
    # `mapped-sub` is built from the surrogate unit, which stores as
    # UCS-4 because of its astral code point, never because of the lone
    # surrogate (that one is below 0x10000 and only defeats the cache).
    expected = "ucs4" if form.storage == "surrogate" else form.storage
    assert storage_kind(doc) == expected


def test_every_form_document_carries_the_same_marker_density():
    """One character count and one marker density: a row difference is a
    difference in the operation or the storage kind, nothing else.

    Exact equality is not reachable: the marker replaces the first word,
    whose width depends on the script, so the tail cut that lands on an
    exact character count falls at a different place per kind. The
    tolerance is the one the published suite uses for the same reason.
    """
    import synthetic

    counts = {}
    for name, form in synthetic.FORMS.items():
        doc = synthetic.make_document(form)
        token = form.token
        counts[name] = doc.count(token.encode() if isinstance(doc, bytes) else token)
    values = list(counts.values())
    assert min(values) > 1000, counts
    assert max(values) / min(values) < 1.02, counts


def test_a_cold_form_never_reuses_a_warmed_object():
    import synthetic

    for name in ("mapped-sub", "cold-ucs4"):
        form = synthetic.FORMS[name]
        assert form.fresh, name
        first = synthetic.make_document(form)
        second = synthetic.make_document(form)
        assert first == second and first is not second, name


def test_cold_builders_hand_out_fresh_objects_where_warm_ones_do_not():
    import synthetic

    cold, _ = synthetic.build(synthetic.FORMS["cold-ucs4"])
    # Both rounds stay alive: freeing one would let the allocator hand
    # its addresses to the next, and the test would fail on reused ids
    # rather than on a reused object.
    first, second = cold(), cold()
    first_ids = {id(call.doc) for call in first}
    assert len(first_ids) == synthetic.COLD_STRINGS
    assert not first_ids & {id(call.doc) for call in second}

    warm, _ = synthetic.build(synthetic.FORMS["literal-str"])
    round_a, round_b = warm(), warm()
    assert len(round_a) == 1 and round_a[0].doc is round_b[0].doc


def test_a_point_reports_the_same_checksum_for_the_same_result():
    import synthetic

    for name, form in synthetic.FORMS.items():
        builder, check = synthetic.build(form)
        again = synthetic.result_check(builder()[0].fn())
        assert again == check, name
        assert check["kind"] in ("str", "bytes", "match", "miss")


def test_checksums_are_compared_only_when_both_sides_report_one():
    import ab

    agree = {"kind": "str", "chars": 4, "sha1": "deadbeef"}
    differ = dict(agree, sha1="feedface")
    assert ab.check_mismatch([], []) is None
    assert ab.check_mismatch([None], [None]) is None
    # The corpus modules report no checksum at all.
    assert ab.check_mismatch([], [agree]) is None
    assert ab.check_mismatch([None, None], [agree]) is None
    assert ab.check_mismatch([agree], [agree]) is None
    assert ab.check_mismatch([agree, agree], [agree]) is None
    assert ab.check_mismatch([agree], [differ]) == [agree, differ]
    # A side that disagrees with itself is not a measurement either.
    assert ab.check_mismatch([agree, differ], [agree]) == [agree, differ]


def run_driver(monkeypatch, tmp_path, point_checks):
    """Drive `ab.main()` with the child process stubbed out."""
    import ab

    def fake_run_point(python, bench, nthreads, form, directory, warmup):
        return {"wall_s": 1.0 if directory == "a" else 0.9,
                "check": point_checks(directory)}

    monkeypatch.setattr(ab, "run_point", fake_run_point)
    out = tmp_path / "ab.json"
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--samples", "2", "--warmup", "0",
        "--baseline", "a", "--candidate", "b", "--json", str(out),
    ])
    ab.main()
    return json.loads(out.read_text())


def test_the_driver_aborts_when_the_two_sides_do_different_work(monkeypatch, tmp_path):
    import ab

    def checks(directory):
        return {"kind": "str", "chars": 4,
                "sha1": "aaaa" if directory == "a" else "bbbb"}

    with pytest.raises(SystemExit, match="checksum mismatch"):
        run_driver(monkeypatch, tmp_path, checks)


def test_the_driver_records_the_checksum_it_compared(monkeypatch, tmp_path):
    agree = {"kind": "str", "chars": 4, "sha1": "cafe"}
    payload = run_driver(monkeypatch, tmp_path, lambda directory: dict(agree))
    row = payload["results"][0]
    assert row["check"] == agree
    assert row["check_compared"] is True
    assert payload["forms"] == ["literal-str"]


def test_the_driver_leaves_a_point_without_a_checksum_alone(monkeypatch, tmp_path):
    payload = run_driver(monkeypatch, tmp_path, lambda directory: None)
    row = payload["results"][0]
    assert row["check"] is None
    assert row["check_compared"] is False
