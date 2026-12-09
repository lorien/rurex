#!/usr/bin/env python3
"""Check that markdown prose wraps at 80 columns.

The rule and its exemptions live in `spec/docs/conventions.md`; this
script is the enforcement. It is a lint, not a formatter: it reports the
lines that break the rule and never rewrites text, so it cannot fight a
hand-formatted table or split a link.

A line is exempt when any of these holds:

- it is inside a fenced code block (``` or ~~~), or indented four or more
  columns (an indented code block: file trees, shell commands);
- it is blank, a heading, a table row, or an ADR `Status:` line;
- its width without markdown link and image targets, or bare URLs, is at
  most the limit: a URL cannot be wrapped, so it does not count;
- it has no space in its first `limit` columns (one unbreakable token).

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


def measured_width(line):
    """Width counted for the rule: link and image targets do not count."""
    line = LINK_TARGET.sub("]", line)
    line = AUTOLINK.sub("", line)
    line = BARE_URL.sub("", line)
    return len(line)


def is_exempt(line):
    """True when the rule does not apply to this line at all."""
    stripped = line.lstrip()
    # A tab indents to the next multiple of four, as CommonMark counts it.
    if len(line[: len(line) - len(stripped)].expandtabs(4)) >= 4:
        return True
    if not stripped:
        return True
    if stripped.startswith("#") or stripped.startswith("|"):
        return True
    if line.startswith("Status:"):
        return True
    return False


def violations(text, limit=LIMIT):
    """(line number, width, text) for every line that breaks the rule."""
    out = []
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        marker = stripped[:3]
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        if marker in ("```", "~~~"):
            fence = marker
            continue
        if is_exempt(line):
            continue
        width = measured_width(line)
        if width <= limit:
            continue
        if " " not in line[:limit]:
            continue
        out.append((number, width, line))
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
        for number, width, line in violations(text, args.limit):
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
