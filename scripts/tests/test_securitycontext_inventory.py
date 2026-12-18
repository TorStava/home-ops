import importlib.util
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / 'securitycontext-inventory.py'
spec = importlib.util.spec_from_file_location('securitycontext_inventory', SCRIPT)
inventory = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inventory)


def release(tmp_path, name, values, chart='app-template'):
    app = tmp_path / name / 'app'
    app.mkdir(parents=True)
    (app / 'helmrelease.yaml').write_text(f'''kind: HelmRelease
metadata: {{name: {name}}}
spec:
  chartRef: {{kind: OCIRepository, name: {chart}}}
  values:
{values}''')


def test_probes_column(tmp_path):
    release(tmp_path, 'probed', '''    controllers:
      main:
        containers:
          app:
            probes:
              liveness: &probe {enabled: true}
              readiness: *probe
''')
    release(tmp_path, 'disabled', '''    controllers:
      main:
        containers:
          app:
            probes: {liveness: {enabled: false, custom: true}}
''')
    release(tmp_path, 'partial', '''    controllers:
      main:
        containers:
          app: {probes: {startup: {enabled: true}}}
          sidecar: {}
      job:
        type: cronjob
        containers:
          app: {}
''')
    release(tmp_path, 'jobs', '''    controllers:
      backup:
        type: cronjob
        containers:
          app: {}
''')
    release(tmp_path, 'other', '''    controllers:
      main:
        containers:
          app: {}
''', chart='immich')
    rows = {name: s[-1] for _, name, _, s in inventory.rows(tmp_path)}
    # A chart default does not count: app-template renders a probe only when it is enabled.
    assert rows == {'probed': 'yes', 'disabled': 'none', 'partial': '1/2', 'jobs': '-', 'other': 'chart'}
    missing = [name for _, name, _, _ in inventory.rows(tmp_path, no_probes=True)]
    assert sorted(missing) == ['disabled', 'partial']


def test_unknown_argument_fails_before_output():
    r = subprocess.run([sys.executable, str(SCRIPT), '--no-probe'], capture_output=True, text=True)
    assert r.returncode != 0
    assert 'unknown argument: --no-probe' in r.stderr
    assert r.stdout == ''
