#!/usr/bin/env python3
"""Pre-merge check: every cluster-wide variable a manifest uses is a key of the live store.

Flux substitutes `${VAR}` from the `cluster-secrets` Secret with strict envsubst. A variable
the Secret lacks makes the post-build step fail for every Kustomization that uses it, and
flux-local cannot see it because its CI fixture supplies placeholders for them.

This collects every `${VAR}` under kubernetes/ where VAR is `SECRET_*` or a key that the
fixture in .github/workflows/flux-local.yaml supplies, and compares the names with the
committed list scripts/cluster-secrets.keys (names only, never values).

Ignored: `$${VAR}` (escaped), `${VAR:-default}` style references (they cannot fail), any
name a Kustomization sets in its own `postBuild.substitute` (only for the files it builds), and files that a configMapGenerator
marks with `kustomize.toolkit.fluxcd.io/substitute: disabled` (Flux leaves them literal).

Runs without a cluster. Exit status 1 with one line per unknown key, 0 when all pass.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

ROOT = Path("kubernetes")
KEYS = Path("scripts/cluster-secrets.keys")
WORKFLOW = Path(".github/workflows/flux-local.yaml")

# `${NAME}` not preceded by `$` (an escaped `$${NAME}` stays literal after envsubst), and
# not followed by a default operator (`:-`, `-`, `:=`, `=`), which cannot fail when unset.
REFERENCE = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])(?!:?[-=])")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FIXTURE_KEY = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_]*):", re.M)

# Referenced in a base manifest but replaced by a patch before Flux substitutes, so it never
# reaches envsubst: components/keda/prometheus-scaler sets `query: ${SCALER_QUERY}` and
# components/keda/nfs-scaler patches the value away for every app that uses it.
PATCHED_AWAY = {"SCALER_QUERY"}

HELP = """
Add the key to the secret store first, then add its name to scripts/cluster-secrets.keys
in the same PR, and put the store step in the PR body. Without the key in the live
Secret, Flux fails every Kustomization that uses it after merge."""


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates custom tags (Authentik's !Env, !Find, ...)."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def read_keys(path: Path) -> set[str]:
    keys = set()
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            keys.add(line)
    return keys


def fixture_keys(path: Path) -> set[str]:
    """Names in the first `stringData:` block of the CI fixture (values are not read)."""
    text = path.read_text()
    start = text.find("stringData:")
    if start == -1:
        return set()
    block = text[start + len("stringData:"):]
    end = block.find("\n          EOF")
    if end != -1:
        block = block[:end]
    return set(FIXTURE_KEY.findall(block))


def walk(node):
    """Yield (spec.path, spec.components, postBuild.substitute) for every Kustomization under node."""
    if isinstance(node, dict):
        spec = node.get("spec")
        if isinstance(spec, dict):
            post = spec.get("postBuild")
            if isinstance(post, dict) and isinstance(post.get("substitute"), dict):
                yield spec.get("path"), spec.get("components"), post["substitute"]
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from walk(value)


def files():
    for file in sorted(ROOT.rglob("*")):
        if file.is_file():
            yield file


def reachable_dirs(base: Path, components=None) -> set[Path]:
    """Directories a Kustomization at `base` builds: base plus every directory its
    kustomization.yaml files pull in through `resources` and `components`, transitively."""
    seen: set[Path] = set()
    todo = [base]
    for entry in components or []:
        todo.append((base / str(entry)).resolve())
    while todo:
        directory = todo.pop()
        if directory in seen or not directory.is_dir():
            continue
        seen.add(directory)
        for name in ("kustomization.yaml", "kustomization.yml"):
            kfile = directory / name
            if not kfile.is_file():
                continue
            try:
                doc = yaml.load(kfile.read_text(), Loader=Loader)
            except (yaml.YAMLError, UnicodeDecodeError):
                continue
            if not isinstance(doc, dict):
                continue
            for key in ("resources", "components"):
                for entry in doc.get(key) or []:
                    target = (directory / str(entry)).resolve()
                    todo.append(target if target.is_dir() else target.parent)
    return seen


def local_scopes() -> list[tuple[set[Path], set[str]]]:
    """(directories, names) for each Kustomization that sets names in postBuild.substitute.

    A name is local only to the files that Kustomization builds (its spec.path and what that
    pulls in); the same name used under another Kustomization is still a cluster-wide reference.
    """
    scopes = []
    for file in files():
        if file.suffix not in (".yaml", ".yml"):
            continue
        try:
            docs = list(yaml.load_all(file.read_text(), Loader=Loader))
        except (yaml.YAMLError, UnicodeDecodeError):
            continue
        for doc in docs:
            for path, components, mapping in walk(doc):
                base = Path(str(path)).resolve() if path else file.parent.resolve()
                scopes.append((reachable_dirs(base, components), {str(k) for k in mapping}))
    return scopes


SKIP_ANNOTATION = "kustomize.toolkit.fluxcd.io/substitute"


def disabled(annotations) -> bool:
    return isinstance(annotations, dict) and annotations.get(SKIP_ANNOTATION) == "disabled"


def unsubstituted_files() -> set[Path]:
    """Generator files that Flux does not substitute, from each kustomization.yaml."""
    skipped = set()
    for file in files():
        if file.name != "kustomization.yaml":
            continue
        try:
            doc = yaml.load(file.read_text(), Loader=Loader)
        except (yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(doc, dict):
            continue
        shared = disabled((doc.get("generatorOptions") or {}).get("annotations"))
        for gen in (doc.get("configMapGenerator") or []) + (doc.get("secretGenerator") or []):
            if not isinstance(gen, dict):
                continue
            own = gen.get("options") or {}
            if shared or disabled(own.get("annotations")):
                for entry in gen.get("files") or []:
                    path = str(entry).split("=", 1)[-1]
                    skipped.add((file.parent / path).resolve())
    return skipped


def references(checked) -> dict[str, list[str]]:
    """Map each checked variable name to the files that reference it."""
    found: dict[str, list[str]] = {}
    skipped = unsubstituted_files()
    for file in files():
        if file.resolve() in skipped:
            continue
        try:
            text = file.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        for name in sorted(set(REFERENCE.findall(text))):
            if checked(name, file):
                found.setdefault(name, []).append(str(file))
    return found


def main() -> int:
    allowed = read_keys(KEYS)
    bad = sorted(n for n in allowed if not NAME.match(n))
    if bad:
        print(f"{KEYS}: not a variable name: {', '.join(bad)}")
        return 1
    fixture = fixture_keys(WORKFLOW)
    scopes = local_scopes()

    def checked(name: str, file: Path) -> bool:
        if name in PATCHED_AWAY or not (name.startswith("SECRET_") or name in fixture):
            return False
        here = file.resolve()
        return not any(name in names and here.parent in dirs for dirs, names in scopes)

    problems = []
    for name, where in sorted(references(checked).items()):
        if name not in allowed:
            shown = ", ".join(where[:3]) + (f" (+{len(where) - 3} more)" if len(where) > 3 else "")
            problems.append(f"unknown cluster-secrets key {name}: used in {shown}")
    if problems:
        print("\n".join(problems))
        print(HELP)
        return 1
    print(f"ok: every cluster-wide variable is in {KEYS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
