"""Unit tests for the benchmark harness's encoding-regime axis.

`benchmarks/run.py` and `benchmarks/suite.py` publish numbers, so a
mistake in the regime construction silently produces a wrong page. These
tests cover the pure parts: what each regime builds, that the storage
kinds are the ones the page claims, that rows differ only in encoding,
and that the regime list and the tests agree.
"""

import itertools
import json
import pathlib
import sys

import pytest

import rurex

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "benchmarks"))

import run  # noqa: E402
import measurement  # noqa: E402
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
    """Threaded and pathological sweeps keep one form."""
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
    "window-search",
    "rotating-32",
    "bytes-like-match",
    "split-str",
    "finditer-words",
    "finditer-markers",
    "finditer-first",
    "scanner-words",
    "early-stop-finditer",
    "early-stop-scanner",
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


SMALL_CALL_ROWS = (
    "search-ascii",
    "search-nonascii",
    "is-match-nonascii",
    "window-match",
    "window-miss",
    "lexer-200k",
    "lexer-ascii-200k",
)


def test_small_call_is_registered_as_one_row_per_scenario():
    import ab
    import small_call

    assert ab.SCRIPTS["small_call"].name == "small_call.py"
    assert small_call.FORM_NAMES == SMALL_CALL_ROWS
    assert ab.FORMS_DEFAULTS["small_call"] == ",".join(SMALL_CALL_ROWS)


def test_small_call_checksums_distinguish_result_kinds():
    import small_call

    match = rurex.compile(r"\w+").search("abc")
    assert small_call.result_check(match) == {
        "kind": "match", "span": [0, 3]
    }
    assert small_call.result_check(None) == {"kind": "miss"}
    assert small_call.result_check(True) == {"kind": "bool", "value": True}
    assert small_call.result_check(False) == {"kind": "bool", "value": False}
    assert small_call.result_check(7) == {"kind": "count", "n": 7}


def test_small_call_point_payload_matches_the_driver_contract(monkeypatch):
    import small_call

    monkeypatch.setattr(small_call, "best_ns", lambda *args: 123.0)
    payload = small_call.point_payload("search-ascii", calls=10, repeat=3)
    assert payload["wall_s"] == pytest.approx(123e-9)
    assert payload["check"] == {"kind": "match", "span": [0, 5]}
    assert payload["measurement"]["calls"] == 30
    assert payload["measurement"]["iterations"] == 3

    monkeypatch.setattr(
        small_call, "_best_lexer", lambda *args: (12.5, 1234)
    )
    payload = small_call.point_payload(
        "lexer-ascii-200k", calls=10, repeat=4
    )
    assert payload["wall_s"] == pytest.approx(0.0125)
    assert payload["check"] == {"kind": "count", "n": 1234}
    assert payload["measurement"]["calls"] == 4


def test_small_call_bench_defaults_to_one_thread(monkeypatch, tmp_path):
    import ab

    seen = []

    def fake_run_point(*args, **kwargs):
        seen.append(args[2])
        return {"wall_s": 1.0, "check": None, "instructions": 1}

    monkeypatch.setattr(ab, "run_point", fake_run_point)
    monkeypatch.setattr(ab, "perf_required", lambda: None)
    out = tmp_path / "small.json"
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "small_call", "--forms", "search-ascii",
        "--samples", "1", "--warmup", "0", "--aa", "--json", str(out),
    ])
    ab.main()
    assert seen == [1, 1]


@pytest.mark.parametrize("name", SYNTHETIC_FORMS)
def test_a_form_document_is_the_shape_it_declares(name):
    import synthetic

    form = synthetic.FORMS[name]
    doc = synthetic.make_document(form)
    if form.document is not None:
        # The early-stop forms carry their own document, which has no
        # marker token.
        assert doc == form.document()
        return
    if form.storage == "bytes":
        expected = suite.regime_text(
            "bytes", synthetic.DOC_CHARS, token=form.token
        )
        if form.mutable:
            # A `match(buf, pos)` call borrows a writable buffer.
            assert isinstance(doc, bytearray)
            assert bytes(doc) == expected
        else:
            assert isinstance(doc, bytes)
            assert doc == expected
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
        if form.document is not None:
            continue
        doc = synthetic.make_document(form)
        token = form.token
        needle = token.encode() if isinstance(doc, (bytes, bytearray)) else token
        counts[name] = doc.count(needle)
    values = list(counts.values())
    assert min(values) > 1000, counts
    assert max(values) / min(values) < 1.02, counts


@pytest.mark.parametrize("name", ["early-stop-finditer", "early-stop-scanner"])
def test_an_early_stop_form_pulls_the_last_match_and_stops(name):
    """The reviewer's repro: 2,100 matches, then a suffix with none."""
    import synthetic

    builder, check = synthetic.build(synthetic.FORMS[name])
    (call,) = builder()
    assert len(call.doc) == 2 * synthetic.EARLY_STOP_PULLS + 8 * 1024 * 1024
    assert call.fn().span() == (2 * 2099, 2 * 2099 + 1)
    assert check == {"kind": "match", "span": [2 * 2099, 2 * 2099 + 1]}


def test_the_window_form_times_a_windowed_search():
    """The window-bounded transcode row: `search(s, len - 8, len)`."""
    import synthetic

    form = synthetic.FORMS["window-search"]
    assert (form.op, form.fresh, form.window) == ("search", True, (8, 0))
    builder, check = synthetic.build(form)
    calls = builder()
    assert len(calls) == synthetic.COLD_STRINGS
    # Cold: a new document per call, so the reuse fill has nothing to warm.
    assert len({id(call.doc) for call in calls}) == synthetic.COLD_STRINGS
    for call in calls:
        start, end = call.fn().span()
        assert len(call.doc) - 8 <= start < end <= len(call.doc)
    assert check == {"kind": "match", "span": check["span"]}


def test_a_window_on_a_non_search_form_is_rejected():
    import synthetic

    form = synthetic.FORMS["literal-str"]._replace(window=(8, 0))
    with pytest.raises(AssertionError):
        synthetic.build(form)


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
        calls = builder()
        if check["kind"] == "many":
            # The multi-call forms (a rotation, a match loop) digest every
            # result of the round, not the first one.
            again = synthetic.digest_many([call.fn() for call in calls])
        else:
            again = synthetic.result_check(calls[0].fn())
        assert again == check, name
        assert check["kind"] in (
            "str", "bytes", "match", "miss", "many", "list", "count"
        )


def test_a_rotation_round_runs_every_pattern_on_one_document():
    import synthetic

    form = synthetic.FORMS["rotating-32"]
    assert len(form.patterns) == synthetic.ROTATE_PATTERNS
    builder, check = synthetic.build(form)
    first, second = builder(), builder()
    assert len(first) == synthetic.ROTATE_PATTERNS
    assert len({id(call.doc) for call in first}) == 1
    assert first[0].doc is second[0].doc
    # A rotation over 32 patterns cannot be described by one result.
    assert check["kind"] == "many" and check["count"] == synthetic.ROTATE_PATTERNS


def test_a_bytes_like_round_calls_match_at_every_position():
    import synthetic

    form = synthetic.FORMS["bytes-like-match"]
    assert form.mutable and form.op == "match"
    builder, check = synthetic.build(form)
    first = builder()
    assert len(first) == synthetic.MATCH_STEPS
    assert isinstance(first[0].doc, bytearray)
    assert len({id(call.doc) for call in first}) == 1
    spans = [call.fn() for call in first]
    assert any(span is not None for span in spans)
    assert check["kind"] == "many" and check["count"] == synthetic.MATCH_STEPS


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


# --- the two floors and the instruction check (issue #10) -------------

def test_a_perf_count_is_read_from_the_csv_row_of_its_event():
    import ab

    text = "0.14,,seconds time elapsed,,100.00,\n623617085,,instructions,,100.00,\n"
    assert ab.parse_perf_count(text) == 623617085
    # Thousands separators, and an unrelated counter order.
    assert ab.parse_perf_count("1 234 567,,instructions,,\n") == 1234567
    # A hybrid CPU reports the event once per core type; both are work.
    hybrid = (
        "# started on Tue Dec  8 11:11:09 2026\n"
        "49678187,,cpu_atom/instructions/,2893790,23.00,,\n"
        "253001491,,cpu_core/instructions/,9604691,76.00,,\n"
    )
    assert ab.parse_perf_count(hybrid) == 49678187 + 253001491
    # A process pinned to a performance core reports the efficiency
    # core's event as `<not counted>`, which is not an instruction count.
    pinned = (
        "<not counted>,,cpu_atom/instructions/,0,0.00,,\n"
        "186619824,,cpu_core/instructions/,27203819,100.00,,\n"
    )
    assert ab.parse_perf_count(pinned) == 186619824
    with pytest.raises(ValueError, match="no instructions count"):
        ab.parse_perf_count("0.14,,seconds time elapsed,,\n")


def test_a_floor_build_must_not_be_the_baseline_build(tmp_path):
    import ab

    first = tmp_path / "base" / "rurex"
    second = tmp_path / "floor" / "rurex"
    for directory, payload in ((first, b"same"), (second, b"same")):
        directory.mkdir(parents=True)
        (directory / "rurex.cpython-313-x86_64-linux-gnu.so").write_bytes(payload)
    assert ab.same_build(str(first), str(second))
    assert ab.extension_fingerprint(str(first)) == ab.extension_fingerprint(
        str(second)
    )
    (second / "rurex.cpython-313-x86_64-linux-gnu.so").write_bytes(b"moved")
    assert not ab.same_build(str(first), str(second))


def test_an_installable_directory_without_an_extension_is_not_fingerprinted(tmp_path):
    import ab

    assert ab.extension_fingerprint("") is None
    assert ab.extension_fingerprint(str(tmp_path)) is None


def run_driver(monkeypatch, tmp_path, point_checks, extra_argv=(), point=None):
    """Drive `ab.main()` with the child process stubbed out."""
    import ab

    def fake_run_point(python, bench, nthreads, form, directory, warmup,
                       instructions=False, iterations=None):
        data = {"wall_s": 1.0 if directory.endswith("a") else 0.9,
                "check": point_checks(directory)}
        if instructions:
            data["instructions"] = (10_000 if directory.endswith("a")
                                    else 9_000)
        if point is not None:
            data.update(point(directory, form, nthreads))
        return data

    monkeypatch.setattr(ab, "run_point", fake_run_point)
    # `main()` still preflights the host for `perf`; this test feeds counts.
    monkeypatch.setattr(ab, "perf_required", lambda: None)
    out = tmp_path / "ab.json"
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--samples", "2", "--warmup", "0",
        "--baseline", "a", "--candidate", "b", "--json", str(out),
        *extra_argv,
    ])
    ab.main()
    return json.loads(out.read_text())


def test_the_instruction_ratio_is_reported_next_to_the_wall_ratio(monkeypatch, tmp_path, capsys):
    agree = {"kind": "str", "chars": 4, "sha1": "cafe"}
    payload = run_driver(
        monkeypatch, tmp_path, lambda directory: dict(agree),
        extra_argv=("--instructions",),
    )
    row = payload["results"][0]
    assert payload["instructions"] is True
    assert row["baseline_instructions"] == [10_000, 10_000]
    assert row["candidate_instructions"] == [9_000, 9_000]
    assert row["instructions_ratio_median"] == pytest.approx(-0.1)
    assert "ins=-10.00%" in capsys.readouterr().out


def test_a_layout_floor_runs_the_same_matrix_and_labels_its_rows(monkeypatch, tmp_path, capsys):
    agree = {"kind": "str", "chars": 4, "sha1": "cafe"}
    payload = run_driver(
        monkeypatch, tmp_path, lambda directory: dict(agree),
        extra_argv=("--layout-floor", "b"),
    )
    assert payload["layout_floor"] == "b"
    assert [row["floor"] for row in payload["results"]] == [None]
    assert [row["floor"] for row in payload["layout_floor_results"]] == [
        "layout"
    ]
    out = capsys.readouterr().out
    assert "floor=layout" in out
    assert "candidate against the layout floor" in out


def refused(monkeypatch, capsys, argv):
    """Run the driver expecting a usage error; return what it printed."""
    import ab

    monkeypatch.setattr(sys, "argv", ["ab.py", "--bench", "synthetic",
                                      "--forms", "literal-str", "--samples",
                                      "1", *argv])
    with pytest.raises(SystemExit) as excinfo:
        ab.main()
    assert excinfo.value.code == 2
    return capsys.readouterr().err


def test_the_driver_refuses_a_floor_that_is_the_baseline(monkeypatch, capsys):
    err = refused(monkeypatch, capsys,
                  ["--baseline", "sides/base", "--layout-floor", "sides/base"])
    assert "--layout-floor is --baseline" in err


def test_the_driver_refuses_a_floor_build_identical_to_the_baseline(monkeypatch, capsys, tmp_path):
    base, floor = tmp_path / "base", tmp_path / "floor"
    for directory in (base, floor):
        package = directory / "rurex"
        package.mkdir(parents=True)
        (package / "rurex.cpython-313-x86_64-linux-gnu.so").write_bytes(b"one")
    err = refused(monkeypatch, capsys,
                  ["--baseline", str(base), "--layout-floor", str(floor)])
    assert "byte-identical to --baseline" in err
    assert "align-all-functions" in err


def test_the_driver_refuses_instructions_without_perf(monkeypatch, capsys):
    import ab

    monkeypatch.setattr(ab, "perf_required",
                        lambda: "--instructions needs `perf` on PATH")
    err = refused(monkeypatch, capsys, ["--instructions"])
    assert "--instructions needs `perf`" in err


# --- stored layout floors (issue #10) ---------------------------------

def write_floors(path, records):
    import json as _json

    path.write_text(_json.dumps({"records": records}))


def test_a_stored_floor_is_matched_by_host_bench_form_and_threads():
    import floors

    records = [
        {"host": "h", "bench": "synthetic", "form": "grp", "threads": 1,
         "floor_pct": -4.6, "measured": "2026-12-08"},
        {"host": "h", "bench": "synthetic", "form": "grp", "threads": 4,
         "floor_pct": -8.0, "measured": "2026-12-08"},
        {"host": "other", "bench": "synthetic", "form": "grp", "threads": 1,
         "floor_pct": -1.0, "measured": "2026-12-08"},
    ]
    assert floors.lookup(records, "h", "synthetic", "grp", 4)["floor_pct"] == -8.0
    assert floors.lookup(records, "h", "synthetic", "grp", 2) is None
    assert floors.lookup(records, "nope", "synthetic", "grp", 1) is None


def test_a_floor_row_without_threads_covers_every_thread_count(tmp_path):
    import floors

    records = [{"host": "h", "bench": "b", "form": "f", "floor_pct": 2.0}]
    assert floors.lookup(records, "h", "b", "f", 8)["floor_pct"] == 2.0


def test_a_floor_run_is_recorded_and_replaces_an_older_record():
    import floors

    def payload(ratio):
        return {
            "bench": "synthetic",
            "layout_floor": "sides/shuffled",
            "layout_floor_results": [
                {"input": "grp", "threads": 1, "ratio_median": ratio,
                 "baseline": [1, 2, 3, 4], "candidate": [1, 2, 3, 4]},
            ],
        }

    new = floors.from_payload(payload(-0.046), host="h")
    assert new[0]["floor_pct"] == pytest.approx(-4.6)
    assert new[0]["threads"] == 1 and new[0]["samples"] == 4
    records = floors.merge([], new)
    again = floors.merge(records, floors.from_payload(payload(-0.02), host="h"))
    assert len(again) == 1 and again[0]["floor_pct"] == pytest.approx(-2.0)


def test_a_payload_without_floor_rows_records_nothing():
    import floors

    assert floors.from_payload({"bench": "synthetic"}, host="h") == []


def test_an_unbounded_run_says_so_and_a_bounded_one_does_not(
        monkeypatch, tmp_path, capsys):
    floors_path = tmp_path / "floors.json"
    write_floors(floors_path, [])
    agree = {"kind": "str", "chars": 4, "sha1": "cafe"}
    payload = run_driver(monkeypatch, tmp_path,
                         lambda directory: dict(agree),
                         extra_argv=("--floors", str(floors_path)))
    out = capsys.readouterr().out
    assert payload["bounded"] is False
    assert payload["results"][0]["layout_floor_pct"] is None
    assert "no layout floor for literal-str/1t" in out

    write_floors(floors_path, [{"host": ab_host(), "bench": "synthetic",
                                "form": "literal-str", "threads": 1,
                                "floor_pct": -4.65, "measured": "2026-12-08"}])
    payload = run_driver(monkeypatch, tmp_path,
                         lambda directory: dict(agree),
                         extra_argv=("--floors", str(floors_path)))
    out = capsys.readouterr().out
    assert payload["bounded"] is True
    row = payload["results"][0]
    assert row["layout_floor_pct"] == -4.65
    assert row["layout_floor_source"] == "stored"
    # The A/A stub gives a 10% speedup, which is not inside the floor.
    assert row["inside_layout_floor"] is False
    assert "no layout floor" not in out


def test_a_delta_inside_the_stored_floor_is_called_out(monkeypatch, tmp_path, capsys):
    import ab

    floors_path = tmp_path / "floors.json"
    write_floors(floors_path, [{"host": ab_host(), "bench": "synthetic",
                                "form": "literal-str", "threads": 1,
                                "floor_pct": -4.65, "measured": "2026-12-08"}])
    monkeypatch.setattr(ab, "run_point", lambda *a, **k: {
        "wall_s": 1.0, "check": {"kind": "str"}})
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--samples", "1", "--baseline", "a",
        "--candidate", "a", "--floors", str(floors_path),
    ])
    ab.main()
    out = capsys.readouterr().out
    assert "is inside the 4.65% layout floor" in out
    assert "re-run with --instructions" in out


def ab_host():
    import platform

    return platform.node()


def test_require_floor_refuses_an_unbounded_run(monkeypatch, tmp_path):
    floors_path = tmp_path / "floors.json"
    write_floors(floors_path, [])
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--samples", "1", "--baseline", "a", "--candidate", "b",
        "--floors", str(floors_path), "--require-floor",
    ])
    import ab

    monkeypatch.setattr(ab, "run_point", lambda *a, **k: {
        "wall_s": 1.0, "check": {"kind": "str"}})
    with pytest.raises(SystemExit, match="no layout floor for literal-str/1t"):
        ab.main()


# --- cold rows stay cold under the reuse fill ----------

# One thread reading a string through its end twice in a row has its UTF-8
# cache filled, so a cold row must never read one object twice in a row.


@pytest.mark.parametrize("kind", ["latin1", "ucs2", "ucs4"])
def test_cold_copies_are_distinct_equal_and_uncached(kind):
    text = suite.script_text(kind, 2000)
    copies = run.cold_copies(text)
    assert len(copies) == run.COLD_COPIES >= 2
    assert all(c == text for c in copies)
    assert len({id(c) for c in (*copies, text)}) == len(copies) + 1
    assert not any(run.utf8_cached(c) for c in copies)


def test_utf8_cached_sees_a_filled_cache_and_nothing_else():
    (text,) = run.cold_copies(suite.script_text("ucs2", 2000), 1)
    assert not run.utf8_cached(text)
    run.warm_utf8(text)
    assert run.utf8_cached(text)


def test_one_reused_object_is_filled_and_a_rotation_is_not():
    rx = rurex.compile("(?s).")
    reused, = run.cold_copies(suite.script_text("ucs2", 2000), 1)
    for _ in range(3):
        rx.search(reused)
    assert run.utf8_cached(reused)

    texts = run.cold_copies(suite.script_text("ucs2", 2000))
    op = run.rotating(rx.search, texts)
    for _ in range(20):
        op()
    assert not any(run.utf8_cached(t) for t in texts)


@pytest.mark.parametrize("kind", ["latin1", "ucs2", "ucs4"])
@pytest.mark.parametrize("op_name", ["search", "findall", "split", "sub"])
def test_a_cold_row_transcodes_on_every_call_and_a_warm_row_never(
    counted, kind, op_name
):
    text = suite.script_text(kind, 5000)
    rx = rurex.compile(r"\w+")
    call = run.bound_call(rx, op_name, "-")
    texts = run.cold_copies(text)
    rotation = run.rotating(call, texts)
    for _ in range(6):
        assert counted(rotation)["transcoded"] > 0
    assert not any(run.utf8_cached(t) for t in texts)

    (warm,) = run.cold_copies(text, 1)
    run.warm_utf8(warm)
    for _ in range(6):
        assert counted(lambda: call(warm))["transcoded"] == 0


def freed_address_reused_by_an_equal_shape_string(text, forget):
    """Read a cold copy of `text` through its end, free it, and make
    another copy until one lands at the freed address. Returns that copy
    after the optional `forget`, or None when the allocator never reuses
    the address."""
    rx = rurex.compile("(?s).")

    def copy():
        return text.encode().decode()

    for _ in range(200):
        first = copy()
        measurement.forget_last_cold_read()
        rx.search(first)
        address = id(first)
        del first
        second = copy()
        if id(second) == address:
            if forget:
                measurement.forget_last_cold_read()
            rx.search(second)
            return second
    return None


@pytest.mark.parametrize("forget", [False, True], ids=["remembered", "forgotten"])
def test_a_string_at_a_freed_address_is_filled_unless_the_record_is_cleared(forget):
    text = suite.script_text("ucs2", 2000)
    second = freed_address_reused_by_an_equal_shape_string(text, forget)
    if second is None:
        pytest.skip("the allocator did not reuse the freed address")
    assert run.utf8_cached(second) is (not forget)


def test_the_warmer_self_check_runs_on_this_build():
    run.check_warmer()


def test_a_cold_synthetic_round_leaves_every_document_uncached():
    import synthetic

    assert synthetic.COLD_STRINGS >= 2
    builder, _ = synthetic.build(synthetic.FORMS["cold-ucs4"])
    calls = builder()
    for call in itertools.chain.from_iterable(itertools.repeat(calls, 5)):
        call.fn()
    assert not any(run.utf8_cached(call.doc) for call in calls)
