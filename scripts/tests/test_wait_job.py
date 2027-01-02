import os
import pathlib
import subprocess

SCRIPT = pathlib.Path(__file__).parents[1] / "wait-job.sh"


def wait(tmp_path, conditions, timeout="3"):
    """Run wait-job.sh against a stub kubectl that prints `conditions` (the Job's True condition types)."""
    stub = tmp_path / "kubectl"
    stub.write_text(f"#!/bin/sh\necho '{conditions}'\n")
    stub.chmod(0o755)
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ['PATH']}")
    return subprocess.run(["sh", str(SCRIPT), "ns", "job", timeout, "1"], env=env, capture_output=True, text=True)


def test_complete_job_exits_zero(tmp_path):
    assert wait(tmp_path, "Complete ").returncode == 0


def test_failed_job_exits_nonzero_at_once(tmp_path):
    r = wait(tmp_path, "Failed ", timeout="60")
    assert r.returncode == 1 and "failed" in r.stderr


def test_failure_target_then_failed(tmp_path):
    assert wait(tmp_path, "FailureTarget Failed ").returncode == 1


def test_running_job_times_out(tmp_path):
    r = wait(tmp_path, "", timeout="1")
    assert r.returncode == 2 and "timed out" in r.stderr
