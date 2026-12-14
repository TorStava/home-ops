#!/usr/bin/env python3
"""Pre-merge check: every cluster-wide variable a manifest uses is a key of the live store.

Flux substitutes `${VAR}` from the `cluster-secrets` Secret with strict envsubst. A variable
the Secret lacks makes the post-build step fail for every Kustomization that uses it, and
flux-local cannot see it because its CI fixture supplies placeholders for them.

This collects every `${VAR}` under kubernetes/ where VAR is `SECRET_*` or a key that the
fixture in .github/workflows/flux-local.yaml supplies, and compares the names with the
committed list scripts/cluster-secrets.keys (names only, never values).

Ignored: `$${VAR}` (escaped), `${VAR:-default}` style references (they cannot fail), any
name set in `postBuild.substitute` by every Kustomization that substitutes the reference,
base64-encoded Secret generator inputs, and resources with substitution disabled.

Runs without a cluster. Exit status 1 with one line per unknown key, 0 when all pass.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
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
    listeners = 0
    fixed = {
        1: {"url": "${RUNNERS_REPO_1_URL}", "maxRunners": 1},
        2: {"url": "${RUNNERS_REPO_2_URL}", "docker": True, "maxRunners": 1, "dockerMaxRunners": 1, "hostDisk": True},
        "org": {"url": "${RUNNERS_BR_ORG_URL}", "maxRunners": 1, "dockerMaxRunners": 1, "hostDisk": True},
    }
    dind_limits = {
        "dindCpuLimit": (r"[1-9][0-9]*", '"6"'),
        "dindMemoryLimit": (r"[1-9][0-9]*Gi", "12Gi"),
    }
    docker_options = {"dockerMaxRunners", *dind_limits}
    allowed = {"id", "docker", "maxRunners", "disabled"} | docker_options | {"hostDisk"}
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
            listeners += 2 if item.get("docker") else 1
            continue
        if unknown := set(item) - allowed:
            errors.append(f"{where}: unknown runner options {unknown}")
            continue
        if type(slot) is not int or f"RUNNERS_REPO_{slot}_URL" not in reserved or slot in seen:
            errors.append(f"{where}: use a unique numeric id reserved for valuesFrom in {KEYS}")
            continue
        seen.add(slot)
        if any(type(item.get(flag, False)) is not bool for flag in ("docker", "disabled", "hostDisk")):
            errors.append(f"{where}: docker, disabled and hostDisk must be booleans")
        elif not item.get("disabled"):
            listeners += 2 if item.get("docker") else 1
        if item.get("docker") is not True:
            for key in sorted((docker_options | {"hostDisk"}).intersection(item)):
                errors.append(f"{where}: {key} requires docker: true")
        for key, (pattern, example) in dind_limits.items():
            if key in item and (not isinstance(item[key], str) or not re.fullmatch(pattern, item[key])):
                errors.append(f"{where}: {key} must be a positive whole quantity like {example}")
        for key in ("maxRunners", "dockerMaxRunners"):
            if key in item and (type(item[key]) is not int or item[key] < 0):
                errors.append(f"{where}: {key} must be a non-negative integer")
    if listeners > 25:
        errors.append(f"{RUNNER_SETS}: {listeners} listeners exceed the budget of 25 "
                      "under the actions-runners ResourceQuota")
    return errors


def walk(node):
    """Yield the spec and substitute names for every Flux Kustomization.

    Kustomizations without postBuild.substitute are yielded too (empty names): they still
    consume the manifests they build, and for those every cluster-wide name must be a key.
    """
    if isinstance(node, dict):
        spec = node.get("spec")
        if node.get("kind") == "Kustomization" and isinstance(spec, dict) and spec.get("path"):
            post = spec.get("postBuild")
            sub = post.get("substitute") if isinstance(post, dict) else None
            yield spec, (sub if isinstance(sub, dict) else {})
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
SUBSTITUTE = "kustomize.toolkit.fluxcd.io/substitute"


# An overlay can replace an annotation without replacing a label, or vice versa.
Settings = dict[str, str]


def settings(metadata) -> Settings:
    result = {}
    if isinstance(metadata, dict):
        for key in ("annotations", "labels"):
            values = metadata.get(key)
            if isinstance(values, dict) and SUBSTITUTE in values:
                result[key] = values[SUBSTITUTE]
    return result


def transformations(doc: dict) -> Settings:
    result = settings({"annotations": doc.get("commonAnnotations"), "labels": doc.get("commonLabels")})
    for label in doc.get("labels") or []:
        if isinstance(label, dict):
            result.update(settings({"labels": label.get("pairs")}))
    return result


@dataclass
class Kustomization:
    paths: set[Path] = field(default_factory=set)
    patches: set[Path] = field(default_factory=set)
    overrides: Settings = field(default_factory=dict)
    needs_render: bool = False
    # None denotes a Secret, whose data is base64-encoded before substitution.
    generators: list[tuple[set[Path], Settings | None]] = field(default_factory=list)


@dataclass
class BuildInputs:
    # The same base can be reached through overlays with different settings.
    paths: dict[Path, list[Settings]] = field(default_factory=dict)
    config_files: set[Path] = field(default_factory=set)
    literal_files: set[Path] = field(default_factory=set)
    rendered_keys: set[str] | None = None


def documents(source: Path | str):
    """Read YAML documents from a manifest file or inline generator definition."""
    try:
        text = source.read_text() if isinstance(source, Path) else source
        yield from yaml.load_all(text, Loader=Loader)
    except (OSError, yaml.YAMLError, UnicodeDecodeError):
        return


def generator_documents(directory: Path, entry: str, inputs: dict[Path, Kustomization]):
    """Kustomize accepts inline plugins, plugin files and directories of resources."""
    if "\n" in entry or entry.lstrip().startswith("{"):
        yield from documents(entry)
        return
    path = (directory / entry).resolve()
    if path in inputs:
        for resource in built(path, None, inputs).paths:
            if resource.is_file():
                yield from documents(resource)
    elif path.is_file():
        yield from documents(path)


def generators(directory: Path, doc: dict, inputs: dict[Path, Kustomization]):
    """Yield generators with their metadata before overlay transformations."""
    for key in ("configMapGenerator", "secretGenerator"):
        for gen in doc.get(key) or []:
            if not isinstance(gen, dict):
                continue
            if gen.get("env"):
                gen = {**gen, "envs": [*(gen.get("envs") or []), gen["env"]]}
            options = settings(doc.get("generatorOptions")) | settings(gen.get("options"))
            yield gen, options if key == "configMapGenerator" else None

    # Built-in plugins use only their own options, even with generatorOptions set.
    for entry in doc.get("generators") or []:
        for gen in generator_documents(directory, str(entry), inputs):
            if not isinstance(gen, dict) or gen.get("apiVersion") != "builtin":
                continue
            if gen.get("kind") in ("ConfigMapGenerator", "SecretGenerator"):
                yield gen, settings(gen.get("options")) if gen["kind"] == "ConfigMapGenerator" else None


def kustomize_inputs() -> dict[Path, Kustomization]:
    """Resolve resources first since generators can refer to other Kustomizations."""
    inputs = {}
    declarations = {}
    for file in files():
        if file.name not in KUSTOMIZATION_NAMES:
            continue
        directory = file.parent.resolve()
        declared = inputs.setdefault(directory, Kustomization())
        doc = next(documents(file), None)
        if not isinstance(doc, dict):
            continue
        declarations[directory] = doc
        declared.overrides = transformations(doc)
        declared.needs_render = doc.get("kind") == "Component" and bool(declared.overrides)
        for field in ("patches", "patchesJson6902", "patchesStrategicMerge"):
            for patch in doc.get(field) or []:
                # A patch can drop an entire metadata map without naming the setting.
                declared.needs_render = True
                path = patch.get("path") if isinstance(patch, dict) else patch
                if path and "\n" not in str(path) and not str(path).lstrip().startswith("{"):
                    declared.patches.add((directory / str(path)).resolve())
        for key in ("resources", "bases", "components"):
            declared.paths.update((directory / str(entry)).resolve() for entry in doc.get(key) or [])

    for directory, doc in declarations.items():
        declared = inputs[directory]
        for gen, options in generators(directory, doc, inputs):
            declared.needs_render |= gen.get("behavior") in ("merge", "replace")
            paths = {(directory / str(entry).split("=", 1)[-1]).resolve() for entry in gen.get("files") or []}
            paths.update((directory / str(entry)).resolve() for entry in gen.get("envs") or [])
            declared.generators.append((paths, options))
    return inputs


def implicit_resources(base: Path, inputs: dict[Path, Kustomization]):
    """Flux discovers YAML resources under a base with no Kustomize file."""
    for root, dirs, names in os.walk(base):
        directory = Path(root)
        kustomizations = [name for name in dirs if directory / name in inputs]
        dirs[:] = [name for name in dirs if name not in kustomizations]
        yield from (directory / name for name in kustomizations)
        yield from (directory / name for name in names if Path(name).suffix in (".yaml", ".yml"))


def rendered_keys(base: Path, components, patches, inputs) -> set[str]:
    """Let Kustomize resolve patch targets, component order and generator merges."""
    relative = base.relative_to(ROOT.resolve())
    with tempfile.TemporaryDirectory() as tmp:
        if components or patches or base not in inputs:
            # Flux appends its components and patches to the consumer's own build.
            # Preserve relative paths without writing into the checkout.
            root = shutil.copytree(ROOT, Path(tmp) / ROOT, symlinks=True)
            if base in inputs:
                name = next(name for name in KUSTOMIZATION_NAMES if (base / name).is_file())
                doc = yaml.safe_load((base / name).read_text())
            else:
                name = "kustomization.yaml"
                doc = {"resources": [str(p.relative_to(base)) for p in implicit_resources(base, inputs)]}
            for key, entries in (("components", components), ("patches", patches)):
                if entries:
                    doc[key] = (doc.get(key) or []) + entries
            base = root / relative
            file = base / name
            file.unlink(missing_ok=True)
            file.write_text(yaml.safe_dump(doc))
        result = subprocess.run(
            ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", str(base)],
            capture_output=True, text=True,
        )
        if result.returncode:
            sys.exit(f"Could not render {ROOT / relative} to check substitution. Check the Kustomization.")
    return resource_references(result.stdout, set(REFERENCE.findall(result.stdout)), {})


def built(base: Path, components, inputs: dict[Path, Kustomization], patches=None) -> BuildInputs:
    """Follow resources and components transitively for one Flux Kustomization."""
    build = BuildInputs()
    config_inputs = set()
    render = bool(patches)
    todo = [(base, {})]
    base_settings = inputs[base].overrides if base in inputs else {}
    todo.extend(((base / str(entry)).resolve(), base_settings) for entry in components or [])
    if base not in inputs:
        todo.extend((path.resolve(), {}) for path in implicit_resources(base, inputs))
    while todo:
        path, outer = todo.pop()
        declared = inputs.get(path)
        # Kustomize transforms inner resources first. The outermost value wins.
        overrides = declared.overrides | outer if declared else outer
        if overrides in build.paths.get(path, []) or not path.exists():
            continue
        build.paths.setdefault(path, []).append(overrides)
        if declared:
            render |= declared.needs_render
            todo.extend((child, overrides) for child in declared.paths)
            for patch in declared.patches:
                build.paths.setdefault(patch, []).append(overrides)
            for paths, options in declared.generators:
                if options is not None:
                    config_inputs.update(paths)
                if options is None or "disabled" in (options | overrides).values():
                    build.literal_files.update(paths)
                else:
                    build.config_files.update(paths)
    if render:
        build.rendered_keys = rendered_keys(base, components, patches, inputs)
        build.config_files = config_inputs
    return build


def consumers(inputs: dict[Path, Kustomization]) -> list[tuple[BuildInputs, set[str]]]:
    """Inputs and names set locally for each Flux Kustomization."""
    scopes = []
    for file in files():
        if file.suffix not in (".yaml", ".yml"):
            continue
        for doc in documents(file):
            for spec, mapping in walk(doc):
                base = Path(str(spec["path"])).resolve()
                build = built(base, spec.get("components"), inputs, spec.get("patches"))
                scopes.append((build, {str(k) for k in mapping}))
    return scopes


def expand_lists(doc):
    """Kustomize expands Lists before Flux sees the individual resources."""
    if isinstance(doc, dict) and doc.get("kind") == "List" and isinstance(doc.get("items"), list):
        for item in doc["items"]:
            yield from expand_lists(item)
    else:
        yield doc


def resource_references(text: str, raw: set[str], overrides: Settings) -> set[str]:
    """Apply the consumer's transformations to each resource independently."""
    if "disabled" in overrides.values():
        return set()
    if SUBSTITUTE not in text and "List" not in text:
        return raw
    try:
        names = set()
        # Keep scalar text, including values with custom YAML tags.
        for doc in yaml.load_all(text, Loader=yaml.BaseLoader):
            for item in expand_lists(doc):
                metadata = settings(item.get("metadata")) if isinstance(item, dict) else {}
                if "disabled" not in (metadata | overrides).values():
                    names.update(REFERENCE.findall(str(item)))
        return names
    except yaml.YAMLError:
        # Non-manifest inputs (scripts, templates, etc.) still need a text scan.
        return raw


def file_uses(scopes) -> dict[Path, list[tuple[Settings | set[str] | None, set[str]]]]:
    """Index resource settings or rendered keys. None scans the entire generator input."""
    uses = {}
    for build, local in scopes:
        for path in build.literal_files:
            # Keep an empty entry so the enclosing directory can't re-enable it.
            uses.setdefault(path, [])
        for path in build.config_files:
            uses.setdefault(path, []).append((build.rendered_keys, local))
        for path, overlays in build.paths.items():
            if build.rendered_keys is not None:
                uses.setdefault(path, []).append((build.rendered_keys, local))
            else:
                uses.setdefault(path, []).extend((overrides, local) for overrides in overlays)
    return uses


def references(inputs, scopes) -> dict[str, list[str]]:
    """Map names missing from at least one substituting consumer to their files."""
    found: dict[str, list[str]] = {}
    # Include standalone builds without treating their bases as independent consumers.
    scoped = file_uses(scopes)
    children = {path for item in inputs.values() for path in item.paths}
    roots = inputs.keys() - children - scoped.keys()
    standalone = file_uses((built(root, None, inputs), set()) for root in roots)
    uses = standalone | scoped
    for file in files():
        try:
            text = file.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        raw = set(REFERENCE.findall(text))
        if not raw:
            continue
        here = file.resolve()
        missing = set()
        # Fall back to the enclosing scope only for files without explicit uses.
        for overrides, local in uses.get(here, uses.get(here.parent, [({}, set())])):
            if isinstance(overrides, set):
                names = raw & overrides
            else:
                names = raw if overrides is None else resource_references(text, raw, overrides)
            missing.update(names - local)
        for name in missing:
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

    problems = []
    for name, where in sorted(references(inputs, scopes).items()):
        if name in PATCHED_AWAY or not (name.startswith("SECRET_") or name in fixture):
            continue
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
