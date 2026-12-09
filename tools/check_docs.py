#!/usr/bin/env python3
"""Check that markdown prose wraps at 80 columns.

The rule and its exemptions live in `spec/docs/conventions.md`; this
script is the enforcement. It is a lint, not a formatter: it reports the
lines that break the rule and never rewrites text, so it cannot fight a
hand-formatted table or split a link.

A line is exempt when any of these holds:

- it is inside fenced code, or inside an indented code block (a run of
  lines indented four or more columns that starts after a blank line);
- it is blank, an ATX heading, a table row, or an ADR `Status:` line;
- its width without markdown link and image targets, or bare URLs, is at
  most the limit: a URL cannot be wrapped, so it does not count;
- it has no space in its first `limit` columns (one unbreakable token).

Fences follow CommonMark: an opener is indented at most three spaces and
carries three or more backticks or tildes (a backtick fence's info string
may not contain a backtick); a closer is the same character, at least as
long as the opener, with nothing but whitespace after it. A line indented
four or more columns is never a fence, which is what keeps an indented
code block from swallowing the prose after it.

`spec/report/` is out of scope: reports are session logs that quote
archived task text. Vendored directories are out of scope too.
"""

import argparse
import pathlib
import re
import subprocess
import sys

LIMIT = 80

# Prefixes whose markdown is not subject to the rule.
EXCLUDED = ("spec/report/",)

LINK_TARGET = re.compile(r"\]\([^)]*\)")
AUTOLINK = re.compile(r"<https?://[^>]*>")
BARE_URL = re.compile(r"https?://\S+")

# CommonMark fences: at most three spaces of indent, three or more of one
# character, then an optional info string.
FENCE = re.compile(r"^ {0,3}(?P<fence>`{3,}|~{3,})(?P<info>.*)$")
# An ATX heading needs a space (or the end of the line) after one to six
# hashes; `#1` is a paragraph.
HEADING = re.compile(r"#{1,6}(?:[ \t]|$)")
# A table row has at least two pipes; a paragraph that starts with one pipe
# is not a row.
TABLE_ROW = re.compile(r"\|.*\|")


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


def is_exempt(line, adr=False):
    """True when the rule does not apply to this line at all."""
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


def is_excluded(name):
    """True when the markdown at `name` is outside the rule."""
    if name.startswith(EXCLUDED):
        return True
    return "vendor" in name.split("/")[:-1]


def markdown_files():
    """Tracked markdown files the rule applies to."""
    listed = subprocess.run(
        ["git", "ls-files", "-z", "*.md"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    for name in listed.split("\0"):
        if not name or is_excluded(name):
            continue
        yield pathlib.Path(name)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--limit", type=int, default=LIMIT, help=f"column limit (default {LIMIT})"
    )
    args = parser.parse_args(argv)

    findings = []
    files = 0
    for path in markdown_files():
        files += 1
        text = path.read_text(encoding="utf-8")
        adr = path.parent.name == "adr"
        for number, width, line in violations(text, args.limit, adr=adr):
            findings.append(f"{path}:{number}:{args.limit + 1}: {width} columns")
    if findings:
        print("\n".join(findings))
        print(
            f"\n{len(findings)} line(s) over {args.limit} columns; "
            "wrap the prose or see spec/docs/conventions.md"
        )
        return 1
    print(f"ok: {files} markdown files, no prose line over {args.limit} columns")
    return 0


if __name__ == "__main__":
    sys.exit(main())
