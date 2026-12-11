"""Root conftest: refuse to run with a replaced stdlib ``re``.

This runs at conftest import time, before pytest's collection hooks can
install the ``tests/cpython`` shim, so it is only a fast fail for a
shadowed interpreter (a plugin, a future shared bootstrap). The
authoritative checks live next to each oracle binding in
``tests/rustregex/parity.py`` and ``tests/divergences/red_live.py``,
because the shim is installed *after* this file has been imported.
"""

import os
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent))

from re_guard import require_stdlib_re  # noqa: E402

require_stdlib_re()


def require_test_hooks():
    """Import `rurex` and skip, or fail under `RUREX_REQUIRE_COUNTERS=1`,
    when the build has no test hooks (the `counters` feature, ADR-0028)."""
    import rurex

    if not hasattr(rurex, "_counters"):
        if os.environ.get("RUREX_REQUIRE_COUNTERS") == "1":
            pytest.fail("RUREX_REQUIRE_COUNTERS=1 but rurex was built without the `counters` feature")
        pytest.skip("rurex was built without the `counters` feature")
    return rurex


@pytest.fixture
def layout_off():
    """Run the test as if the PEP 393 layout detection had failed (ADR-0043).

    The hook belongs to the `counters` build, like `counted`.
    """
    rurex = require_test_hooks()
    rurex._layout_off(True)
    yield
    rurex._layout_off(False)


@pytest.fixture
def counted():
    """`counted(fn)` runs `fn` and returns the work counters it caused.

    The counters exist only in an extension built with the `counters`
    feature (ADR-0028). Without it the test skips, unless
    `RUREX_REQUIRE_COUNTERS=1` (CI and `make test-all` set it), where
    a build without them is a failure rather than a silent skip.
    """
    rurex = require_test_hooks()

    def run(fn):
        rurex._counters()
        fn()
        return rurex._counters()

    return run
