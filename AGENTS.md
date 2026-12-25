# rurex — Python bindings to the Rust regex crate

Read `spec/docs/index.md` (the catalog and reading order of all design
documents) before working in this repository, then the workflow files in
`spec/skills/` — `work.md`, `doc_sync.md`, `report_tracking.md`.
Those are the authoritative starting points: present
your plan, and keep the docs in sync with the code.

## Credentials

- The GitHub token for `gh` lives in `.env` (`GITHUB_TOKEN=…`,
  gitignored). It is not exported automatically; without it `gh`
  silently falls back to a weaker keyring token that cannot write
  (release creation fails with HTTP 403). Before any `gh` command:
  `set -a; . ./.env; set +a`. Never print or commit the value.

## Remote hosts

- Never write a remote benchmark server's IPv4 address into the
  repository, documentation, benchmark provenance, reports, commit
  messages, or generated pages. Refer to it by its host alias instead
  (for example `regexus`). Keep addresses in the local SSH configuration
  or `/etc/hosts`, not in tracked files.
- Redact addresses from logs or results before committing them.

## Measuring single-thread cost

- On macOS, compare builds by instructions retired
  (`/usr/bin/time -l python script.py`), not by wall time. Wall time of
  two builds of the same source moves 3–8% with code layout. To size a
  suspect component, build a throwaway variant without it and compare
  instruction counts.
- When you build a tree extracted with `git archive` into a shared
  `CARGO_TARGET_DIR`, run `touch src/*.rs` first. The extracted files
  keep old mtimes, so cargo reuses the previous build and the A/B
  builds are silently identical. Touch before each tree's build, not once
  for all of them, and compare the built `.so` md5 values before measuring.
- When two builds differ by a few hundred instructions per call, take
  the minimum over 5–7 processes at 2,000 or more iterations. One process
  differs from the next by about 5%; the minimum differs by less than 1%.
