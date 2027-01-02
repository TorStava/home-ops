"""Run the Radarr import guard shell tests (scripts/tests/radarr-guard-test.sh)."""

import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_radarr_guard_shell_tests():
    done = subprocess.run(["sh", str(HERE / "radarr-guard-test.sh")], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FAIL" not in done.stdout
    # Without jq the shell suite skips the whole event flow and would pass on the decision table alone.
    assert shutil.which("jq"), "jq is required for the Radarr guard event-flow tests"
    assert "skip event flow" not in done.stdout, done.stdout
