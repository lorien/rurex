## Report on task: an agent skill for one PR review

### Task (from the owner, in session)

Build a reusable skill that reviews a pull request and enforces one rule:
every finding must either be fixed on the branch or tracked by a GitHub
issue whose body names the PR. The owner's requirements, as given:

- analyze the PR and post a review;
- the review asks for each finding to be fixed or to become an issue that
  names this PR;
- do not mention findings an existing review already raised when no commit
  followed that review;
- if commits followed a review and neither fixed the finding nor produced a
  back-linking issue, mention it again;
- the skill never posts by itself: it shows the draft and waits for a
  go-ahead, and the trigger message is never that go-ahead;
- no checklists, no hidden markers, no persisted ledger: each run reads the
  PR's real state from GitHub;
- no flags the owner would never type.

### Done

- `.pi/skills/pr-review/SKILL.md`: the one-run protocol. Phase 1 snapshots
  the head SHA and CI, reads the reviews with their `commit_id`, the inline
  comments, the discussion and the issues that name the PR, then decides per
  earlier finding (skip, verify, or raise again quoting both SHAs). It
  carries a review method (hunks with surrounding code, pasted command
  output, `re` differential probes, docs against code, would-the-test-fail,
  CI coverage read from the workflow, no undemonstrated risks, "static"
  when the tree is not at the head), a composing rule (prose, no checkboxes
  or markers), and the posting command (`--body-file -` from stdin, so
  nothing lands in the repository).
- The gate: the draft is shown with the exact text, then the run stops.
  Only a later message that says to post counts; an ambiguous answer is
  re-asked once; a correction re-drafts; the head is re-read before posting
  so stale text is never posted against a new SHA.
- `.pi/prompts/pr-review.md`: the `/pr-review <number>` entry point.
- `spec/docs/dev.md`: a short section next to the issue-to-pr loop that
  describes the one-pass review, the gate, and that it never creates or
  edits an issue.

### Docs checked

- `spec/docs/dev.md:95` — the one-pass review, the go-ahead gate, that the
  skill never creates or edits an issue, and that the trigger is not
  consent — read against `.pi/skills/pr-review/SKILL.md` (the "Hard rules"
  and "The gate" sections) and `.pi/prompts/pr-review.md`.
- `spec/docs/dev.md:88` — the issue-to-pr paragraph is unchanged by this
  work — `git diff --stat` lists only `dev.md` and the two new `.pi` files.

### Spec/ADR amendments

None: no behavior, API or engine decision changes. The skill is agent
tooling, and `dev.md` already documents the agent resources.

### Future-task notes

- [open] The mid-sentence trigger (`now do /pr-review 14`) relies on the
  model loading the skill from its description; the docs state that prompt
  templates expand when typed as a command, so the literal-token wording in
  the description is what makes the sentence form work. `/skill:pr-review`
  is the fallback when the model does not load it.
- [open] `gh pr view --json reviews` reports `commitId` as null; the review
  SHAs come from `gh api .../pulls/<n>/reviews`. Any future tooling that
  reads review metadata must use the REST endpoint.

### Tooling/process

- Verified before writing: `gh pr review --body-file -` reads stdin (from
  `gh pr review --help`), and `tools/check_docs.py` wraps `.pi` markdown
  because it lists tracked `*.md` through `git ls-files`.
