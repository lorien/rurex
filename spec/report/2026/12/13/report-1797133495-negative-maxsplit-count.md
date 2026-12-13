## Report on task: Negative maxsplit/count raise OverflowError instead of behaving like re (issue 34)

### Done

- `split`'s `maxsplit` and `sub`/`subn`'s `count` are now `isize` in every
  signature (`src/lib.rs` module functions, `Pattern.split/sub/subn` in
  `src/regex.rs`, and the internal `split_from`/`substitute`). A negative
  value is `re`'s "do nothing": `split` returns the whole haystack as one
  piece (the original `str`, or a `bytes` copy of a bytes-like input) and
  `sub`/`subn` return the haystack unchanged with a substitution count of
  0. `0` still means unlimited.
- The replacement template is still validated first, as `re` does.
- New test `test_negative_maxsplit_and_count_do_nothing_like_re` in
  `tests/test_match.py` compares the module forms and the Pattern methods
  with `re` for `str` and `bytes`, and pins `0` as unlimited.

### Docs checked

- `spec/docs/api.md` module-function and Pattern entries for
  `split(maxsplit=0)`, `sub(..., count=0)` and `subn(..., count=0)` —
  searched with `rg -n "maxsplit|count=0" spec/docs/api.md`: they state
  the defaults but no type, and 0 is still unlimited, so no document was
  stale.
- `make docs-check` passes.

### Future-task notes

- No open item remains for this issue.
