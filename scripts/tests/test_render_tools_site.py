"""Exercise scripts/render-tools-site.py against small tool lists."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "render-tools-site.py"
LIST = Path("kubernetes/apps/tools/tools.yaml")
OUT = Path("kubernetes/apps/tools/site/app/site")


def run(root, *args):
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=root, capture_output=True, text=True)


def setup(root, text):
    (root / LIST).parent.mkdir(parents=True)
    (root / LIST).write_text(text)


def test_cards_for_every_entry(tmp_path):
    setup(tmp_path, "tools:\n  - {name: One, host: one, description: First <b>, icon: A}\n  - {name: Two, host: two-x, description: Second, icon: B}\n")
    assert run(tmp_path).returncode == 0
    page = (tmp_path / OUT / "tools.html").read_text()
    assert "https://one.${SECRET_DOMAIN_TOOLS}/" in page and "https://two-x.${SECRET_DOMAIN_TOOLS}/" in page
    assert "First &lt;b&gt;" in page
    assert run(tmp_path, "--check").returncode == 0


def test_check_fails_when_stale(tmp_path):
    setup(tmp_path, "tools: []\n")
    run(tmp_path)
    setup_text = "tools:\n  - {name: One, host: one, description: d, icon: A}\n"
    (tmp_path / LIST).write_text(setup_text)
    r = run(tmp_path, "--check")
    assert r.returncode == 1 and "tools.html" in r.stderr


@pytest.mark.parametrize(
    "entry",
    [
        "{name: A, host: Bad_Host, description: d, icon: x}",
        "{name: A, host: www, description: d, icon: x}",
        "{name: A, host: a, description: d}",
        "{name: A, host: a, description: '${X}', icon: x}",
    ],
)
def test_invalid_entries_fail(tmp_path, entry):
    setup(tmp_path, f"tools:\n  - {entry}\n")
    assert run(tmp_path).returncode == 1


def test_duplicate_host_fails(tmp_path):
    e = "{name: A, host: a, description: d, icon: x}"
    setup(tmp_path, f"tools:\n  - {e}\n  - {e}\n")
    assert run(tmp_path).returncode == 1


TWO = "tools:\n  - {name: One, host: one, description: First <b>, icon: A}\n  - {name: Two, host: two-x, description: Second, icon: B}\n"


def test_landing_lists_tools(tmp_path):
    setup(tmp_path, TWO)
    assert run(tmp_path).returncode == 0
    page = (tmp_path / OUT / "index.html").read_text()
    assert "https://one.${SECRET_DOMAIN_TOOLS}/" in page and "https://two-x.${SECRET_DOMAIN_TOOLS}/" in page
    assert "First &lt;b&gt;" in page and "<h2>Two</h2>" in page
    assert "No tools are published yet" not in page


def test_empty_list_shows_empty_state_on_both_pages(tmp_path):
    setup(tmp_path, "tools: []\n")
    assert run(tmp_path).returncode == 0
    for name in ("index.html", "tools.html"):
        assert "No tools are published yet" in (tmp_path / OUT / name).read_text()


def test_not_found_page_links_home(tmp_path):
    setup(tmp_path, TWO)
    run(tmp_path)
    page = (tmp_path / OUT / "404.html").read_text()
    assert "<title>Page not found</title>" in page and 'href="/"' in page
