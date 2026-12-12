#!/usr/bin/env python3
"""Pre-merge check: every cluster-wide variable a manifest uses is a key of the live store.

Flux substitutes `${VAR}` from the `cluster-secrets` Secret with strict envsubst. A variable
the Secret lacks makes the post-build step fail for every Kustomization that uses it, and
flux-local cannot see it because its CI fixture supplies placeholders for them.

This collects every `${VAR}` under kubernetes/ where VAR is `SECRET_*` or a key that the
fixture in .github/workflows/flux-local.yaml supplies, and compares the names with the
committed list scripts/cluster-secrets.keys (names only, never values).

Ignored: `$${VAR}` (escaped), `${VAR:-default}` style references (they cannot fail), any
name set in `postBuild.substitute` by every Kustomization that builds the file (a file shared with a Kustomization that lacks the name still needs the key), and files that a configMapGenerator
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
RUNNER_SETS = ROOT / "apps/actions-runners/scale-sets/app/resourceset.yaml"

# `${NAME}` not preceded by `$` (an escaped `$${NAME}` stays literal after envsubst), and
# not followed by a default operator (`:-`, `-`, `:=`, `=`), which cannot fail when unset.
REFERENCE = re.compile(r"(?<!\$)\$\{([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])(?!:?[-=])")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FIXTURE_KEY = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_]*):", re.M)

# Referenced in a base manifest but replaced by a patch before Flux substitutes, so it never
# reaches envsubst: components/keda/prometheus-scaler sets `query: ${SCALER_QUERY}` and `name: ${SCALER_SILENT}${APP}`, and
# components/keda/nfs-scaler patches both values away for every app that uses it.
PATCHED_AWAY = {"SCALER_QUERY", "SCALER_SILENT"}

HELP = """
Add the key to the secret store first, then add its name to scripts/cluster-secrets.keys
in the same PR, and put the store step in the PR body. Without the key in the live
Secret, Flux fails every Kustomization that uses it after merge."""


class Loader(yaml.SafeLoader):
    """SafeLoader that tolerates custom tags (Authentik's !Env, !Find, ...)."""


Loader.add_multi_constructor("!", lambda loader, suffix, node: None)


def read_keys(path: Path) -> tuple[set[str], set[str]]:
    keys, reserved = set(), set()
    for line in path.read_text().splitlines():
        name, _, note = line.partition("#")
        # Reserved runner URLs are read by individual HelmReleases. They
        # are not guaranteed to exist for strict Kustomization substitution.
        if name.strip():
            target = reserved if note.strip() == "valuesFrom only" else keys
            target.add(name.strip())
    return keys, reserved


def fixture_keys(path: Path) -> list[set[str]]:
    """Names in each CI fixture, without reading the values."""
    return [
        set(FIXTURE_KEY.findall(re.split(r"\n\s*EOF\b", block, maxsplit=1)[0]))
        for block in path.read_text().split("stringData:")[1:]
    ]


def check_runner_inputs(reserved: set[str], fixtures: list[set[str]]) -> list[str]:
    """Flux Local sees the ResourceSet, not the generated valuesFrom references."""
    errors = []
    for key in sorted(reserved):
        if len(fixtures) != 2 or not all(key in fixture for fixture in fixtures):
            errors.append(f"{WORKFLOW}: {key} must appear in both fixtures")
    if not RUNNER_SETS.exists():
        return errors
    inputs = yaml.safe_load(RUNNER_SETS.read_text())["spec"].get("inputs")
    if not isinstance(inputs, list) or not inputs:
        return errors + [f"{RUNNER_SETS}: keep one disabled input when no slots are active"]
    seen = set()
    listeners = 1  # The original repository Docker set remains hand-managed.
    fixed = {
        1: {"url": "${RUNNERS_REPO_1_URL}", "maxRunners": 4},
        2: {"url": "${RUNNERS_REPO_2_URL}", "maxRunners": 4},
        "org": {"url": "${RUNNERS_BR_ORG_URL}"},
    }
    for index, item in enumerate(inputs):
        where = f"{RUNNER_SETS}: inputs[{index}]"
        if not isinstance(item, dict) or type(item.get("id")) not in (int, str):
            errors.append(f"{where}: expected a runner id")
            continue
        slot = item["id"]
        if slot in fixed:
            if item != {"id": slot, **fixed[slot]} or slot in seen:
                errors.append(f"{where}: duplicate or changed fixed runner input {slot}")
            seen.add(slot)
            listeners += 1
            continue
        if set(item) - {"id", "docker", "maxRunners", "dockerMaxRunners", "disabled"}:
            errors.append(f"{where}: expected id and optional docker, maxRunners, dockerMaxRunners, disabled")
            continue
        if type(slot) is not int or f"RUNNERS_REPO_{slot}_URL" not in reserved or slot in seen:
            errors.append(f"{where}: use a unique numeric id reserved for valuesFrom in {KEYS}")
            continue
        seen.add(slot)
        if any(type(item.get(flag, False)) is not bool for flag in ("docker", "disabled")):
            errors.append(f"{where}: docker and disabled must be booleans")
        elif not item.get("disabled"):
            listeners += 2 if item.get("docker") else 1
        if "dockerMaxRunners" in item and item.get("docker") is not True:
            errors.append(f"{where}: dockerMaxRunners requires docker: true")
        for key in ("maxRunners", "dockerMaxRunners"):
            if key in item and (type(item[key]) is not int or item[key] < 0):
                errors.append(f"{where}: {key} must be a non-negative integer")
    if listeners > 25:
        errors.append(f"{RUNNER_SETS}: {listeners} listeners exceed the budget of 25 "
                      "under the actions-runners ResourceQuota")
    return errors


def walk(node):
    """Yield (spec.path, spec.components, substitute names) for every Flux Kustomization.

    Kustomizations without postBuild.substitute are yielded too (empty names): they still
    consume the manifests they build, and for those every cluster-wide name must be a key.
    """
    if isinstance(node, dict):
        spec = node.get("spec")
        if node.get("kind") == "Kustomization" and isinstance(spec, dict) and spec.get("path"):
            post = spec.get("postBuild")
            sub = post.get("substitute") if isinstance(post, dict) else None
            yield spec["path"], spec.get("components"), (sub if isinstance(sub, dict) else {})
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
    """Directories and individual files built (see `built`); files are listed as themselves."""
    return built(base, components)


def built(base: Path, components=None) -> set[Path]:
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
                    if target.is_dir():
                        todo.append(target)
                    elif target.is_file():
                        seen.add(target)
    return seen


def consumers() -> list[tuple[set[Path], set[str]]]:
    """(directories built, names set locally) for each Flux Kustomization.

    A name is local to a consumer only for the files it builds (its spec.path and what that
    pulls in). A file built by several Kustomizations needs the cluster-wide key unless every
    one of them sets the name itself.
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
                base = Path(str(path)).resolve()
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
    allowed, reserved = read_keys(KEYS)
    bad = sorted(n for n in allowed | reserved if not NAME.match(n))
    if bad:
        print(f"{KEYS}: not a variable name: {', '.join(bad)}")
        return 1
    overlap = allowed & reserved
    if overlap:
        print(f"{KEYS}: duplicate live and valuesFrom-only keys. "
              f"Keep only the marked entry for {', '.join(sorted(overlap))}.")
        return 1
    fixtures = fixture_keys(WORKFLOW)
    problems = check_runner_inputs(reserved, fixtures)
    if problems:
        print("\n".join(problems))
        return 1
    fixture = set().union(*fixtures)
    scopes = consumers()

    def checked(name: str, file: Path) -> bool:
        if name in PATCHED_AWAY or not (name.startswith("SECRET_") or name in fixture):
            return False
        here = file.resolve()
        mine = [names for dirs, names in scopes if here in dirs or here.parent in dirs]
        return not mine or any(name not in names for names in mine)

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
