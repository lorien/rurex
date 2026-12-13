## Report on task: RegexFlag repr renders unnamed bits as rurex.1 (issue 50)

### Done

- `RegexFlag.__repr__` (`src/lib.rs`) renders the unnamed-bit part of a
  composite name as hex (`0x1`) instead of prefixing it with the module
  name (`rurex.1`), matching `re` from 3.13 on (before that,
  `re.RegexFlag` still has `TEMPLATE = 1` and names it instead):
  `str(rurex.RegexFlag(3))` is `rurex.IGNORECASE|0x1` and
  `str(rurex.RegexFlag(509))` ends in `rurex.DEBUG|0x1`.
- `test_regexflag_enum` (`tests/test_module.py`) compares values 3 and
  509 with `re`, guarded to 3.13+ for that reason.

### Docs checked

- `spec/docs/api.md:24-27` — the flag paragraph says
  `str(rurex.I)` renders as `rurex.IGNORECASE` and nothing about
  composites — `rg -n "RegexFlag|0x1|unnamed" spec/docs` finds no stale
  claim, and the single-member rendering is unchanged.
- `make docs-check` passes.

### Future-task notes

- The pre-3.11 fallback branch still drops unnamed bits entirely
  (`re` on 3.10 has its own shape); the issue's repro is 3.11+.
