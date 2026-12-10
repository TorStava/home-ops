#!/usr/bin/env python3
"""Render the tools zone's landing page and links page from kubernetes/apps/tools/tools.yaml.

Writes index.html (landing, zone apex), tools.html (one card per tool) and style.css into
kubernetes/apps/tools/site/app/site/, which a configMapGenerator mounts into an nginx pod
(docs/tools-hosting.md, docs/design.md). Links use the Flux variable ${SECRET_DOMAIN_TOOLS}, so no domain is in git;
Flux fills it in when it applies the ConfigMap.

  render-tools-site.py           write the pages
  render-tools-site.py --check   exit 1 when the committed pages differ from a fresh render (CI)

Run from the repository root. Needs PyYAML.
"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path

import yaml

LIST = Path("kubernetes/apps/tools/tools.yaml")
OUT = Path("kubernetes/apps/tools/site/app/site")
DOMAIN = "${SECRET_DOMAIN_TOOLS}"
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
# Hosts that must not be a tool: the zone's own pages and names people expect to be the site itself.
RESERVED = {"www", "mail", "tools"}

STYLE = """\
:root { color-scheme: light dark; --bg: #fafaf8; --fg: #1c1c1a; --muted: #5d5d58; --card: #ffffff; --line: #deded8; --accent: #1b5fa8; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #151514; --fg: #ecece8; --muted: #a2a29b; --card: #1e1e1c; --line: #34342f; --accent: #7db4f0; }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 1rem/1.55 system-ui, sans-serif; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.25rem; }
h1 { font-size: 1.75rem; margin: 0 0 .5rem; }
p { color: var(--muted); margin: 0 0 1.5rem; }
a { color: var(--accent); }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
a.nav { display: inline-block; padding: .4rem 0; }
.cards { display: grid; gap: 1rem; grid-template-columns: repeat(auto-fill, minmax(15rem, 1fr)); list-style: none; padding: 0; margin: 0; }
.card { display: block; height: 100%; padding: 1rem 1.1rem; background: var(--card); border: 1px solid var(--line); border-radius: .6rem; color: inherit; text-decoration: none; }
.card:hover { border-color: var(--accent); }
.card .icon { font-size: 1.5rem; line-height: 1; }
.card h2 { font-size: 1.05rem; margin: .5rem 0 .25rem; }
.card p { margin: 0; font-size: .95rem; }
.empty { color: var(--muted); }
"""


def page(title: str, body: str) -> str:
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)}</title>\n"
        '<link rel="stylesheet" href="/style.css">\n</head>\n<body>\n<main>\n'
        f"{body}</main>\n</body>\n</html>\n"
    )


def load(path: Path = LIST) -> list[dict]:
    data = yaml.safe_load(path.read_text()) or {}
    tools = data.get("tools")
    if not isinstance(tools, list):
        raise ValueError(f"{path}: `tools` must be a list")
    seen: set[str] = set()
    for i, t in enumerate(tools):
        where = f"{path}: tools[{i}]"
        if not isinstance(t, dict):
            raise ValueError(f"{where}: must be a mapping")
        for key in ("name", "host", "description", "icon"):
            if not isinstance(t.get(key), str) or not t[key].strip():
                raise ValueError(f"{where}: `{key}` must be a non-empty string")
        if not LABEL.match(t["host"]) or t["host"] in RESERVED:
            raise ValueError(f"{where}: host {t['host']!r} must be a lowercase DNS label and not one of {sorted(RESERVED)}")
        if t["host"] in seen:
            raise ValueError(f"{where}: duplicate host {t['host']!r}")
        seen.add(t["host"])
        if "$" in "".join(t[k] for k in ("name", "description", "icon")):
            raise ValueError(f"{where}: `$` is not allowed (Flux would substitute it)")
    return tools


def render(tools: list[dict]) -> dict[str, str]:
    if tools:
        cards = "".join(
            f'<li><a class="card" href="https://{t["host"]}.{DOMAIN}/">'
            f'<span class="icon" aria-hidden="true">{html.escape(t["icon"])}</span>'
            f'<h2>{html.escape(t["name"])}</h2><p>{html.escape(t["description"])}</p></a></li>\n'
            for t in tools
        )
        listing = f'<ul class="cards">\n{cards}</ul>\n'
    else:
        listing = '<p class="empty">No tools are published yet. Check back soon.</p>\n'
    return {
        "index.html": page(
            "Tools",
            "<h1>Tools</h1>\n<p>Small one-page web tools, each on its own address.</p>\n" + listing,
        ),
        "tools.html": page(
            "All tools",
            '<h1>All tools</h1>\n<p><a class="nav" href="/">Back to the start page</a></p>\n' + listing,
        ),
        "404.html": page("Page not found", '<h1>Page not found</h1>\n<p>This address does not exist here.</p>\n<p><a class="nav" href="/">Go to the start page</a></p>\n'),
        "style.css": STYLE,
    }


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        files = render(load())
    except (ValueError, yaml.YAMLError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if argv:
        stale = [n for n, c in files.items() if not (OUT / n).is_file() or (OUT / n).read_text() != c]
        for n in stale:
            print(f"{OUT / n}: stale, run scripts/render-tools-site.py", file=sys.stderr)
        return 1 if stale else 0
    OUT.mkdir(parents=True, exist_ok=True)
    for n, c in files.items():
        (OUT / n).write_text(c)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
