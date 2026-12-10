#!/usr/bin/env python3
"""Generate the app inventory from repository manifests (requires PyYAML)."""
import argparse
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def documents(path):
    with path.open() as source:
        return [doc for doc in yaml.safe_load_all(source) if isinstance(doc, dict)]


def walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from walk(child)


def safe_name(value):
    # Permit Kubernetes names only; never copy addresses, variables or digests.
    return value if isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9-]*', value) else None


def inventory(root):
    rows = []
    for ks in sorted((root / 'kubernetes/apps').glob('*/*/ks.yaml')):
        namespace, app = ks.parent.parent.name, ks.parent.name
        if not safe_name(namespace) or not safe_name(app):
            raise ValueError('App directory and namespace must be Kubernetes names')
        dependencies, images, gateways = set(), set(), set()
        volsync = gatus = False
        for doc in documents(ks):
            if doc.get('kind') != 'Kustomization':
                continue
            spec = doc.get('spec') or {}
            for dep in spec.get('dependsOn') or []:
                name = safe_name(dep.get('name'))
                ns = safe_name(dep.get('namespace', doc.get('metadata', {}).get('namespace', namespace)))
                if name and ns:
                    dependencies.add(f'{ns}/{name}')
            for component in spec.get('components') or []:
                parts = Path(component).parts
                volsync |= 'volsync' in parts
                gatus |= 'gatus' in parts
        for path in sorted(ks.parent.rglob('*.yaml')):
            if path == ks or path.name.endswith('.sops.yaml'):
                continue
            if not re.search(r'^kind:\s*(HelmRelease|HTTPRoute|GRPCRoute|TCPRoute|TLSRoute)\s*$', path.read_text(), re.MULTILINE):
                continue
            for doc in documents(path):
                kind = doc.get('kind')
                if kind == 'HelmRelease':
                    for node in walk((doc.get('spec') or {}).get('values') or {}):
                        image = node.get('image')
                        if isinstance(image, dict):
                            image = image.get('repository')
                        if isinstance(image, str):
                            name = safe_name(image.split('@')[0].split('/')[-1].split(':')[0])
                            if name:
                                images.add(name)
                if kind in ('HelmRelease', 'HTTPRoute', 'GRPCRoute', 'TCPRoute', 'TLSRoute'):
                    for node in walk(doc.get('spec') or {}):
                        for parent in node.get('parentRefs') or []:
                            if isinstance(parent, dict) and parent.get('name') in ('internal', 'external'):
                                gateways.add(parent['name'])
        def cell(items):
            return ', '.join(sorted(items)) or '—'
        rows.append(f'| {app} | {namespace} | {cell(images)} | {cell(gateways)} | {"yes" if volsync else "no"} | {"yes" if gatus else "no"} | {cell(dependencies)} |')
    return '\n'.join([
        '# App inventory', '',
        'Generated from app manifests; run `python3 scripts/gen-app-inventory.py` after changes (requires PyYAML). CI checks freshness with `--check`.', '',
        'One row per app directory, including infrastructure. Images are explicit HelmRelease values (names only); chart defaults and non-Helm workloads are not resolved. Gateways are declared internal/external parent references. VolSync and Gatus indicate components declared in Flux Kustomizations, not live status. Dependencies are Flux Kustomization names, qualified by namespace; they include infrastructure and app data stores. A dash means none found in these sources, not necessarily absent from the cluster. See [backups](backups.md) and [storage inventory](storage-inventory.md) for storage and backup details.', '',
        '| App | Namespace | Image | Route gateway | VolSync | Gatus | Depends on |',
        '| --- | --- | --- | --- | --- | --- | --- |', *rows, ''
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='fail if the committed inventory is stale')
    args = parser.parse_args()
    output = ROOT / 'docs/apps.md'
    generated = inventory(ROOT)
    if args.check:
        if not output.exists() or output.read_text() != generated:
            parser.exit(1, 'docs/apps.md is stale; run python3 scripts/gen-app-inventory.py\n')
    else:
        output.write_text(generated)


if __name__ == '__main__':
    main()
