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


GATUS_LABEL = 'gatus.io/enabled'
EXCEPTIONS = 'scripts/gatus-coverage.exceptions'
ROUTE_KINDS = ('HelmRelease', 'HTTPRoute', 'GRPCRoute', 'TCPRoute', 'TLSRoute')
GATEWAYS = ('internal', 'external', 'direct')


def gatus_labelled(doc):
    # A Gatus endpoint ConfigMap of the app's own: written out, or from a kustomize configMapGenerator.
    def labelled(labels):
        return isinstance(labels, dict) and str(labels.get(GATUS_LABEL, '')).lower() == 'true'
    kind = doc.get('kind')
    if kind == 'ConfigMap':
        return labelled((doc.get('metadata') or {}).get('labels'))
    if kind == 'Kustomization' and str(doc.get('apiVersion', '')).startswith('kustomize.config.k8s.io/'):
        generators = [item for item in doc.get('configMapGenerator') or [] if isinstance(item, dict)]
        # generatorOptions.labels apply to every generated ConfigMap.
        if generators and labelled((doc.get('generatorOptions') or {}).get('labels')):
            return True
        return any(labelled((item.get('options') or {}).get('labels')) for item in generators)
    return False


def gatus_exceptions(root):
    # namespace/app followed by the reason it has no Gatus check; # starts a comment line.
    path = root / EXCEPTIONS
    reasons = {}
    if not path.exists():
        return reasons
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, _, reason = line.partition(' ')
        namespace, _, app = key.partition('/')
        if not (safe_name(namespace) and safe_name(app) and reason.strip()):
            raise ValueError(f'{EXCEPTIONS}:{number}: expected "<namespace>/<app> <reason>"')
        reasons[key] = reason.strip()
    return reasons


def scan(root):
    apps = []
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
            if GATUS_LABEL in path.read_text():
                gatus |= any(gatus_labelled(doc) for doc in documents(path))
            if not any(kind in path.read_text() for kind in ROUTE_KINDS):
                continue  # cheap pre-filter; the kind itself comes from the parsed YAML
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
                if kind in ROUTE_KINDS:
                    for node in walk(doc.get('spec') or {}):
                        for parent in node.get('parentRefs') or []:
                            if isinstance(parent, dict) and parent.get('name') in GATEWAYS:
                                gateways.add(parent['name'])
        apps.append(dict(app=app, namespace=namespace, images=images, gateways=gateways,
                         volsync=volsync, gatus=gatus, dependencies=dependencies))
    return apps


def cell(items):
    return ', '.join(sorted(items)) or '—'


def gatus_gaps(root, apps=None):
    """Apps with a route on a gateway and no Gatus check, with the recorded reason (or None)."""
    apps = scan(root) if apps is None else apps
    reasons = gatus_exceptions(root)
    gaps = [(f"{a['namespace']}/{a['app']}", a, reasons.get(f"{a['namespace']}/{a['app']}"))
            for a in apps if a['gateways'] and not a['gatus']]
    stale = sorted(set(reasons) - {key for key, _, _ in gaps})
    if stale:
        raise ValueError(f'{EXCEPTIONS} lists apps that have a Gatus check or no route: {", ".join(stale)}')
    return gaps


def inventory(root):
    apps = scan(root)
    rows = [f"| {a['app']} | {a['namespace']} | {cell(a['images'])} | {cell(a['gateways'])} | "
            f"{'yes' if a['volsync'] else 'no'} | {'yes' if a['gatus'] else 'no'} | {cell(a['dependencies'])} |"
            for a in apps]
    gaps = [f"| {a['app']} | {a['namespace']} | {cell(a['gateways'])} | {reason or '**No check yet.**'} |"
            for _, a, reason in gatus_gaps(root, apps)] or ['| — | — | — | None. |']
    return '\n'.join([
        '# App inventory', '',
        'Generated from app manifests; run `python3 scripts/gen-app-inventory.py` after changes (requires PyYAML). CI checks freshness with `--check`.', '',
        'One row per app directory, including infrastructure. Images are explicit HelmRelease values (names only); chart defaults and non-Helm workloads are not resolved. Gateways are declared internal/external/direct parent references. VolSync indicates the component declared in the Flux Kustomization; Gatus indicates the gatus component there or a ConfigMap labelled `gatus.io/enabled` in the app folder. Neither is live status. Dependencies are Flux Kustomization names, qualified by namespace; they include infrastructure and app data stores. A dash means none found in these sources, not necessarily absent from the cluster. See [backups](backups.md) and [storage inventory](storage-inventory.md) for storage and backup details.', '',
        '| App | Namespace | Image | Route gateway | VolSync | Gatus | Depends on |',
        '| --- | --- | --- | --- | --- | --- | --- |', *rows, '',
        '## Gatus coverage', '',
        f'Apps with a route on the internal, external or direct gateway and no Gatus check. Each has its reason in `{EXCEPTIONS}`; an app without one needs a check (see [Gatus checks](gatus.md)). `python3 scripts/gen-app-inventory.py --gaps` prints this list.', '',
        '| App | Namespace | Route gateway | Why no check |',
        '| --- | --- | --- | --- |', *gaps, ''
    ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='fail if the committed inventory is stale')
    parser.add_argument('--gaps', action='store_true',
                        help='print the apps with a route and no Gatus check; exit 1 if one has no recorded reason')
    args = parser.parse_args()
    if args.gaps:
        gaps = gatus_gaps(ROOT)
        for key, app, reason in gaps:
            print(f"{key} ({cell(app['gateways'])}): {reason or 'NO CHECK, no reason recorded'}")
        parser.exit(1 if any(reason is None for _, _, reason in gaps) else 0)
    output = ROOT / 'docs/apps.md'
    generated = inventory(ROOT)
    if args.check:
        if not output.exists() or output.read_text() != generated:
            parser.exit(1, 'docs/apps.md is stale; run python3 scripts/gen-app-inventory.py\n')
    else:
        output.write_text(generated)


if __name__ == '__main__':
    main()
