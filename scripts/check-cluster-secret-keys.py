#!/usr/bin/env python3
"""Pre-merge check: every cluster-wide variable a manifest uses is a key of the live store.

Flux substitutes `${VAR}` from the `cluster-secrets` Secret with strict envsubst. A variable
the Secret lacks makes the post-build step fail for every Kustomization that uses it, and
flux-local cannot see it because its CI fixture supplies placeholders for them.

This collects every `${VAR}` under kubernetes/ where VAR is `SECRET_*` or a key that the
fixture in .github/workflows/flux-local.yaml supplies, and compares the names with the
committed list scripts/cluster-secrets.keys (names only, never values).

Ignored: `$${VAR}` (escaped), `${VAR:-default}` style references (they cannot fail), any
name set in `postBuild.substitute` by every Kustomization that substitutes the file, and
uses of generator inputs marked with `kustomize.toolkit.fluxcd.io/substitute: disabled`.

Runs without a cluster. Exit status 1 with one line per unknown key, 0 when all pass.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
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
        if set(item) - {"id", "docker", "maxRunners", "disabled"}:
            errors.append(f"{where}: expected id and optional docker, maxRunners, disabled")
            continue
        if type(slot) is not int or f"RUNNERS_REPO_{slot}_URL" not in reserved or slot in seen:
            errors.append(f"{where}: use a unique numeric id reserved for valuesFrom in {KEYS}")
            continue
        seen.add(slot)
        if any(type(item.get(flag, False)) is not bool for flag in ("docker", "disabled")):
            errors.append(f"{where}: docker and disabled must be booleans")
        elif not item.get("disabled"):
            listeners += 2 if item.get("docker") else 1
        maximum = item.get("maxRunners", 2)
        if type(maximum) is not int or maximum < 0:
            errors.append(f"{where}: maxRunners must be a non-negative integer")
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


KUSTOMIZATION_NAMES = {"kustomization.yaml", "kustomization.yml", "Kustomization"}
SKIP_ANNOTATION = "kustomize.toolkit.fluxcd.io/substitute"


@dataclass
class BuildInputs:
    # Paths include directories, ordinary resources and inputs to enabled generators.
    paths: set[Path] = field(default_factory=set)
    literal_files: set[Path] = field(default_factory=set)


def annotations(options):
    value = options.get("annotations") if isinstance(options, dict) else None
    return value if isinstance(value, dict) else {}


def kustomize_inputs() -> dict[Path, BuildInputs]:
    """Record both ways a build can use a file, by the directory declaring each use."""
    inputs = {}
    for file in files():
        if file.name not in KUSTOMIZATION_NAMES:
            continue
        directory = file.parent.resolve()
        declared = inputs.setdefault(directory, BuildInputs())
        try:
            doc = yaml.load(file.read_text(), Loader=Loader)
        except (yaml.YAMLError, UnicodeDecodeError):
            continue
        if not isinstance(doc, dict):
            continue
        for key in ("resources", "components"):
            declared.paths.update((directory / str(entry)).resolve() for entry in doc.get(key) or [])

        shared = annotations(doc.get("generatorOptions"))
        for gen in (doc.get("configMapGenerator") or []) + (doc.get("secretGenerator") or []):
            if not isinstance(gen, dict):
                continue
            own = annotations(gen.get("options"))
            annotation = own.get(SKIP_ANNOTATION, shared.get(SKIP_ANNOTATION))
            paths = declared.literal_files if annotation == "disabled" else declared.paths
            for entry in gen.get("files") or []:
                paths.add((directory / str(entry).split("=", 1)[-1]).resolve())
            paths.update((directory / str(entry)).resolve() for entry in gen.get("envs") or [])
    return inputs


def implicit_resources(base: Path, inputs: dict[Path, BuildInputs]):
    """Flux discovers YAML resources under a base with no Kustomize file."""
    for root, dirs, names in os.walk(base):
        directory = Path(root)
        kustomizations = [name for name in dirs if directory / name in inputs]
        dirs[:] = [name for name in dirs if name not in kustomizations]
        yield from (directory / name for name in kustomizations)
        yield from (directory / name for name in names if Path(name).suffix in (".yaml", ".yml"))


def built(base: Path, components, inputs: dict[Path, BuildInputs]) -> BuildInputs:
    """Follow resources and components transitively for one Flux Kustomization."""
    build = BuildInputs()
    todo = [base]
    todo.extend(base / str(entry) for entry in components or [])
    if base not in inputs:
        todo.extend(implicit_resources(base, inputs))
    while todo:
        path = todo.pop().resolve()
        if path in build.paths or not path.exists():
            continue
        build.paths.add(path)
        if path in inputs:
            todo.extend(inputs[path].paths)
            build.literal_files.update(inputs[path].literal_files)
    return build


def consumers(inputs: dict[Path, BuildInputs]) -> list[tuple[BuildInputs, set[str]]]:
    """Inputs and names set locally for each Flux Kustomization."""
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
                scopes.append((built(base, components, inputs), {str(k) for k in mapping}))
    return scopes


def references(checked) -> dict[str, list[str]]:
    """Map each checked variable name to the files that reference it."""
    found: dict[str, list[str]] = {}
    for file in files():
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
    inputs = kustomize_inputs()
    scopes = consumers(inputs)
    literal_files = set().union(*(item.literal_files for item in inputs.values()))
    declared_paths = set().union(*(item.paths for item in inputs.values()))

    def checked(name: str, file: Path) -> bool:
        if name in PATCHED_AWAY or not (name.startswith("SECRET_") or name in fixture):
            return False
        here = file.resolve()
        # A generator input needs a tracked use. Sharing a directory with other
        # resources does not make the input an ordinary resource.
        mine = [names for build, names in scopes
                if here in build.paths or (here not in literal_files and here.parent in build.paths)]
        if mine:
            return any(name not in names for names in mine)
        if any(here in build.literal_files for build, _ in scopes):
            return False
        # Also scan files outside the Flux build graph, unless their only declared use is literal.
        return here not in literal_files or here in declared_paths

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
