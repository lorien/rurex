PYTHON := .venv/bin/python
FREE_PYTHON := .venv-t/bin/python
VENV := $(CURDIR)/.venv
FREE_VENV := $(CURDIR)/.venv-t
MATURIN := $(PYTHON) -m maturin

venv:
	python3 -m venv .venv
	.venv/bin/python -m pip install --upgrade pip
	.venv/bin/python -m pip install maturin pytest matplotlib markdown py-spy 'tomli; python_version < "3.11"'

# `build` is the optimized build: the project is benchmark-driven, and a
# debug extension left installed silently makes every measurement wrong.
build: build-release

build-debug:
	VIRTUAL_ENV=$(VENV) $(MATURIN) develop

build-release:
	VIRTUAL_ENV=$(VENV) $(MATURIN) develop --release

# The test build: release plus the work counters the cost tests read
# (ADR-0028). Never benchmark or ship this build.
build-test:
	VIRTUAL_ENV=$(VENV) $(MATURIN) develop --release --features counters

# Optional: the free-threaded venv is used by the Telegram benchmark
# when it exists. Missing it is not an error.
build-free:
	@if [ -x $(FREE_PYTHON) ]; then \
		VIRTUAL_ENV=$(FREE_VENV) $(FREE_PYTHON) -m maturin develop --release; \
	else \
		echo "no $(FREE_PYTHON); skipping free-threaded build"; \
	fi

# Runs against whatever extension is installed; the counter tests skip
# unless it was built by `build-test`.
test:
	$(PYTHON) -m pytest tests/ -q

# The CPython harness installs a process-wide `re` shim; the parity
# suites below need the genuine stdlib `re` as their oracle. Two pytest
# invocations = two interpreters. Do not merge these lines.
test-conformance:
	$(PYTHON) -m pytest tests/cpython/vendored_test_re.py -q
	$(PYTHON) -m pytest \
		tests/rustregex/vendored_corpus_engine.py \
		tests/rustregex/vendored_corpus_parity.py \
		tests/divergences/vendored_divergences_live.py \
		tests/divergences/vendored_divergences_engine.py -q

# Final checks: the counter tests need the `build-test` extension, so a
# missing counter fails here instead of skipping. The plain release build
# goes back in last, and the suite runs once more against it, so the
# installed artifact stays benchmark-ready and the configuration users
# install is the one that was tested (issue #4).
test-all: build-test
	RUREX_REQUIRE_COUNTERS=1 $(PYTHON) -m pytest tests/ -q
	$(MAKE) test-conformance
	$(MAKE) build-release
	RUREX_REQUIRE_COUNTERS= $(PYTHON) -m pytest tests/ -q

fmt:
	cargo fmt --check

clippy:
	cargo clippy --all-targets -- -D warnings
	cargo clippy --all-targets --features counters -- -D warnings

rust-test:
	cargo test

# The documentation checks (spec/docs/conventions.md, spec/skills/doc_sync.md).
# `docs-check` runs the ones that need no report (wrap, links, ADRs, counts):
# stdlib only, so no venv, and it sits in `make check` right after `fmt`.
# `docs-report` adds the gate that needs the report to exist, so `work.md`
# runs it once the report is written, and CI runs it on the PR.
BASE ?= origin/main
docs-check:
	python3 tools/check_docs.py

docs-report:
	python3 tools/check_docs.py --base $(BASE)

check: fmt docs-check clippy rust-test test-all

# Publishing a number needs a layout floor: without one, a few percent of
# the row is build layout and nothing can tell a real delta from it (see
# benchmarks/floors.py and issue #10). The check runs first so a host that
# has never measured its floor stops the publication before it costs an
# hour.
bench: build-release
	@$(MAKE) build-free
	$(PYTHON) benchmarks/floors.py --require --bench suite
	$(PYTHON) benchmarks/run.py
	$(PYTHON) benchmarks/bench_tables.py
	$(PYTHON) benchmarks/make_charts.py

bench-telegram: build-release build-free
	$(PYTHON) benchmarks/floors.py --require --bench telegram
	$(PYTHON) benchmarks/telegram.py
	$(PYTHON) benchmarks/telegram_charts.py

bench-rebar:
	$(PYTHON) benchmarks/rebar_run.py

bench-html: build-release build-free
	$(PYTHON) benchmarks/floors.py --require --bench homepage
	$(PYTHON) benchmarks/frontend_html.py
	$(PYTHON) benchmarks/frontend_html_charts.py

# The two documents in docs/ about the UCS to UTF-8 problem. Typst is a
# standalone binary, not a build dependency of the extension; the built
# PDFs are committed, so this target is only needed after editing a .typ.
TYPST := typst

docs-pdf:
	@command -v $(TYPST) >/dev/null 2>&1 || { \
		echo "typst not found; install the static binary from"; \
		echo "https://github.com/typst/typst/releases (no Python/Cargo dependency)"; \
		exit 1; }
	$(TYPST) compile docs/ucs-explainer.typ docs/ucs-explainer.pdf
	$(TYPST) compile docs/ucs-slides.typ docs/ucs-slides.pdf

.PHONY: venv build build-debug build-release build-test build-free test \
	test-conformance test-all fmt clippy rust-test check bench \
	bench-telegram bench-html bench-rebar docs-pdf
