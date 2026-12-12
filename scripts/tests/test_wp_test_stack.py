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
  "exec -i "*) tar -tf - >> copied ;;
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


@pytest.fixture(params=["up", "cp"])
def plugin_command(request, plugin):
    if request.param == "up":
        return ("up", "new", "--plugin", plugin, "--slug", "plug")
    return ("cp", "existing", plugin, "plug")


@pytest.mark.parametrize("status", [1, 0])
def test_failed_or_incomplete_install_stops_before_create_or_copy(plugin_command, status):
    docker = Path("docker")
    docker.write_text(f'#!/bin/sh\necho "$@" > invocation\nexit {status}\n')
    docker.chmod(0o755)
    result = run(*plugin_command)
    assert result.returncode != 0
    assert "composer install" in result.stderr.lower()
    if status == 0:
        assert "vendor/autoload.php" in result.stderr
    args = Path("invocation").read_text().split()
    assert {"composer:2", "install", "--no-dev", "-o"} <= set(args)
    assert not Path("unexpected").exists()
    assert not Path("copied").exists()


def test_retry_after_failed_post_autoload_dump(plugin, plugin_command):
    docker = Path("docker")
    docker.write_text(f"""#!/bin/sh
echo install >> attempts
mkdir -p "{plugin}/vendor"
touch "{plugin}/vendor/autoload.php"
exit 1
""")
    docker.chmod(0o755)
    for _ in range(2):
        result = run(*plugin_command)
        assert result.returncode != 0
        assert "composer install failed" in result.stderr
    assert Path("attempts").read_text().splitlines() == ["install", "install"]
    assert not (plugin / "vendor/autoload.php").exists()
    assert not Path("unexpected").exists()
    assert not Path("copied").exists()


@pytest.fixture
def signal_contention(plugin):
    # Signal actual lock contention so the build can finish without a timing guess.
    real_flock = shutil.which("flock")
    flock = Path("flock")
    flock.write_text(f"""#!/bin/sh
"{real_flock}" -n "$@" && exit 0
touch waiting
exec "{real_flock}" "$@"
""")
    flock.chmod(0o755)


def test_timeout_forces_waiting_copy_to_rebuild(plugin, plugin_command, signal_contention):
    docker = Path("docker")
    docker.write_text(f"""#!/bin/sh
set -e
mkdir -p "{plugin}/vendor"
touch "{plugin}/vendor/autoload.php"
if [ ! -f waiting ]; then
    echo building
    exec sleep 15
fi
touch "{plugin}/generated.php"
""")
    docker.chmod(0o755)
    with subprocess.Popen(
        ["timeout", "2s", STACK, *plugin_command], stdout=subprocess.PIPE, text=True
    ) as first:
        assert any(line.strip() == "building" for line in first.stdout)
        second = run("cp", "existing", plugin, "plug")
        assert first.wait(timeout=15) == 124
        assert second.returncode == 0, second.stderr
    assert Path("waiting").exists()
    assert not Path("unexpected").exists()
    copied = Path("copied").read_text().splitlines()
    assert copied.count("./vendor/autoload.php") == 1
    assert copied.count("./generated.php") == 1


def test_overlapping_copies_wait_for_post_autoload_dump(plugin, signal_contention):
    docker = Path("docker")
    docker.write_text(f"""#!/bin/sh
set -e
mkdir "{plugin}/vendor"
touch "{plugin}/vendor/autoload.php"
echo building
for i in $(seq 500); do
    if [ -f waiting ]; then
        touch "{plugin}/generated.php"
        exit 0
    fi
    [ ! -f copied ] || exit 1
    sleep 0.02
done
exit 1
""")
    docker.chmod(0o755)
    args = ("cp", "existing", plugin, "plug")
    with subprocess.Popen([STACK, *args], stdout=subprocess.PIPE, text=True) as first:
        assert any(line.strip() == "building" for line in first.stdout)
        second = run(*args)
        assert second.returncode == 0, second.stderr
        assert first.wait(timeout=15) == 0
    assert Path("copied").read_text().splitlines().count("./generated.php") == 2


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
