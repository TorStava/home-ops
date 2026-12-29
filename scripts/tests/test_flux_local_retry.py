"""scripts/flux-local-retry.sh: retry only on a fetch error, with a fake docker."""

import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "flux-local-retry.sh"


def run(tmp_path, outputs):
    """outputs: list of (exit code, text) per docker call; returns (result, calls)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for i, (rc, text) in enumerate(outputs, 1):
        (tmp_path / f"out{i}").write_text(f"{text}\n{rc}\n")
    fake = bin_dir / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        f"d={tmp_path}\n"
        'n=$(( $(cat "$d/n" 2>/dev/null || echo 0) + 1 ))\n'
        'echo $n > "$d/n"\n'
        'echo "$@" >> "$d/args"\n'
        'f="$d/out$n"; [ -f "$f" ] || f="$d/out$(ls "$d" | grep -c "^out")"\n'
        'head -n -1 "$f"; exit "$(tail -n 1 "$f")"\n'
    )
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}",
           "FLUX_LOCAL_IMAGE": "img", "BACKOFF": "0", "GITHUB_WORKSPACE": str(tmp_path)}
    result = subprocess.run([str(SCRIPT), "test"], env=env, capture_output=True, text=True)
    calls = int((tmp_path / "n").read_text())
    return result, calls


def test_retries_a_503_then_passes(tmp_path):
    result, calls = run(tmp_path, [(1, "failed to fetch index: 503 Service Unavailable"), (0, "ok")])
    assert result.returncode == 0 and calls == 2


def test_real_failure_is_not_retried(tmp_path):
    result, calls = run(tmp_path, [(1, "schema validation failed")])
    assert result.returncode == 1 and calls == 1


def test_gives_up_after_three_attempts(tmp_path):
    result, calls = run(tmp_path, [(1, "HTTP 503")] * 3)
    assert result.returncode == 1 and calls == 3


def test_docker_run_sets_a_writable_home(tmp_path):
    result, _ = run(tmp_path, [(0, "ok")])
    assert result.returncode == 0
    args = (tmp_path / "args").read_text()
    assert "-e HOME=/tmp/flux-local-home" in args
    assert "-e XDG_CACHE_HOME=/tmp/flux-local-home/.cache" in args
    assert "-e XDG_CONFIG_HOME=/tmp/flux-local-home/.config" in args
