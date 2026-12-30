"""check-all.py: one line per check, keeps going after a failure, exit status from the results."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
STUBBED = [
    "check-authentik-blueprints.py",
    "check-external-routes.py",
    "check-markdown-links.py",
    "check-adr-numbers.py",
    "check-cluster-secret-keys.py",
    "check-wp-public-zone-safety.py",
    "gen-app-inventory.py",
    "render-tools-site.py",
]


def fake_repo(tmp_path, failing=()):
    """A checkout whose check scripts are stubs; the runner finds them from its own location."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy(SCRIPTS / "check-all.py", scripts)
    for name in STUBBED:
        code = 1 if name in failing else 0
        (scripts / name).write_text(f"import sys\nprint('output of {name}')\nsys.exit({code})\n")
    return scripts / "check-all.py"


def run(script, *args, path=None):
    env = {"PATH": path} if path is not None else None
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          env=env, check=False)


def lines(result):
    return [line for line in result.stdout.splitlines() if line[:4] in ("PASS", "FAIL", "SKIP")]


def test_failure_is_named_and_later_checks_still_run(tmp_path):
    script = fake_repo(tmp_path, failing={"check-external-routes.py"})
    names = ["authentik-blueprints", "external-routes", "markdown-links"]
    result = run(script, *names)
    assert result.returncode == 1
    assert lines(result) == ["PASS authentik-blueprints", "FAIL external-routes", "PASS markdown-links"]
    assert "output of check-external-routes.py" in result.stdout
    assert "output of check-authentik-blueprints.py" not in result.stdout
    assert "1 failed: external-routes" in result.stderr


def test_all_pass_exits_zero(tmp_path):
    result = run(fake_repo(tmp_path), "markdown-links", "app-inventory")
    assert result.returncode == 0
    assert lines(result) == ["PASS markdown-links", "PASS app-inventory"]


def test_missing_tool_skips_and_strict_fails(tmp_path):
    script = fake_repo(tmp_path)
    empty = str(tmp_path / "no-bin")  # No docker, kubeconform or node on PATH.
    result = run(script, "kubeconform", "runner-cache", path=empty)
    assert result.returncode == 0
    assert lines(result) == ["SKIP kubeconform: docker not found", "SKIP runner-cache: node not found"]
    strict = run(script, "--strict", "kubeconform", path=empty)
    assert strict.returncode == 1
    assert "1 failed: kubeconform" in strict.stderr


def test_script_tests_require_openssl(tmp_path):
    script = fake_repo(tmp_path)
    for tool in ("kubectl", "jq", "curl"):
        (tmp_path / tool).symlink_to(sys.executable)
    result = run(script, "--strict", "script-tests", path=str(tmp_path))
    assert lines(result) == ["SKIP script-tests: openssl not found"]
    assert result.returncode == 1


def test_unknown_check_or_option_is_a_usage_error_before_any_check(tmp_path):
    script = fake_repo(tmp_path, failing=set(STUBBED))
    for args in (["no-such-check"], ["--bogus"]):
        result = run(script, *args)
        assert result.returncode == 2
        assert lines(result) == []
        assert "Unknown: " + args[0] in result.stderr


def test_missing_python_module_fails_with_the_install_hint(tmp_path):
    script = fake_repo(tmp_path)
    block = tmp_path / "block"
    block.mkdir()
    (block / "sitecustomize.py").write_text("import sys\nsys.modules['yaml'] = None\n")
    result = subprocess.run([sys.executable, str(script), "external-routes", "markdown-links"],
                            capture_output=True, text=True, check=False,
                            env={**os.environ, "PYTHONPATH": str(block)})
    assert result.returncode == 1
    assert lines(result) == ["FAIL external-routes", "PASS markdown-links"]
    assert "pip install pyyaml pytest" in result.stdout


def test_exception_in_a_check_is_a_fail_and_the_run_continues(tmp_path):
    script = fake_repo(tmp_path)  # Not a git work tree: kubeconform's `git ls-files` exits 128.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("docker", "kubeconform"):
        (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
        (bin_dir / name).chmod(0o755)
    git = shutil.which("git")
    path = f"{bin_dir}{os.pathsep}{Path(git).parent}"
    result = run(script, "kubeconform", "markdown-links", path=path)
    assert lines(result) == ["PASS markdown-links", "FAIL kubeconform"]
    assert "Traceback" not in result.stderr


def test_every_ci_check_script_has_an_entry():
    """A scripts/check-*.py that CI runs but CHECKS lacks would let `task check` pass a failing PR."""
    text = (SCRIPTS / "check-all.py").read_text()
    for path in sorted(SCRIPTS.glob("check-*.py")):
        if path.name in ("check-all.py", "check-kubeconform.py"):
            continue  # kubeconform has its own step
        assert path.name in text, f"{path.name} is not in CHECKS"
