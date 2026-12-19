#!/usr/bin/env python3
"""Pre-merge check: ADR numbers under docs/adr/ are unique and have no gaps.

Every ADR is a file `docs/adr/NNNN-title.md` with a four-digit number. The numbers
must run 0001, 0002, ... without a duplicate or a skipped number, so two PRs that pick
the same number are caught: a check that passed before the other PR merged needs a
re-run (merge main) before this PR merges, and the run on `main` turns red if a clash
lands anyway. A Markdown file in `docs/adr/` whose name
starts with digits but not in the `NNNN-` form is reported too.

Runs from the repository root without a cluster. Exit status 1 with one line per
problem naming the offending files, 0 when the numbers are clean.
"""

from __future__ import annotations

import re
import sys
from collections import defaultdict
from pathlib import Path

ADR_DIR = Path("docs/adr")
NUMBERED = re.compile(r"^(\d{4})-.+\.md$")
DIGITS = re.compile(r"^\d")


def problems(directory: Path = ADR_DIR) -> list[str]:
    found: list[str] = []
    by_number: dict[int, list[Path]] = defaultdict(list)
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.md")):
        match = NUMBERED.match(path.name)
        if match:
            by_number[int(match.group(1))].append(path)
        elif DIGITS.match(path.name):
            found.append(f"{path}: name must be NNNN-title.md (four-digit number)")
    for number, paths in sorted(by_number.items()):
        if len(paths) > 1:
            names = ", ".join(str(p) for p in paths)
            found.append(f"duplicate ADR number {number:04d}: {names}")
    if by_number:
        missing = sorted(set(range(1, max(by_number) + 1)) - set(by_number))
        for number in missing:
            after = min(n for n in by_number if n > number)
            names = ", ".join(str(p) for p in by_number[after])
            found.append(f"skipped ADR number {number:04d}: next is {names}")
    return found


def main() -> int:
    found = problems()
    for problem in found:
        print(problem)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
