"""PrometheusRule discovery in scripts/test-alert-rules.py, with small manifests."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "test-alert-rules.py"
spec = importlib.util.spec_from_file_location("test_alert_rules", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SPELLINGS = {
    "plain": "kind: PrometheusRule\n",
    "double-quoted": 'kind: "PrometheusRule"\n',
    "single-quoted": "kind: 'PrometheusRule'\n",
    "extra-space": "kind:   PrometheusRule\n",
    "flow-mapping": "{apiVersion: monitoring.coreos.com/v1, kind: PrometheusRule}\n",
    "after-other-doc": "kind: ConfigMap\n---\nkind: PrometheusRule\n",
}


def write(tmp_path, name, text):
    path = tmp_path / "kubernetes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.mark.parametrize("text", SPELLINGS.values(), ids=SPELLINGS.keys())
def test_alternate_spellings_are_discovered(tmp_path, text):
    write(tmp_path, "a.yaml", text)
    assert mod.prometheus_rules(tmp_path) == {"kubernetes/a.yaml": 1}


def test_yml_and_other_kinds(tmp_path):
    write(tmp_path, "deep/b.yml", "kind: PrometheusRule\n")
    write(tmp_path, "c.yaml", "kind: ConfigMap\ndata: {note: kind PrometheusRule}\n")
    assert mod.prometheus_rules(tmp_path) == {"kubernetes/deep/b.yml": 1}


def test_unmapped_rule_fails(tmp_path):
    write(tmp_path, "a.yaml", 'kind: "PrometheusRule"\n')
    problems = mod.coverage_problems(mod.prometheus_rules(tmp_path), set())
    assert len(problems) == 1 and "no promtool fixture" in problems[0]


def test_second_document_in_mapped_file_fails(tmp_path):
    write(tmp_path, "a.yaml", "kind: PrometheusRule\n---\nkind: PrometheusRule\n")
    found = mod.prometheus_rules(tmp_path)
    assert found == {"kubernetes/a.yaml": 2}
    problems = mod.coverage_problems(found, {"kubernetes/a.yaml"})
    assert len(problems) == 1 and "2 PrometheusRule documents" in problems[0]


def test_single_mapped_rule_is_clean(tmp_path):
    write(tmp_path, "a.yaml", "kind: PrometheusRule\n")
    assert mod.coverage_problems(mod.prometheus_rules(tmp_path), {"kubernetes/a.yaml"}) == []


def test_real_repo_is_fully_mapped():
    assert mod.coverage_problems(mod.prometheus_rules(), set(mod.RULES.values())) == []
