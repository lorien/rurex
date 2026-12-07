"""Helpers shared by the differential and work-counting test files."""

import pathlib
import sys

# The UTF-8 cache warmer is the benchmark harness's; there is exactly one
# implementation, because "is this haystack warm" must mean the same thing
# in a test and in a measured point.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "benchmarks"))

from suite import warm_utf8_cache  # noqa: E402,F401


def same_match(ours, theirs, context):
    """Assert two matches (or two misses) agree on span, regs and groups."""
    assert (ours is None) == (theirs is None), context
    if theirs is None:
        return
    assert ours.span() == theirs.span(), context
    assert tuple(ours.regs) == tuple(theirs.regs), context
    assert ours.groups() == theirs.groups(), context
