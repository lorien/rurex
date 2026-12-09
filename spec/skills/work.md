## Workflow

Study documents inside `spec/docs/` directory, this is collection of documents
describing the current project.
Read `spec/skills/doc_sync.md`.
Read `spec/skills/report_tracking.md`.
Read `spec/skills/adr_tracking.md`.
The user gives you the task. If they have not given you one, ask; do not
choose one yourself.
Before implementing a task, present your implementation plan and wait
for the owner's approval.
After task is done do these action (in this very order):
- perform final checks (see below)
- verify the documentation sync (see `doc_sync.md`) and correct every stale
  claim in the same change
- create new report file (see `report_tracking.md`), including its
  `### Docs checked` section, then run `make docs-report`, which checks that
  section against `BASE` (`make check` deliberately runs only the checks
  that do not need the report)
- reconcile report markers (see `report_tracking.md`): run
  `grep -rn "\[open\]|\[needs-decision\]" spec/report/` and mark `[acted]`
  any item this work resolved, appending a one-line note; the reported set
  must contain only items that are genuinely still open or undecided
- make a new github commit, in commit message describe what you have done

Do not do github commit and do not create report file if you have not worked
on any task to completion (like when there is no work to do).

## Task Work Final List

1. Run the test suite and checks described in `spec/docs/testing.md`,
   and fix anything they surface.
2. Ensure the security credentials are not hard-coded


## When work is blocked

If work on a task cannot proceed (missing prerequisite, wrong assumption,
owner decision needed), present the situation to the user and continue per
their direction. Do not write any failure files and do not change the
task's status; a task is not reported until its work is complete and
committed.

## Missing instruments

When a task needs an instrument that is not installed — a profiler,
debugger, build tool, or CLI utility (`perf`, `py-spy`, `valgrind`,
`make`, ...) — stop the moment the need is identified and ask the
user to install it: name the tool, say why it is needed, and give the
exact install command. Do not improvise a substitute measurement or
keep digging by hand (black-box timing loops, source reading in place
of profiling, ad-hoc scripts) when a proper instrument exists — that
burns the session's time and produces weaker evidence. The same rule
applies to Python packages and Rust crates needed for the work.

## Documentation Sync

This project is documentation-driven: the `spec/docs/` documents describe
the intended design. At the commit/finish point of any task you MUST
check whether the work made any document stale or inaccurate, update any
stale document in the same change so the docs never lag behind the
implementation, and ask the owner in plain text when a mismatch is
ambiguous (for example, when it is unclear whether the code or the
document reflects the intended behavior). Do not guess.

The procedure is `doc_sync.md`: search the documents for the behaviour
that changed and for the words that carry a claim, open the code each hit
describes, correct what is stale, and record what was checked in the
report's `### Docs checked` section. The claim rules it applies are in
`conventions.md`; the mechanical half is `tools/check_docs.py`.