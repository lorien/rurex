## Report on task: NOFLAG is missing from RegexFlag and the module (issue 47)

### Done

- Added `NOFLAG = 0` to the `RegexFlag` class defined in `src/lib.rs`
  and to the module's flag exports, so `rurex.NOFLAG` and
  `rurex.RegexFlag.NOFLAG` exist like `re.NOFLAG` (3.11+).
- `RegexFlag`'s iteration on 3.11+ is unchanged: `IntFlag` skips its
  zero-valued member there, so `[f.name for f in rurex.RegexFlag]` still
  starts at `ASCII`. On 3.10 `IntFlag` yields `NOFLAG` last, so the
  iteration assertion in the test filters zero members (`if f`) instead.
  `repr(rurex.RegexFlag(0))` is now `rurex.NOFLAG`, as in `re`.
- Tests in `tests/test_module.py`: the module attribute list includes
  `NOFLAG`, plus value, identity, `str`/`repr` and `re` parity assertions
  (the parity ones guarded with `hasattr(stdre, "NOFLAG")` for 3.10).
- `spec/docs/api.md`: the flags table lists `NOFLAG` (value 0).

### Docs checked

- `spec/docs/api.md` "Flags" table and the `RegexFlag` paragraph above
  it — searched with `rg -n "NOFLAG|same members" spec/docs README.md`:
  the table now carries the member first (it is ordered by value), and
  the paragraph's "same members and values" claim holds on 3.11+; on
  3.10 `re` has no `NOFLAG`, and `IntFlag` iteration there yields it
  last, which the test accounts for.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
