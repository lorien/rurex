"""A `str` subclass's `__del__` may call back into rurex.

rurex drops the last reference to such an object when a cache entry, the
per-thread last hit or `Scanner.match` is replaced. A release under a
lock deadlocks the reentrant call, and a release under a `RefCell` borrow
panics it. Each case runs in its own process, so a deadlock fails at the
timeout. The script asserts what the reentrant call answered: an
exception raised in `__del__` does not fail the process.
"""

import subprocess
import sys

import pytest

PRELUDE = """\
import threading
import warnings

import rurex

released = []


def record(probe):
    try:
        released.append(probe())
    except BaseException as exc:
        released.append(repr(exc))


class Pattern(str):
    def __del__(self):
        record(lambda: rurex.search("b+", "abbbc").span())


def span(pattern, text):
    return rurex.search(pattern, text).span()


def compile_twice(pattern, again):
    \"\"\"Search `pattern`, which must warn while it compiles. The warning
    hook runs `again`, which caches the same key, then moves the last hit
    elsewhere: the outer call then replaces the shared entry.\"\"\"
    entered = []

    def hook(*args, **kwargs):
        if not entered:
            entered.append(True)
            assert span(again(), "aaa") == (0, 3)
            assert span("other", "other") == (0, 5)

    warnings.simplefilter("always")
    warnings.showwarning = hook
    assert span(pattern, "aaa") == (0, 3)
    assert entered
"""

SCANNER_MATCH = """\
scanner = rurex.Scanner([("a", lambda s, token: token)])


class Text(str):
    def __del__(self):
        record(lambda: scanner.match.string)


assert scanner.scan(Text("a")) == (["a"], "")
assert released == []
assert scanner.scan("aa") == (["a", "a"], "")
assert released == ["aa"], released
"""

EVICTION = """\
assert span(Pattern("x"), "x") == (0, 1)
for i in range(511):
    rurex.search(f"p{i}", "")
assert released == []
assert span("y", "xy") == (1, 2)
assert released == [(1, 4)], released
"""

PURGE = """\
assert span(Pattern("x"), "x") == (0, 1)
assert span("y", "y") == (0, 1)
assert released == []
rurex.purge()
assert released == [(1, 4)], released
"""

# After `purge`, only this thread's last hit holds the pattern.
LAST_HIT_AFTER_SHARED_HIT = """\
assert span(Pattern("x"), "x") == (0, 1)
rurex.purge()
other = threading.Thread(target=rurex.search, args=("y", "y"))
other.start()
other.join()
assert released == []
assert span("y", "xy") == (1, 2)
assert released == [(1, 4)], released
"""

LAST_HIT_AFTER_COMPILE = """\
assert span(Pattern("x"), "x") == (0, 1)
rurex.purge()
assert released == []
assert span("y", "xy") == (1, 2)
assert released == [(1, 4)], released
"""

REPLACED_ENTRY = """\
outer = Pattern("a++")
compile_twice(outer, lambda: Pattern("a++"))
assert released == [(1, 4)], released
assert rurex.search(Pattern("a++"), "aaa").re.pattern is outer
"""

# The replaced key must stay once in the eviction order: the third new
# pattern over the limit then evicts the third oldest entry.
REPLACED_ENTRY_EVICTION_ORDER = """\
class Witness(str):
    def __del__(self):
        released.append("witness")


# Two entries: "a++" and "other".
compile_twice("a++", lambda: "a++")
rurex.search(Witness("w"), "")
for i in range(509):
    rurex.search(f"p{i}", "")
rurex.search("n1", "")
rurex.search("n2", "")
assert released == []
rurex.search("n3", "")
assert released == ["witness"], released
"""


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(SCANNER_MATCH, id="scanner-match"),
        pytest.param(EVICTION, id="eviction"),
        pytest.param(PURGE, id="purge"),
        pytest.param(LAST_HIT_AFTER_SHARED_HIT, id="last-hit-after-shared-hit"),
        pytest.param(LAST_HIT_AFTER_COMPILE, id="last-hit-after-compile"),
        pytest.param(REPLACED_ENTRY, id="replaced-entry"),
        pytest.param(REPLACED_ENTRY_EVICTION_ORDER, id="replaced-entry-eviction-order"),
    ],
)
def test_release_allows_reentry(body):
    script = PRELUDE + body + 'print("ok")\n'
    done = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.strip() == "ok"
