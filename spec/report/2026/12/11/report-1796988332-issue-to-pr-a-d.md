## Report on task: Tighten the issue-to-pr gate, evidence and gh fallback

### Done

- Size gate (A): the plan phase is skipped when no changed line outside
  `tests/test_*.py` is executable. Markdown, standalone comments and lines
  inside `tests/test_*.py` are skippable; docstrings, string literals, moved
  lines, harness files, `conftest.py`, generators and expected data keep the
  gate. The round-0 inventory must be non-empty whenever any file is in
  scope, and both applications (inventory and staged diff) use the rule.
- Evidence (B): the author's round 0 and the report paste real command
  output in a fence longer than any backtick run inside it; a number is
  pasted, never re-typed, and "unverifiable here" requires the attempt to be
  shown.
- Optional items (C): round 0 says whether the plan takes an optional change
  and why; the gate classifies that decision.
- `gh` fallback (D): on an HTTP 5xx only, retry once, then REST — review via
  `-F body=@<file> -f event=COMMENT`, CI via the commits check-runs endpoint,
  and one retry then stop for `gh pr create`, a summary comment and an issue.
  Merge is deliberately absent: the loop never merges.
- `spec/docs/dev.md`: the gate paragraph rewritten for the tests rule, and a
  `## Merging` section with the owner's REST merge command.
- The template carries the same evidence, gate and fallback wording.

### Docs checked

- `spec/docs/dev.md:88` — "markdown, comments or test files skips the plan
  review" — verified against `.pi/skills/issue-to-pr/SKILL.md` as written,
  and against `git ls-files 'tests/*.py'`, which shows the non-`test_*.py`
  files are only harness, conftest, generators and the vendored suites.
- `spec/docs/dev.md:97` — the `## Merging` recipe — verified with
  `gh api --help`: `-f` is a raw string, `-F` reads a file, and `PUT
  /repos/{owner}/{repo}/pulls/{n}/merge` is the documented endpoint.

### Spec/ADR amendments

- None. This is operational tooling for the repository, the same class as
  the loop itself, which PR #62 added without an ADR.

### Future-task notes

- After this change most small fixes will skip the plan phase, so the
  always-on staging checkpoint becomes the larger remaining cost. Revisit
  running it only when the plan phase was skipped (item E, not taken here).

### Tooling/process

- The claim "tests skip the plan phase" is narrower than it sounds: only
  `tests/test_*.py` qualifies, so the conformance suites
  (`tests/cpython/vendored_test_re.py`, `tests/rustregex/*`,
  `tests/divergences/vendored_*`) and the expected-data files still keep the
  gate. The saving is real for ordinary unit tests and smaller than "all
  tests".
- No report marker applied: no `[open]` or `[needs-decision]` item concerns
  the loop protocol, so the marker set is unchanged by this work.
- The `gh` fallback exists because GraphQL returned 5xx three times in this
  session — on a review, on `gh pr checks`, and on every merge attempt. REST
  worked each time.
