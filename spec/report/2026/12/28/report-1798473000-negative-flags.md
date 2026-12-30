## Report on task: preserve signed flags and validation order

### Done

1. `FlagsArg` retains the low 32 bits and a range marker. In
   `src/lib.rs`, compiled patterns reject nonzero flags even when the low
   bits are zero. Wide inputs bypass both cache levels. Pattern, Scanner
   and set construction use `translate_arg` to check mode conflicts before
   raising `OverflowError` with `Python int too large to convert to C int`.
   `sub` and `subn` pass the cached pattern to `substitute`.
2. Negative masks retain bit 1, DEBUG and unknown bits. They enable
   neither template semantics nor debug output. Non-negative masks
   still reject those bits. LOCALE remains unsupported.
3. `Pattern.__repr__` keeps unnamed bits as a signed hex remainder.
   For `-256`, `int(rurex.ASCII)|-0x200` performs integer OR so IntFlag
   cannot normalize away the high bits. Positive masks keep their names
   and order.
4. Added cases in `tests/test_compile.py` and `src/flags.rs` for signed
   normalization, range boundaries, wide inputs, cache separation, repr,
   substitution, set membership and scanner results. The negative bit 1
   case uses explicit expectations because TEMPLATE varies by Python
   version.
5. Mode errors intentionally take precedence for positive masks too.
   For `compile("a", 1 | 4)`, the LOCALE error precedes the unsupported
   TEMPLATE error. Added Python and Rust cases for that order.

### Docs checked

- `spec/docs/api.md:64` — range and mode order — read
  `src/lib.rs:cached_compile` and `src/flags.rs:translate_arg`.
- `spec/docs/api.md:181` — signed repr — read `src/regex.rs:__repr__`.
- `spec/docs/architecture.md:24` — flag propagation — read
  `src/regex.rs:build_unwarned` and `src/regexset.rs:build`.
- `README.md:118` — unsupported bits — read `src/flags.rs:translate`.

### Spec amendments

- [acted] Documented which bits are retained without enabling their
  behavior. No Python type stubs are present.

### Future-task notes

- [open] #143 covers Scanner flag normalization and #144 covers the bytes
  ASCII with LOCALE diagnostic. Both remain separate.

### Tooling/process

- [acted] Formatted the changed Rust files with `rustfmt --edition 2024
  --config skip_children=true`. Build and execution are deferred to CI.
