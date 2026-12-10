import importlib.util
from pathlib import Path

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
