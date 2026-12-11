---
description: Review a pull request, then ask for a fix or a linked issue per
  finding
argument-hint: "<pr-number>"
---

Run the pr-review skill for PR $1 in lorien/rurex.

1. Read `.pi/skills/pr-review/SKILL.md` and follow it exactly.
2. Phase 1: analyze PR $1 at its current head SHA: the diff with the
   surrounding code, the CI for that SHA, the earlier reviews with the
   commits after them, and the issues whose bodies name the PR.
3. Compose the review and show the exact text. Then stop for the go-ahead;
   post nothing.
