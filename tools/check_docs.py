#!/usr/bin/env python3
"""Check the documentation rules that can be checked mechanically.

The rules live in `spec/docs/conventions.md` (width, claims) and in
`spec/skills/` (`doc_sync.md`, `adr_tracking.md`, `report_tracking.md`).
This script is the enforcement, and it is a lint, not a formatter: it
reports what is wrong and never rewrites text, so it cannot fight a
hand-formatted table or split a link.

Checks, all on by default:

- **wrap**: prose wraps at 80 columns. Exempt: fenced code, indented code
  blocks (a run of lines indented four or more columns that starts after a
  blank line), table rows, ATX headings, an ADR `Status:` line, a link or
  image target, and a line with no space in its first 80 columns.
  `spec/report/` is out of scope: reports quote archived task text.
- **links**: relative markdown links resolve.
- **adrs**: every record is listed once in `spec/docs/index.md`, numbers
  are unique and contiguous from 0000, and a record that says
  "revises"/"supersedes ADR-NNNN" is named back in NNNN's `Status:`
  paragraph (and the other way round for "revised by").
- **counts**: the artifact count in `spec/docs/dev.md` matches the release
  workflow's matrix rows plus its sdist jobs.
- **report**, only with `--base`: a change that touches `spec/docs/` adds a
  report whose `Docs checked` section records what was verified.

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
ADR_DIR = REPO / "spec/docs/adr"
ADR_INDEX = REPO / "spec/docs/index.md"
DEV_DOC = REPO / "spec/docs/dev.md"
RELEASE_WORKFLOW = REPO / ".github/workflows/release.yml"

# Wrapped only for the prose rule; every other check sees reports too.
WRAP_EXCLUDED = ("spec/report/",)

LINK_TARGET = re.compile(r"\]\([^)]*\)")
AUTOLINK = re.compile(r"<https?://[^>]*>")
BARE_URL = re.compile(r"https?://\S+")

LINK = re.compile(r"\[[^\]]*\]\(([^)#]+)(#[^)]*)?\)")
ADR_INDEX_NAME = re.compile(r"adr/\d{4}-[^)#]+\.md$")

FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
TABLE_ROW = re.compile(r"\|.*\|")

ADR_ACTIVE = re.compile(r"\b(?:revises|supersedes)\s+ADR-(\d{4})", re.I)
ADR_PASSIVE = re.compile(
    r"\b(?:revised|superseded)\s+(?:in part\s+)?by\s+ADR-(\d{4})", re.I
)
INLINE_CODE = re.compile(r"`[^`]*`")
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


def is_exempt(line, adr=False):
    """True when the prose rule does not apply to this line at all."""
    stripped = line.lstrip()
    if not stripped:
        return True
    if HEADING.match(stripped) or TABLE_ROW.match(stripped):
        return True
    return adr and line.startswith("Status: ")


def violations(text, limit=LIMIT, adr=False):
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
                skip = in_code or is_exempt(line, adr)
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
        adr = path.parent.name == "adr"
        for number, width, _ in violations(path.read_text(encoding="utf-8"), limit, adr=adr):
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


# --- ADRs ----------------------------------------------------------------


def status_paragraph(text):
    """The `Status:` paragraph of an ADR: from `Status:` to the next blank."""
    out = []
    collecting = False
    for line in text.splitlines():
        if line.startswith("Status:"):
            collecting = True
        elif collecting and not line.strip():
            break
        if collecting:
            out.append(line)
    return "\n".join(out)


ADR_NAME = re.compile(r"\d{4}-[\w.-]+\.md$")


def label(path):
    """A path as the findings print it: repo-relative when possible."""
    try:
        return path.relative_to(REPO).as_posix()
    except ValueError:
        return path.name


def adr_records(adr_dir=ADR_DIR):
    """(records, strays): `(number, path)` pairs, and files that are not ADRs."""
    records, strays = [], []
    for path in sorted(adr_dir.glob("*.md")):
        if not ADR_NAME.match(path.name):
            strays.append(path)
            continue
        records.append((int(path.name[:4]), path))
    return records, strays


def adr_findings(index_text, records):
    """Findings for `(number, name, text)` records and the index text."""
    findings = []
    linked = set()
    listed = {}
    for match in LINK.finditer(index_text):
        target = match.group(1).strip().removeprefix("./")
        if not ADR_INDEX_NAME.match(target):
            continue
        linked.add(target)
        listed[target] = listed.get(target, 0) + 1
    for number, name, _ in records:
        if f"adr/{name}" not in linked:
            findings.append(f"spec/docs/adr/{name}: not listed in spec/docs/index.md")
    numbers = [number for number, _, _ in records]
    expected = list(range(numbers[-1] + 1)) if numbers else []
    for missing in sorted(set(expected) - set(numbers)):
        findings.append(f"spec/docs/adr: numbering gap at ADR-{missing:04d}")

    by_number = {}
    for number, name, _ in records:
        by_number.setdefault(number, []).append(name)
    duplicated = set()
    for number in sorted(by_number):
        names = sorted(by_number[number])
        if len(names) > 1:
            duplicated.add(number)
            findings.append(
                f"spec/docs/adr: ADR-{number:04d} is used by {', '.join(names)}; "
                "numbers must be unique"
            )

    for target in sorted(listed):
        if listed[target] > 1:
            findings.append(
                f"spec/docs/index.md: {target} listed {listed[target]} times"
            )

    status = {}
    body = {}
    for number, _, text in records:
        if number in duplicated:
            continue
        status[number] = status_paragraph(text)
        body[number] = INLINE_CODE.sub("", without_fenced_code(text))

    for number, text in body.items():
        for match in ADR_ACTIVE.finditer(text):
            cited = int(match.group(1))
            if cited in duplicated:
                continue
            if cited != number and f"ADR-{number:04d}" not in status.get(cited, ""):
                findings.append(
                    f"spec/docs/adr: ADR-{number:04d} revises or supersedes "
                    f"ADR-{cited:04d}, whose Status: paragraph does not name it"
                )
        for match in ADR_PASSIVE.finditer(text):
            successor = int(match.group(1))
            if successor in duplicated:
                continue
            if successor != number and f"ADR-{successor:04d}" not in status.get(number, ""):
                findings.append(
                    f"spec/docs/adr: ADR-{number:04d} says it was revised by "
                    f"ADR-{successor:04d} but its Status: paragraph does not say so"
                )
    return findings


def check_adrs(adr_dir=ADR_DIR, index=ADR_INDEX):
    pairs, strays = adr_records(adr_dir)
    findings = [
        f"{label(path)}: not an ADR record (expected NNNN-name.md)" for path in strays
    ]
    records = [
        (number, path.name, path.read_text(encoding="utf-8")) for number, path in pairs
    ]
    findings += adr_findings(index.read_text(encoding="utf-8"), records)
    return findings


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
    """A change touching spec/docs/ must record what was checked."""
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

    `added` is the subset of `changed` this change creates: editing an old
    report must not satisfy a rule that asks for a report of this session.
    A heading inside a fenced block is an example, not the section.
    """
    if not any(name.startswith("spec/docs/") for name in changed):
        return []
    reports = [
        name
        for name in changed
        if name in added
        and name.startswith("spec/report/")
        and name.endswith(".md")
        and (root / name).exists()
    ]
    if not reports:
        return [
            "spec/docs/ changed, but the change adds no report under "
            "spec/report/: add one with a 'Docs checked' section (doc_sync.md)"
        ]
    findings = []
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
        ("adrs", check_adrs()),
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
        "ADRs indexed, unique and annotated, counts match"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
