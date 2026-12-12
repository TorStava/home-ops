"""Check the operator's actual Playwright gate against both Zot layouts."""

import hashlib
import json
from pathlib import Path
import re
import subprocess
import textwrap


def test_playwright_waits_for_committed_index(tmp_path):
    root = Path(__file__).resolve().parents[2]
    doc = (root / "docs/runbooks/runner-cache.md").read_text()
    blocks = re.findall(r"```bash\n(.*?)```", doc, re.S)
    probe, = (textwrap.dedent(block) for block in blocks if '"$NAS_PATH/runner-cache" "$PLAYWRIGHT"' in block)
    probe = re.sub(r"timeout \S+ python3", "timeout 1s python3", probe)

    repo = tmp_path / "runner-cache/public/mcr/playwright"
    staged = repo / ".sync/fixture/public/mcr/playwright"
    blobs = staged / "blobs/sha256"
    blobs.mkdir(parents=True)

    def store(content):
        digest = hashlib.sha256(content).hexdigest()
        (blobs / digest).write_bytes(content)
        return {"digest": "sha256:" + digest}

    manifest = {"config": store(b"{}"), "layers": [store(b"layer")]}
    descriptor = store(json.dumps(manifest).encode())
    (staged / "index.json").write_text(json.dumps({"manifests": [descriptor]}))

    def check():
        return subprocess.run(
            ["bash", "-c", probe],
            env={"NAS_PATH": str(tmp_path), "PLAYWRIGHT": "playwright@" + descriptor["digest"]},
            timeout=5, capture_output=True, text=True, check=False,
        )

    assert check().returncode == 124
    (repo / "index.json").write_text(json.dumps({"manifests": None}))
    assert check().returncode == 124
    (staged / "blobs").rename(repo / "blobs")
    (staged / "index.json").rename(repo / "index.json")
    result = check()
    assert result.returncode == 0, result.stderr
    assert "Playwright committed and verified" in result.stdout
