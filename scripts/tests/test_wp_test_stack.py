"""Exercise plugin builds with a fake stack manager and the actual tar stream."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

STACK = Path(__file__).resolve().parents[1] / "wp-test-stack"


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("WP_TEST_DOMAIN", "example.com")
    kubectl = tmp_path / "kubectl"
    kubectl.write_text("""#!/bin/sh
shift 2  # -n namespace
case "$*" in
  "get configmap new-stack") exit 1 ;;
  "get configmap -l "*|"get configmap existing-stack") exit 0 ;;
  "exec -i "*) tar -tf - > copied ;;
  *) echo "$1" >> unexpected; exit 1 ;;
esac
""")
    kubectl.chmod(0o755)
    path = Path("plugin source")
    path.mkdir()
    (path / "composer.json").write_text('{"repositories":[{"packagist.org":false}]}')
    return path


def run(*args):
    return subprocess.run([STACK, *args], capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("command", ["up", "cp"])
@pytest.mark.parametrize("status", [1, 0])
def test_failed_or_incomplete_install_stops_before_create_or_copy(plugin, command, status):
    docker = Path("docker")
    docker.write_text(f'#!/bin/sh\necho "$@" > invocation\nexit {status}\n')
    docker.chmod(0o755)
    if command == "up":
        result = run("up", "new", "--plugin", plugin, "--slug", "plug")
    else:
        result = run("cp", "existing", plugin, "plug")
    assert result.returncode != 0
    assert "composer install" in result.stderr.lower()
    if status == 0:
        assert "vendor/autoload.php" in result.stderr
    args = Path("invocation").read_text().split()
    assert {"composer:2", "install", "--no-dev", "-o"} <= set(args)
    assert not Path("unexpected").exists()
    assert not Path("copied").exists()


@pytest.mark.parametrize("prebuilt", [True, False])
def test_copy_skips_docker_for_prebuilt_or_plain_plugin(plugin, prebuilt):
    if prebuilt:
        (plugin / "vendor").mkdir()
        (plugin / "vendor/autoload.php").touch()
    else:
        (plugin / "composer.json").unlink()
    docker = Path("docker")
    docker.write_text("#!/bin/sh\ntouch invoked\nexit 1\n")
    docker.chmod(0o755)
    result = run("cp", "existing", plugin, "plug")
    assert result.returncode == 0, result.stderr
    assert not Path("invoked").exists()
    assert ("./vendor/autoload.php" in Path("copied").read_text().splitlines()) == prebuilt


@pytest.mark.skipif(shutil.which("docker") is None, reason="needs Docker for composer:2")
def test_copy_includes_composer_autoloader(plugin):
    result = run("cp", "existing", plugin, "plug")
    assert result.returncode == 0, result.stderr
    assert "./vendor/autoload.php" in Path("copied").read_text().splitlines()
