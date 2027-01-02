"""Run the Whisparr setup script shell tests (scripts/tests/whisparr-setup-test.sh)."""

import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent


def test_whisparr_setup_shell_tests():
    done = subprocess.run(["sh", str(HERE / "whisparr-setup-test.sh")], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FAIL" not in done.stdout
