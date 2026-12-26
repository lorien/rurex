"""Synthetic single-call workloads for the paired A/B driver.

The corpus benchmarks (`telegram.py`, `frontend_html.py`) are
findall-shaped: one scan per document over a whole pile, `--op` only
reaches the Telegram corpus, and the published suite in `run.py` times
piles of operations rather than one call. This module measures the other
shape: **one regex call on one document**, timed per call, which is how
per-call costs (a `sub` with a literal template, a group-reference
template, a zero-width pattern, a result string that has to be restored
from a lone surrogate) actually show up.

    python benchmarks/ab.py --bench synthetic --forms literal-str \
        --threads 1 --samples 8 --baseline A --candidate B

`ab.py` runs `workload(form)` in its workers; see `worker.py`.

Documents come from `suite.script_text`/`regime_text`, so every form
holds the same number of characters and the same number of marker
tokens, and a row difference is a difference in the operation or in the
storage kind, never in the input size.

Two properties the driver relies on:

- `check` — every burst reports a checksum of its result, so `ab.py` can
  abort when the two sides did different work (a build that skips work
  would otherwise read as a speedup).
- `rotating-32`, `bytes-like-match` and `split-str` time a rotation over
  many patterns, a `match(buf, pos)` call on a mutable buffer and one
  split of a large document: the shapes the engine-cache,
  buffer-borrowing and per-piece cache-handoff changes are measured on.

- `cold-ucs4` and `mapped-sub` hand every burst `COLD_STRINGS` new
  documents and time a rotation over them, so a call never reads the
  object the previous call read. CPython caches the UTF-8 form per `str`
  object, and rurex fills that cache when one thread reads a string
  through its end twice in a row; one reused object would be
  warm from its second call on. Every other form is warmed once with
  `suite.warm_utf8_cache` before the timer starts. The warmer is the
  engine-independent one on purpose: both A/B sides must start from the
  same storage state, which is not true of a warmer that goes through
  the library under test.
"""

import hashlib
import json
import time
from typing import NamedTuple

import measurement
import suite
import worker

DOC_CHARS = 256 * 1024
MARKER = "@user"
# Documents a cold round rotates over. At least 2: a string read twice in
# a row has its UTF-8 cache filled.
COLD_STRINGS = 36
# Patterns one `rotating-32` round rotates through, and calls one
# `bytes-like-match` round makes.
ROTATE_PATTERNS = 32
MATCH_STEPS = 32


class Form(NamedTuple):
    """One named scenario.

    `storage` is what the document must be (`str` kinds by name, or
    `bytes`); `fresh` marks a form whose timed calls rotate over
    `COLD_STRINGS` new `str` objects, so none is read twice in a row and
    no UTF-8 cache can serve them; `patterns` marks a
    round that rotates over several compiled patterns on one document;
    `mutable` builds the document as a `bytearray`, which is what a
    `match(buf, pos)` call borrows instead of copying; `window` makes the
    call read `[len - start, len - end)`, both counted from the end, which
    is how a windowed call is expressed independently of the document
    length.
    """

    storage: str
    pattern: object = None
    repl: object = None
    op: str = "sub"
    token: object = MARKER
    fresh: bool = False
    patterns: tuple = ()
    mutable: bool = False
    window: tuple | None = None
    document: object = None


# The early-stop forms' document: 2,100 matches two bytes apart, then 8 MiB
# with no match, so a caller that stops at the 2,100th match leaves a long
# suffix that a look-ahead search must not scan.
EARLY_STOP_PULLS = 2100


def early_stop_document():
    return b"a " * EARLY_STOP_PULLS + b"x" * (8 * 1024 * 1024)


FORMS = {
    # Literal replacement template: one `find_iter` scan that collects
    # spans only, on a document whose storage is zero-copy.
    "literal-str": Form(storage="ascii", pattern=r"\s+", repl=" "),
    "literal-bytes": Form(storage="bytes", pattern=rb"\s+", repl=b" "),
    # Group-reference template: the replacement has to expand captures,
    # on ASCII and on a 2-byte script.
    "group-str": Form(storage="ascii", pattern=r"(\w+)@", repl=r"\1 at"),
    "group-nonascii": Form(storage="ucs2", pattern=r"(\w+)", repl=r"[\1]"),
    # Zero-width pattern: a match at every position, so the result is
    # built from one replacement per character.
    "zero-width": Form(storage="ascii", pattern=r"x*", repl="-"),
    # A document that can never have its UTF-8 cached: lone surrogates
    # are not encodable, so every call transcodes and every result gap
    # goes through the surrogate-preserving decode.
    "mapped-sub": Form(
        storage="surrogate", pattern=r"\s+", repl="-", fresh=True
    ),
    # The cold transcode probe: one search per fresh string, so the
    # UCS-4 encode is inside the timed window on every call.
    "cold-ucs4": Form(
        storage="ucs4", pattern=".", op="search", repl=None, fresh=True
    ),
    # A windowed search on a cold string: `search(s, len - 8, len)`. The
    # point is that the call reads eight characters, so its cost must not
    # follow the document length; before this change the whole string was
    # transcoded and the prefilter scanned all of it.
    "window-search": Form(
        storage="ucs2", pattern=r"\w", op="search", repl=None, fresh=True,
        window=(8, 0),
    ),
    # A sequential rotation over 32 compiled patterns, one document each:
    # on the old four-slot table every call missed and rebuilt
    # a cold lazy DFA, and the handoff keeps each engine's four bundles
    # with the engine, so this round reuses one and rebuilds nothing. It
    # does not reach the 16-entry busy path, which needs more than four
    # searches in flight on one engine. The patterns are Unicode-class
    # based so the lazy DFA is not trivial to rebuild.
    "rotating-32": Form(
        storage="ascii",
        patterns=tuple(
            rf"\w*{'the quick brown fox jumps'.split()[i % 5]}\w{{0,{i}}}"
            for i in range(ROTATE_PATTERNS)
        ),
        op="search",
    ),
    # A `match(buf, pos)` call on a bytearray: before the
    # borrow, every call copied the whole buffer, so this is where a
    # quadratic loop showed up as a per-call cost.
    "bytes-like-match": Form(
        storage="bytes", pattern=rb"\S+", op="match", mutable=True
    ),
    # One `split` call on a document with a separator everywhere: the
    # per-piece cost (`Engine::with` around each piece) is a
    # per-call cost here, which the corpus run cannot show (its posts
    # hold about one piece each, and the call overhead dominates).
    "split-str": Form(storage="ascii", pattern=r"\s+", op="split"),
    # A whole `finditer` or scanner `search` loop over one document:
    # the loops scan ahead of the caller and release the GIL once per
    # batch, so the thread count is the point. `words` is dense
    # (about 50,000 matches, a match every 9 bytes, where the Python side
    # dominates), `markers` finds the 1,267 marker words (a match every
    # 370 bytes, where the engine dominates), `first` takes one match of an
    # iterator that is dropped, which is what the ramp keeps cheap.
    "finditer-words": Form(storage="bytes", pattern=rb"\S+", op="finditer"),
    "finditer-markers": Form(storage="bytes", pattern=rb"\w+", op="finditer"),
    "finditer-first": Form(storage="bytes", pattern=rb"\S+", op="first"),
    "scanner-words": Form(storage="bytes", pattern=rb"\S+", op="scanner"),
    # A caller that stops at the last match of a document whose suffix has no
    # more: the refill that takes the remaining matches must not go on to
    # scan the suffix for one nobody asked for.
    "early-stop-finditer": Form(
        storage="bytes", pattern=rb"a", op="stop-finditer",
        document=early_stop_document,
    ),
    "early-stop-scanner": Form(
        storage="bytes", pattern=rb"a", op="stop-scanner",
        document=early_stop_document,
    ),
}

class Call(NamedTuple):
    """One timed unit: the document and the zero-argument call on it."""

    doc: object
    fn: object


def make_document(form):
    """Build the form's document. A new object every call: only the
    point decides whether to reuse it, which is what makes the `fresh`
    forms cold."""
    if form.document is not None:
        return form.document()
    if form.storage == "bytes":
        text = suite.regime_text("bytes", DOC_CHARS, token=form.token)
        return bytearray(text) if form.mutable else text
    return suite.script_text(form.storage, DOC_CHARS, token=form.token)


def result_check(value):
    """A stable digest of a call result, so both A/B sides can be shown
    to have produced the same thing."""
    if isinstance(value, bytes):
        return {
            "kind": "bytes",
            "size": len(value),
            "sha1": hashlib.sha1(value).hexdigest()[:16],
        }
    if isinstance(value, str):
        return {
            "kind": "str",
            "chars": len(value),
            "sha1": hashlib.sha1(value.encode("utf-8", "surrogatepass"))
            .hexdigest()[:16],
        }
    if isinstance(value, list):
        # A `split` result: the piece count and a digest over the pieces.
        return {
            "kind": "list",
            "count": len(value),
            "sha1": hashlib.sha1(json.dumps(value).encode()).hexdigest()[:16],
        }
    if value is None:
        return {"kind": "miss"}
    if isinstance(value, int):
        return {"kind": "count", "n": value}
    return {"kind": "match", "span": list(value.span())}


def digest_many(values):
    """A digest over several call results.

    The forms that time more than one call per round report this instead
    of a single result, so the driver can still tell two sides apart that
    did different work."""
    digests = [result_check(value) for value in values]
    blob = json.dumps(digests, sort_keys=True).encode()
    return {
        "kind": "many",
        "count": len(digests),
        "sha1": hashlib.sha1(blob).hexdigest()[:16],
    }


def build(form):
    """Return `(builder, check)` for one form.

    `builder()` yields the list of `Call`s for one timed round: a warm
    form hands out the same warmed object every time, a fresh form hands
    out new objects, because CPython caches the UTF-8 form per `str` and
    rurex fills it for a string read twice in a row.
    """
    import rurex

    if form.patterns:
        # One round rotates over every compiled pattern on one document.
        engines = [rurex.compile(pattern) for pattern in form.patterns]
        doc = make_document(form)
        if isinstance(doc, str):
            suite.warm_utf8_cache(doc)

        def builder():
            return [Call(doc, lambda rx=rx, doc=doc: rx.search(doc))
                    for rx in engines]

        return builder, digest_many([rx.search(doc) for rx in engines])

    rx = rurex.compile(form.pattern)

    if form.op == "match":
        # One round calls `match` at every position of a mutable buffer.
        doc = make_document(form)
        step = max(1, len(doc) // MATCH_STEPS)
        positions = [i * step for i in range(MATCH_STEPS)]

        def builder():
            return [Call(doc, lambda at=at: rx.match(doc, at))
                    for at in positions]

        return builder, digest_many([rx.match(doc, at) for at in positions])

    # A window is only meaningful for a search: `sub` and `match` have their
    # own shapes, so a form that declares one on another op is a mistake, not
    # a scenario, and it fails here instead of silently timing a search.
    assert form.window is None or form.op == "search", form
    if form.window is not None:
        start_from_end, end_from_end = form.window

        def one(doc):
            length = len(doc)
            return rx.search(doc, length - start_from_end, length - end_from_end)
    elif form.op == "search":
        def one(doc):
            return rx.search(doc)
    elif form.op == "split":
        def one(doc):
            return rx.split(doc)
    elif form.op == "finditer":
        def one(doc):
            return sum(1 for _ in rx.finditer(doc))
    elif form.op == "first":
        def one(doc):
            return next(rx.finditer(doc))
    elif form.op == "scanner":
        def one(doc):
            scanner, n = rx.scanner(doc), 0
            while scanner.search() is not None:
                n += 1
            return n
    elif form.op == "stop-finditer":
        def one(doc):
            it = rx.finditer(doc)
            for _ in range(EARLY_STOP_PULLS - 1):
                next(it)
            return next(it)
    elif form.op == "stop-scanner":
        def one(doc):
            scanner = rx.scanner(doc)
            for _ in range(EARLY_STOP_PULLS - 1):
                scanner.search()
            return scanner.search()
    else:
        sub = rx.sub

        def one(doc, repl=form.repl):
            return sub(repl, doc)

    if form.fresh:
        def builder():
            docs = [make_document(form) for _ in range(COLD_STRINGS)]
            # Runs on the measuring thread, before its timer starts.
            measurement.forget_last_cold_read()
            return [Call(doc, lambda doc=doc: one(doc)) for doc in docs]
    else:
        doc = make_document(form)
        if isinstance(doc, str):
            suite.warm_utf8_cache(doc)

        def builder():
            return [Call(doc, lambda: one(doc))]

    check = result_check(one(make_document(form)))
    return builder, check


def round_check(form, calls):
    """The checksum of one prepared round. A form that rotates over several
    calls digests all of them; a fresh form's calls are copies of one, so
    the first stands for all."""
    if form.fresh or len(calls) == 1:
        return result_check(calls[0].fn())
    return digest_many([call.fn() for call in calls])


def run_round(calls, iterations):
    for _ in range(iterations):
        for call in calls:
            call.fn()


def workload(name):
    """The `worker.Workload` of one form."""
    if name not in FORMS:
        raise SystemExit(
            f"unknown form {name!r}; forms: {', '.join(FORMS)}"
        )
    form = FORMS[name]
    builder, _ = build(form)
    return worker.Workload(
        prepare=lambda index, nthreads: builder(),
        run=run_round,
        calls=len(builder()),
        check=lambda calls: round_check(form, calls),
        # Process time: threads that wait for the GIL are not stolen
        # cores, so this asks whether the process kept a core busy.
        clock=time.process_time,
    )
