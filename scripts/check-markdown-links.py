#!/usr/bin/env python3
"""Pre-merge check: relative links in tracked Markdown files point at files that exist.

Scans every `*.md` file tracked by git (or, outside a git checkout, found under the
current directory) for inline links and images `[text](target)` and for reference
definitions `[label]: target`. External links (`scheme:`), mail links, in-page anchors
and absolute `/` paths are skipped. A relative target is resolved against the folder of
the file that holds it; `#fragment` and `?query` are dropped, and the path must exist.
Fenced code blocks and inline code spans are ignored.

It also checks that `docs/README.md` links to every other file under `docs/` and
`docs/adr/`, so the operator index stays complete.

Runs without a cluster. Exit status 1 with one `file:line: target` line per broken
link, 0 when everything passes.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

INLINE = re.compile(r"!?\[((?:[^\[\]]|\[[^\]]*\])*)\]\(\s*(<[^>]*>|[^)\s]*)[^)]*\)")
REFERENCE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
CODE_SPAN = re.compile(r"(`+).*?\1")
FENCE = re.compile(r"^\s{0,3}(```+|~~~+)(.*)$")
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def markdown_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z", "--", "*.md"],
            check=True, capture_output=True, text=True,
        ).stdout
        files = [Path(p) for p in out.split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        files = [p for p in Path(".").rglob("*.md") if ".git" not in p.parts]
    return sorted(p for p in files if p.is_file())


def inline_targets(line: str):
    """Yield the destination of every inline link, including links nested in a label."""
    for match in INLINE.finditer(line):
        yield match.group(2)
        yield from inline_targets(match.group(1))


def targets(text: str):
    """Yield (line number, link target) for every link outside code."""
    fence = None
    for number, line in enumerate(text.splitlines(), 1):
        match = FENCE.match(line)
        if match:
            run, rest = match.group(1), match.group(2)
            if fence is None:
                fence = run
                continue
            # A closing fence uses the same character, is at least as long as the
            # opening one and carries no info string.
            if run[0] == fence[0] and len(run) >= len(fence) and not rest.strip():
                fence = None
            continue
        if fence:
            continue
        line = CODE_SPAN.sub("", line)
        for found in inline_targets(line):
            yield number, found
        reference = REFERENCE.match(line)
        if reference:
            yield number, reference.group(1)


def broken(path: Path):
    for number, target in targets(path.read_text(encoding="utf-8")):
        target = target.strip("<>")
        if not target or target.startswith(("#", "/")) or SCHEME.match(target):
            continue
        relative = unquote(re.split(r"[#?]", target, maxsplit=1)[0])
        if relative and not (path.parent / relative).exists():
            yield number, target


INDEX = Path("docs/README.md")


def unindexed(files: list[Path]):
    """Yield docs that the operator index does not link to."""
    if not INDEX.is_file():
        return
    linked = {
        (INDEX.parent / unquote(re.split(r"[#?]", t, maxsplit=1)[0])).resolve()
        for _, t in targets(INDEX.read_text(encoding="utf-8"))
        if not SCHEME.match(t)
    }
    for path in files:
        in_docs = path.parent in (INDEX.parent, INDEX.parent / "adr")
        if in_docs and path != INDEX and path.resolve() not in linked:
            yield path


def main() -> int:
    files = markdown_files()
    problems = [
        f"{path}:{number}: broken link {target}"
        for path in files
        for number, target in broken(path)
    ]
    problems += [f"{path}: not listed in {INDEX}" for path in unindexed(files)]
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
