import importlib.util
import sys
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


def write_app(root, namespace, app, ks, files):
    folder = root / 'kubernetes/apps' / namespace / app
    folder.mkdir(parents=True)
    (folder / 'ks.yaml').write_text(ks)
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)


ROUTE = '''kind: HelmRelease
spec:
  values:
    route:
      app:
        parentRefs: [{name: internal}]
'''


def test_app_without_helmrelease(tmp_path):
    write_app(tmp_path, 'demo', 'worker', 'kind: Kustomization\n', {
        'app/deployment.yaml': '''kind: Deployment
spec:
  template:
    spec:
      containers:
        - name: worker
          image: example.com/worker:1
''',
        'app/route.yaml': '''kind: HTTPRoute
spec:
  parentRefs: [{name: internal}]
''',
    })
    # Non-Helm workload images are outside the inventory's declared image sources.
    assert '| worker | demo | — | internal | no | no | — |' in inventory.inventory(tmp_path)


def test_app_ks_without_path(tmp_path):
    write_app(tmp_path, 'demo', 'sample', '''kind: Kustomization
spec:
  dependsOn: [{name: database}]
  components: [../../components/volsync]
''', {'app/helmrelease.yaml': ROUTE})
    assert '| sample | demo | — | internal | yes | no | demo/database |' in inventory.inventory(tmp_path)


def test_duplicate_app_names_across_namespaces(tmp_path):
    ks = 'kind: Kustomization\nspec:\n  dependsOn: [{name: database}]\n'
    write_app(tmp_path, 'second', 'sample', ks, {'app/helmrelease.yaml': ROUTE})
    write_app(tmp_path, 'first', 'sample', ks, {
        'app/helmrelease.yaml': ROUTE.replace('internal', 'external'),
    })
    (tmp_path / 'scripts').mkdir()
    (tmp_path / inventory.EXCEPTIONS).write_text('second/sample Checked elsewhere.\n')

    result = inventory.inventory(tmp_path)
    rows = [line for line in result.splitlines() if line.startswith('| sample |')]
    assert rows == [
        '| sample | first | — | external | no | no | first/database |',
        '| sample | second | — | internal | no | no | second/database |',
        '| sample | first | external | **No check yet.** |',
        '| sample | second | internal | Checked elsewhere. |',
    ]


def test_app_multi_document_helmreleases_deduplicate_images(tmp_path):
    write_app(tmp_path, 'demo', 'sample', 'kind: Kustomization\n', {
        'app/helmrelease.yaml': '''kind: HelmRelease
spec:
  values:
    containers:
      - image: example.com/worker:1
      - image: {repository: example.com/helper, tag: '2'}
---
kind: HelmRelease
spec:
  values:
    containers:
      - image: example.com/worker@sha256:abcdef
      - image: example.com/sidecar@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
---
kind: HelmRelease
spec: null
''',
    })
    assert '| sample | demo | helper, sidecar, worker | — | no | no | — |' in inventory.inventory(tmp_path)


def test_inventory_ignores_sops_files(tmp_path):
    write_app(tmp_path, 'demo', 'sample', 'kind: Kustomization\n', {
        'app/encrypted.sops.yaml': '''kind: HelmRelease
spec:
  values:
    image: example.com/ignored:1
''',
    })
    result = inventory.inventory(tmp_path)
    assert '| sample | demo | — | — | no | no | — |' in result
    assert 'ignored' not in result


def test_inventory_check_detects_stale_output(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(inventory, 'ROOT', tmp_path)
    (tmp_path / 'docs').mkdir()
    monkeypatch.setattr(sys, 'argv', ['gen-app-inventory.py'])
    inventory.main()

    monkeypatch.setattr(sys, 'argv', ['gen-app-inventory.py', '--check'])
    inventory.main()
    write_app(tmp_path, 'demo', 'sample', 'kind: Kustomization\n', {})
    with pytest.raises(SystemExit) as error:
        inventory.main()
    assert error.value.code == 1
    assert 'docs/apps.md is stale' in capsys.readouterr().err


def test_gatus_counts_own_configmaps_and_lists_gaps_with_reasons(tmp_path):
    ks = 'kind: Kustomization\nmetadata: {namespace: demo}\n'
    write_app(tmp_path, 'demo', 'generated', ks, {'app/helmrelease.yaml': ROUTE, 'app/kustomization.yaml': '''
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
configMapGenerator:
  - name: generated-gatus
    files: [config.yaml=./gatus.yaml]
    options:
      labels: {gatus.io/enabled: "true"}
'''})
    write_app(tmp_path, 'demo', 'written', ks, {'app/helmrelease.yaml': ROUTE, 'app/gatus.yaml': '''
kind: ConfigMap
metadata:
  name: written-gatus
  labels: {gatus.io/enabled: 'true'}
'''})
    write_app(tmp_path, 'demo', 'unchecked', ks, {'app/helmrelease.yaml': ROUTE})
    write_app(tmp_path, 'demo', 'explained', ks, {'app/helmrelease.yaml': ROUTE})
    # A selector for the label, as in the Gatus HelmRelease, is not a check.
    write_app(tmp_path, 'demo', 'selector', ks, {'app/helmrelease.yaml': ROUTE + '''    sidecar:
      label: gatus.io/enabled
'''})
    write_app(tmp_path, 'demo', 'no-route', ks, {})
    (tmp_path / 'scripts').mkdir()
    exceptions = tmp_path / inventory.EXCEPTIONS
    exceptions.write_text('# comment\ndemo/explained Checked elsewhere.\n')

    gaps = {key: reason for key, _, reason in inventory.gatus_gaps(tmp_path)}
    assert gaps == {'demo/explained': 'Checked elsewhere.', 'demo/selector': None, 'demo/unchecked': None}
    result = inventory.inventory(tmp_path)
    assert '| generated | demo | — | internal | no | yes | — |' in result
    assert '| written | demo | — | internal | no | yes | — |' in result
    assert '| explained | demo | internal | Checked elsewhere. |' in result
    assert '| unchecked | demo | internal | **No check yet.** |' in result

    exceptions.write_text('demo/written Stale.\n')
    try:
        inventory.gatus_gaps(tmp_path)
    except ValueError as error:
        assert 'demo/written' in str(error)
    else:
        raise AssertionError('a stale exception must fail')
    exceptions.write_text('demo/unchecked\n')
    try:
        inventory.gatus_gaps(tmp_path)
    except ValueError as error:
        assert 'expected' in str(error)
    else:
        raise AssertionError('an exception without a reason must fail')


def run_gaps(root, monkeypatch):
    monkeypatch.setattr(inventory, 'ROOT', root)
    monkeypatch.setattr(sys, 'argv', ['gen-app-inventory.py', '--gaps'])
    try:
        inventory.main()
    except SystemExit as error:
        return error.code
    raise AssertionError('--gaps must exit')


def test_gaps_exit_code_follows_unexplained_gaps(tmp_path, monkeypatch):
    ks = 'kind: Kustomization\nmetadata: {namespace: demo}\n'
    write_app(tmp_path, 'demo', 'unchecked', ks, {'app/helmrelease.yaml': ROUTE})
    (tmp_path / 'scripts').mkdir()
    assert run_gaps(tmp_path, monkeypatch) == 1
    (tmp_path / inventory.EXCEPTIONS).write_text('demo/unchecked Checked elsewhere.\n')
    assert run_gaps(tmp_path, monkeypatch) == 0


def test_generator_options_labels_are_a_gatus_check():
    doc = {'apiVersion': 'kustomize.config.k8s.io/v1beta1', 'kind': 'Kustomization',
           'configMapGenerator': [{'name': 'x'}], 'generatorOptions': {'labels': {inventory.GATUS_LABEL: 'true'}}}
    assert inventory.gatus_labelled(doc)
    del doc['configMapGenerator']
    assert not inventory.gatus_labelled(doc)


def test_direct_gateway_routes_are_gaps(tmp_path):
    ks = 'kind: Kustomization\nmetadata: {namespace: demo}\n'
    write_app(tmp_path, 'demo', 'edge', ks, {'app/helmrelease.yaml': ROUTE.replace('internal', 'direct')})
    assert [key for key, _, _ in inventory.gatus_gaps(tmp_path)] == ['demo/edge']
    assert '| edge | demo | direct |' in inventory.inventory(tmp_path)


def test_route_kind_is_read_from_parsed_yaml(tmp_path):
    ks = 'kind: Kustomization\nmetadata: {namespace: demo}\n'
    for name, kind in (('quoted', '"HTTPRoute"'), ('commented', 'HTTPRoute # external')):
        route = f'kind: {kind}\nspec:\n  parentRefs: [{{name: external}}]\n'
        write_app(tmp_path, 'demo', name, ks, {'app/route.yaml': route})
    assert sorted(key for key, _, _ in inventory.gatus_gaps(tmp_path)) == ['demo/commented', 'demo/quoted']
