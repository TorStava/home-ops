#!/usr/bin/env python3
"""CI check: validate flux-local's rendered manifests against Kubernetes and CRD schemas.

Flux Local checks that everything renders; it does not check CRD field types. This runs
kubeconform over the full render (every Kustomization and HelmRelease) with the Datree CRD
catalog, so a wrong type or an unknown field in a CNPG, KEDA, VolSync or Gateway API
object fails the PR.

Subcommands:

  fixture             Write the CI-only `cluster-secrets` fixture (one source: the heredoc
                      in .github/workflows/flux-local.yaml) into kubernetes/components/common
                      and list it in that component. Only for an ephemeral CI checkout.
  check RENDERED      Fill flux-local's `..PLACEHOLDER_<KEY>..` markers with the fixture
                      values, run kubeconform, and compare failures with
                      scripts/kubeconform.allowlist. Also load labelled ConfigMap YAML
                      files in the cluster's pinned Gatus image.

Allow-list line: `<Kind> <name-glob> <json-pointer>[ props=<a,b>]  # <reason>`. A reason is
required. A failure is allowed only when every leaf error of the resource is covered by a line.
Without `props=` a line covers every error at or under the pointer. With `props=` it covers only
the "additional properties ... not allowed" error at exactly that pointer, and only when the
rejected property names are exactly the listed ones, so a new typo beside a known one still
fails. A listed entry that no longer matches anything fails the check: remove the stale line.

Exit status 1 with one line per problem, 0 when everything passes.
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

FIXTURE = Path("kubernetes/components/common/ci-fixture-secret.yaml")
COMPONENT = Path("kubernetes/components/common/kustomization.yaml")
WORKFLOW = Path(".github/workflows/flux-local.yaml")
ALLOWLIST = Path("scripts/kubeconform.allowlist")
# Pinned commit of datreeio/CRDs-catalog, so a catalog change cannot break CI unreviewed.
CATALOG = (
    "https://raw.githubusercontent.com/datreeio/CRDs-catalog/"
    "e77573f8bd91a04b640a8547b5815a326a1de875/"
    "{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"
)
PLACEHOLDER = re.compile(r"\.\.PLACEHOLDER_([A-Z0-9_]+)\.\.")
LEAF_ERROR = re.compile(r"at '([^']*)': (?!validation failed)")
ADDITIONAL = re.compile(r"^additional properties (.+) not allowed$")


def fixture_text() -> str:
    """The cluster-secrets fixture, read from the first heredoc in the Flux Local workflow."""
    lines = WORKFLOW.read_text().splitlines()
    start = next(
        (i for i, line in enumerate(lines) if "cat <<'EOF'" in line and FIXTURE.name in line),
        None,
    )
    if start is None:
        sys.exit(f"{WORKFLOW}: fixture heredoc not found; update scripts/check-kubeconform.py")
    body = []
    for line in lines[start + 1 :]:
        if line.strip() == "EOF":
            break
        body.append(line)
    indent = len(body[0]) - len(body[0].lstrip())
    return "\n".join(line[indent:] for line in body) + "\n"


def cmd_fixture() -> int:
    FIXTURE.write_text(fixture_text())
    data = yaml.safe_load(COMPONENT.read_text())
    resources = data.setdefault("resources", [])
    if f"./{FIXTURE.name}" not in resources:
        resources.append(f"./{FIXTURE.name}")
    COMPONENT.write_text(yaml.safe_dump(data, sort_keys=False))
    return 0


def load_allowlist() -> list[dict]:
    entries = []
    for number, raw in enumerate(ALLOWLIST.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        spec, _, reason = line.partition("#")
        parts = spec.split()
        props = None
        if len(parts) == 4 and parts[3].startswith("props=") and len(parts[3]) > 6:
            props = frozenset(parts[3][6:].split(","))
            parts = parts[:3]
        if len(parts) != 3 or not reason.strip():
            sys.exit(
                f"{ALLOWLIST}:{number}: want `<Kind> <name-glob> <pointer>[ props=<a,b>]  # <reason>`"
            )
        entries.append(
            {
                "kind": parts[0], "name": parts[1], "pointer": parts[2], "props": props,
                "line": number, "used": False,
            }
        )
    return entries


def rejected_properties(message: str) -> frozenset[str] | None:
    """Names in kubeconform's `additional properties 'a', 'b' not allowed`, else None."""
    match = ADDITIONAL.match(message)
    return frozenset(re.findall(r"'([^']*)'", match.group(1))) if match else None


def covered(entries: list[dict], kind: str, name: str, pointer: str, message: str = "") -> bool:
    for entry in entries:
        if entry["kind"] != kind or not fnmatch.fnmatchcase(name, entry["name"]):
            continue
        if entry["props"] is not None:
            ok = pointer == entry["pointer"] and rejected_properties(message) == entry["props"]
        else:
            ok = pointer == entry["pointer"] or pointer.startswith(entry["pointer"] + "/")
        if ok:
            entry["used"] = True
            return True
    return False


def leaf_errors(res: dict) -> list[tuple[str, str]]:
    """(pointer, message) of every leaf error of an invalid resource."""
    # An anyOf/oneOf failure adds a parent entry, "validation failed", above its leaves: skip it.
    structured = [
        (e.get("path", ""), e.get("msg", ""))
        for e in res.get("validationErrors") or []
        if e.get("msg") != "validation failed"
    ]
    if structured:
        return structured
    return [(p, "") for p in LEAF_ERROR.findall(res.get("msg", ""))]


def is_blank_document(text: str) -> bool:
    """True for an empty or comment-only YAML document."""
    return all(not line.strip() or line.lstrip().startswith("#") for line in text.splitlines())


def is_helm_pull_noise(text: str) -> bool:
    """True for the stray document flux-local emits when Helm pulls an OCI chart.

    It is exactly `Pulled: <ref>`, `Digest: <sha>` and a `metadata` holding only the
    kustomize index annotations: no `kind`, no `apiVersion`. Anything else stays.
    """
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    if not isinstance(doc, dict) or set(doc) != {"Pulled", "Digest", "metadata"}:
        return False
    meta = doc["metadata"]
    annotations = meta.get("annotations") if isinstance(meta, dict) else None
    return (
        isinstance(doc["Pulled"], str)
        and isinstance(doc["Digest"], str)
        and isinstance(meta, dict)
        and set(meta) == {"annotations"}
        and isinstance(annotations, dict)
        and set(annotations) <= {"config.kubernetes.io/index", "internal.config.kubernetes.io/index"}
    )


def strip_blank_documents(text: str) -> str:
    """Drop empty, comment-only and Helm-pull-noise documents that flux-local emits.

    Any other document stays, so one with no `kind` still reaches kubeconform and fails.
    """
    documents = re.split(r"^---[ \t]*$", text, flags=re.M)
    kept = [d for d in documents if not is_blank_document(d) and not is_helm_pull_noise(d)]
    return "".join(f"---\n{d.strip(chr(10))}\n" for d in kept)


def rendered_text(rendered: Path) -> str:
    values = yaml.safe_load(FIXTURE.read_text())["stringData"]
    text = PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), m.group(0))), rendered.read_text())
    return strip_blank_documents(text)


def check_gatus(text: str) -> int:
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        directory.chmod(0o755)
        count = 0
        for document in re.split(r"^---[ \t]*$", text, flags=re.M):
            # Other resources may use YAML 1.2 scalars PyYAML's safe loader rejects.
            if not re.search(r"^kind:[ \t]+ConfigMap[ \t]*$", document, flags=re.M):
                continue
            doc = yaml.safe_load(document)
            metadata = doc["metadata"]
            if metadata.get("labels", {}).get("gatus.io/enabled") != "true":
                continue
            for key, value in doc.get("data", {}).items():
                if key.endswith((".yaml", ".yml")):
                    namespace = metadata.get("namespace", "default")
                    (directory / f"{count}-{namespace}-{metadata['name']}-{key}").write_text(value)
                    count += 1
        if count == 0:
            return 0
        path = Path("kubernetes/apps/observability/gatus/app/helmrelease.yaml")
        gatus = yaml.safe_load(path.read_text())["spec"]["values"]["controllers"]["gatus"]
        image = gatus["containers"]["app"]["image"]
        container = subprocess.check_output(
            [
                "docker", "run", "--detach", "--network", "none",
                "--volume", f"{directory}:/config:ro", "--env", "GATUS_CONFIG_PATH=/config",
                f"{image['repository']}:{image['tag']}",
            ],
            text=True,
        ).strip()
        try:
            for _ in range(30):
                logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True, check=True)
                output = logs.stdout + logs.stderr
                running = subprocess.check_output(
                    ["docker", "inspect", "--format", "{{.State.Running}}", container], text=True
                ).strip()
                if running != "true":
                    break
                if "[controller.Handle] Listening on " in output:
                    print(f"Gatus loaded {count} rendered config files")
                    return 0
                time.sleep(1)
            print(output, file=sys.stderr)
            error = next((line for line in output.splitlines() if line.startswith("panic:")), "")
            print(f"::error::Gatus failed to start with the rendered configuration. {error}")
            return 1
        finally:
            subprocess.run(["docker", "rm", "--force", container], stdout=subprocess.DEVNULL, check=True)


def cmd_check(rendered: Path) -> int:
    text = rendered_text(rendered)
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "rendered.yaml"
        source.write_text(text)
        result = subprocess.run(
            [
                "kubeconform", "-strict", "-ignore-missing-schemas", "-skip", "Secret",
                "-summary", "-output", "json", "-schema-location", "default", "-schema-location", CATALOG,
                str(source),
            ],
            capture_output=True,
            text=True,
        )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        print(f"kubeconform failed to run:\n{result.stdout}{result.stderr}")
        return 1

    entries = load_allowlist()
    problems = []
    allowed = 0
    for res in report.get("resources", []):
        status, kind, name, msg = res["status"], res["kind"], res["name"], res.get("msg", "")
        if status in ("statusValid", "statusSkipped"):
            continue
        errors = leaf_errors(res) if status == "statusInvalid" else []
        if errors and all(covered(entries, kind, name, p, m) for p, m in errors):
            allowed += 1
            continue
        problems.append(f"{kind}/{name}: {msg}")
    problems += [
        f"{ALLOWLIST}:{e['line']}: stale entry, matches nothing: {e['kind']} {e['name']} {e['pointer']}"
        for e in entries
        if not e["used"]
    ]
    summary = report.get("summary", {})
    print(f"kubeconform: {summary.get('valid', 0)} valid, {allowed} allow-listed, {len(problems)} problems")
    for problem in problems:
        print(f"::error::{problem}")
    return 1 if problems else check_gatus(text)


def main(argv: list[str]) -> int:
    if argv[:1] == ["fixture"] and len(argv) == 1:
        return cmd_fixture()
    if argv[:1] == ["check"] and len(argv) == 2:
        return cmd_check(Path(argv[1]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
