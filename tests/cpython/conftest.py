r"""Conformance harness: run CPython's vendored `test_re.py` against
rurex by shimming `re` -> rurex and `test.support` -> support_stub.

Every test that does not pass must be recorded in EXPECTED below with
a reason, so the suite stays an honest compatibility ledger: what runs
green is compatible, what does not is accounted for. Buckets:

  by-design   — rurex intentionally rejects/behaves differently
                (no backrefs/lookaround/atomic/possessive, `\Z`,
                octal escapes, Pattern(...) constructible; see
                spec/docs/api.md "Semantic differences" and ADRs).
  internals   — tests of CPython implementation internals (re._parser,
                _compiler, _cache, pickle reconstruction via re._compile).
  harness     — artifacts of running the file outside CPython's own
                test runner (subprocess/locale specifics).

Tests that fail only because the running interpreter's stdlib lacks
the probed behavior are skipped by version range in
INTERPRETER_VERSIONS below (ADR-0021).

Update EXPECTED when rurex closes a gap (remove the entry) or a new
failure appears (add the entry with its bucket).
"""

import sys
import types

import pytest

import rurex

# ------------------------------------------------------------------ shim

RE_PUBLIC = {k: v for k, v in vars(rurex).items() if not k.startswith("_")}


def _install_shims():
    re_mod = types.ModuleType("re")
    re_mod.__dict__.update(RE_PUBLIC)
    re_mod.__dict__.update(
        {
            "Pattern": rurex.Pattern,
            "Match": rurex.Match,
            "Scanner": rurex.Scanner,
            "_compile": rurex.compile,  # pickle reconstruction helper
            "__name__": "re",
        }
    )

    test_pkg = types.ModuleType("test")
    test_pkg.__path__ = []

    import support_stub

    support_mod = types.ModuleType("test.support")
    support_mod.__dict__.update(vars(support_stub))

    if sys.version_info < (3, 11):
        # `re._constants` (the module the vendored test imports
        # MAXGROUPS from) was `sre_constants` before 3.11. On 3.11+ the
        # stdlib `re` has already put it in sys.modules.
        import _sre

        constants = types.ModuleType("re._constants")
        constants.MAXGROUPS = _sre.MAXGROUPS
        sys.modules["re._constants"] = constants

    sys.modules["re"] = re_mod
    sys.modules["test"] = test_pkg
    sys.modules["test.support"] = support_mod
    test_pkg.support = support_mod

    # test.re_tests: the external data suite, vendored from the same
    # tag (contains `tests`, `benchmarks`, FAIL, SYNTAX_ERROR).
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "test.re_tests",
        __import__("pathlib").Path(__file__).with_name("vendored_re_tests.py"),
    )
    re_tests = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(re_tests)
    sys.modules["test.re_tests"] = re_tests
    test_pkg.re_tests = re_tests


def pytest_pycollect_makemodule(module_path, parent):
    # Install the shims only when the vendored suite is really being
    # collected (this hook runs after the test-file name filter), so a
    # plain `pytest` run never sees a patched `re`.
    if module_path.name == "vendored_test_re.py":
        _install_shims()
    return None



# ---------------------------------------------------------------- ledger

EXPECTED = {
    # Triage ledger, 2026-10-16: every non-passing test and its bucket.
    "DebugTests.test_atomic_group": "DEBUG flag unsupported (ADR-0004)",
    "DebugTests.test_debug_flag": "DEBUG flag unsupported (ADR-0004)",
    "DebugTests.test_possesive_repeat": "DEBUG flag unsupported (ADR-0004)",
    "DebugTests.test_possesive_repeat_one": "DEBUG flag unsupported (ADR-0004)",
    "ExternalTests.test_re_tests": "backreferences unsupported (ADR-0002)",
    "ImplementationTest.test_overlap_table": "tests CPython implementation internals (re._compiler, _parser, sre_*)",
    "ImplementationTest.test_repeat_minmax_overflow_maxrepeat": "engine compiled-size limit on huge bounded repeats (by-design)",
    "ImplementationTest.test_signedness": "tests CPython implementation internals (re._compiler, _parser, sre_*)",
    "PatternReprTests.test_bytes": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_flags_repr": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_inline_flags": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_locale": "LOCALE/L flag unsupported (ADR-0004)",
    "PatternReprTests.test_long_pattern": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_multiple_flags": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_quotes": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_single_flag": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_unicode_flag": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_unknown_flags": "repr is rurex.compile(...) by decision (ADR-0008)",
    "PatternReprTests.test_without_flags": "repr is rurex.compile(...) by decision (ADR-0008)",
    "ReTests.test_ASSERT_NOT_mark_bug": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_MIN_REPEAT_ONE_mark_bug": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_REPEAT_ONE_mark_bug": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_ascii_and_unicode_flag": "bytes pattern with a raw non-UTF-8 byte unsupported (pattern text must be UTF-8; by-design)",
    "ReTests.test_atomic_grouping": "atomic groups (?>...) unsupported (ADR-0002)",
    "ReTests.test_bigcharset": "error-message/position parity (follow-up task)",
    "ReTests.test_bug_16688": "backreferences unsupported (ADR-0002)",
    "ReTests.test_bug_2537": "empty loop iteration capture differs: engine does not re-enter a loop body on empty match (by-design)",
    "ReTests.test_bug_34294": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_bug_725149": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_character_set_errors": "error-message/position parity (follow-up task)",
    "ReTests.test_dollar_matches_twice": "`$` matches only at the end of the haystack: the engine has no `before a final newline` assertion and no lookaround, so `re`'s non-MULTILINE `$` (end, or before a terminating `\n`) cannot be expressed (api.md, 'Semantic differences')",
    "ReTests.test_error": "error-message/position parity (follow-up task)",
    "ReTests.test_fail": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_findall_atomic_grouping": "atomic groups (?>...) unsupported (ADR-0002)",
    "ReTests.test_findall_possessive_quantifiers": "possessive quantifiers unsupported: engine parses a*+ as stacked repetition (ADR-0002)",
    "ReTests.test_flags": "LOCALE/L flag unsupported (ADR-0004)",
    "ReTests.test_fullmatch_atomic_grouping": "atomic groups (?>...) unsupported (ADR-0002)",
    "ReTests.test_ignore_case": "backreferences unsupported (ADR-0002)",
    "ReTests.test_locale_flag": "LOCALE/L flag unsupported (ADR-0004)",
    "ReTests.test_look_behind_overflow": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_lookahead": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_lookbehind": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_match_repr": "backreferences unsupported (ADR-0002)",
    "ReTests.test_misc_errors": "error-message/position parity (follow-up task)",
    "ReTests.test_misuse_flags": "DeprecationWarning/FutureWarning expectations for re-specific deprecations (by-design)",
    "ReTests.test_named_unicode_escapes": "error-message/position parity (follow-up task)",
    "ReTests.test_nothing_to_repeat": "error-message/position parity (follow-up task)",
    "ReTests.test_other_escapes": "error-message/position parity (follow-up task)",
    "ReTests.test_possessive_quantifiers": "possessive quantifiers unsupported: engine parses a*+ as stacked repetition (ADR-0002)",
    "ReTests.test_possible_set_operations": "DeprecationWarning/FutureWarning expectations for re-specific deprecations (by-design)",
    "ReTests.test_qualified_re_split": "DeprecationWarning/FutureWarning expectations for re-specific deprecations (by-design)",
    "ReTests.test_qualified_re_sub": "DeprecationWarning/FutureWarning expectations for re-specific deprecations (by-design)",
    "ReTests.test_re_escape": "verbose mode ignores Unicode whitespace; re only ASCII (engine, by-design)",
    "ReTests.test_re_escape_bytes": "bytes pattern with a raw non-UTF-8 byte unsupported (pattern text must be UTF-8; by-design)",
    "ReTests.test_re_groupref": "backreferences unsupported (ADR-0002)",
    "ReTests.test_re_groupref_exists": "conditional groups (?(N)...) unsupported (ADR-0002)",
    "ReTests.test_re_groupref_exists_validation_bug": "conditional groups (?(N)...) unsupported (ADR-0002)",
    "ReTests.test_re_subn": "DeprecationWarning/FutureWarning expectations for re-specific deprecations (by-design)",
    "ReTests.test_regression_gh94675": "lookaround unsupported (engine has no backtracking; ADR-0002)",
    "ReTests.test_repeat_minmax": "error-message/position parity (follow-up task)",
    "ReTests.test_repeat_minmax_overflow": "engine compiled-size limit on huge bounded repeats (by-design)",
    "ReTests.test_scoped_flags": "error-message/position parity for malformed inline flags (follow-up task)",
    "ReTests.test_special_escapes": "`\\Z` unsupported, spelled `\\z` by the engine (by-design)",
    "ReTests.test_sre_byte_class_literals": "backreferences unsupported (ADR-0002)",
    "ReTests.test_sre_byte_literals": "backreferences unsupported (ADR-0002)",
    "ReTests.test_sre_character_class_literals": "backreferences unsupported (ADR-0002)",
    "ReTests.test_sre_character_literals": "backreferences unsupported (ADR-0002)",
    "ReTests.test_symbolic_refs": "error-message/position parity (follow-up task)",
    "ReTests.test_symbolic_refs_errors": "error-message/position parity (follow-up task)",
    "ReTests.test_word_boundaries": "LOCALE/L flag unsupported (ADR-0004)",
    "ReTests.test_zerowidth": "error-message/position parity (follow-up task)",
    "ExternalTests.test_re_benchmarks": "benchmarks data contains backreference patterns (ADR-0002)",

    "ReTests.test_basic_re_sub": "DeprecationWarning expectation for re-specific deprecation (by-design)",
    "ReTests.test_keep_buffer": "snapshot semantics: iteration over a bytes-like input copies once; re locks the buffer and raises BufferError on resize (by-design)",
    "ReTests.test_re_fullmatch": "lookaround unsupported (ADR-0002)",
    "ReTests.test_re_split": "lookaround separators unsupported (ADR-0002)",
    "ReTests.test_bug_3629": "conditional groups (?(name)) unsupported (ADR-0002)",
    "ReTests.test_bug_gh100061": "atomic groups (?>...) and lookaround unsupported (ADR-0002)",
    "ReTests.test_bug_gh91616": "atomic groups (?>...) and lookaround unsupported (ADR-0002)",
    "ReTests.test_symbolic_groups": "backreference (?P=name) unsupported (ADR-0002)",
    "ReTests.test_symbolic_groups_errors": "conditional groups (?(...)) unsupported (ADR-0002)",
    "ImplementationTest.test_immutable": "frozen pyclass raises AttributeError, not TypeError, on attribute set (by-design)",
}

# The vendored suite is CPython 3.13's own test file. A test that fails
# only because the running interpreter's stdlib lacks (or no longer has)
# the behavior it probes is skipped outside the versions that have it.
# rurex itself follows 3.13 semantics on every interpreter
# (spec/docs/api.md), so these tests probe the interpreter, not rurex.
# Keys as in EXPECTED; values are (first version, first version without
# it or None, reason); versions compare against sys.version_info[:3].
INTERPRETER_VERSIONS = {
    "ReTests.test_empty_array": (
        (3, 13),
        None,
        "array typecode 'w' (array.array('w')) was added in Python 3.13; "
        "the test loops over it. Other typecodes are covered by "
        "tests/test_buffers.py::test_empty_array_haystack",
    ),
    "ReTests.test_bug_40736": (
        (3, 11),
        None,
        "the TypeError names the argument's type (\"got 'int'\") only from "
        "Python 3.11; rurex words it like the running interpreter's `re` "
        "(tests/test_buffers.py::test_error_parity_unchanged compares them)",
    ),
    "ImplementationTest.test_deprecated_modules": (
        (3, 11),
        (3, 15),
        "sre_compile/sre_constants/sre_parse emit a DeprecationWarning "
        "only from Python 3.11 and are removed in 3.15 (stdlib "
        "behavior, not rurex's)",
    ),
    "ImplementationTest.test_sre_template_invalid_group_index": (
        (3, 12),
        None,
        "calls the stdlib's private _sre.template(), which exists only "
        "since Python 3.12; exercises CPython's _sre, not rurex",
    ),
    "ImplementationTest.test_dealloc": (
        (3, 11, 7),
        None,
        "calls the stdlib's private _sre.compile(), which raises "
        "OverflowError instead of TypeError before 3.11.7 and 3.12.1 "
        "(gh-110590; never fixed in 3.10). The gate is 3.11.7, so "
        "3.12.0 still fails; exercises CPython's _sre, not rurex",
    ),
}


def pytest_collection_modifyitems(config, items):
    for item in items:
        cls = getattr(item, "cls", None)
        key = f"{cls.__name__}.{item.name}" if cls else item.name
        if key in INTERPRETER_VERSIONS:
            first, until, reason = INTERPRETER_VERSIONS[key]
            if not first <= sys.version_info[:3] < (until or (99, 0)):
                item.add_marker(
                    pytest.mark.skip(reason=f"interpreter version: {reason}")
                )
        if key in EXPECTED:
            # skip (not xfail): unittest subTest failures inside a
            # method are reported independently and would bypass the
            # marker; the ledger is kept honest by review — closing a
            # gap means removing the entry so the test runs again.
            item.add_marker(pytest.mark.skip(reason=EXPECTED[key]))
