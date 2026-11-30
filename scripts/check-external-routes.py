#!/usr/bin/env python3
"""Pre-merge check: every route that attaches to the `external` gateway is allow-listed.

The external gateway accepts routes from every namespace, so one
`parentRefs: [{name: external}]` in the wrong place publishes an app with public DNS.
This walks every YAML file under kubernetes/ for a `parentRefs` list that names the
`external` gateway (an HTTPRoute, or the `route:` block of an app-template HelmRelease)
and compares what it finds with scripts/external-routes.allowlist.

- A route that is not listed fails the check: add it to the list in the same PR, so a
  reviewer sees that it becomes public.
- A listed route that no longer exists fails too: remove the stale line.

Runs without a cluster. Exit status 1 with one line per problem, 0 when everything passes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path("kubernetes")
ALLOWLIST = Path("scripts/external-routes.allowlist")
GATEWAY = "external"
NAMES_GATEWAY = re.compile(rf"^\s*(?:-\s*)?name:\s*[\"']?{GATEWAY}[\"']?\s*(?:#.*)?$", re.M)


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates custom tags (Authentik's !Env, !Find, ...)."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def walk(node, path: tuple[str, ...]):
    """Yield (path, parentRefs) for every `parentRefs` list under node."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "parentRefs" and isinstance(value, list):
                yield path, value
            else:
                yield from walk(value, path + (str(key),))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from walk(value, path + (str(i),))


def targets_external(refs: list) -> bool:
    return any(
        isinstance(r, dict)
        and r.get("name") == GATEWAY
        and r.get("kind", "Gateway") == "Gateway"
        for r in refs
    )


def found_routes() -> set[str]:
    found = set()
    for file in sorted(ROOT.rglob("*.y*ml")):
        if file.suffix not in (".yaml", ".yml"):
            continue
        try:
            docs = list(yaml.load_all(file.read_text(), Loader=Loader))
        except yaml.YAMLError:
            # Not plain YAML (templated or unusual). A file we cannot parse could hide a
            # route, so fall back to a text match for `name: external` and fail on a hit.
            if NAMES_GATEWAY.search(file.read_text()):
                found.add(f"UNPARSEABLE {file}")
            continue
        for doc in docs:
            if not isinstance(doc, dict):
                continue
            kind = doc.get("kind", "?")
            name = (doc.get("metadata") or {}).get("name", "?")
            for path, refs in walk(doc, ()):
                if targets_external(refs):
                    found.add(f"{file} {kind}/{name} {'.'.join(path)}")
    return found


def allowed_routes() -> set[str]:
    allowed = set()
    for line in ALLOWLIST.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            allowed.add(" ".join(line.split()))
    return allowed


def main() -> int:
    found, allowed = found_routes(), allowed_routes()
    problems = []
    for entry in sorted(found - allowed):
        if entry.startswith("UNPARSEABLE"):
            problems.append(f"{entry}: cannot be parsed and names `{GATEWAY}`; fix the YAML or list it")
        else:
            problems.append(
                f"not allow-listed: {entry}\n"
                f"  This route attaches to the public `{GATEWAY}` gateway. If that is intended, "
                f"add the line above to {ALLOWLIST}; otherwise use the `internal` gateway."
            )
    for entry in sorted(allowed - found):
        problems.append(f"stale allow-list line (no such route any more): {entry}")
    for p in problems:
        print(p)
    if not problems:
        print(f"ok: {len(found)} external routes, all allow-listed")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
