"""Tests for scripts/check-kubeconform.py: blank-document stripping and the exact allow-list."""

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "check-kubeconform.py"
spec = importlib.util.spec_from_file_location("check_kubeconform", SCRIPT)
kc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kc)

SC = "/spec/template/spec/containers/0/securityContext"


def entries(text, tmp_path, monkeypatch):
    allowlist = tmp_path / "allow"
    allowlist.write_text(text)
    monkeypatch.setattr(kc, "ALLOWLIST", allowlist)
    return kc.load_allowlist()


def invalid(props):
    return {
        "status": "statusInvalid",
        "validationErrors": [{"path": SC, "msg": f"additional properties {props} not allowed"}],
    }


def allowed(allow, res):
    return all(kc.covered(allow, "Deployment", "app", p, m) for p, m in kc.leaf_errors(res))


def test_strip_drops_blank_and_comment_only_documents():
    text = "# header\n---\n# Source: chart/templates/x.yaml\n---\nkind: A\nmetadata: {name: a}\n---\n\n---\nkind: B\n"
    out = kc.strip_blank_documents(text)
    assert [d.strip() for d in out.split("---\n") if d.strip()] == [
        "kind: A\nmetadata: {name: a}",
        "kind: B",
    ]


def test_strip_keeps_nonempty_document_without_kind():
    out = kc.strip_blank_documents("kind: A\n---\n# note\nmetadata: {name: orphan}\n")
    assert "orphan" in out and "# note" in out


def run_check(tmp_path, rendered, kubeconform_json):
    """Run `check` with a fake kubeconform that prints canned JSON and keeps its input."""
    root = tmp_path / "root"
    (root / "scripts").mkdir(parents=True)
    (root / "kubernetes/components/common").mkdir(parents=True)
    (root / "kubernetes/components/common/ci-fixture-secret.yaml").write_text("stringData: {}\n")
    (root / "scripts/kubeconform.allowlist").write_text("")
    fake = tmp_path / "bin" / "kubeconform"
    fake.parent.mkdir()
    fake.write_text(
        "#!/bin/sh\n"
        'for last; do :; done\n'
        f'cp "$last" "{tmp_path}/seen.yaml"\n'
        f"cat <<'EOF'\n{json.dumps(kubeconform_json)}\nEOF\n"
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    src = tmp_path / "rendered.yaml"
    src.write_text(rendered)
    env = {**os.environ, "PATH": f"{fake.parent}:{os.environ['PATH']}"}
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "check", str(src)],
        cwd=root, env=env, capture_output=True, text=True, check=False,
    )
    return result, (tmp_path / "seen.yaml").read_text()


def test_check_hides_comment_only_documents_from_kubeconform(tmp_path):
    ok = {"resources": [{"status": "statusValid", "kind": "A", "name": "a"}], "summary": {"valid": 1}}
    result, seen = run_check(tmp_path, "# only a comment\n---\nkind: A\nmetadata: {name: a}\n---\n# trailing\n", ok)
    assert result.returncode == 0, result.stdout
    assert "# only" not in seen and "# trailing" not in seen and "kind: A" in seen


def test_check_fails_on_missing_kind_in_nonempty_document(tmp_path):
    missing = {
        "resources": [
            {"status": "statusError", "kind": "", "name": "", "msg": "error while parsing: missing 'kind' key"}
        ],
        "summary": {"errors": 1},
    }
    result, seen = run_check(tmp_path, "metadata: {name: orphan}\n", missing)
    assert result.returncode == 1
    assert "missing 'kind' key" in result.stdout
    assert "orphan" in seen


def test_gatus_check_ignores_non_configmaps_with_yaml_1_2_scalars():
    assert kc.check_gatus("---\nkind: HelmRelease\nmatchType: =\n") == 0


def test_props_entry_allows_exact_set_in_any_order(tmp_path, monkeypatch):
    allow = entries(f"Deployment app {SC} props=fsGroup,fsGroupChangePolicy  # why\n", tmp_path, monkeypatch)
    assert allowed(allow, invalid("'fsGroupChangePolicy', 'fsGroup'"))


@pytest.mark.parametrize("props", ["'fsGroup', 'fsGroupChangePolicy', 'runAsUsr'", "'fsGroup'"])
def test_props_entry_rejects_additional_or_missing_property(props, tmp_path, monkeypatch):
    allow = entries(f"Deployment app {SC} props=fsGroup,fsGroupChangePolicy  # why\n", tmp_path, monkeypatch)
    assert not allowed(allow, invalid(props))


def test_props_entry_rejects_other_pointer_and_other_message(tmp_path, monkeypatch):
    allow = entries(f"Deployment app {SC} props=fsGroup  # why\n", tmp_path, monkeypatch)
    deeper = {"validationErrors": [{"path": SC + "/capabilities", "msg": "additional properties 'fsGroup' not allowed"}]}
    typed = {"validationErrors": [{"path": SC, "msg": "got string, want integer"}]}
    assert not allowed(allow, deeper)
    assert not allowed(allow, typed)


def test_props_entry_rejects_extra_error_on_same_resource(tmp_path, monkeypatch):
    allow = entries(f"Deployment app {SC} props=fsGroup  # why\n", tmp_path, monkeypatch)
    res = {
        "validationErrors": [
            {"path": SC, "msg": "additional properties 'fsGroup' not allowed"},
            {"path": SC + "/runAsUser", "msg": "got string, want integer"},
        ]
    }
    assert not allowed(allow, res)


def test_plain_entry_still_covers_subtree(tmp_path, monkeypatch):
    allow = entries("ScaledObject * /spec/triggers/0/metadata/threshold  # why\n", tmp_path, monkeypatch)
    assert kc.covered(allow, "ScaledObject", "x", "/spec/triggers/0/metadata/threshold", "got number, want string")


def test_repo_allowlist_pins_every_securitycontext_entry():
    for line in (SCRIPT.parent / "kubeconform.allowlist").read_text().splitlines():
        spec_part = line.partition("#")[0].split()
        if len(spec_part) >= 3 and spec_part[2].endswith("/securityContext"):
            assert len(spec_part) == 4 and spec_part[3].startswith("props="), line


def test_parent_validation_failed_entry_is_not_a_leaf(tmp_path, monkeypatch):
    allow = entries("ScaledObject * /spec/triggers/1/metadata/value  # why\n", tmp_path, monkeypatch)
    res = {
        "validationErrors": [
            {"path": "/spec/triggers/0/metadata", "msg": "validation failed"},
            {"path": "/spec/triggers/1/metadata/value", "msg": "got number, want string"},
        ]
    }
    assert kc.leaf_errors(res) == [("/spec/triggers/1/metadata/value", "got number, want string")]
    assert all(kc.covered(allow, "ScaledObject", "x", p, m) for p, m in kc.leaf_errors(res))


def test_strip_drops_helm_pull_noise_only():
    noise = (
        "Pulled: ghcr.io/org/chart:1.0.0\nDigest: sha256:abc\nmetadata:\n  annotations:\n"
        "    config.kubernetes.io/index: '0'\n    internal.config.kubernetes.io/index: '0'\n"
    )
    out = kc.strip_blank_documents(f"kind: A\n---\n{noise}---\n{noise}extra: 1\n")
    # The pure noise document goes; the one with an extra key stays.
    assert out.count("Pulled:") == 1 and "extra: 1" in out and "kind: A" in out
