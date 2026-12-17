import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('app_inventory', Path(__file__).parents[1] / 'gen-app-inventory.py')
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


def test_inventory_collects_declared_data_without_addresses(tmp_path):
    app = tmp_path / 'kubernetes/apps/demo/sample'
    app.mkdir(parents=True)
    (app / 'ks.yaml').write_text('''kind: Kustomization
metadata: {namespace: demo}
spec:
  components: [../../components/volsync, ../../components/gatus/internal]
  dependsOn: [{name: database, namespace: storage}]
''')
    (app / 'helmrelease.yaml').write_text('''kind: HelmRelease
spec:
  values:
    controllers:
      app:
        containers:
          app:
            image: {repository: registry.example.com/team/sample, tag: "1@sha256:abcdef"}
    route:
      app:
        hostnames: [private.example.com]
        parentRefs: [{name: external}]
''')
    result = inventory.inventory(tmp_path)
    assert '| sample | demo | sample | external | yes | yes | storage/database |' in result
    assert 'private.example.com' not in result
    assert 'registry.example.com' not in result
    assert 'sha256' not in result
    assert result == inventory.inventory(tmp_path)
    (app.parent / 'new-app').mkdir()
    (app.parent / 'new-app/ks.yaml').write_text('kind: Kustomization\n')
    assert inventory.inventory(tmp_path) != result


HEADER_ROWS = 2  # the table header and its separator


def app(root, namespace, name, ks, files=None):
    folder = root / 'kubernetes/apps' / namespace / name
    folder.mkdir(parents=True)
    (folder / 'ks.yaml').write_text(ks)
    for path, text in (files or {}).items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return folder


def rows(root):
    lines = [line for line in inventory.inventory(root).splitlines() if line.startswith('| ')]
    return lines[HEADER_ROWS:]


DEPLOYMENT = '''kind: Deployment
spec:
  template:
    spec:
      containers: [{name: app, image: ghcr.io/example/plain:1.0}]
'''


def test_app_without_helmrelease_gets_dashes(tmp_path):
    # Only HelmRelease values are read: a plain Deployment's image is not resolved.
    app(tmp_path, 'demo', 'plain', 'kind: Kustomization\nspec: {path: ./app}\n',
        {'app/deployment.yaml': DEPLOYMENT, 'app/kustomization.yaml': 'resources: [deployment.yaml]\n'})
    assert rows(tmp_path) == ['| plain | demo | — | — | no | no | — |']


def test_route_without_helmrelease_reports_gateway(tmp_path):
    route = 'kind: HTTPRoute\nspec:\n  parentRefs: [{name: internal}, {name: other}]\n'
    app(tmp_path, 'demo', 'routed', 'kind: Kustomization\n', {'app/httproute.yaml': route})
    assert rows(tmp_path) == ['| routed | demo | — | internal | no | no | — |']


@pytest.mark.parametrize('ks', [
    'kind: Kustomization\nmetadata: {name: nopath}\nspec:\n  dependsOn: [{name: db}]\n  components: [../../components/gatus/external]\n',
    'kind: Kustomization\nspec:\n',
    'kind: Kustomization\n',
    '',
], ids=['no-path', 'null-spec', 'no-spec', 'empty-file'])
def test_ks_without_path_is_still_listed(tmp_path, ks):
    app(tmp_path, 'demo', 'nopath', ks)
    expected = '| nopath | demo | — | — | no | yes | demo/db |' if 'dependsOn' in ks else '| nopath | demo | — | — | no | no | — |'
    assert rows(tmp_path) == [expected]


def test_duplicate_app_names_across_namespaces(tmp_path):
    for namespace, gateway in [('beta', 'external'), ('alpha', 'internal')]:
        release = f'kind: HelmRelease\nspec:\n  values:\n    image: {{repository: example/{namespace}-image}}\n    route:\n      app:\n        parentRefs: [{{name: {gateway}}}]\n'
        app(tmp_path, namespace, 'same', 'kind: Kustomization\nspec:\n  dependsOn: [{name: database}]\n',
            {'app/helmrelease.yaml': release})
    assert rows(tmp_path) == [
        '| same | alpha | alpha-image | internal | no | no | alpha/database |',
        '| same | beta | beta-image | external | no | no | beta/database |',
    ]


def test_depends_on_namespace_resolution(tmp_path):
    ks = '''kind: Kustomization
metadata: {name: first, namespace: other}
spec:
  dependsOn: [{name: from-metadata}, {name: explicit, namespace: storage}, {name: "${APP}-db"}]
---
kind: GitRepository
spec:
  dependsOn: [{name: not-a-kustomization}]
---
kind: Kustomization
spec:
  dependsOn: [{name: from-directory}]
  components: [../../components/volsync]
'''
    app(tmp_path, 'demo', 'multi', ks)
    assert rows(tmp_path) == ['| multi | demo | — | — | yes | no | demo/from-directory, other/from-metadata, storage/explicit |']


def test_sops_files_and_unsafe_image_names_are_skipped(tmp_path):
    secret = 'kind: HelmRelease\nspec:\n  values:\n    image: {repository: example/hidden}\n'
    release = '''kind: HelmRelease
spec:
  values:
    first: {image: "ghcr.io/example/tagged:1.2@sha256:abc"}
    second: {image: "${IMAGE}"}
    third: {image: {tag: "1.0"}}
    fourth: {image: "ghcr.io/example/pinned@sha256:abc"}
'''
    app(tmp_path, 'demo', 'images', 'kind: Kustomization\n',
        {'app/secret.sops.yaml': secret, 'app/helmrelease.yaml': release})
    assert rows(tmp_path) == ['| images | demo | pinned, tagged | — | no | no | — |']


@pytest.mark.parametrize('namespace, name', [('Demo', 'app'), ('demo', 'my_app'), ('demo', '1app')])
def test_non_kubernetes_directory_names_are_rejected(tmp_path, namespace, name):
    app(tmp_path, namespace, name, 'kind: Kustomization\n')
    with pytest.raises(ValueError, match='Kubernetes names'):
        inventory.inventory(tmp_path)
