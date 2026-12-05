"""Helpers shared by the differential and cost-scaling test files."""

import ctypes
import time


def same_match(ours, theirs, context):
    """Assert two matches (or two misses) agree on span, regs and groups."""
    assert (ours is None) == (theirs is None), context
    if theirs is None:
        return
    assert ours.span() == theirs.span(), context
    assert tuple(ours.regs) == tuple(theirs.regs), context
    assert ours.groups() == theirs.groups(), context


def best(fn, number, repeat=5):
    """Best-of-`repeat` mean seconds per call of `fn` over `number` calls."""
    best_time = float("inf")
    for _ in range(repeat):
        start = time.perf_counter()
        for _ in range(number):
            fn()
        best_time = min(best_time, (time.perf_counter() - start) / number)
    return best_time


def warm_utf8_cache(text):
    """Fill CPython's UTF-8 cache so the haystack is borrowed, not transcoded."""
    ctypes.pythonapi.PyUnicode_AsUTF8.argtypes = [ctypes.py_object]
    ctypes.pythonapi.PyUnicode_AsUTF8.restype = ctypes.c_char_p
    ctypes.pythonapi.PyUnicode_AsUTF8(text)
    return text
