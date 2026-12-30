"""Unit tests for the benchmark harness's encoding-regime axis.

`benchmarks/run.py` and `benchmarks/suite.py` publish numbers, so a
mistake in the regime construction silently produces a wrong page. These
tests cover the pure parts: what each regime builds, that the storage
kinds are the ones the page claims, that rows differ only in encoding,
and that the regime list and the tests agree.
"""

import contextlib
import ctypes
import fcntl
import importlib
import itertools
import json
import os
import pathlib
import random
import runpy
import signal
import subprocess
import sys
import threading
import time
import tracemalloc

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
    import worker

    assert worker.MODULES["synthetic"] == "synthetic"
    assert set(worker.MODULES) == set(ab.FORMS_DEFAULTS)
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
    import worker

    assert worker.MODULES["small_call"] == "small_call"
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


@pytest.mark.parametrize("row, check", [
    ("search-ascii", {"kind": "match", "span": [0, 5]}),
    ("is-match-nonascii", {"kind": "bool", "value": True}),
    ("window-match", {"kind": "match", "span": [900_000, 900_003]}),
    ("window-miss", {"kind": "miss"}),
])
def test_a_small_call_workload_makes_the_calls_it_reports(
        monkeypatch, row, check):
    import small_call

    made = []
    monkeypatch.setattr(
        small_call, "run_calls",
        lambda function, arguments, calls: made.append(calls))
    work = small_call.workload(row)
    state = work.prepare(0, 1, 3)
    work.run(state, 3)
    assert made == [3 * work.calls]
    assert work.check([state]) == check


@pytest.mark.parametrize("row", ["lexer-200k", "lexer-ascii-200k"])
def test_a_small_call_lexer_workload_lexes_a_new_string_per_iteration(
        monkeypatch, row):
    import small_call

    lexed = []  # keeps the strings alive, so that no address is reused

    def lex(match, text):
        lexed.append(text)
        return 11

    monkeypatch.setattr(small_call, "lex", lex)
    work = small_call.workload(row)
    text, fresh = state = work.prepare(0, 1, 3)
    work.run(state, 3)
    assert work.calls == 1
    assert lexed == [text] * 3
    # The strings of `prepare`, which makes none in the timed `run`.
    assert list(map(id, lexed)) == list(map(id, fresh))
    assert len({id(t) for t in [text, *lexed]}) == 4
    assert work.check([state]) == {"kind": "count", "n": 11}


def test_small_call_bench_defaults_to_one_thread(monkeypatch, tmp_path):
    import ab

    monkeypatch.setattr(ab, "Side", fake_side(lambda directory: {}))
    out = tmp_path / "small.json"
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "small_call", "--forms", "search-ascii",
        "--samples", "2", "--warmup", "0", "--aa", "--json", str(out),
    ])
    ab.main()
    payload = json.loads(out.read_text())
    assert [row["threads"] for row in payload["results"]] == [1]


def test_the_driver_refuses_a_threaded_small_call_run(monkeypatch, capsys):
    err = refused(monkeypatch, capsys,
                  ["--bench", "small_call", "--threads", "1,4"])
    assert "single-threaded" in err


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
    # A corpus row reports one with its first pair only.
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
    # An unprivileged user counts user space only, and perf says so.
    assert ab.parse_perf_count("5,,instructions:u,,\n") == 5
    assert ab.parse_perf_count(
        "5,,cpu_atom/instructions/u,,\n7,,cpu_core/instructions/u,,\n") == 12
    for other in ("branch-instructions:u", "instructions-retired",
                  "cpu_core/branch-instructions/u"):
        with pytest.raises(ValueError, match="no instructions count"):
            ab.parse_perf_count(f"5,,{other},,\n")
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


def fake_side(point, log=None, on_burst=None):
    """An `ab.Side` with no process behind it: `point(directory)` gives the
    fields a burst of that side replies with, `log` receives what each
    worker was asked, in order, and `on_burst(side)` runs inside every
    burst."""
    log = [] if log is None else log
    count = itertools.count()

    class FakeSide:
        def __init__(self, args, nthreads, form, directory, warmup):
            self.nthreads, self.form = nthreads, form
            self.directory = directory
            self.n = next(count)
            log.append(("start", self.n, directory, warmup))

        def wait_ready(self):
            log.append(("ready", self.n))
            return {"extension": {"directory": self.directory}}

        def calibrate(self, target_s):
            log.append(("calibrate", self.n, target_s))
            return 7 + self.n

        def burst(self, iterations, warmup_s, check):
            log.append(("burst", self.n, iterations, warmup_s))
            if on_burst is not None:
                on_burst(self)
            return {"wall_s": 1.0, "calls": None, "check": None,
                    "rejected": None, **point(self.directory)}

        def kill(self):
            log.append(("kill", self.n))

        def close(self):
            log.append(("close", self.n))

    return FakeSide


def run_driver(monkeypatch, tmp_path, point_checks, extra_argv=()):
    """Drive `ab.main()` with the workers stubbed out."""
    import ab

    def point(directory):
        first = directory.endswith("a")
        return {"wall_s": 1.0 if first else 0.9,
                "check": point_checks(directory),
                "instructions": 10_000 if first else 9_000}

    monkeypatch.setattr(ab, "Side", fake_side(point))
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


def test_the_instruction_ratio_is_reported_without_wall_times(
        monkeypatch, tmp_path, capsys):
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
    assert row["instructions_ratio_ci95"] == pytest.approx([-0.1, -0.1])
    # No wall time and no layout floor: neither means anything for a count.
    assert not {"baseline", "candidate", "baseline_median",
                "candidate_median", "ratio_median", "ratio_mean",
                "ratio_ci95", "layout_floor_pct"} & set(row)
    assert not {"bounded", "layout_floor", "floors_path"} & set(payload)
    out = capsys.readouterr().out
    assert "ins=-10.00% ci95=[-10.00%,-10.00%] pairs=2\n" in out
    assert "base=" not in out and "layout floor" not in out


@pytest.mark.parametrize("base, cand, shown", [
    (1.5, 1.25, "base=1.500s cand=1.250s"),
    (0.0131, 0.0129, "base=13.100ms cand=12.900ms"),
    (6.5e-6, 6.25e-6, "base=6.500µs cand=6.250µs"),
    (108.6e-9, 104.2e-9, "base=108.600ns cand=104.200ns"),
    # One unit per row, the one the faster side needs.
    (1.002e-6, 998e-9, "base=1002.000ns cand=998.000ns"),
])
def test_a_row_prints_both_times_in_a_unit_that_shows_them(
        monkeypatch, capsys, base, cand, shown):
    import ab

    monkeypatch.setattr(ab, "Side", fake_side(
        lambda directory: {"wall_s": base if directory == "a" else cand}))
    monkeypatch.setattr(ab, "bootstrap_ci", lambda ratios: (0.0, 0.0))
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--samples", "1", "--max-samples", "1",
        "--baseline", "a", "--candidate", "b",
    ])
    ab.main()
    assert shown in capsys.readouterr().out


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


@pytest.mark.parametrize("argv", [
    ["--samples", "0"],
    ["--samples", "9", "--max-samples", "8"],
], ids=["no-pairs", "cap-below-minimum"])
def test_the_driver_refuses_a_pair_range_that_cannot_be_met(
        monkeypatch, capsys, argv):
    assert "--max-samples" in refused(monkeypatch, capsys, argv)


# --- pairing and the stopping rule ------------------------------------

def test_each_pair_runs_both_sides_once_in_a_random_order():
    import ab

    asked = []

    def burst(side):
        asked.append(side)
        return {"side": side, "n": len(asked), "rejected": None}

    pairs = list(itertools.islice(ab.paired_bursts(
        lambda: contextlib.nullcontext(burst), random.Random(1), retries=0),
        16))
    orders = [tuple(asked[i:i + 2]) for i in range(0, len(asked), 2)]
    assert set(orders) == {("baseline", "candidate"),
                           ("candidate", "baseline")}
    for i, pair in enumerate(pairs):
        # A pair holds the two bursts that ran next to each other, each
        # under its own side whatever the order was.
        assert {pair["baseline"]["n"], pair["candidate"]["n"]} == {
            2 * i + 1, 2 * i + 2}
        assert pair["baseline"]["side"] == "baseline"
        assert pair["candidate"]["side"] == "candidate"


@pytest.mark.parametrize("bad_bursts, outcome", [
    ((), "kept"),
    ((1,), "kept"),
    ((1, 3), "kept"),
    ((1, 3, 5), "abort"),
], ids=["none", "one", "up-to-the-retries", "too-many"])
def test_a_pair_with_a_rejected_burst_is_measured_again(bad_bursts, outcome):
    import ab

    count = itertools.count(1)

    def burst(side):
        n = next(count)
        return {"n": n, "rejected": "load" if n in bad_bursts else None}

    bursts = ab.paired_bursts(
        lambda: contextlib.nullcontext(burst), random.Random(0), retries=2)
    if outcome == "abort":
        with pytest.raises(SystemExit, match="rejected after 3 attempts"):
            next(bursts)
        return
    pair = next(bursts)
    first = 2 * len(bad_bursts) + 1
    assert {pair["baseline"]["n"], pair["candidate"]["n"]} == {
        first, first + 1}


def test_every_pair_starts_new_workers_and_the_row_keeps_one_count(
        monkeypatch, tmp_path):
    import ab

    log = []
    monkeypatch.setattr(ab, "Side", fake_side(lambda directory: {}, log))
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--samples", "3", "--max-samples", "3",
        "--baseline", "a", "--candidate", "b",
    ])
    ab.main()

    def entries(kind):
        return [entry[1:] for entry in log if entry[0] == kind]

    # Two workers that calibrate, then three pairs, two new workers each; only
    # the first two warm up.
    assert [(n, directory, warmup) for n, directory, warmup in
            entries("start")] == [
        (0, "a", 1.0), (1, "b", 1.0), (2, "a", 0), (3, "b", 0),
        (4, "a", 0), (5, "b", 0), (6, "a", 0), (7, "b", 0)]
    # Both sides calibrate, in workers that time no burst, and every burst
    # runs the baseline's count, seven here.
    assert entries("calibrate") == [(0, 0.25), (1, 0.25)]
    assert sorted(entries("burst")) == [(n, 7, 0.05) for n in range(2, 8)]
    # The workers of a pair load together, and a pair is gone before the
    # next one starts, as the calibration workers are before the first.
    for first in (0, 2, 4, 6):
        steps = [entry for entry in log if entry[1] in (first, first + 1)]
        assert [entry[0] for entry in steps[:4]] == [
            "start", "start", "ready", "ready"]
        assert [entry[:2] for entry in steps[-2:]] == [
            ("close", first), ("close", first + 1)]
        if first:
            assert log.index(("close", first - 1)) < log.index(steps[0])


def noisy(seed, spread):
    rng = random.Random(seed)
    return lambda i: rng.uniform(-spread, spread)


@pytest.mark.parametrize("stream, minimum, stops_at, reason", [
    # Tight from the start: the minimum is still respected.
    (lambda i: 0.001, 8, 8, "ci"),
    (noisy(1, 0.001), 8, 8, "ci"),
    (noisy(1, 0.001), 12, 12, "ci"),
    # Too noisy for a 0.5% interval at any count.
    (noisy(2, 0.2), 8, 30, "cap"),
    # A minimum equal to the cap fixes the count.
    (noisy(2, 0.2), 30, 30, "cap"),
], ids=["constant", "tight", "higher-minimum", "noisy", "fixed-count"])
def test_pairs_are_taken_until_the_interval_is_narrow_or_the_cap(
        stream, minimum, stops_at, reason):
    import ab

    ratios = []
    stopped = None
    while stopped is None:
        ratios.append(stream(len(ratios)))
        stopped = ab.stop_reason(ratios, minimum, 30, 0.005)
    assert (len(ratios), stopped) == (stops_at, reason)


def test_one_pair_has_no_interval_to_stop_on():
    import ab

    assert ab.stop_reason([0.0], 1, 30, 0.005) is None
    assert ab.stop_reason([0.0, 0.0], 1, 30, 0.005) == "ci"


# --- counting instructions --------------------------------------------

LOCKED = (0, 1, 2, 3)


def fake_host(monkeypatch, cores=4, siblings=1, available=None, known=True):
    """A host of `cores` physical cores of `siblings` logical CPUs each, of
    which this process may use the CPUs `available` (default: all). A Mac
    reads the same `cores` as its performance cores. With `known` false, no
    host tool reports the topology.

    A timed `ab.main()` of several threads needs it: a small CI host is
    refused."""
    cpus = range(cores * siblings)
    topology = {(0, core): list(cpus[core::cores]) for core in range(cores)}
    monkeypatch.setattr(measurement, "_lscpu_topology",
                        lambda: topology if known else {})
    monkeypatch.setattr(measurement, "_sysfs_topology", lambda: {})
    monkeypatch.setattr(measurement, "_available_cpus",
                        lambda: set(cpus if available is None else available))
    # A test that sets `sys.platform` to darwin has no `sysctl` on Linux.
    if known:
        monkeypatch.setattr(measurement, "performance_cores", lambda: cores)


def drive(monkeypatch, tmp_path, argv, side=None, locked=LOCKED, **host):
    """`ab.main()` as a holder of the `locked` CPUs, over fake sides, on the
    `fake_host` that `host` describes."""
    import ab

    monkeypatch.setattr(ab, "Side", side or fake_side(
        lambda directory: {"instructions": 10_000}))
    fake_host(monkeypatch, **host)
    monkeypatch.setattr(ab, "perf_required", lambda: None)
    out = tmp_path / "ab.json"
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--threads", "1", "--baseline", "a", "--candidate", "b",
        "--json", str(out), *argv,
    ])
    ab.main(locked)
    return json.loads(out.read_text())


@pytest.mark.parametrize("argv, pairs", [
    ([], 8),
    (["--instructions"], 5),
    (["--instructions", "--samples", "3"], 3),
    (["--instructions", "--samples", "12"], 12),
], ids=["wall", "counted", "fewer", "more"])
def test_a_count_needs_fewer_pairs_than_a_time(
        monkeypatch, tmp_path, argv, pairs):
    payload = drive(monkeypatch, tmp_path, argv)
    assert payload["samples"] == pairs
    assert payload["results"][0]["pairs"] == pairs


@pytest.mark.parametrize("platform, argv, calls, calibrated", [
    ("darwin", [], 7, True),
    ("darwin", ["--instructions"], 7, True),
    ("linux", ["--instructions"], 7, True),
    ("darwin", ["--instructions", "--iterations", "3"], 3, False),
    # A corpus burst is one pass, with nothing to calibrate.
    ("darwin", ["--bench", "telegram"], None, False),
    ("darwin", ["--bench", "telegram", "--instructions"], None, False),
], ids=["timed", "counted", "under-perf", "given", "single-pass",
        "single-pass-counted"])
def test_the_iterations_of_a_row(
        monkeypatch, tmp_path, platform, argv, calls, calibrated):
    """A burst runs in a worker that has only loaded its form before it,
    so the workers that calibrate are not the ones that are measured."""
    import telegram

    monkeypatch.setattr(telegram, "load_posts", lambda limit=None: [])
    monkeypatch.setattr(sys, "platform", platform)
    log = []
    payload = drive(
        monkeypatch, tmp_path, argv,
        side=fake_side(
            lambda directory: {"instructions": 70, "calls": calls}, log))

    def workers(kind):
        return {entry[1] for entry in log if entry[0] == kind}

    apart = {0, 1} if calibrated else set()
    assert workers("calibrate") == apart
    assert workers("burst") == workers("start") - apart
    assert len(workers("burst")) == 2 * payload["results"][0]["pairs"]
    # Every burst runs the baseline's count: 7 calibrated, or the one given.
    assert {entry[2] for entry in log if entry[0] == "burst"} == {calls}
    assert payload["results"][0]["iterations"] == calls
    assert workers("close") == workers("start")


@pytest.mark.parametrize("platform, argv, target", [
    ("darwin", [], 0.25),
    ("darwin", ["--instructions"], 0.05),
    ("linux", ["--instructions"], 0.05),
    ("darwin", ["--instructions", "--burst", "0.5"], 0.5),
    ("linux", ["--instructions", "--burst", "0.01"], 0.01),
], ids=["wall", "counted", "under-perf", "asked", "asked-under-perf"])
def test_how_long_a_calibrated_burst_lasts(
        monkeypatch, tmp_path, platform, argv, target):
    monkeypatch.setattr(sys, "platform", platform)
    log = []
    payload = drive(
        monkeypatch, tmp_path, argv,
        side=fake_side(lambda directory: {"instructions": 1}, log))
    assert {entry[2] for entry in log if entry[0] == "calibrate"} == {target}
    assert payload["burst_s"] == target


@pytest.mark.parametrize("argv, row_warmup, burst_warmup", [
    ([], 1.0, 0.05),
    # No workers calibrate here, so the first pair is the one that warms up.
    (["--bench", "telegram"], 1.0, 0.05),
    (["--instructions"], 0, 0),
    (["--instructions", "--warmup", "2", "--burst-warmup", "1"], 0, 0),
], ids=["wall", "corpus", "counted", "counted-asked"])
def test_only_a_timed_run_warms_up(
        monkeypatch, tmp_path, argv, row_warmup, burst_warmup):
    import telegram

    monkeypatch.setattr(telegram, "load_posts", lambda limit=None: [])
    log = []
    drive(monkeypatch, tmp_path, argv,
          side=fake_side(lambda directory: {"instructions": 1}, log))
    starts = [entry[3] for entry in log if entry[0] == "start"]
    assert starts[:2] == [row_warmup] * 2
    assert set(starts[2:]) == {0}
    assert {entry[3] for entry in log if entry[0] == "burst"} == {burst_warmup}


def test_a_counted_row_prints_the_interval_of_its_ratio(
        monkeypatch, tmp_path, capsys):
    counts = itertools.count(9_000, 100)

    def point(directory):
        return {"instructions": 10_000 if directory == "a" else next(counts)}

    payload = drive(monkeypatch, tmp_path,
                    ["--instructions", "--max-samples", "5"],
                    side=fake_side(point))
    assert payload["results"][0]["instructions_ratio_ci95"] == pytest.approx(
        [-0.1, -0.06])
    assert ("ins=-8.00% ci95=[-10.00%,-6.00%] pairs=5 NOT CONVERGED: "
            "interval wider than --ci at --max-samples"
            in capsys.readouterr().out)


@pytest.mark.parametrize("argv, aborts", [
    ([], True),
    (["--instructions"], False),
], ids=["wall", "counted"])
def test_only_a_timed_burst_is_rejected(monkeypatch, tmp_path, argv, aborts):
    side = fake_side(lambda directory: {"instructions": 1,
                                        "rejected": "load 9.00 > 1.00"})
    expected = (pytest.raises(SystemExit, match="rejected after") if aborts
                else contextlib.nullcontext())
    with expected:
        drive(monkeypatch, tmp_path, argv, side=side)


@pytest.mark.parametrize("argv, message", [
    (["--jobs", "2"], "--jobs applies to --instructions only"),
    (["--instructions", "--jobs", "0"], "--jobs must be at least 1"),
    (["--instructions", "--layout-floor", "x"], "layout does not move"),
    (["--instructions", "--require-floor"], "layout does not move"),
], ids=["timed-jobs", "no-jobs", "floor", "required-floor"])
def test_the_driver_refuses_what_a_count_or_a_time_cannot_use(
        monkeypatch, capsys, argv, message):
    assert message in refused(monkeypatch, capsys, argv)


def test_the_driver_refuses_more_jobs_than_locked_cores(monkeypatch, capsys):
    import ab

    monkeypatch.setattr(ab, "perf_required", lambda: None)
    monkeypatch.setattr(sys, "platform", "linux")
    err = refused(monkeypatch, capsys, ["--instructions", "--jobs", "2"])
    assert "the core lock holds 1" in err


@pytest.mark.parametrize("platform_name, locked, jobs, slots", [
    ("linux", (0, 2, 4, 6), None, [0, 2, 4, 6]),
    ("linux", (0, 2, 4, 6), 2, [0, 2]),
    # A host with two cores locks each of them twice.
    ("linux", (0, 1, 0, 1), None, [0, 1]),
    ("linux", (), None, [None]),
    ("darwin", LOCKED, None, [None] * 6),
    ("darwin", LOCKED, 10, [None] * 10),
], ids=["linux", "linux-fewer", "two-cores", "no-lock", "mac", "mac-more"])
def test_each_row_that_runs_at_once_gets_a_locked_core_of_its_own(
        monkeypatch, platform_name, locked, jobs, slots):
    import ab

    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr(ab.measurement, "performance_cores", lambda: 6)
    assert ab.job_slots(None, jobs, locked) == slots


@pytest.mark.parametrize("sysctls, cores", [
    ({"hw.perflevel0.physicalcpu": "8", "hw.physicalcpu": "12"}, 8),
    ({"hw.physicalcpu": "6"}, 6),
], ids=["two-kinds-of-core", "one-kind"])
def test_the_performance_cores_of_a_mac(monkeypatch, sysctls, cores):
    def sysctl(command, **options):
        value = sysctls.get(command[-1])
        return subprocess.CompletedProcess(
            command, 0 if value else 1, f"{value}\n" if value else "")

    monkeypatch.setattr(measurement.subprocess, "run", sysctl)
    assert measurement.performance_cores() == cores


@pytest.mark.parametrize("platform, host, threads, asked, cores, kind", [
    ("linux", {"cores": 2}, "4", 4, 2, "physical"),
    # Every count of the list is run, so the largest one decides.
    ("linux", {"cores": 2}, "1,4,2", 4, 2, "physical"),
    # SMT siblings are not cores.
    ("linux", {"cores": 2, "siblings": 2}, "4", 4, 2, "physical"),
    # Two cores of four, with both siblings of each.
    ("linux", {"cores": 4, "siblings": 2, "available": (0, 4, 1, 5)},
     "4", 4, 2, "physical"),
    ("darwin", {"cores": 3}, "1,4", 4, 3, "performance"),
], ids=["linux", "any-count", "smt", "affinity", "mac"])
def test_a_timed_run_with_too_few_cores_starts_no_worker(
        monkeypatch, tmp_path, capsys, platform, host, threads, asked, cores,
        kind):
    monkeypatch.setattr(sys, "platform", platform)
    log = []
    with pytest.raises(SystemExit) as excinfo:
        drive(monkeypatch, tmp_path, ["--threads", threads],
              side=fake_side(lambda directory: {}, log), **host)
    assert excinfo.value.code == 2
    assert (f"a timed run needs one {kind} core per thread. --threads asks "
            f"for {asked} threads. {kind.capitalize()} cores available to "
            f"this process: {cores}. Use --threads {cores} or lower."
            in capsys.readouterr().err)
    assert log == []


@pytest.mark.parametrize("platform, host, argv", [
    ("linux", {"cores": 4}, ["--threads", "1,4"]),
    ("darwin", {"cores": 4}, ["--threads", "1,4"]),
    # A count needs no free core.
    ("linux", {"cores": 2}, ["--threads", "4", "--instructions"]),
    ("darwin", {"cores": 2}, ["--threads", "4", "--instructions"]),
], ids=["linux-exact", "mac-exact", "linux-counted", "mac-counted"])
def test_a_run_that_has_the_cores_it_needs_goes_on(
        monkeypatch, tmp_path, platform, host, argv):
    monkeypatch.setattr(sys, "platform", platform)
    payload = drive(monkeypatch, tmp_path, argv, **host)
    assert payload["results"][-1]["threads"] == 4


def no_sysctl(command, **options):
    raise FileNotFoundError(command[0])


def failed_sysctl(command, **options):
    return subprocess.CompletedProcess(command, 1, "")


@pytest.mark.parametrize("platform, sysctl", [
    ("linux", None), ("darwin", failed_sysctl), ("darwin", no_sysctl),
], ids=["linux", "mac-no-answer", "mac-no-sysctl"])
@pytest.mark.parametrize("threads, refused", [("4", False), ("5", True)])
def test_a_host_of_unknown_topology_counts_its_cpus_as_cores(
        monkeypatch, tmp_path, platform, sysctl, threads, refused):
    monkeypatch.setattr(sys, "platform", platform)
    if sysctl:
        monkeypatch.setattr(measurement.subprocess, "run", sysctl)
    expected = (pytest.raises(SystemExit) if refused
                else contextlib.nullcontext())
    with expected:
        drive(monkeypatch, tmp_path, ["--threads", threads], cores=2,
              siblings=2, known=False)


@pytest.mark.parametrize("threads, locks", [("4", 0), ("2", 1)])
def test_too_few_cores_end_the_run_before_the_core_lock(
        monkeypatch, threads, locks):
    import ab
    import corelock

    class Locked(Exception):
        pass

    taken = []

    def core_lock(**options):
        taken.append(options)
        raise Locked

    fake_host(monkeypatch, cores=2)
    monkeypatch.setattr(corelock, "CoreLock", core_lock)
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--threads", threads])
    with pytest.raises(Locked if locks else SystemExit):
        runpy.run_path(str(ab.HERE / "ab.py"), run_name="__main__")
    assert len(taken) == locks


def row_of(side):
    return side.nthreads, side.form


@pytest.mark.parametrize("argv, at_once", [
    (["--instructions", "--jobs", "2"], True),
    ([], False),
], ids=["counted", "wall"])
def test_only_single_threaded_counted_rows_run_at_once(
        monkeypatch, tmp_path, argv, at_once):
    # Both single-threaded rows have to be inside a burst to pass.
    together = threading.Barrier(2, timeout=10)
    open_rows = []
    bursts = []

    def on_burst(side):
        if at_once and side.nthreads == 1:
            together.wait()
        bursts.append((row_of(side), set(open_rows)))

    class Side(fake_side(lambda directory: {"instructions": 1},
                         on_burst=on_burst)):
        def __init__(self, args, nthreads, form, directory, warmup):
            super().__init__(args, nthreads, form, directory, warmup)
            open_rows.append(row_of(self))

        def close(self):
            open_rows.remove(row_of(self))

    drive(monkeypatch, tmp_path,
          ["--threads", "4,1", "--forms", "literal-str,group-str", *argv],
          side=Side)
    alone = [(row, seen) for row, seen in bursts
             if not (at_once and row[0] == 1)]
    assert all(seen == {row} for row, seen in alone)
    if at_once:
        # The threaded rows come after all the others.
        threads = [row[0] for row, _ in bursts]
        assert threads == sorted(threads)


def test_rows_that_run_at_once_are_held_to_different_cores(
        monkeypatch, tmp_path):
    import ab

    monkeypatch.setattr(sys, "platform", "linux")
    held = threading.local()
    monkeypatch.setattr(ab.measurement, "pin_current",
                        lambda cpu: setattr(held, "cpu", cpu))
    together = threading.Barrier(2, timeout=10)
    cores = {}

    def on_burst(side):
        together.wait()
        cores.setdefault(side.form, set()).add(held.cpu)

    drive(monkeypatch, tmp_path,
          ["--instructions", "--forms", "literal-str,group-str"],
          side=fake_side(lambda directory: {"instructions": 1},
                         on_burst=on_burst),
          locked=(2, 4))
    assert sorted(map(sorted, cores.values())) == [[2], [4]]


def test_rows_keep_matrix_order_and_print_as_they_finish(
        monkeypatch, tmp_path, capsys):
    import ab

    second_done = threading.Event()
    row_line = ab.row_line

    def announce(row):
        if row["input"] == "group-str":
            second_done.set()
        return row_line(row)

    def on_burst(side):
        if side.form == "literal-str":
            assert second_done.wait(timeout=10)

    monkeypatch.setattr(ab, "row_line", announce)
    payload = drive(
        monkeypatch, tmp_path,
        ["--instructions", "--jobs", "2", "--forms", "literal-str,group-str"],
        side=fake_side(lambda directory: {"instructions": 1},
                       on_burst=on_burst))
    assert [row["input"] for row in payload["results"]] == [
        "literal-str", "group-str"]
    out = capsys.readouterr().out
    assert out.index("group-str") < out.index("literal-str")


@pytest.mark.parametrize("how", ["a-row-fails", "ctrl-c"])
def test_a_run_of_rows_at_once_ends_with_every_worker_closed(
        monkeypatch, tmp_path, how):
    together = threading.Barrier(2, timeout=10)
    seen = set()
    log = []

    def on_burst(side):
        if side.form in seen:
            return
        seen.add(side.form)
        first = together.wait() == 0
        if how == "a-row-fails" and side.form == "group-str":
            raise RuntimeError("this row broke")
        if how == "ctrl-c" and first:
            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)

    expected = (pytest.raises(RuntimeError, match="this row broke")
                if how == "a-row-fails"
                else pytest.raises(KeyboardInterrupt))
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with expected:
            drive(monkeypatch, tmp_path,
                  ["--instructions", "--jobs", "2", "--samples", "5000",
                   "--forms", "literal-str,group-str"],
                  side=fake_side(lambda directory: {"instructions": 1}, log,
                                 on_burst))
    finally:
        signal.signal(signal.SIGINT, previous)
    started = {entry[1] for entry in log if entry[0] == "start"}
    assert started == {entry[1] for entry in log if entry[0] == "close"}
    # The row left running did not go on to its 5000 pairs.
    assert sum(entry[0] == "burst" for entry in log) < 2 * 5000


# `perf stat` as far as the driver uses it: it runs its command as a child,
# counts from the start or, under `--delay=-1`, while its control FIFO has it
# enabled, acknowledges each command and says so on standard error as `perf`
# does, and writes the count when the child ends. The "instructions" it counts
# are the bytes the child adds to $FAKE_PERF_WORK, or 1234 where that is not
# set; $FAKE_PERF_VALUE is reported instead where it is set.
FAKE_PERF = """\
import os, select, subprocess, sys, time

args = sys.argv[1:]
assert args.pop(0) == "stat"
counting, ctl = True, None
while args[0].startswith("-"):
    option = args.pop(0)
    if option in ("-e", "-o"):
        value = args.pop(0)
        if option == "-o":
            out = value
    elif option == "--delay=-1":
        counting = False
    elif option.startswith("--control=fifo:"):
        # As `perf` opens them: an open at the other end never blocks.
        ctl, ack = [os.open(path, os.O_RDWR | os.O_NONBLOCK)
                    for path in option.partition(":")[2].split(",")]

work = os.environ.get("FAKE_PERF_WORK")
done = lambda: os.path.getsize(work) if work else 0
total, since = 0, done() if counting else None
counted = counting
say = lambda text: print(text, file=sys.stderr, flush=True)
if not counting:
    say("Events disabled")
child = subprocess.Popen(args)
while child.poll() is None:
    if ctl is None:
        time.sleep(0.01)
    elif select.select([ctl], [], [], 0.01)[0]:
        for command in os.read(ctl, 64).split():
            if command == b"enable":
                since, counted = done(), True
                say("Events enabled")
            else:
                assert command == b"disable", command
                total, since = total + done() - since, None
                say("Events disabled")
            os.write(ack, b"ack\\n\\0")
if since is not None:
    total += done() - since
with open(out, "w") as report:
    value = (total if work else 1234) if counted else "<not counted>"
    value = os.environ.get("FAKE_PERF_VALUE", value)
    report.write(f"{value},,instructions,,\\n")
sys.exit(child.returncode)
"""


def install_perf(monkeypatch, tmp_path, script):
    """Put a `perf` with the shell `script` first on PATH, on a Linux host."""
    perf = tmp_path / "perf"
    perf.write_text(f"#!/bin/sh\n{script}\n")
    perf.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(sys, "platform", "linux")


def fake_perf(monkeypatch, tmp_path):
    """The Linux path, with `FAKE_PERF` for `perf`."""
    stand_in = tmp_path / "fake_perf.py"
    stand_in.write_text(FAKE_PERF)
    install_perf(monkeypatch, tmp_path,
                 f'exec "{sys.executable}" "{stand_in}" "$@"')


# A `worker.py` that answers as far as it is told to and then no more. It
# holds a lock on its marker for as long as it lives, and leaves a second file
# if nothing ended it within 20 s. The `fails` form exits once the others are
# all stuck.
STUCK_WORKER = """\
import fcntl, json, os, pathlib, signal, sys, time

here = pathlib.Path(os.environ["STUCK_DIR"])
stuck = lambda: len(list(here.glob("*.stuck")))
if sys.argv[3] == "fails":
    while stuck() < int(os.environ["STUCK_COUNT"]):
        time.sleep(0.01)
    sys.exit("this row broke")
at = os.environ["STUCK_AT"]
if at != "loading":
    print(json.dumps({"ready": True, "extension": {}}), flush=True)
    stays = False
    for line in sys.stdin:
        if json.loads(line)["cmd"] == "calibrate":
            print(json.dumps({"iterations": 1}), flush=True)
            stays = at == "calibrated"
        elif at == "burst":
            break
        else:  # "exit": it answers, and stays once its input ends
            stays = True
            print(json.dumps(
                {"instructions": 1, "calls": 1, "check": None}), flush=True)
    else:
        if not stays:
            sys.exit()  # the input of an idle worker ended
marker = open(here / f"{os.getpid()}.new", "w")
fcntl.flock(marker, fcntl.LOCK_EX)
os.rename(marker.name, here / f"{os.getpid()}.stuck")
if "STUCK_INTERRUPTS" in os.environ and stuck() >= int(
        os.environ["STUCK_COUNT"]):
    try:
        (here / "interrupted").touch(exist_ok=False)
    except FileExistsError:
        pass
    else:
        os.kill(int(os.environ["STUCK_INTERRUPTS"]), signal.SIGINT)
time.sleep(20)
(here / f"{os.getpid()}.survived").touch()
"""


@pytest.mark.parametrize("how, at, threads, platform", [
    ("a-row-fails", "loading", "1", "linux"),
    ("a-row-fails", "burst", "1", "linux"),
    ("ctrl-c", "loading", "1", "linux"),
    ("ctrl-c", "burst", "1", "linux"),
    ("ctrl-c", "burst", "1", "darwin"),
    # Rows that run alone, which two threads do.
    ("ctrl-c", "burst", "2", "linux"),
    # Interrupted while the first side of a pair closes, so the second one
    # is still open.
    ("ctrl-c", "exit", "2", "darwin"),
    # Interrupted while a worker that calibrated closes.
    ("ctrl-c", "calibrated", "2", "darwin"),
])
def test_a_run_that_ends_early_does_not_wait_for_a_stuck_worker(
        monkeypatch, tmp_path, how, at, threads, platform):
    import ab

    stand_in = tmp_path / "stuck_worker.py"
    stand_in.write_text(STUCK_WORKER)
    monkeypatch.setattr(ab, "WORKER", stand_in)
    # An interrupt must not sit the timeout out: the terminal's signal does
    # not reach a worker behind a wrapper, so the driver has to end it.
    monkeypatch.setattr(ab, "CLOSE_TIMEOUT_S",
                        0.2 if how == "a-row-fails" else 60)
    if platform == "linux":
        fake_perf(monkeypatch, tmp_path)
    else:
        monkeypatch.setattr(sys, "platform", platform)
    forms = ("hangs" if threads == "2"
             else "hangs,fails" if how == "a-row-fails" else "hangs,hangs")
    # A row is stuck in both its workers while they load, or else in one.
    count = forms.split(",").count("hangs") * (2 if at == "loading" else 1)
    monkeypatch.setenv("STUCK_DIR", str(tmp_path))
    monkeypatch.setenv("STUCK_AT", at)
    monkeypatch.setenv("STUCK_COUNT", str(count))
    if how == "ctrl-c":
        monkeypatch.setenv("STUCK_INTERRUPTS", str(os.getpid()))
        expected = pytest.raises(KeyboardInterrupt)
    else:
        expected = pytest.raises(SystemExit, match="exited with status 1")

    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with expected:
            drive(monkeypatch, tmp_path,
                  ["--python", sys.executable, "--instructions", "--jobs", "2",
                   "--threads", threads, "--forms", forms],
                  side=ab.Side)
    finally:
        signal.signal(signal.SIGINT, previous)

    markers = list(tmp_path.glob("*.stuck"))
    for marker in markers:
        with open(marker) as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # returns once the worker is gone
    assert not list(tmp_path.glob("*.survived"))
    assert len(markers) == count


# A `worker.py` that notes its burst and, some time after its input ends, its
# exit.
ENDING_WORKER = """\
import json, os, sys, time


def note(what):
    with open(os.environ["EVENTS"], "a") as events:
        events.write(f"{what} {os.getpid()}\\n")


print(json.dumps({"ready": True, "extension": {}}), flush=True)
for line in sys.stdin:
    if json.loads(line)["cmd"] == "calibrate":
        print(json.dumps({"iterations": None}), flush=True)
        continue
    note("burst")
    print(json.dumps({"wall_s": 1.0, "calls": None, "check": None,
                      "rejected": None, "instructions": 1}), flush=True)
time.sleep(0.2)
note("exit")
"""


@pytest.mark.parametrize("platform, argv", [
    ("darwin", []),
    ("darwin", ["--instructions"]),
    ("linux", []),
    ("linux", ["--instructions"]),
], ids=["timed-mac", "counted-mac", "timed", "under-perf"])
def test_a_side_has_ended_before_the_other_one_bursts(
        monkeypatch, tmp_path, platform, argv):
    """A corpus worker holds GBs, and an exit must not run beside a timed
    burst."""
    import ab
    import telegram

    monkeypatch.setattr(telegram, "load_posts", lambda limit=None: [])
    stand_in = tmp_path / "ending_worker.py"
    stand_in.write_text(ENDING_WORKER)
    monkeypatch.setattr(ab, "WORKER", stand_in)
    events = tmp_path / "events"
    monkeypatch.setenv("EVENTS", str(events))
    if platform == "linux":
        fake_perf(monkeypatch, tmp_path)
        # The stand-in worker does not enable the counting.
        monkeypatch.setenv("FAKE_PERF_VALUE", "1")
    else:
        monkeypatch.setattr(sys, "platform", platform)
    drive(monkeypatch, tmp_path,
          ["--python", sys.executable, "--bench", "telegram", "--forms", "str",
           "--samples", "1", "--max-samples", "1", *argv], side=ab.Side)
    noted = [line.split() for line in events.read_text().splitlines()]
    assert [what for what, _ in noted] == ["burst", "exit"] * 2
    first, second = noted[0][1], noted[2][1]
    assert [pid for _, pid in noted] == [first, first, second, second]


def test_a_worker_that_starts_as_the_run_stops_is_ended_too(monkeypatch):
    import ab

    sides = ab.OpenSides()
    stopping = threading.Thread(target=sides.stop)

    class Starting:
        killed = False

        def __init__(self):
            stopping.start()  # the stop arrives while this one starts

        def kill(self):
            self.killed = True

    monkeypatch.setattr(ab, "Side", Starting)
    side = sides.open()
    stopping.join(timeout=10)
    assert side.killed
    with pytest.raises(SystemExit, match="stopped"):
        sides.open()


def test_the_order_of_a_rows_pairs_depends_on_the_seed_alone(
        monkeypatch, tmp_path):
    def orders(seed, jobs):
        ran = {}

        def on_burst(side):
            ran.setdefault(side.form, []).append(side.directory)

        drive(monkeypatch, tmp_path,
              ["--instructions", "--samples", "20", "--seed", seed,
               "--jobs", jobs, "--forms", "literal-str,group-str"],
              side=fake_side(lambda directory: {"instructions": 1},
                             on_burst=on_burst))
        return ran

    assert orders("7", "1") == orders("7", "2")
    assert orders("7", "1") != orders("8", "1")


@pytest.mark.parametrize("bench, module, builder", [
    ("telegram", "telegram", "load_posts"),
    ("homepage", "frontend_html", "resolve_corpus"),
])
def test_a_corpus_cache_is_built_before_any_worker_starts(
        monkeypatch, tmp_path, bench, module, builder):
    log = []
    monkeypatch.setattr(importlib.import_module(module), builder,
                        lambda **options: log.append(("cache",)))
    drive(monkeypatch, tmp_path, ["--bench", bench, "--forms", "str"],
          side=fake_side(lambda directory: {}, log))
    assert log[0] == ("cache",) and log.count(("cache",)) == 1


# --- the parsed telegram cache ----------------------------------------

POSTS = ["hi @someuser", "", "привет @other", "lone \ud800 and \udfff",
         "\U0001f600 pair", "line\nbreak\x00"]


def write_source(path, posts):
    path.write_text("".join(json.dumps({"text": post}) + "\n"
                            for post in posts))


def encoded(posts):
    return [post.encode("utf-8", "surrogatepass") for post in posts]


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    """A source of `POSTS` with its parsed cache in the same directory."""
    path = tmp_path / "posts.jsonl"
    write_source(path, POSTS)
    monkeypatch.setenv("RUREX_TG_DATA", str(path))
    monkeypatch.setenv("RUREX_TG_CACHE", str(tmp_path / "cache"))
    return path


@pytest.mark.parametrize("limit", [None, 1, 4, 100])
def test_the_cache_gives_back_the_posts_without_a_second_parse(
        monkeypatch, corpus, limit):
    import telegram

    assert telegram.load_posts(limit) == encoded(POSTS)[:limit]

    def parsed_again(*args, **options):
        raise AssertionError("the source was read again")

    monkeypatch.setattr(telegram, "load_texts", parsed_again)
    monkeypatch.setattr(telegram, "resolve_data", parsed_again)
    assert telegram.load_posts(limit) == encoded(POSTS)[:limit]


@pytest.mark.parametrize("form, expected", [
    ("str", POSTS), ("bytes", encoded(POSTS)),
])
def test_a_telegram_workload_works_on_the_posts_of_the_source(
        monkeypatch, corpus, form, expected):
    import telegram

    monkeypatch.delenv("RUREX_TG_LIMIT", raising=False)
    for _ in range(2):  # building the cache, then reading it
        assert telegram.workload(form).prepare(0, 1, None) == expected


def only_cache(corpus):
    (cache,) = (corpus.parent / "cache").iterdir()
    return cache


class ModuleProxy:
    """A module-like view with selected attributes replaced."""

    def __init__(self, base, **changes):
        self.base = base
        self.changes = changes

    def __getattr__(self, name):
        if name in self.changes:
            return self.changes[name]
        return getattr(self.base, name)


class CacheFile:
    """A cache file proxy that can fail or truncate its reads."""

    def __init__(self, inner, fail=None, post_start=None):
        self.inner = inner
        self.fail = fail
        self.post_start = post_start

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.inner.close()

    def fileno(self):
        return self.inner.fileno()

    def read(self, n=-1):
        if self.fail == "header":
            raise OSError("cannot read the cache header")
        if (self.post_start is not None
                and self.inner.tell() >= self.post_start):
            if self.fail == "post":
                raise OSError("cannot read a post")
            if self.fail == "short":
                data = self.inner.read(n)
                return data[:-1] if data else data
        return self.inner.read(n)


def through_cache_file(monkeypatch, telegram, cache, make, active=None):
    """Route opens of the cache for reading through `make(file)`."""
    real_open = open
    active = active or (lambda: True)

    def wrapped(path, mode="r", *args, **kwargs):
        f = real_open(path, mode, *args, **kwargs)
        if active() and pathlib.Path(path) == cache and "r" in mode:
            return make(f)
        return f

    monkeypatch.setattr(telegram, "open", wrapped, raising=False)


def longer_source(corpus, monkeypatch):
    write_source(corpus, [*POSTS, "one more"])
    return [*POSTS, "one more"]


def newer_source_of_the_same_size(corpus, monkeypatch):
    posts = ["ho @someuser", *POSTS[1:]]
    before = corpus.stat()
    write_source(corpus, posts)
    os.utime(corpus, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
    assert corpus.stat().st_size == before.st_size
    return posts


def another_format(corpus, monkeypatch):
    import telegram

    monkeypatch.setattr(telegram, "POSTS_MAGIC", b"RUREXTG9")
    return POSTS


def damaged(change):
    def apply(corpus, monkeypatch):
        cache = only_cache(corpus)
        cache.write_bytes(change(cache.read_bytes()))
        return POSTS

    return apply


def first_length_off_by(delta):
    def change(data):
        import telegram

        at = telegram.POSTS_HEADER.size
        length = int.from_bytes(data[at:at + 4], sys.byteorder) + delta
        return data[:at] + length.to_bytes(4, sys.byteorder) + data[at + 4:]

    return damaged(change)


@pytest.mark.parametrize("change", [
    longer_source,
    newer_source_of_the_same_size,
    another_format,
    damaged(lambda data: data[:-1]),
    damaged(lambda data: data[:10]),
    damaged(lambda data: b""),
    damaged(lambda data: data + b"x"),
    first_length_off_by(-1),
    first_length_off_by(1),
], ids=["longer-source", "newer-source", "format", "truncated", "half-header",
        "empty", "trailing", "lengths-short", "lengths-long"])
def test_a_cache_that_is_stale_or_not_whole_is_built_again(
        monkeypatch, corpus, change):
    import telegram

    telegram.load_posts()
    posts = change(corpus, monkeypatch)
    assert telegram.load_posts() == encoded(posts)
    # And what was built is current.
    monkeypatch.setattr(telegram, "load_texts", None)
    assert telegram.load_posts() == encoded(posts)


def test_a_cache_that_cannot_be_opened_is_ignored(monkeypatch, corpus):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    key = telegram.source_key(corpus)

    def fail(*args, **kwargs):
        raise PermissionError("cache is not readable")

    monkeypatch.setattr(telegram, "open", fail, raising=False)
    assert telegram.read_posts(cache, key, None) is None


def test_a_cache_with_a_header_read_error_is_ignored(monkeypatch, corpus):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    key = telegram.source_key(corpus)
    through_cache_file(
        monkeypatch, telegram, cache,
        lambda f: CacheFile(f, fail="header"))
    assert telegram.read_posts(cache, key, None) is None


def test_a_cache_with_a_fstat_error_is_ignored(monkeypatch, corpus):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    key = telegram.source_key(corpus)

    def fail(fd):
        raise OSError("fstat failed")

    real_fstat = os.fstat
    monkeypatch.setattr(telegram, "os", ModuleProxy(telegram.os, fstat=fail))
    assert os.fstat is real_fstat
    assert telegram.read_posts(cache, key, None) is None


def test_a_cache_with_a_truncated_length_table_is_ignored(
        monkeypatch, corpus):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    key = telegram.source_key(corpus)

    class TruncatedArray(telegram.array.array):
        def fromfile(self, f, n):
            raise EOFError("cache ended in the length table")

    monkeypatch.setattr(telegram, "array",
                        ModuleProxy(telegram.array, array=TruncatedArray))
    assert telegram.read_posts(cache, key, None) is None


@pytest.mark.parametrize("fail", ["post", "short"])
def test_a_cache_with_a_bad_post_read_is_ignored(
        monkeypatch, corpus, fail):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    key = telegram.source_key(corpus)
    post_start = telegram.POSTS_HEADER.size + 4 * len(POSTS)
    through_cache_file(
        monkeypatch, telegram, cache,
        lambda f: CacheFile(f, fail=fail, post_start=post_start))
    assert telegram.read_posts(cache, key, 1) is None


@pytest.mark.parametrize("failure", ["oserror", "eof", "short"])
def test_a_cache_with_a_read_error_is_built_again(
        monkeypatch, corpus, failure):
    import telegram

    telegram.load_posts()
    cache = only_cache(corpus)
    real_load = telegram.load_texts
    parsed = []

    def counting_load(*args, **kwargs):
        parsed.append(1)
        return real_load(*args, **kwargs)

    monkeypatch.setattr(telegram, "load_texts", counting_load)
    broken = [True]
    if failure == "oserror":
        real_fstat = telegram.os.fstat

        def fstat(fd):
            if broken[0]:
                raise OSError("cache read failed")
            return real_fstat(fd)

        monkeypatch.setattr(telegram, "os",
                            ModuleProxy(telegram.os, fstat=fstat))
    elif failure == "eof":
        real_array = telegram.array.array

        class MaybeTruncated(real_array):
            def fromfile(self, f, n):
                if broken[0]:
                    raise EOFError("cache ended in the length table")
                return super().fromfile(f, n)

        monkeypatch.setattr(telegram, "array",
                            ModuleProxy(telegram.array, array=MaybeTruncated))
    else:
        post_start = telegram.POSTS_HEADER.size + 4 * len(POSTS)
        through_cache_file(
            monkeypatch, telegram, cache,
            lambda f: CacheFile(f, fail="short", post_start=post_start),
            active=lambda: broken[0])
    assert telegram.load_posts() == encoded(POSTS)
    assert parsed == [1]
    broken[0] = False

    def fail(*args, **kwargs):
        raise AssertionError("cache was not rebuilt")

    monkeypatch.setattr(telegram, "load_texts", fail)
    assert telegram.load_posts() == encoded(POSTS)


def test_two_sources_do_not_share_a_cache(monkeypatch, corpus):
    import telegram

    other = corpus.with_name("other.jsonl")
    write_source(other, ["another corpus"])
    assert telegram.load_posts() == encoded(POSTS)
    monkeypatch.setenv("RUREX_TG_DATA", str(other))
    assert telegram.load_posts() == encoded(["another corpus"])
    assert len(list((corpus.parent / "cache").iterdir())) == 2


def test_a_write_that_fails_leaves_no_cache(tmp_path):
    import telegram

    with pytest.raises(TypeError):
        telegram.write_posts(tmp_path / "posts.bin", b"k" * 32,
                             [b"whole", "not bytes"])
    assert list(tmp_path.iterdir()) == []


# --- the worker process -----------------------------------------------

@pytest.fixture
def tiny_corpus(tmp_path, monkeypatch):
    """A two-post Telegram corpus, so that a corpus burst costs nothing."""
    path = tmp_path / "posts.jsonl"
    path.write_text('{"text": "hi @someuser"}\n{"text": "привет @other"}\n')
    monkeypatch.setenv("RUREX_TG_DATA", str(path))
    monkeypatch.setenv("RUREX_TG_CACHE", str(tmp_path / "cache"))


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
@pytest.mark.parametrize("bench, form, calls, check_kind", [
    ("synthetic", "literal-str", 1, "str"),
    ("synthetic", "rotating-32", 32, "many"),
    ("telegram", "str", None, "results"),
], ids=["one-call", "rotation", "corpus"])
def test_a_worker_serves_bursts_until_its_input_ends(
        tiny_corpus, monkeypatch, bench, form, calls, check_kind):
    import ab

    # One thread's share of a loaded test run must not read as a stolen core.
    monkeypatch.setenv("RUREX_MIN_EFFICIENCY", "0")
    on_darwin = sys.platform == "darwin"
    expects_counter = on_darwin and not macos_is_virtual_machine()
    worker = ab.Worker(sys.executable, bench, 2, form, "", warmup=0)
    try:
        ready = worker.wait_ready()
        assert ready["ready"] is True
        assert ready["extension"]["sha256"]
        counted = worker.request(cmd="calibrate", target_s=0.001)
        if calls is None:
            assert counted == {"iterations": None}
        else:
            assert counted["iterations"] >= 1
        replies = [
            worker.request(cmd="burst", iterations=3, warmup_s=0,
                           check=check)
            for check in (True, True, False)
        ]
    finally:
        worker.close()
    assert worker.process.returncode == 0
    for reply in replies:
        assert reply["wall_s"] > 0
        assert reply["rejected"] is None
        # Two threads, three iterations each.
        assert reply["calls"] == (None if calls is None else 2 * 3 * calls)
        if not on_darwin:
            assert reply["instructions"] is None
        elif expects_counter:
            assert reply["instructions"] > 0
        else:
            assert reply["instructions"] is None or reply["instructions"] > 0
    assert replies[0]["check"]["kind"] == check_kind
    assert replies[0]["check"] == replies[1]["check"]
    # Only a burst that is asked for its check makes one.
    assert replies[2]["check"] is None


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
def test_a_worker_that_cannot_build_its_form_ends_the_run():
    import ab

    worker = ab.Worker(
        sys.executable, "synthetic", 1, "no-such-form", "", warmup=0)
    try:
        with pytest.raises(SystemExit, match="worker exited"):
            worker.wait_ready()
    finally:
        worker.close()


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
def test_an_interrupt_in_the_middle_of_a_burst_ends_the_worker(monkeypatch):
    """Ctrl-C reaches the worker while its main thread waits for the
    measuring threads. A worker that stays leaves the driver waiting for it
    with the core lock held."""
    import ab

    monkeypatch.setenv("RUREX_MIN_EFFICIENCY", "0")
    # A shell that runs the tests in the background ignores SIGINT, and a
    # child inherits that; a handled signal is reset to the default.
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        worker = ab.Worker(
            sys.executable, "synthetic", 2, "literal-str", "", warmup=0)
    finally:
        signal.signal(signal.SIGINT, previous)
    try:
        worker.wait_ready()
        count = worker.request(cmd="calibrate", target_s=0.05)["iterations"]
        # A burst of about three seconds, interrupted well inside it.
        worker.process.stdin.write(json.dumps(
            {"cmd": "burst", "iterations": 60 * count, "warmup_s": 0,
             "check": False}) + "\n")
        worker.process.stdin.flush()
        time.sleep(0.5)
        worker.process.send_signal(signal.SIGINT)
        assert worker.process.wait(timeout=20) != 0
    finally:
        worker.process.kill()
        worker.close()


@pytest.mark.skipif(not hasattr(os, "sched_setaffinity")
                    or hasattr(rurex, "_counters"),
                    reason="needs thread affinity and a plain build")
def test_a_worker_pins_to_the_core_its_starting_thread_is_held_to():
    """What gives rows that run at once a core each."""
    import concurrent.futures

    import ab

    cpu = max(os.sched_getaffinity(0))

    def ready():
        assert measurement.pin_current(cpu)
        worker = ab.Worker(
            sys.executable, "synthetic", 1, "literal-str", "", warmup=0)
        try:
            return worker.wait_ready()
        finally:
            worker.close()

    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        assert pool.submit(ready).result()["affinity_cpus"] == [cpu]


def test_closing_a_worker_that_does_not_end_kills_it(monkeypatch):
    import ab

    monkeypatch.setattr(ab, "CLOSE_TIMEOUT_S", 0.2, raising=False)
    # A stand-in that never reads its input, in place of a stuck worker behind
    # a wrapper such as `perf`: the child speaks up if it outlives the close.
    worker = ab.Worker(
        sys.executable, "synthetic", 1, "literal-str", "", warmup=0,
        wrapper=("sh", "-c", "(sleep 3; echo survived) & wait"))
    with os.fdopen(os.dup(worker.process.stdout.fileno())) as output:
        worker.close()
        assert output.read() == ""
    assert worker.process.returncode == -signal.SIGKILL


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
def test_off_macos_a_counted_worker_runs_under_perf(
        monkeypatch, tmp_path):
    """The count is read after the worker ends, so a normal close must leave
    `perf` alive to write it."""
    import argparse

    import ab

    fake_perf(monkeypatch, tmp_path)
    monkeypatch.setenv("RUREX_MIN_EFFICIENCY", "0")
    args = argparse.Namespace(python=sys.executable, bench="synthetic",
                              instructions=True)
    side = ab.Side(args, 1, "literal-str", "", 0)
    try:
        assert side.wait_ready()["extension"]["sha256"]
        reply = side.burst(2, 0, True)
    finally:
        side.close()
    assert (reply["instructions"], reply["calls"]) == (1234, 2)
    assert side.worker.process.returncode == 0


@pytest.mark.parametrize("bad", ["missing", "malformed"])
def test_a_burst_without_a_readable_count_aborts(
        monkeypatch, tmp_path, bad):
    import argparse

    import ab

    fake_perf(monkeypatch, tmp_path)
    if bad == "malformed":
        monkeypatch.setenv("FAKE_PERF_VALUE", "<not counted>")
    stand_in = tmp_path / "speaking_worker.py"
    stand_in.write_text(SPEAKING_WORKER)
    monkeypatch.setattr(ab, "WORKER", stand_in)
    args = argparse.Namespace(python=sys.executable, bench="synthetic",
                              instructions=True)
    side = ab.Side(args, 1, "literal-str", "", 0)
    try:
        side.wait_ready()
        if bad == "missing":
            side.counts = tmp_path / "absent.csv"
        with pytest.raises(SystemExit,
                           match="cannot read the instruction count"):
            side.burst(1, 0, False)
    finally:
        side.close()
    assert side.perf is None


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
def test_closing_a_side_cleans_up_without_its_captured_stderr(
        monkeypatch, tmp_path):
    import argparse

    import ab

    fake_perf(monkeypatch, tmp_path)
    args = argparse.Namespace(python=sys.executable, bench="synthetic",
                              instructions=True)
    side = ab.Side(args, 1, "literal-str", "", 0)
    path = pathlib.Path(side.perf.name)
    try:
        assert side.wait_ready()["ready"] is True
        side.said.unlink()
        side.close()
    finally:
        side.close()
    assert side.perf is None and not path.exists()


@pytest.mark.skipif(hasattr(rurex, "_counters"),
                    reason="a worker refuses to time the counting build")
def test_closing_a_side_cleans_up_when_worker_close_fails(
        monkeypatch, tmp_path):
    import argparse

    import ab

    fake_perf(monkeypatch, tmp_path)
    args = argparse.Namespace(python=sys.executable, bench="synthetic",
                              instructions=True)
    side = ab.Side(args, 1, "literal-str", "", 0)
    path = pathlib.Path(side.perf.name)
    original = side.worker.close

    def close():
        original()
        raise RuntimeError("close broke")

    try:
        monkeypatch.setattr(side.worker, "close", close)
        with pytest.raises(RuntimeError, match="close broke"):
            side.close()
    finally:
        assert side.perf is None and not path.exists()


def test_a_side_that_cannot_start_leaves_no_temp_directory(
        monkeypatch):
    import argparse

    import ab

    monkeypatch.setattr(sys, "platform", "linux")
    seen = []
    real = ab.perf_stat

    def record(directory):
        seen.append(pathlib.Path(directory))
        return real(directory)

    class Broken:
        def __init__(self, *args, **options):
            raise RuntimeError("worker failed")

    monkeypatch.setattr(ab, "perf_stat", record)
    monkeypatch.setattr(ab, "Worker", Broken)
    args = argparse.Namespace(python=sys.executable, bench="synthetic",
                              instructions=True)
    with pytest.raises(RuntimeError, match="worker failed"):
        ab.Side(args, 1, "literal-str", "", 0)
    assert len(seen) == 1 and not seen[0].exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS struct")
def test_the_instruction_field_sits_where_the_sdk_puts_it():
    """`<sys/resource.h>`: after the 16-byte UUID `ri_instructions` is the
    30th of the 35 64-bit counters of `rusage_info_v4`. One further is
    `ri_cycles`, which also grows with the work."""
    layout = measurement._RusageInfoV4
    assert layout.ri_instructions.offset == 16 + 29 * 8
    assert layout.ri_user_time.offset == 16
    assert layout.ri_system_time.offset == 16 + 8
    assert layout.ri_runnable_time.offset == 16 + 34 * 8
    assert ctypes.sizeof(layout) == 16 + 35 * 8


def _macos_sysctl_value(key):
    """A macOS sysctl value, or None when the probe cannot be read."""
    try:
        result = subprocess.run(
            ["sysctl", "-n", key], capture_output=True, text=True,
            timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def macos_is_virtual_machine():
    """Whether this macOS host is a virtual machine.

    `kern.hv_vmm_present` is 1 under a hypervisor; some Apple
    Virtualization guests instead expose a `Virtual*` `hw.model`. A failed
    or unknown probe counts as bare hardware, so the counter tests stay
    strict there rather than skipping."""
    if sys.platform != "darwin":
        return False
    if _macos_sysctl_value("kern.hv_vmm_present") == "1":
        return True
    model = _macos_sysctl_value("hw.model")
    return model is not None and model.startswith("Virtual")


def _fake_sysctl(monkeypatch, answers):
    calls = []

    def run(argv, **options):
        calls.append((argv, options))
        answer = answers.get(argv[-1])
        if isinstance(answer, BaseException):
            raise answer
        if answer is None:
            return subprocess.CompletedProcess(argv, 1, "", "unknown oid")
        return subprocess.CompletedProcess(argv, 0, answer, "")

    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize("platform, answers, expected, queried", [
    ("darwin", {"kern.hv_vmm_present": "1\n"}, True,
     ["kern.hv_vmm_present"]),
    ("darwin", {"kern.hv_vmm_present": "0\n",
                "hw.model": "VirtualMac2,1\n"}, True,
     ["kern.hv_vmm_present", "hw.model"]),
    ("darwin", {"kern.hv_vmm_present": "0\n",
                "hw.model": "MacBookPro18,3\n"}, False,
     ["kern.hv_vmm_present", "hw.model"]),
    ("darwin", {"kern.hv_vmm_present": "\n", "hw.model": "\n"}, False,
     ["kern.hv_vmm_present", "hw.model"]),
    ("darwin", {"kern.hv_vmm_present":
                subprocess.TimeoutExpired(["sysctl"], 10),
                "hw.model": "VirtualMac2,1\n"}, True,
     ["kern.hv_vmm_present", "hw.model"]),
    ("darwin", {"kern.hv_vmm_present": FileNotFoundError("sysctl"),
                "hw.model": None}, False,
     ["kern.hv_vmm_present", "hw.model"]),
    ("linux", {}, False, []),
], ids=["hypervisor-flag", "model-fallback", "hardware-model",
        "empty-output", "probe-timeout", "missing-sysctl",
        "other-platform"])
def test_macos_virtual_machine_probe(
        monkeypatch, platform, answers, expected, queried):
    monkeypatch.setattr(sys, "platform", platform)
    calls = _fake_sysctl(monkeypatch, answers)
    assert macos_is_virtual_machine() is expected
    assert [argv for argv, _ in calls] == [
        ["sysctl", "-n", key] for key in queried]
    for _, options in calls:
        assert options["capture_output"] is True
        assert options["text"] is True
        assert options["timeout"] == 10


def test_a_zero_instruction_count_is_unavailable(monkeypatch):
    class Info:
        ri_instructions = 0

    monkeypatch.setattr(measurement, "_rusage", lambda: Info())
    assert measurement.instructions_retired() is None

    class Counted:
        ri_instructions = 123

    monkeypatch.setattr(measurement, "_rusage", lambda: Counted())
    assert measurement.instructions_retired() == 123


def test_a_macos_host_without_the_counter_is_refused(monkeypatch):
    import ab

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(measurement, "instructions_retired", lambda: None)
    reason = ab.perf_required()
    assert "--instructions" in reason and "reports none" in reason


def test_a_macos_counter_error_is_refused(monkeypatch):
    import ab

    def fail():
        raise OSError("proc_pid_rusage failed")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(measurement, "instructions_retired", fail)
    reason = ab.perf_required()
    assert "--instructions" in reason
    assert "proc_pid_rusage failed" in reason


def test_a_macos_host_with_a_counter_is_accepted(monkeypatch):
    import ab

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(measurement, "instructions_retired", lambda: 123)
    assert ab.perf_required() is None


def test_a_gate_drops_an_instruction_count_when_one_reading_is_missing(
        monkeypatch):
    import worker

    readings = iter([100, None])
    monkeypatch.setattr(measurement, "instructions_retired",
                        lambda: next(readings))
    monkeypatch.setattr(measurement, "process_times_s", lambda: None)
    gates = worker.Gates(0)
    gates.follow()
    assert gates.instructions is None


def test_a_burst_without_an_instruction_count_is_refused():
    import ab

    with pytest.raises(SystemExit, match="no instruction count"):
        ab.instruction_count({"instructions": None, "calls": 1})


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS counter")
def test_the_instruction_counter_grows_with_the_work():
    before = measurement.instructions_retired()
    if before is None:
        assert macos_is_virtual_machine(), (
            "a macOS host that is not a virtual machine reported no "
            "retired instructions")
        pytest.skip("this virtual machine reports no retired instructions")
    assert before > 0
    for _ in range(100_000):
        pass
    after = measurement.instructions_retired()
    assert after is not None
    assert after - before > 100_000


# --- what a burst counts, scores and checks ----------------------------

@pytest.fixture
def unpinned(monkeypatch):
    """`worker.Bursts` in this process: no pinning, which would outlast the
    test, and no refusal of the counting build."""
    monkeypatch.setattr(measurement, "pick_physical_cpus",
                        lambda n: ([0] * n, True))
    monkeypatch.setattr(measurement, "pin_process", lambda cpus: False)
    monkeypatch.setattr(measurement, "pin_current", lambda cpu: False)
    monkeypatch.setenv(measurement.WARMUP_ENV, "0")
    monkeypatch.delenv("RUREX_MIN_EFFICIENCY", raising=False)
    monkeypatch.delenv("RUREX_MAX_LOAD", raising=False)


PAGES = [b'<a href="one">', b"<img src='two'>"]


def bench_workload(monkeypatch, bench, form):
    """The real workload of one row, the corpus benches over two documents
    (`tiny_corpus` for telegram)."""
    import frontend_html
    import worker

    monkeypatch.setattr(frontend_html, "resolve_corpus", lambda: None)
    monkeypatch.setattr(frontend_html, "load_docs", lambda form, limit: PAGES)
    return importlib.import_module(worker.MODULES[bench]).workload(form)


def gil_burst(monkeypatch, cpu, thread_lost=None, process_lost=None):
    """One burst on a GIL build, a thread per entry of `cpu`, on fake clocks:
    every wall is one second, and `cpu` and `thread_lost` give each thread's
    CPU time and wait for a core. `process_lost` is that wait for all of
    them together. None is a wait the host does not report."""
    import worker

    own = threading.local()
    monkeypatch.setattr(measurement, "gil_enabled", lambda: True)
    monkeypatch.setattr(time, "perf_counter",
                        lambda: getattr(own, "wall", 0.0))
    monkeypatch.setattr(time, "thread_time", lambda: getattr(own, "cpu", 0.0))
    monkeypatch.setattr(
        measurement, "thread_run_delay_s",
        lambda: None if thread_lost is None else getattr(own, "lost", 0.0))
    # CPU time and run-or-ready time, before the burst and after it.
    times = iter([None, None] if process_lost is None else
                 [(0.0, 0.0), (sum(cpu), sum(cpu) + process_lost)])
    monkeypatch.setattr(measurement, "process_times_s", lambda: next(times))

    def run(index, iterations):
        own.wall, own.cpu = 1.0, cpu[index]
        if thread_lost is not None:
            own.lost = thread_lost[index]

    workload = worker.Workload(
        prepare=lambda index, nthreads, iterations: index, run=run,
        calls=None, check=None)
    return worker.Bursts(len(cpu)).run(workload, 1)


@pytest.mark.parametrize("cpu, thread_lost, process_lost, score", [
    # Three threads on their cores, the fourth ready but without one.
    ([1, 1, 1, 0.1], [0, 0, 0, 0.9], None, 0.1),
    ([1, 1, 1, 0.1], None, 0.9, 3.1 / 4.0),
    # The same CPU times where the fourth waited for the GIL, not a core.
    ([1, 1, 1, 0.1], [0, 0, 0, 0], None, 1.0),
    ([1, 1, 1, 0.1], None, 0.0, 1.0),
    ([0.53] * 4, [0] * 4, None, 1.0),
    ([0.53] * 4, None, 0.0, 1.0),
    # One thread alone loses 30%, 7.5% of the whole.
    ([1, 1, 1, 0.7], [0, 0, 0, 0.3], None, 0.7),
    # No core lost, and too little CPU for even one thread at a time.
    ([0.4, 0.4], [0, 0], None, 0.8),
    ([0.4, 0.4], None, 0.0, 0.8),
    # A wait beyond the wall, which takes in the clock reads around it.
    ([0.1, 1], [1.5, 0], None, 0.0),
    # No wait known: the lowest thread once the sum shows them in parallel.
    ([1, 1, 1, 0.1], None, None, 0.1),
    ([0.53] * 4, None, None, 0.53),
    ([0.4, 0.55], None, None, 0.95),
], ids=[
    "no-core", "no-core-process", "gil-wait", "gil-wait-process",
    "all-wait-for-gil", "all-wait-for-gil-process", "one-thread-loses",
    "idle", "idle-process", "wait-over-wall", "unknown-no-core",
    "unknown-gil-wait", "unknown-one-at-a-time",
])
def test_a_gil_burst_is_scored_by_the_time_its_threads_had_no_core(
        monkeypatch, unpinned, cpu, thread_lost, process_lost, score):
    reply = gil_burst(monkeypatch, cpu, thread_lost, process_lost)
    assert reply["efficiency"] == pytest.approx(score)
    assert (reply["rejected"] is None) == (score >= 0.9), reply


@pytest.mark.parametrize("text, delay", [
    ("3000000000 2500000000 7\n", 2.5),
    ("3000000000 0 7\n", 0.0),
    ("0 0 0\n", None),  # a kernel without scheduler statistics
    (None, None),
], ids=["waited", "never-waited", "all-zero", "absent"])
def test_the_run_delay_of_a_thread_comes_from_schedstat(
        monkeypatch, tmp_path, text, delay):
    path = tmp_path / "schedstat"
    if text is not None:
        path.write_text(text)
    monkeypatch.setattr(measurement, "SCHEDSTAT", str(path))
    assert measurement.thread_run_delay_s() == delay


@pytest.mark.skipif(sys.platform != "linux", reason="Linux counter")
def test_the_run_delay_of_this_thread_is_a_number_or_unknown():
    delay = measurement.thread_run_delay_s()
    assert delay is None or delay >= 0


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS counter")
def test_the_process_times_grow_with_the_work():
    cpu, runnable = measurement.process_times_s()
    clock = time.process_time()
    while time.process_time() - clock < 0.05:
        pass
    used = time.process_time() - clock
    cpu_after, runnable_after = measurement.process_times_s()
    # In seconds: the counters are in mach time units, 24 MHz on Apple chips.
    assert used / 2 < cpu_after - cpu < used * 2
    assert runnable_after - runnable > used / 2


@pytest.mark.parametrize("bench, form", [
    ("synthetic", "literal-str"),
    ("small_call", "search-ascii"),
    ("small_call", "lexer-200k"),
    ("telegram", "str"),
    ("homepage", "str"),
])
def test_a_thread_without_a_core_is_rejected_on_a_free_threaded_build(
        monkeypatch, unpinned, tiny_corpus, bench, form):
    """Fails too when the CPU clock behind the efficiency is process-wide:
    the thread that sleeps would report what the other one used."""
    import worker

    monkeypatch.setattr(measurement, "gil_enabled", lambda: False)
    workload = bench_workload(monkeypatch, bench, form)
    turns = itertools.count()

    def run(state, iterations):
        if next(turns):
            end = time.perf_counter() + 0.2
            while time.perf_counter() < end:
                pass
        else:
            time.sleep(0.2)

    reply = worker.Bursts(2).run(workload._replace(run=run), 1)
    assert (reply["rejected"] or "").startswith("efficiency"), reply


def test_threads_that_wait_for_the_gil_part_of_the_time_are_not_rejected(
        monkeypatch, unpinned, tiny_corpus):
    """Under the GIL, one thread on a core throughout and one for half the
    time: parallel work enough, and no stolen core."""
    import worker

    monkeypatch.setattr(measurement, "gil_enabled", lambda: True)
    used = threading.local()
    monkeypatch.setattr(time, "thread_time", lambda: getattr(used, "cpu", 0.0))
    # Neither thread ever waits for a core.
    monkeypatch.setattr(measurement, "thread_run_delay_s", lambda: 0.0)
    monkeypatch.setattr(measurement, "process_times_s", lambda: (0.0, 0.0))
    workload = bench_workload(monkeypatch, "telegram", "str")
    turns = itertools.count()

    def run(state, iterations):
        share = 1.0 if next(turns) else 0.5
        start = time.perf_counter()
        time.sleep(0.05)
        used.cpu = share * (time.perf_counter() - start)

    reply = worker.Bursts(2).run(workload._replace(run=run), 1)
    # Per thread the lower share, one half, would be rejected.
    assert reply["rejected"] is None, reply


@pytest.mark.parametrize("row", ["lexer-200k", "lexer-ascii-200k"])
def test_a_lexer_burst_only_lexes_inside_the_counted_window(
        monkeypatch, unpinned, row):
    import small_call
    import worker

    events = []  # keeps the strings alive, so that no address is reused
    monkeypatch.setattr(measurement, "instructions_retired",
                        lambda: events.append("counter") or 0)
    monkeypatch.setattr(measurement, "forget_last_cold_read",
                        lambda: events.append("forget"))
    monkeypatch.setattr(small_call, "lex",
                        lambda match, text: events.append(text) or 11)
    worker.Bursts(1).run(small_call.workload(row), 3)
    opened, closed = [i for i, e in enumerate(events) if e == "counter"]
    inside = events[opened + 1:closed]
    assert [len(text) for text in inside] == [small_call.LEXER_CHARS] * 3
    assert len({id(text) for text in inside}) == 3
    assert events[:opened] == ["forget"]


def test_a_lexer_row_holds_a_bounded_number_of_strings(monkeypatch, unpinned):
    import small_call
    import worker

    monkeypatch.setattr(small_call, "LEXER_MAX_STRINGS", 3)
    workload = small_call.workload("lexer-ascii-200k")
    bursts = worker.Bursts(1)
    # A target that three strings cannot reach.
    assert bursts.calibrate(workload, 1e9) == 3
    with pytest.raises(SystemExit, match="at most 3"):
        bursts.run(workload, 4)


def in_process_side(module, candidate_rx):
    """An `ab.Side` whose bursts run in this process, the candidate's with
    the engine that `candidate_rx(engine, form)` gives."""
    import worker

    class InProcess:
        def __init__(self, args, nthreads, form, directory, warmup):
            with pytest.MonkeyPatch.context() as patch:
                if directory == "b":
                    patch.setattr(module, "make_rx", candidate_rx)
                self.workload = module.workload(form)
            self.bursts = worker.Bursts(nthreads)

        def wait_ready(self):
            return {"extension": {}}

        def calibrate(self, target_s):
            return self.bursts.calibrate(self.workload, target_s)

        def burst(self, *args):
            return self.bursts.run(self.workload, *args)

        def kill(self):
            pass

        def close(self):
            pass

    return InProcess


def engine(pattern):
    return lambda engine, form: rurex.compile(
        pattern if form == "str" else pattern.encode())


def drive_corpus(monkeypatch, tmp_path, bench, form, candidate_rx):
    """Two threads, so that each of the two documents is in another's part."""
    import frontend_html
    import telegram

    module = telegram if bench == "telegram" else frontend_html
    monkeypatch.setattr(frontend_html, "resolve_corpus", lambda: None)
    monkeypatch.setattr(frontend_html, "load_docs", lambda form, limit: PAGES)
    monkeypatch.setenv("RUREX_MIN_EFFICIENCY", "0")
    return drive(monkeypatch, tmp_path,
                 ["--bench", bench, "--forms", form, "--threads", "2",
                  "--samples", "2", "--max-samples", "2", "--warmup", "0"],
                 side=in_process_side(module, candidate_rx))


@pytest.mark.parametrize("candidate", [
    # No match anywhere, and no match in the second thread's part alone.
    r"[^\s\S]", r"@some[a-z]+",
], ids=["empty", "wrong-in-the-second-part"])
@pytest.mark.parametrize("form", ["str", "bytes"])
@pytest.mark.parametrize("op", ["findall", "split", "sub", "subn"])
def test_a_telegram_candidate_with_other_results_aborts_the_run(
        monkeypatch, tmp_path, unpinned, tiny_corpus, op, form, candidate):
    monkeypatch.setenv("RUREX_TG_OP", op)
    with pytest.raises(SystemExit, match="checksum mismatch"):
        drive_corpus(monkeypatch, tmp_path, "telegram", form,
                     engine(candidate))


@pytest.mark.parametrize("candidate", [
    r"[^\s\S]", r"""(?i)\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""",
], ids=["empty", "wrong-in-the-second-part"])
@pytest.mark.parametrize("form", ["str", "bytes"])
def test_a_homepage_candidate_with_other_results_aborts_the_run(
        monkeypatch, tmp_path, unpinned, form, candidate):
    with pytest.raises(SystemExit, match="checksum mismatch"):
        drive_corpus(monkeypatch, tmp_path, "homepage", form,
                     engine(candidate))


@pytest.mark.parametrize("bench", ["telegram", "homepage"])
def test_a_corpus_row_records_the_check_both_sides_agreed_on(
        monkeypatch, tmp_path, unpinned, tiny_corpus, bench):
    import frontend_html
    import telegram

    module = telegram if bench == "telegram" else frontend_html
    payload = drive_corpus(monkeypatch, tmp_path, bench, "str", module.make_rx)
    row = payload["results"][0]
    assert row["check"]["kind"] == "results"
    assert row["check_compared"] is True


@pytest.mark.parametrize("bench, asked_of_later_pairs", [
    ("telegram", False), ("synthetic", True),
])
def test_a_rejected_first_pair_does_not_lose_the_check(
        monkeypatch, tmp_path, bench, asked_of_later_pairs):
    """A corpus check is a full pass, so the first pair that counts carries
    it alone; the other benches check every burst."""
    import telegram

    monkeypatch.setattr(telegram, "load_posts", lambda limit=None: [])
    asked = []

    class Side(fake_side(lambda directory: {})):
        def burst(self, iterations, warmup_s, check):
            asked.append(check)
            reply = super().burst(iterations, warmup_s, check)
            reply["rejected"] = "load" if len(asked) == 1 else None
            reply["check"] = {"kind": "count", "n": 1} if check else None
            return reply

    payload = drive(monkeypatch, tmp_path,
                    ["--bench", bench, "--forms", "str", "--samples", "3",
                     "--max-samples", "3"], side=Side)
    # The rejected pair, the first that counts, and two more.
    assert asked == [True] * 4 + [asked_of_later_pairs] * 4
    row = payload["results"][0]
    assert (row["check"], row["check_compared"]) == (
        {"kind": "count", "n": 1}, True)


# A `worker.py` that notes each piece of work in the file the stand-in `perf`
# counts, inside and outside the burst.
NOTING_WORKER = """\
import os, sys
sys.path.insert(0, os.environ["BENCHMARKS"])
import measurement, synthetic, worker

measurement.pick_physical_cpus = lambda n: ([0] * n, True)
measurement.pin_process = lambda cpus: False


def note(units):
    with open(os.environ["FAKE_PERF_WORK"], "ab") as work:
        work.write(b"x" * units)


def workload(form):
    note(100_000)  # start-up and corpus load
    return synthetic.workload(form)._replace(
        prepare=lambda *args: note(10_000),
        run=lambda state, iterations: note(iterations),
        check=lambda state: note(1_000))


worker.MODULES["synthetic"] = "__main__"
worker.main()
"""


def test_perf_counts_the_burst_and_nothing_before_or_after_it(
        monkeypatch, tmp_path):
    import ab

    fake_perf(monkeypatch, tmp_path)
    work = tmp_path / "work"
    work.touch()
    stand_in = tmp_path / "noting_worker.py"
    stand_in.write_text(NOTING_WORKER)
    monkeypatch.setattr(ab, "WORKER", stand_in)
    monkeypatch.setenv("FAKE_PERF_WORK", str(work))
    monkeypatch.setenv("BENCHMARKS", str(ab.HERE))
    payload = drive(monkeypatch, tmp_path,
                    ["--python", sys.executable, "--instructions",
                     "--iterations", "7", "--samples", "1",
                     "--max-samples", "1"], side=ab.Side)
    row = payload["results"][0]
    # One call per iteration: seven units of work over seven calls.
    assert row["baseline_instructions"] == [1.0]
    assert row["candidate_instructions"] == [1.0]
    # The work outside the burst was done, by both workers.
    assert work.stat().st_size >= 2 * 111_007


def test_a_perf_with_the_control_option_is_accepted(monkeypatch, tmp_path):
    import ab

    fake_perf(monkeypatch, tmp_path)
    assert ab.perf_required() is None


def test_a_perf_without_the_control_option_is_refused(monkeypatch, tmp_path):
    import ab

    install_perf(monkeypatch, tmp_path,
                 'echo "  Error: unknown option: control" >&2; exit 129')
    reason = ab.perf_required()
    assert "perf 5.10" in reason and "unknown option" in reason


@pytest.mark.parametrize("value", ["<not supported>", "<not counted>"])
def test_a_perf_that_cannot_count_the_event_is_refused(
        monkeypatch, tmp_path, value):
    import ab

    fake_perf(monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_PERF_VALUE", value)
    reason = ab.perf_required()
    assert value in reason and "Events" not in reason


def test_a_perf_that_does_not_finish_is_refused(monkeypatch, tmp_path):
    import ab

    install_perf(monkeypatch, tmp_path, "exec sleep 30")
    monkeypatch.setattr(ab, "PERF_PROBE_TIMEOUT_S", 0.2)
    assert "did not finish within 0.2 s" in ab.perf_required()


def test_a_perf_with_no_count_file_is_refused(monkeypatch, tmp_path):
    import ab

    install_perf(monkeypatch, tmp_path,
                 'echo "Events disabled" >&2; exit 0')
    reason = ab.perf_required()
    assert "perf 5.10" in reason and "perf.csv" in reason
    assert "Events" not in reason


def test_a_perf_that_cannot_be_started_is_refused(monkeypatch):
    import ab

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(ab.shutil, "which", lambda name: "/missing/perf")

    def fail(*args, **options):
        raise OSError("perf vanished")

    monkeypatch.setattr(ab.subprocess, "run", fail)
    reason = ab.perf_required()
    assert "perf vanished" in reason and "perf 5.10" in reason


def test_a_perf_with_undecodable_stderr_is_refused(monkeypatch, tmp_path):
    import ab

    install_perf(monkeypatch, tmp_path, "printf '\\377' >&2; exit 2")
    reason = ab.perf_required()
    assert "perf 5.10" in reason


@pytest.mark.parametrize("text, kept", [
    ("Events enabled\nEvents disabled\r\nworker says\n", "worker says\n"),
    ("\x1b[31mEvents enabled\x1b[0m\n[  1.234] Events disabled\n"
     "worker says\n", "worker says\n"),
    ("worker\nEvents enabled", "worker\n"),
    ("[1.0] Events enabled extra\nworker says Events enabled\n",
     "[1.0] Events enabled extra\nworker says Events enabled\n"),
], ids=["lf-crlf", "ansi-and-timestamp", "no-final-newline", "near-miss"])
def test_only_bare_or_prefixed_perf_notices_are_removed(text, kept):
    import ab

    assert ab.without_perf_notices(text) == kept


# A `worker.py` that writes to standard error, and the `fails` form of which
# exits before it is ready.
SPEAKING_WORKER = """\
import json, os, sys

print("the worker says this", file=sys.stderr, flush=True)
if sys.argv[3] == "fails":
    sys.exit("this row broke")
ctl, ack = os.environ["RUREX_PERF_CONTROL"].split(os.pathsep)
print(json.dumps({"ready": True, "extension": {}}), flush=True)
for line in sys.stdin:
    for command in ("enable", "disable"):
        with open(ctl, "w") as control:
            control.write(command + "\\n")
        with open(ack) as answer:
            answer.readline()
    print(json.dumps({"calls": None, "check": None}), flush=True)
"""


@pytest.mark.parametrize("form, perf, said, ends", [
    ("speaks", None, ["the worker says this"], None),
    ("fails", None, ["the worker says this", "this row broke"],
     "exited with status 1"),
    ("speaks", 'echo "Error: no permission" >&2; exit 255',
     ["Error: no permission"], "exited with status 255"),
], ids=["a-run", "a-worker-that-fails", "a-perf-that-fails"])
def test_only_the_notices_of_perf_are_kept_from_standard_error(
        monkeypatch, tmp_path, capfd, form, perf, said, ends):
    import ab

    stand_in = tmp_path / "speaking_worker.py"
    stand_in.write_text(SPEAKING_WORKER)
    monkeypatch.setattr(ab, "WORKER", stand_in)
    if perf is None:
        fake_perf(monkeypatch, tmp_path)
    else:
        install_perf(monkeypatch, tmp_path, perf)
    expected = (pytest.raises(SystemExit, match=ends) if ends
                else contextlib.nullcontext())
    with expected:
        drive(monkeypatch, tmp_path,
              ["--python", sys.executable, "--instructions", "--iterations",
               "1", "--forms", form, "--samples", "1", "--max-samples", "1"],
              side=ab.Side)
    err = capfd.readouterr().err
    for text in said:
        assert text in err
    assert "Events " not in err


@pytest.mark.parametrize("perf, error, message", [
    ("never-opened", OSError, None),
    ("ended", SystemExit, "perf closed"),
    ("silent", SystemExit, "did not acknowledge"),
])
def test_a_worker_does_not_hang_on_a_perf_that_does_not_answer(
        monkeypatch, tmp_path, perf, error, message):
    import worker

    ctl, ack = tmp_path / "ctl", tmp_path / "ack"
    os.mkfifo(ctl)
    os.mkfifo(ack)
    held = [] if perf == "never-opened" else [ctl, ack]
    ends = [os.open(path, os.O_RDWR | os.O_NONBLOCK) for path in held]
    monkeypatch.setattr(worker, "PERF_ACK_TIMEOUT_S", 0.2)
    try:
        with pytest.raises(error, match=message):
            control = worker.PerfControl(str(ctl), str(ack))
            if perf == "ended":
                os.close(ends.pop())  # the acknowledgement's only writer
            control.send("enable")
    finally:
        for end in ends:
            os.close(end)


@pytest.mark.parametrize("argv, message", [
    (["--instructions", "--iterations", "0"], "--iterations must be at least"),
    (["--instructions", "--iterations", "-3"], "--iterations must be at least"),
    (["--iterations", "3"], "--iterations applies to --instructions only"),
    (["--instructions", "--iterations", "3", "--bench", "telegram"],
     "a corpus burst is one pass"),
    (["--instructions", "--iterations", "513", "--bench", "small_call", "--forms", "search-ascii,lexer-200k", "--threads", "1"],
     "--iterations is at most 512 for the lexer rows"),
], ids=["zero", "negative", "timed", "corpus", "lexer"])
def test_the_driver_refuses_an_iteration_count_it_cannot_use(
        monkeypatch, tmp_path, capsys, argv, message):
    import telegram

    monkeypatch.setattr(telegram, "load_posts", lambda limit=None: [])
    with pytest.raises(SystemExit) as excinfo:
        drive(monkeypatch, tmp_path, argv)
    assert excinfo.value.code == 2
    assert message in capsys.readouterr().err


def test_reading_the_posts_does_not_hold_them_twice(tmp_path):
    import telegram

    posts = [bytes([65 + i % 26]) * 16_384 for i in range(512)]
    cache = tmp_path / "posts.bin"
    telegram.write_posts(cache, b"k" * 32, posts)
    tracemalloc.start()
    try:
        read = telegram.read_posts(cache, b"k" * 32, None)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert read == posts
    assert peak < 1.5 * sum(map(len, posts))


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
    monkeypatch.setattr(ab, "Side", fake_side(
        lambda directory: {"check": {"kind": "str"}}))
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
    fake_host(monkeypatch)  # the default run has a row of four threads
    floors_path = tmp_path / "floors.json"
    write_floors(floors_path, [])
    monkeypatch.setattr(sys, "argv", [
        "ab.py", "--bench", "synthetic", "--forms", "literal-str",
        "--samples", "1", "--baseline", "a", "--candidate", "b",
        "--floors", str(floors_path), "--require-floor",
    ])
    import ab

    monkeypatch.setattr(ab, "Side", fake_side(
        lambda directory: {"check": {"kind": "str"}}))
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
