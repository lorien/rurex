---
name: pr-review
description: >-
  Review a GitHub pull request and enforce the fix-or-track rule with one
  comment review. Load only when the user's message contains the literal
  text `/pr-review` followed by a PR number, or through the `/pr-review`
  prompt template. Never posts without a separate go-ahead.
---

# pr-review

One run reviews one pull request at one head SHA, shows the review text,
and posts it only after the user says to post. The review asks that every
finding be fixed on the branch or tracked by an issue that names the PR.

## Hard rules

- Never merge, never push to `main`, never create, edit or close an issue.
  This skill reads GitHub and, after the gate, posts one review.
- Never post a review before the go-ahead in "The gate".
- `gh` needs `set -a; . ./.env; set +a` in the same command. Never print
  the token, never write it or a remote host address into the repository.
- One review per head SHA: do not review a SHA that already carries a
  review from this skill.
- Review only: no edits to the branch, no rebase, no force-push.

## Trigger and arguments

- `/pr-review <number>` in the editor, or a message that contains that
  literal text (`now do /pr-review 14`). `/skill:pr-review <number>`
  forces the skill when wording did not.
- The only argument is the PR number or URL. There are no flags.
- The repository comes from `origin` unless the user names another.

## Phase 1: analysis

1. Snapshot the PR and fix the head SHA for the whole run:
   `gh pr view <n> --json number,title,state,headRefOid,baseRefOid,body,`
   `commits,files,mergeable,mergeStateStatus`, then `gh pr checks <n>`.
   Read CI for that SHA, never for an earlier one.
2. Read the conversation: review bodies with their `commit_id` from
   `gh api repos/<o>/<r>/pulls/<n>/reviews` (`gh pr view --json reviews`
   reports `commitId` as null), inline comments from
   `.../pulls/<n>/comments`, and the discussion comments with the author's
   replies.
3. For each finding raised earlier, decide from the live state:
   - no commit after the review that raised it: do not mention it;
   - commits after it: if the finding is gone, drop it; if an issue whose
     body names this PR matches it, drop it; otherwise raise it again,
     quoting the earlier claim and both SHAs;
   - a finding the author refuted with evidence is not raised again
     without new evidence.
4. Read the diff (`gh pr diff <n>`) with the surrounding code at the head
   SHA. A fork PR is read through the fork repository.
5. Review by the method below, then classify each finding as blocker,
   should-fix or nit, and as in scope (introduced here or required by the
   issue) or out of scope (pre-existing).
6. Compose the review, following "Composing the review".

## Review method

- Read each hunk with the code around it, not the diff alone.
- Verify every claim with a command and paste its real output. Cite a
  symbol plus the search that finds it, not a bare `file:line`.
- When the change touches matching, parsing, spans, error messages or
  positions, compare against stdlib `re` with `.venv/bin/python` and paste
  both answers.
- Check docs against code in both directions: every changed claim has a
  symbol behind it, and every changed behavior is described.
- For a new test, say which mutation would make it fail.
- Check that CI actually covers the path: read the workflow file for the
  cells the change needs instead of trusting the report.
- Do not dress an undemonstrated risk as a finding. If the scenario cannot
  be shown, call it style.
- If the local tree is not at the head SHA, say the review was static and
  which claims could not be run.

## The gate

Show the exact review text that would be posted, then one line naming what
will happen (`COMMENT review on #14 at <sha>`), and stop.

- Only a message sent after that counts, and it must say to post
  (`post it`, `send`, `go ahead`).
- The trigger never counts, however it is phrased: `do /pr-review 14 and
  post it` still stops here.
- An ambiguous answer (`ok`, `looks good`) is not consent: ask once more,
  in one line.
- Any other answer means no post. A correction re-drafts and shows the new
  text, then waits again.
- Before posting, read the head again. If it moved, say so and re-draft
  instead of posting text written for the old SHA.

## Composing the review

Ordinary prose, in this order:

1. one line with the repo, the PR, the head SHA, the base and the CI state;
2. `VERDICT: READY` or `VERDICT: CHANGES`;
3. the new findings, numbered, each with its severity, its scope, the
   evidence, and what would close it;
4. the findings raised again, marked in words with both SHAs and why they
   are still open;
5. one paragraph: before merge, every finding must be fixed on this branch
   or tracked by an issue whose body names this PR.

No checkboxes, no hidden markers, no machine-readable blocks.

## Posting

`gh pr review <n> --comment --body-file -` with the body on stdin, so
nothing is written to the repository. On an HTTP 5xx, retry once; if it
fails again, write the body to a `mktemp` file, post through
`gh api repos/<o>/<r>/pulls/<n>/reviews -F body=@<file> -f event=COMMENT`,
and delete the file.

## Matching an earlier finding

- Match by the defect, quoted claim plus location, never by file alone.
  When a match is uncertain, treat it as already raised.
- Backlinks: `gh search issues --repo <o>/<r> "in:body #<n>"`, then keep
  only issues whose body actually names this PR. An issue that mentions
  the number for another reason is not a backlink.
- A closed issue counts as tracked. Say in the review that it is closed,
  so the reader knows the finding was declined or resolved.

## Limits

- Other reviewers write free text: matching them is semantic and
  conservative, and a missed duplicate is worse than a repeated line only
  when it contradicts a refutation.
- Compare SHAs, never ancestry: a force-push can drop a commit without
  changing the finding.
- If GitHub is unreachable, report that and stop; do not guess the state.

## Definition of done for one run

Either a `COMMENT` review posted on the reviewed SHA after the go-ahead, or
the exact text shown and waiting for it. The report back names the SHA, the
CI state, what was verified by running something, and each finding with its
status (fixed, tracked by issue #N, or raised again).
