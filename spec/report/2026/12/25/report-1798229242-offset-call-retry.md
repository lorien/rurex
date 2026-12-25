## Report on task: Retry offset-call descriptor replacement after a failed import

### Done

- `src/match_.rs::offset_call::replace` now installs the method descriptor
  with `setattr` before recording the generated PyO3 function in the
  `OnceLock`. A failure in `PyDescr_NewMethod` or `setattr` leaves the lock
  unset, so a retry import installs the method that failed. A successful
  partial install keeps the completed method and retries only the other.
- Added a Rust unit test with a test-only failure point and a small
  `#[pyclass]` whose `start` is a fastcall method descriptor. It asserts
  that a failed `replace` leaves both the lock and the attribute unchanged,
  and that the retry replaces the descriptor.
- Updated `spec/docs/architecture.md` to state the installation-order rule:
  a replacement is recorded only after `setattr` succeeds, while a repeated
  successful import leaves the type as the caller left it.
- Final checks passed: `cargo fmt --check`, both `cargo clippy` feature
  sets, `cargo test` (120 passed), `make test-all`, `make docs-check`, and
  `make docs-report`.

### Docs checked

- `spec/docs/architecture.md:374` — `offset_call` replacement and the
  failed-import retry rule — read
  `src/match_.rs:offset_call::replace` and the new
  `a_failed_replace_is_retried_on_the_next_import` test; ran `cargo test`
  and `make docs-check`.
- `spec/docs/architecture.md:388` — `abi3` skips the descriptor layout and
  the replacement is recorded only after `setattr` succeeds — read the
  `#[cfg(not(feature = "abi3"))]` module and `replace`; no other document
  claims a failed import leaves the lock populated.

### Spec amendments

- `spec/docs/architecture.md`: added the install-ordering rule for
  `offset_call` retries.

### Future-task notes

- None.

### Tooling/process

- The regression test uses a `#[cfg(test)]` failure point inside
  `offset_call`; it is not compiled into release or `counters` builds.
