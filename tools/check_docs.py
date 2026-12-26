#!/usr/bin/env python3
"""Check the documentation rules that can be checked mechanically.

The rules live in `spec/docs/conventions.md` (width, claims) and in
`spec/skills/` (`doc_sync.md`, `report_tracking.md`).
This script is the enforcement, and it is a lint, not a formatter: it
reports what is wrong and never rewrites text, so it cannot fight a
hand-formatted table or split a link.

Checks, all on by default:

- **wrap**: prose wraps at 80 columns. Exempt: fenced code, indented code
  blocks (a run of lines indented four or more columns that starts after a
  blank line), table rows, ATX headings, a link or image target, and a
  line with no space in its first 80 columns.
  `spec/report/` is out of scope: reports quote historical task text.
- **links**: relative markdown links resolve.
- **counts**: the artifact count in `spec/docs/dev.md` matches the release
  workflow's matrix rows plus its sdist jobs.
- **report**, only with `--base`: a change that touches `spec/docs/` adds a
  new report whose `Docs checked` section records what was verified, and
  a change does not modify or delete a report already at the base
  revision.

Fences follow CommonMark: an opener is indented at most three spaces and
carries three or more backticks or tildes (a backtick fence's info string
may not contain a backtick); a closer is the same character, at least as
long as the opener, with nothing but whitespace after it. A line indented
four or more columns is never a fence.

Vendored directories are out of scope for every check.
"""

import argparse
import pathlib
import re
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent

LIMIT = 80
DEV_DOC = REPO / "spec/docs/dev.md"
RELEASE_WORKFLOW = REPO / ".github/workflows/release.yml"

# Wrapped only for the prose rule; every other check sees reports too.
WRAP_EXCLUDED = ("spec/report/",)

LINK_TARGET = re.compile(r"\]\([^)]*\)")
AUTOLINK = re.compile(r"<https?://[^>]*>")
BARE_URL = re.compile(r"https?://\S+")

LINK = re.compile(r"\[[^\]]*\]\(([^)#]+)(#[^)]*)?\)")

FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
TABLE_ROW = re.compile(r"\|.*\|")
DOCS_CHECKED = re.compile(r"(?m)^#{2,4} Docs checked\b")


# --- shared markdown walking ---------------------------------------------


def is_vendored(name):
    return "vendor" in name.split("/")[:-1]


def tracked_markdown():
    """Every tracked markdown file that is ours to check."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "*.md"],
        check=True,
        capture_output=True,
        text=True,
        cwd=REPO,
    ).stdout
    for name in listed.split("\0"):
        if not name or is_vendored(name):
            continue
        yield name


def is_excluded(name):
    """True when the markdown at `name` is outside the prose rule."""
    return name.startswith(WRAP_EXCLUDED) or is_vendored(name)


def markdown_files():
    """Tracked markdown files the prose rule applies to."""
    for name in tracked_markdown():
        if not is_excluded(name):
            yield pathlib.Path(REPO / name)


# --- wrap ----------------------------------------------------------------


def measured_width(line):
    """Width counted for the rule: link and image targets do not count."""
    line = LINK_TARGET.sub("]", line)
    line = AUTOLINK.sub("", line)
    line = BARE_URL.sub("", line)
    return len(line)


def indent_width(line):
    """Leading indentation in columns, with a tab taking four."""
    stripped = line.lstrip()
    return len(line[: len(line) - len(stripped)].expandtabs(4))


def fence_opener(line):
    """(character, length) when the line opens a fenced block, else None."""
    match = FENCE.match(line)
    if not match:
        return None
    fence, info = match.group("fence"), match.group("info")
    if fence[0] == "`" and "`" in info:
        return None
    return fence[0], len(fence)


def fence_closes(line, opener):
    """True when the line closes the block opened by `opener`."""
    match = FENCE.match(line)
    if not match or match.group("info").strip():
        return False
    fence = match.group("fence")
    return fence[0] == opener[0] and len(fence) >= opener[1]


def without_fenced_code(text):
    """Text with fenced blocks removed, using the same rules as the wrap check."""
    out = []
    fence = None
    for line in text.splitlines():
        if fence is not None:
            if fence_closes(line, fence):
                fence = None
            continue
        opener = fence_opener(line)
        if opener is not None:
            fence = opener
            continue
        out.append(line)
    return "\n".join(out)


def is_exempt(line):
    """True when the prose rule does not apply to this line at all."""
    stripped = line.lstrip()
    if not stripped:
        return True
    return bool(HEADING.match(stripped) or TABLE_ROW.match(stripped))


def violations(text, limit=LIMIT):
    """(line number, width, text) for every line that breaks the rule."""
    out = []
    fence = None
    in_code = False
    # An indented code block cannot interrupt a paragraph, so it may start
    # only after a blank line or after a line that ends another block.
    boundary_before = True
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        indent = indent_width(line)
        skip = False
        boundary_after = not stripped
        if fence is not None:
            if fence_closes(line, fence):
                fence = None
                boundary_after = True
            skip = True
        else:
            opener = fence_opener(line)
            if opener is not None:
                fence = opener
                boundary_after = True
                skip = True
            else:
                if in_code:
                    in_code = bool(stripped) and indent >= 4
                elif indent >= 4 and boundary_before:
                    in_code = True
                skip = in_code or is_exempt(line)
                boundary_after = boundary_after or bool(HEADING.match(stripped))
        if not skip:
            width = measured_width(line)
            if width > limit and " " in line[:limit]:
                out.append((number, width, line))
        boundary_before = boundary_after
    return out


def check_wrap(limit=LIMIT):
    findings = []
    for path in markdown_files():
        name = path.relative_to(REPO).as_posix()
        for number, width, _ in violations(path.read_text(encoding="utf-8"), limit):
            findings.append(f"{name}:{number}:{limit + 1}: {width} columns")
    return findings


# --- links ---------------------------------------------------------------


def link_findings(root, names):
    """Relative links in `names` (relative to `root`) that do not resolve."""
    findings = []
    for name in names:
        path = root / name
        for match in LINK.finditer(path.read_text(encoding="utf-8")):
            target = match.group(1).strip()
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            if not (path.parent / target).exists():
                findings.append(f"{name}: link target does not exist: {target}")
    return findings


def check_links():
    return link_findings(REPO, list(tracked_markdown()))


# --- counts --------------------------------------------------------------


def count_findings(release, dev):
    """The artifact count in `dev` against the matrix in `release`."""
    wheels = len(re.findall(r"- \{ py:", release))
    sdists = len(re.findall(r"(?m)^  sdist:$", release))
    total = wheels + sdists
    match = re.search(r"builds (\d+) artifacts", dev)
    if not match:
        return ["spec/docs/dev.md: no 'builds N artifacts' sentence to check"]
    claimed = int(match.group(1))
    if claimed != total:
        return [
            f"spec/docs/dev.md: claims {claimed} artifacts, release.yml builds "
            f"{wheels} wheel(s) + {sdists} sdist(s) = {total}"
        ]
    return []


def check_counts():
    return count_findings(
        RELEASE_WORKFLOW.read_text(encoding="utf-8"),
        DEV_DOC.read_text(encoding="utf-8"),
    )


# --- report --------------------------------------------------------------


def _git_lines(args):
    out = subprocess.run(
        ["git", *args], check=True, capture_output=True, text=True, cwd=REPO
    ).stdout
    return [line for line in out.splitlines() if line]


def check_report(base):
    """A change must not edit existing reports and must document docs changes."""
    if not base:
        return []
    resolved = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    if resolved.returncode != 0:
        print(f"note: base {base!r} not found; skipping the report check")
        return []
    changed = set(_git_lines(["diff", "--name-only", f"{base}...HEAD"]))
    # A report is written before the commit that adds it, and `make check`
    # may run before that commit, so the working tree counts too.
    changed |= set(_git_lines(["diff", "--name-only"]))
    changed |= set(_git_lines(["diff", "--name-only", "--cached"]))
    untracked = set(_git_lines(["ls-files", "--others", "--exclude-standard"]))
    changed |= untracked
    added = set(_git_lines(["diff", "--diff-filter=A", "--name-only", f"{base}...HEAD"]))
    added |= set(_git_lines(["diff", "--diff-filter=A", "--name-only", "--cached"]))
    added |= untracked
    return report_findings(changed, REPO, added)


def report_findings(changed, root, added):
    """Findings for a change list, given a tree to read reports from.

    `added` is the subset of `changed` this change creates: a PR may revise
    a report it adds, but a report already present at the base is
    immutable and changing it is a finding. A heading inside a fenced
    block is an example, not the section.
    """
    findings = [
        f"{name}: report changed; existing reports are immutable"
        for name in sorted(changed)
        if name.startswith("spec/report/")
        and name.endswith(".md")
        and name not in added
    ]
    if not any(name.startswith("spec/docs/") for name in changed):
        return findings
    reports = [
        name
        for name in changed
        if name in added
        and name.startswith("spec/report/")
        and name.endswith(".md")
        and (root / name).exists()
    ]
    if not reports:
        findings.append(
            "spec/docs/ changed, but the change adds no report under "
            "spec/report/: add one with a 'Docs checked' section (doc_sync.md)"
        )
        return findings
    for name in reports:
        text = without_fenced_code((root / name).read_text(encoding="utf-8"))
        if not DOCS_CHECKED.search(text):
            findings.append(f"{name}: no 'Docs checked' section (doc_sync.md)")
    return findings


# --- main ----------------------------------------------------------------


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limit", type=int, default=LIMIT, help=f"column limit (default {LIMIT})"
    )
    parser.add_argument(
        "--base",
        default=None,
        help="git ref to diff against for the report check (skipped without it)",
    )
    args = parser.parse_args(argv)

    groups = [
        ("wrap", check_wrap(args.limit)),
        ("links", check_links()),
        ("counts", check_counts()),
        ("report", check_report(args.base)),
    ]
    failed = False
    for label, findings in groups:
        for finding in findings:
            print(f"{label}: {finding}")
            failed = True
    if failed:
        print("\nsee spec/docs/conventions.md and spec/skills/doc_sync.md")
        return 1
    files = sum(1 for _ in markdown_files())
    print(
        f"ok: {files} markdown files wrapped at {args.limit}, links resolve, "
        "counts match"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
