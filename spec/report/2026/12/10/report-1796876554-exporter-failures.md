## Report on task: PEP 688 exporter failures match `re` (issue 14)

### Done

- `Export::get` (`src/regex.rs:919`) classifies a failed export by its
  origin, not by exception type: a CPython refusal (no buffer protocol, a
  strided view, a released memoryview, a closed `mmap`) is raised from C
  and carries no Python traceback, so it still takes the copy fallback;
  the same types raised by an object's own `__buffer__` carry a traceback
  and are returned to the caller.
- `bytes_like` (`src/regex.rs:682`) makes the same split, so the copy
  route (the iterator snapshot and the abi3 build) does not swallow an
  exporter's own exception either.
- `haystack_export_error` (`src/regex.rs:657`) turns an exporter failure
  on a haystack into `re`'s `TypeError: expected string or bytes-like
  object, got 'X'`, and is used by `extract_hay_impl`
  (`src/regex.rs:1061`) and by `buffer_piece` for group reads
  (`src/regex.rs:764`). A `MemoryError` or a `BaseException` still
  propagates.
- The `repl` template path (`src/regex.rs:2714`) keeps the exporter's own
  exception, type and message, which is what `re.sub` does; a structural
  refusal keeps the `repl` message.
- Tests: the two exporter tests were rewritten to the `re`-parity rule and
  five were added (`tests/test_one_shot_bytes_like.py:431-489`) for the
  three built-in types plus a custom exception on a haystack, `finditer`,
  group reads, `repl`, a closed `mmap` staying structural, and an exporter
  that fails once no longer being retried.
- ADR-0031 decision 2 (`spec/docs/adr/0031-borrow-bytes-like-one-shot.md:43`)
  states the origin-based rule and `re`'s behaviour on both surfaces;
  `spec/docs/api.md:228` says the same for users.

### Evidence

Before the change, on `d0813df` (the commit before this one), with `__buffer__`
raising `ValueError("boom")`:

| call | rurex before | `re` |
|---|---|---|
| `search` | `TypeError: expected string or bytes-like object, got 'Bad'`, exporter called 2 times | same TypeError, 1 call |
| `finditer` | same TypeError, 1 call | same TypeError |
| `m.group()` | same TypeError, 2 calls | same TypeError |
| `sub(rb"a", Bad(), ...)` | `TypeError: repl must be bytes or callable, not str` | `ValueError: boom` |
| exporter raising a custom exception | propagated | TypeError |

After the change every row matches `re`, with one call on the haystack;
the `repl` row propagates `ValueError: boom` with the same message. An
exporter that fails once and then succeeds is no longer retried, so its
data is not scanned where `re` rejects it.

The structural fallbacks are unchanged and tested: a non-buffer gives
`re`'s TypeError, a strided view is copied and scanned, a released
memoryview and a closed `mmap` give TypeError.

Suites: `tests/test_one_shot_bytes_like.py` (82 passed, 14 skipped),
`tests/test_buffers.py` with the other bytes suites (659 passed, 26
skipped), `make check` (10799 passed, 230 skipped). The abi3 wheel built
with `--features abi3` into `var/venv-abi3` passes
`test_one_shot_bytes_like.py` and `test_buffers.py` (103 passed, 24
skipped), so the copy path classifies the same way.

### Docs checked

- `spec/docs/adr/0031-borrow-bytes-like-one-shot.md:43` — "A failed export
  whose exception carries no Python traceback is a structural refusal …
  An exception raised by the object's own `__buffer__` … is reported the
  way `re` reports it: on a haystack … as the same `TypeError`, with the
  exporter asked once; on a template `repl`, with its own type and
  message" — read against `Export::get`, `bytes_like`,
  `haystack_export_error`, the repl mapping and the tests above; the `re`
  side of each row was measured in the same session.
- `spec/docs/api.md:228` — the same rule stated for users — read against
  the two tests that compare the message with `re`
  (`test_a_haystack_exporter_failure_is_res_type_error_once`,
  `test_a_repl_exporter_failure_propagates_like_re`).
- ADR-0031 decision 2's earlier promise ("any other exception … propagates;
  `re` turns every failure into `TypeError`") was wrong on both counts:
  `re` propagates a template `repl` failure and wraps a haystack one. The
  text was corrected, and the `Status:` paragraph now names decision 2 and
  issue 14 alongside the issue 13 revisions.
- `spec/docs/conventions.md:11` — wrap at 80; `make docs-check` passes.

### Future-task notes

- [open] The discriminator is the presence of a Python traceback. It is
  what separates CPython's C-raised refusals from a Python `__buffer__`,
  and the tests pin all five structural cases (non-buffer, strided,
  released view, closed `mmap`, `finditer` snapshot). If CPython ever
  attaches a traceback to a structural error, that case would start to
  propagate; the structural tests would catch it.
- [open] `re` invokes a `repl` exporter three times; rurex invokes it
  once. The outcome matches; only observable side effects of the exporter
  differ, and no test pins the count.
- [open] The messages for a structural `repl` refusal still differ from
  `re`'s (rurex says `repl must be bytes or callable`; `re` says
  `decoding to str: need a bytes-like object, int found` for an `int`, or
  `sequence item 0: expected a bytes-like object, str found` for a
  `str`). A callable's returned exporter also keeps rurex's `TypeError`
  message where `re` raises the same type with different wording. Both
  are pre-existing, not part of issue 14.

### Tooling/process

- `PyErr::traceback(py)` (pyo3 0.30) is readable before the error reaches
  a Python frame, which is what makes the origin test possible from Rust.
- The abi3 build can be exercised locally without disturbing the
  development venv: `maturin build --release --features abi3 --out
  var/abi3-wheel`, a throwaway `uv venv var/venv-abi3 --seed --python
  3.13`, install the wheel and `pytest`.
