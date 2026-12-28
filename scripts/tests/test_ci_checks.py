"""Exercise the checkout-relative command-line checks with small manifests."""

import os
import subprocess
import sys
from pathlib import Path
from textwrap import indent

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
APP = Path("kubernetes/apps/security/authentik/app")
BLUEPRINT = """entries:
  - model: authentik_blueprints.metaapplyblueprint
    attrs: {identifiers: {path: mounted/cm-authentik-blueprints/access-groups.yaml}}
  - model: authentik_providers_oauth2.oauth2provider
    identifiers: {name: demo}
    attrs: {signing_key: demo, grant_types: [authorization_code], client_id: !Env AK_DEMO}
  - model: authentik_core.application
    identifiers: {slug: demo}
  - model: authentik_policies.policybinding
    identifiers:
      target: !KeyOf demo
      group: !Find [authentik_core.group, [name, Guests]]
"""
GENERATOR = """configMapGenerator:
  - name: authentik-blueprints
    files:
      - app-demo.yaml=./resources/blueprints/apps/demo.yaml
"""
CREDENTIALS = """kind: ExternalSecret
spec:
  target:
    template:
      data: {AK_DEMO: placeholder}
"""


def write(root, path, content):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


def run_check(root, script, *, github=False):
    env = os.environ.copy()
    env.pop("GITHUB_ACTIONS", None)
    if github:
        env["GITHUB_ACTIONS"] = "true"
    return subprocess.run(
        [sys.executable, str(SCRIPTS / script)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def authentik(root, blueprint=BLUEPRINT, generator=GENERATOR, *, outposts=None, github=False):
    write(root, APP / "resources/blueprints/apps/demo.yaml", blueprint)
    write(root, APP / "kustomization.yaml", generator)
    write(root, APP / "externalsecret-app-credentials.yaml", CREDENTIALS)
    if outposts is not None:
        write(root, APP / "resources/blueprints/outposts.yaml", outposts)
    return run_check(root, "check-authentik-blueprints.py", github=github)


def test_valid_blueprint(tmp_path):
    result = authentik(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "checked 1 app blueprint(s): 0 problem(s)" in result.stdout


@pytest.mark.parametrize(("before", "after", "message"), [
    ("metaapplyblueprint", "other", "first entry must be a metaapplyblueprint"),
    ("access-groups.yaml", "other.yaml", "first entry must be a metaapplyblueprint"),
    ("oauth2provider", "other", "expected exactly one provider"),
    ("authentik_core.application", "authentik_core.other", "expected exactly one application"),
    ("slug: demo", "slug: other", "application slug must be"),
    ("name, Guests", "name, Unknown", "binding must be to one of"),
    ("name, Guests", "name, Penpot Agents", "expected exactly one binding to a nested access group, found 0"),
    ("authentik_core.group", "authentik_core.user", "binding must be to one of"),
    ("policybinding", "other", "expected exactly one binding to a nested access group"),
    ("!KeyOf demo", "demo", "binding target must be"),
    ("signing_key: demo, ", "", "OAuth2 provider must set signing_key"),
    ("grant_types: [authorization_code], ", "", "OAuth2 provider must list grant_types"),
    ("AK_DEMO", "AK_UNKNOWN", "!Env AK_UNKNOWN is not in"),
    ("!Env AK_DEMO", "!Env [AK_UNKNOWN, default]", "!Env AK_UNKNOWN is not in"),
])
def test_invalid_blueprint(tmp_path, before, after, message):
    result = authentik(tmp_path, BLUEPRINT.replace(before, after), github=True)
    assert result.returncode == 1, result.stderr
    assert any(line.startswith("::error::") and message in line for line in result.stdout.splitlines())


@pytest.mark.parametrize(("group", "expected_count"), [("Penpot Agents", None), ("Operators", 2)])
def test_second_group_binding(tmp_path, group, expected_count):
    binding = f"""  - model: authentik_policies.policybinding
    identifiers:
      target: !KeyOf demo
      group: !Find [authentik_core.group, [name, {group}]]
"""
    result = authentik(tmp_path, BLUEPRINT + binding)
    assert result.returncode == (1 if expected_count is not None else 0), result.stderr
    if expected_count is not None:
        assert f"expected exactly one binding to a nested access group, found {expected_count}" in result.stdout
    else:
        assert "0 problem(s)" in result.stdout


@pytest.mark.parametrize("generator", [
    "configMapGenerator: []\n",
    GENERATOR.replace("/demo.yaml", "/other.yaml"),
    GENERATOR.replace("authentik-blueprints", "other-generator"),
])
def test_blueprint_missing_generator_entry(tmp_path, generator):
    result = authentik(tmp_path, generator=generator)
    assert result.returncode == 1, result.stderr
    assert "not listed in configMapGenerator" in result.stdout


def test_generator_references_missing_blueprint(tmp_path):
    generator = GENERATOR + "      - app-extra.yaml=./resources/blueprints/apps/extra.yaml\n"
    result = authentik(tmp_path, generator=generator)
    assert result.returncode == 1, result.stderr
    assert "app-extra.yaml points at missing" in result.stdout


@pytest.mark.parametrize(("outposts", "message"), [
    (None, "missing, but app files define proxy providers"),
    ("entries: []\n", "proxy providers not listed"),
    ("providers: [!Find [authentik_core.application, [name, demo]]]\n", "proxy providers not listed"),
    ("providers: [!Find [authentik_providers_proxy.proxyprovider, [name, demo]]]\n", None),
])
def test_proxy_outpost_registration(tmp_path, outposts, message):
    blueprint = BLUEPRINT.replace(
        "authentik_providers_oauth2.oauth2provider", "authentik_providers_proxy.proxyprovider"
    )
    result = authentik(tmp_path, blueprint, outposts=outposts)
    assert result.returncode == (1 if message else 0), result.stderr
    if message:
        assert message in result.stdout


ROUTE = """kind: HTTPRoute
metadata: {name: demo}
spec:
  parentRefs:
    - name: external
"""
RELEASE = """kind: HelmRelease
metadata: {name: demo}
spec:
  values:
    route:
      app:
        parentRefs:
          - name: external
"""
ROUTE_ENTRY = "kubernetes/demo.yaml HTTPRoute/demo spec"
RELEASE_ENTRY = "kubernetes/demo.yaml HelmRelease/demo spec.values.route.app"


def routes(root, manifests, allowlist, *, filename="demo.yaml"):
    write(root, Path("kubernetes") / filename, manifests)
    write(root, "scripts/external-routes.allowlist", allowlist)
    return run_check(root, "check-external-routes.py")


def test_allowlisted_route_and_helmrelease(tmp_path):
    manifests = ROUTE + "---\n" + RELEASE + "---\nvalue: !Env DEMO\n"
    spaced_entry = ROUTE_ENTRY.replace(" ", "  ")
    allowlist = f"# Public test routes\n{spaced_entry}  # direct route\n{RELEASE_ENTRY}\n"
    result = routes(tmp_path, manifests, allowlist)
    assert result.returncode == 0, result.stderr
    assert "ok: 2 external routes" in result.stdout


@pytest.mark.parametrize(("manifest", "entry"), [(ROUTE, ROUTE_ENTRY), (RELEASE, RELEASE_ENTRY)])
def test_unlisted_external_route(tmp_path, manifest, entry):
    result = routes(tmp_path, manifest, "")
    assert result.returncode == 1, result.stderr
    assert f"not allow-listed: {entry}" in result.stdout


def test_unlisted_external_route_in_yml_file(tmp_path):
    result = routes(tmp_path, ROUTE, "", filename="demo.yml")
    assert result.returncode == 1, result.stderr
    assert "not allow-listed: kubernetes/demo.yml HTTPRoute/demo spec" in result.stdout


def test_stale_allowlist_entry(tmp_path):
    result = routes(tmp_path, ROUTE.replace("external", "internal"), ROUTE_ENTRY + "\n")
    assert result.returncode == 1, result.stderr
    assert f"stale allow-list line (no such route any more): {ROUTE_ENTRY}" in result.stdout


def test_external_name_on_non_gateway_parent(tmp_path):
    route = ROUTE + "      kind: Service\n"
    result = routes(tmp_path, route, "")
    assert result.returncode == 0, result.stderr
    assert "ok: 0 external routes" in result.stdout


def test_unparseable_yaml_naming_external_gateway(tmp_path):
    result = routes(tmp_path, ROUTE + "broken: [\n", "")
    assert result.returncode == 1, result.stderr
    assert "UNPARSEABLE kubernetes/demo.yaml" in result.stdout
    assert "cannot be parsed and names `external`" in result.stdout


def links(root, files):
    for name, content in files.items():
        write(root, name, content)
    return run_check(root, "check-markdown-links.py")


def test_markdown_links_resolve(tmp_path):
    result = links(tmp_path, {
        "README.md": "[a](docs/a.md#top) [web](https://example.com/x.md) [self](#here) [m](mailto:a@example.com)\n"
                     "```\n[fenced](missing.md)\n```\nInline `[code](missing.md)` is skipped.\n",
        "docs/a.md": "[up](../README.md) ![img](<pic one.png>)\n\n[ref]: ../README.md\n",
        "docs/pic one.png": "",
        "docs/README.md": "[a](a.md)\n",
    })
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""


@pytest.mark.parametrize("link", ["[x](docs/gone.md)", "![x](gone.png)", "[x]: gone.md", "[x](gone.md#part)"])
def test_markdown_broken_link(tmp_path, link):
    result = links(tmp_path, {"README.md": f"intro\n\n{link}\n"})
    assert result.returncode == 1
    assert "README.md:3: broken link" in result.stdout


def test_markdown_linked_image_checks_outer_target(tmp_path):
    result = links(tmp_path, {
        "README.md": "ok\n\n[![badge](badge.svg)](missing.md)\n",
        "badge.svg": "",
    })
    assert result.returncode == 1
    assert "README.md:3: broken link missing.md" in result.stdout
    assert "badge.svg" not in result.stdout


def test_markdown_short_fence_does_not_close_long_fence(tmp_path):
    result = links(tmp_path, {
        "README.md": "````md\n```\n[x](missing.md)\n```\n````\n\n[after](gone.md)\n",
    })
    assert result.returncode == 1
    assert "README.md:7: broken link gone.md" in result.stdout
    assert "missing.md" not in result.stdout


def test_markdown_doc_missing_from_index(tmp_path):
    result = links(tmp_path, {
        "docs/README.md": "[a](a.md)\n[adr](adr/0001-x.md)\n",
        "docs/a.md": "# A\n",
        "docs/b.md": "# B\n",
        "docs/adr/0001-x.md": "# X\n",
        "docs/adr/0002-y.md": "# Y\n",
    })
    assert result.returncode == 1
    assert "docs/b.md: not listed in docs/README.md" in result.stdout
    assert "docs/adr/0002-y.md: not listed in docs/README.md" in result.stdout
    assert "docs/a.md" not in result.stdout



def adrs(root, names):
    for name in names:
        write(root, f"docs/adr/{name}", "# ADR\n")
    return run_check(root, "check-adr-numbers.py")


def test_adr_numbers_clean(tmp_path):
    result = adrs(tmp_path, ["0001-a.md", "0002-b.md", "0003-c.md"])
    assert result.returncode == 0, result.stdout
    assert result.stdout == ""


def test_adr_numbers_no_adrs(tmp_path):
    assert run_check(tmp_path, "check-adr-numbers.py").returncode == 0


def test_adr_duplicate_number(tmp_path):
    result = adrs(tmp_path, ["0006-a.md", "0007-b.md", "0007-c.md", "0008-d.md"]
                  + [f"000{n}-x.md" for n in range(1, 6)])
    assert result.returncode == 1
    assert result.stdout == ("duplicate ADR number 0007: "
                             "docs/adr/0007-b.md, docs/adr/0007-c.md\n")


def test_adr_skipped_number(tmp_path):
    result = adrs(tmp_path, ["0001-a.md", "0002-b.md", "0005-e.md"])
    assert result.returncode == 1
    assert "skipped ADR number 0003: next is docs/adr/0005-e.md" in result.stdout
    assert "skipped ADR number 0004: next is docs/adr/0005-e.md" in result.stdout


def test_adr_skipped_number_names_next_adr(tmp_path):
    result = adrs(tmp_path, ["0001-a.md", "0004-d.md", "0006-f.md"])
    assert result.returncode == 1
    assert result.stdout == (
        "skipped ADR number 0002: next is docs/adr/0004-d.md\n"
        "skipped ADR number 0003: next is docs/adr/0004-d.md\n"
        "skipped ADR number 0005: next is docs/adr/0006-f.md\n")


def test_adr_first_number_skipped(tmp_path):
    result = adrs(tmp_path, ["0002-b.md"])
    assert result.returncode == 1
    assert "skipped ADR number 0001" in result.stdout


@pytest.mark.parametrize("name", ["002-b.md", "00002-b.md", "0002.md", "0002_b.md"])
def test_adr_malformed_number(tmp_path, name):
    result = adrs(tmp_path, ["0001-a.md", name, "template.md"])
    assert result.returncode == 1
    assert result.stdout == f"docs/adr/{name}: name must be NNNN-title.md (four-digit number)\n"

WORKFLOW_FIXTURE = """steps:
  - run: |
      cat <<'EOF' > fixture.yaml
      stringData:
        NAS_IP: "192.0.2.1"
        SECRET_DOMAIN: "example.com"
        SCALER_NAME: "cpu"
      EOF
"""
KS_SUBSTITUTE = """kind: Kustomization
spec:
  path: ./kubernetes
  postBuild:
    substitute:
      SCALER_NAME: demo
"""


def secret_keys(root, manifests, keys="NAS_IP\nSECRET_DOMAIN  # comment\n"):
    write(root, ".github/workflows/flux-local.yaml", WORKFLOW_FIXTURE)
    write(root, "scripts/cluster-secrets.keys", keys)
    for name, text in manifests.items():
        write(root, f"kubernetes/{name}", text)
    return run_check(root, "check-cluster-secret-keys.py")


def test_secret_keys_all_listed(tmp_path):
    result = secret_keys(tmp_path, {"a.yaml": "x: ${SECRET_DOMAIN} ${NAS_IP} ${APP}\n"})
    assert result.returncode == 0, result.stdout
    assert "ok:" in result.stdout


def test_secret_keys_unknown_secret_names_key_and_fix(tmp_path):
    result = secret_keys(tmp_path, {"app/a.yaml": "x: ${SECRET_DOMAIN_TOOLS}\n"})
    assert result.returncode == 1
    assert "SECRET_DOMAIN_TOOLS" in result.stdout
    assert "app/a.yaml" in result.stdout
    assert "secret store first" in result.stdout


def test_reserved_values_from_key_cannot_satisfy_strict_substitution(tmp_path):
    write(tmp_path, ".github/workflows/flux-local.yaml", WORKFLOW_FIXTURE * 2)
    write(tmp_path, "scripts/cluster-secrets.keys", "NAS_IP  # valuesFrom only\n")
    write(tmp_path, "kubernetes/a.yaml", "x: ${NAS_IP}\n")
    result = run_check(tmp_path, "check-cluster-secret-keys.py")
    assert result.returncode == 1
    assert "unknown cluster-secrets key NAS_IP" in result.stdout


def test_reserved_runner_url_requires_both_fixtures(tmp_path):
    result = secret_keys(tmp_path, {}, keys="RUNNERS_REPO_3_URL  # valuesFrom only\n")
    assert result.returncode == 1
    assert "RUNNERS_REPO_3_URL must appear in both fixtures" in result.stdout


def test_reserved_runner_url_cannot_also_be_listed_as_live(tmp_path):
    key = "RUNNERS_REPO_3_URL"
    write(tmp_path, ".github/workflows/flux-local.yaml", WORKFLOW_FIXTURE.replace("NAS_IP", key) * 2)
    write(tmp_path, "scripts/cluster-secrets.keys", f"{key}  # valuesFrom only\n{key}\n")
    write(tmp_path, "kubernetes/a.yaml", "x: ${RUNNERS_REPO_3_URL}\n")
    result = run_check(tmp_path, "check-cluster-secret-keys.py")
    assert result.returncode == 1
    assert "Keep only the marked entry for RUNNERS_REPO_3_URL" in result.stdout


@pytest.mark.parametrize("inputs, expected", [
    ("[]", 1),
    ("[{id: 3}]", 0),
    ("[{id: 3, docker: true, maxRunners: 0}]", 0),
    ("[{id: 3, docker: true, maxRunners: 4, dockerMaxRunners: 6}]", 0),
    ('[{id: 3, docker: true, dindCpuLimit: "6", dindMemoryLimit: 12Gi}]', 0),
    ('[{id: 3, docker: true, hostDisk: true}]', 1),
    ('[{id: 3, dindCpuLimit: "6"}]', 1),
    ("[{id: 3, dindMemoryLimit: 12Gi}]", 1),
    ('[{id: 3, docker: true, dindCpuLimit: "0"}]', 1),
    ("[{id: 3, docker: true, dindMemoryLimit: 12}]", 1),
    ("[{id: 3, dockerMaxRunners: 6}]", 1),
    ("[{id: 3, docker: true, dockerMaxRunners: -1}]", 1),
    ("[{id: 3, docker: true, dockerMaxRunners: false}]", 1),
    ("[{id: 3, disabled: true}]", 0),
    ("[{id: 3}, {id: 3}]", 1),
    ("[{id: 2}]", 1),  # migration requires its original URL and maximum
    ("[{id: 1, url: '${RUNNERS_REPO_1_URL}', maxRunners: 1}]", 0),
    ("[{id: 2, url: '${RUNNERS_REPO_1_URL}', maxRunners: 1}]", 1),
    ("[{id: org, url: '${RUNNERS_BR_ORG_URL}', maxRunners: 1, dockerMaxRunners: 1}]", 0),
    ("[{id: org, url: '${RUNNERS_BR_ORG_URL}'}]", 1),
    ("[{id: org, url: '${RUNNERS_REPO_1_URL}', maxRunners: 1, dockerMaxRunners: 1}]", 1),
    ("[{id: org, url: '${RUNNERS_BR_ORG_URL}', maxRunners: 3, dockerMaxRunners: 1}]", 1),
    ("[{id: 3, url: '${RUNNERS_BR_ORG_URL}'}]", 1),
    ("[{id: 4}]", 1),  # no reserved key
    ("[{id: 3, docker: 'false'}]", 1),
    ("[{id: 3, maxRunners: -1}]", 1),
    ("[{id: 3, maxRunner: 1}]", 1),
])
def test_runner_url_inputs(tmp_path, inputs, expected):
    write(tmp_path, "kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml",
          f"spec:\n  inputs: {inputs}\n")
    fixture = WORKFLOW_FIXTURE.replace("NAS_IP", "RUNNERS_REPO_3_URL")
    write(tmp_path, ".github/workflows/flux-local.yaml", fixture * 2)
    write(tmp_path, "scripts/cluster-secrets.keys",
          "RUNNERS_REPO_2_URL\nRUNNERS_REPO_3_URL  # valuesFrom only\n")
    result = run_check(tmp_path, "check-cluster-secret-keys.py")
    assert result.returncode == expected, result.stdout


@pytest.mark.parametrize("last, expected", [
    ("{id: 19}", 0),                         # slot 2 pair + 28 paired + 2 plain + last
    ("{id: 19, docker: true}", 1),
    ("{id: 19, docker: true, disabled: true}", 0),
    ("{id: org, url: '${RUNNERS_BR_ORG_URL}', maxRunners: 1, dockerMaxRunners: 1}", 0),  # Docker only
])
def test_runner_listener_budget(tmp_path, last, expected):
    slots = range(3, 20)
    fixed = "{id: 2, url: '${RUNNERS_REPO_2_URL}', docker: true, maxRunners: 1, dockerMaxRunners: 1}"
    entries = [fixed] + [f"{{id: {n}, docker: true}}" for n in range(3, 17)] + ["{id: 17}", "{id: 18}", last]
    write(tmp_path, "kubernetes/apps/actions-runners/scale-sets/app/resourceset.yaml",
          f"spec:\n  inputs: [{', '.join(entries)}]\n")
    names = [f"RUNNERS_REPO_{n}_URL" for n in slots]
    fixture = "stringData:\n" + "".join(f"  {key}: fixture\n" for key in names) + "EOF\n"
    write(tmp_path, ".github/workflows/flux-local.yaml", fixture * 2)
    write(tmp_path, "scripts/cluster-secrets.keys", "".join(f"{key}  # valuesFrom only\n" for key in names))
    result = run_check(tmp_path, "check-cluster-secret-keys.py")
    assert result.returncode == expected, result.stdout
    if expected:
        assert "34 listeners" in result.stdout and "ResourceQuota" in result.stdout


def test_secret_keys_unknown_fixture_variable(tmp_path):
    result = secret_keys(tmp_path, {"a.yaml": "x: ${SCALER_NAME}\n"})
    assert result.returncode == 1
    assert "SCALER_NAME" in result.stdout


@pytest.mark.parametrize(
    "text",
    [
        "x: $${SECRET_NOPE}\n",
        "x: ${SECRET_NOPE:-fallback}\n",
        "x: ${SECRET_NOPE:=fallback}\n",
        "x: ${NOT_CLUSTER_WIDE}\n",
    ],
)
def test_secret_keys_ignored_references(tmp_path, text):
    result = secret_keys(tmp_path, {"a.yaml": text})
    assert result.returncode == 0, result.stdout


def test_secret_keys_default_does_not_hide_prefix_match(tmp_path):
    result = secret_keys(tmp_path, {"a.yaml": "x: ${SECRET_DOMAIN:=test}\n"}, keys="NAS_IP\n")
    assert result.returncode == 0, result.stdout


def test_secret_keys_per_kustomization_substitute(tmp_path):
    result = secret_keys(tmp_path, {"a.yaml": "x: ${SCALER_NAME}\n", "ks.yaml": KS_SUBSTITUTE})
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("path", ["", "  path: null\n", "  path: ''\n"],
                         ids=["absent", "null", "empty"])
def test_secret_keys_kustomization_without_path_cannot_supply_a_key(tmp_path, path):
    ks = f"kind: Kustomization\nspec:\n{path}  postBuild:\n    substitute:\n      SECRET_NEW: demo\n"
    result = secret_keys(tmp_path, {"ks.yaml": ks, "app/config.yaml": SHARED_CONFIG})
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/app/config.yaml" in result.stdout


def test_secret_keys_substitute_is_scoped_to_its_kustomization(tmp_path):
    ks = """kind: Kustomization
spec:
  path: ./kubernetes/one
  postBuild:
    substitute:
      SECRET_NEW: demo
"""
    result = secret_keys(
        tmp_path,
        {"ks.yaml": ks, "one/a.yaml": "x: ${SECRET_NEW}\n", "two/b.yaml": "x: ${SECRET_NEW}\n"},
    )
    assert result.returncode == 1, result.stdout
    assert "SECRET_NEW" in result.stdout
    assert "two/b.yaml" in result.stdout
    assert "one/a.yaml" not in result.stdout


def test_secret_keys_shared_resource_needs_key_for_every_consumer(tmp_path):
    def ks(name, with_value):
        sub = "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n" if with_value else ""
        return f"kind: Kustomization\nmetadata:\n  name: {name}\nspec:\n  path: ./kubernetes/{name}\n  components:\n    - ../shared\n{sub}"

    result = secret_keys(
        tmp_path,
        {
            "ks-a.yaml": ks("a", True),
            "ks-b.yaml": ks("b", False),
            "a/kustomization.yaml": "kind: Kustomization\n",
            "b/kustomization.yaml": "kind: Kustomization\n",
            "shared/x.yaml": "x: ${SECRET_NEW}\n",
        },
    )
    assert result.returncode == 1, result.stdout
    assert "SECRET_NEW" in result.stdout


def test_secret_keys_shared_resource_ok_when_every_consumer_sets_it(tmp_path):
    def ks(name):
        return (f"kind: Kustomization\nspec:\n  path: ./kubernetes/{name}\n  components:\n    - ../shared\n"
                "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n")

    result = secret_keys(
        tmp_path,
        {"ks-a.yaml": ks("a"), "ks-b.yaml": ks("b"), "a/k.yaml": "x: 1\n", "b/k.yaml": "x: 1\n",
         "shared/x.yaml": "x: ${SECRET_NEW}\n"},
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("flux_consumer", [False, True], ids=["standalone", "flux-consumer"])
def test_secret_keys_substitution_disabled_generator_file(tmp_path, flux_consumer):
    kustomization = """generatorOptions:
  annotations:
    kustomize.toolkit.fluxcd.io/substitute: disabled
configMapGenerator:
  - name: cfg
    files:
      - config.yaml=./resources/config.yaml
"""
    manifests = {"app/kustomization.yaml": kustomization, "app/resources/config.yaml": "p: ${SECRET_NOPE}\n"}
    if flux_consumer:
        manifests["ks.yaml"] = "kind: Kustomization\nspec:\n  path: ./kubernetes/app\n"
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout


SHARED_CONFIG = """apiVersion: v1
kind: ConfigMap
metadata:
  name: cfg
data:
  value: ${SECRET_NEW}
"""
DISABLED_CONFIG = SHARED_CONFIG.replace("  name: cfg", """  name: literal
  annotations:
    kustomize.toolkit.fluxcd.io/substitute: disabled""")
SHARED_GENERATOR = """configMapGenerator:
  - name: cfg
    files:
      - config.yaml=../shared/nested/config.yaml
"""
BUILTIN_GENERATOR = """apiVersion: builtin
kind: ConfigMapGenerator
metadata: {name: cfg}
files: [../shared/nested/config.yaml]
"""


def shared_generator_input(second_use, content=SHARED_CONFIG, local_value=False):
    post_build = "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n" if local_value else ""
    second_path = "shared" if second_use is None else "second"
    manifests = {
        "ks.yaml": (
            "kind: Kustomization\nspec:\n  path: ./kubernetes/disabled\n"
            f"---\nkind: Kustomization\nspec:\n  path: ./kubernetes/{second_path}\n{post_build}"
        ),
        "disabled/kustomization.yaml": SHARED_GENERATOR + (
            "    options:\n      annotations:\n        kustomize.toolkit.fluxcd.io/substitute: disabled\n"
        ),
        "shared/nested/config.yaml": content,
    }
    if second_use is not None:
        manifests["second/kustomization.yml"] = second_use
    return manifests


@pytest.mark.parametrize("enabled_use, extra, content", [
    ("resources: [../shared/nested/config.yaml]\n", {}, SHARED_CONFIG),
    (SHARED_GENERATOR, {}, SHARED_CONFIG),
    (None, {}, SHARED_CONFIG),
    ("generators: [plugins/config.yaml]\n", {"second/plugins/config.yaml": BUILTIN_GENERATOR}, SHARED_CONFIG),
    ("generators: [plugins]\n", {
        "second/plugins/kustomization.yaml": "resources: [config.yaml]\n",
        "second/plugins/config.yaml": BUILTIN_GENERATOR,
    }, SHARED_CONFIG),
    ("generators:\n  - |\n" + indent(BUILTIN_GENERATOR, "    "), {}, SHARED_CONFIG),
    ("bases: [../shared]\n", {"shared/Kustomization": "resources: [nested/config.yaml]\n"}, SHARED_CONFIG),
    ("configMapGenerator:\n  - name: cfg\n    env: ../shared/nested/config.yaml\n", {}, "KEY=${SECRET_NEW}\n"),
    (SHARED_GENERATOR, {}, DISABLED_CONFIG),
    ("generatorOptions:\n  labels:\n    kustomize.toolkit.fluxcd.io/substitute: disabled\n"
     + SHARED_GENERATOR + "    options:\n      labels:\n        kustomize.toolkit.fluxcd.io/substitute: enabled\n",
     {}, SHARED_CONFIG),
], ids=["resource", "generator", "implicit-resource", "builtin", "builtin-dir", "builtin-inline", "bases", "env",
        "disabled-resource-as-data", "override-label"])
@pytest.mark.parametrize("local_value", [False, True], ids=["missing-key", "local-key"])
def test_secret_keys_shared_disabled_generator_input(tmp_path, enabled_use, extra, content, local_value):
    manifests = shared_generator_input(enabled_use, content, local_value)
    result = secret_keys(tmp_path, {**manifests, **extra})
    if local_value:
        assert result.returncode == 0, result.stdout
    else:
        assert result.returncode == 1, result.stdout
        assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout


def test_secret_keys_disabled_and_enabled_generators_in_same_build(tmp_path):
    manifests = {
        "ks.yaml": "kind: Kustomization\nspec:\n  path: ./kubernetes/app\n",
        "app/kustomization.yaml": """configMapGenerator:
  - name: literal
    files: [config.txt]
    options:
      annotations:
        kustomize.toolkit.fluxcd.io/substitute: disabled
  - name: substituted
    files: [config.txt]
""",
        "app/config.txt": "${SECRET_NEW}\n",
    }
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/app/config.txt" in result.stdout


@pytest.mark.parametrize("second_local_value, third_local_value", [
    (True, False),
    (False, True),
    (True, True),
], ids=["second-only", "third-only", "both"])
def test_secret_keys_disabled_generator_and_two_enabled_consumers(tmp_path, second_local_value, third_local_value):
    manifests = shared_generator_input(SHARED_GENERATOR, "KEY=${SECRET_NEW}\n", local_value=second_local_value)
    manifests["third/kustomization.yaml"] = """configMapGenerator:
  - name: variables
    envs: [../shared/nested/config.yaml]
"""
    manifests["ks.yaml"] += "---\nkind: Kustomization\nspec:\n  path: ./kubernetes/third\n"
    if third_local_value:
        manifests["ks.yaml"] += "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n"

    result = secret_keys(tmp_path, manifests)
    all_local = second_local_value and third_local_value
    assert result.returncode == (0 if all_local else 1), result.stdout
    if not all_local:
        assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout


@pytest.mark.parametrize("second_use", [
    SHARED_GENERATOR.replace("configMapGenerator", "secretGenerator"),
    "generatorOptions:\n  labels:\n    kustomize.toolkit.fluxcd.io/substitute: disabled\n" + SHARED_GENERATOR,
    SHARED_GENERATOR + "    options:\n      labels:\n        kustomize.toolkit.fluxcd.io/substitute: disabled\n",
], ids=["secret", "shared-label", "own-label"])
def test_secret_keys_shared_literal_generator_inputs(tmp_path, second_use):
    result = secret_keys(tmp_path, shared_generator_input(second_use))
    assert result.returncode == 0, result.stdout


def test_secret_keys_generator_and_resource_use_different_references(tmp_path):
    # Only the ConfigMap generator needs the variable from the disabled document.
    content = DISABLED_CONFIG + "---\n" + SHARED_CONFIG.replace("SECRET_NEW", "SECRET_OTHER")
    manifests = shared_generator_input("resources: [../shared/nested/config.yaml]\n", content)
    manifests["ks.yaml"] += (
        "  postBuild:\n    substitute:\n      SECRET_OTHER: demo\n"
        "---\nkind: Kustomization\nspec:\n  path: ./kubernetes/third\n"
        "  postBuild:\n    substitute:\n      SECRET_OTHER: demo\n"
    )
    manifests["third/kustomization.yaml"] = SHARED_GENERATOR
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "SECRET_NEW" in result.stdout
    assert "SECRET_OTHER" not in result.stdout

    manifests["ks.yaml"] += "      SECRET_NEW: demo\n"
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("use", ["resources: [../shared/nested/config.yaml]\n", None], ids=["explicit", "implicit"])
def test_secret_keys_resource_opt_out_per_document(tmp_path, use):
    manifests = shared_generator_input(use, DISABLED_CONFIG)
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout

    manifests["shared/nested/config.yaml"] += "---\n" + SHARED_CONFIG.replace("SECRET_NEW", "SECRET_OTHER")
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "SECRET_OTHER" in result.stdout
    assert "SECRET_NEW" not in result.stdout


@pytest.mark.parametrize("field", ["patches", "patchesStrategicMerge", "patchesJson6902"])
@pytest.mark.parametrize("local_value", [False, True], ids=["missing-key", "local-key"])
def test_secret_keys_shared_patch(tmp_path, local_value, field):
    path = "../shared/nested/config.yaml"
    patch = {"path": path}
    content = SHARED_CONFIG
    if field == "patchesJson6902":
        patch["target"] = {"version": "v1", "kind": "ConfigMap", "name": "cfg"}
        content = "- op: replace\n  path: /data/value\n  value: ${SECRET_NEW}\n"
    overlay = {"resources": ["target.yaml"], field: [path if field == "patchesStrategicMerge" else patch]}
    manifests = shared_generator_input(yaml.safe_dump(overlay), content, local_value)
    manifests["disabled/kustomization.yaml"] = SHARED_GENERATOR.replace("configMapGenerator", "secretGenerator")
    manifests["second/target.yaml"] = SHARED_CONFIG.replace("${SECRET_NEW}", "original")
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == (0 if local_value else 1), result.stdout
    if not local_value:
        assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout


@pytest.mark.parametrize("field", ["annotations", "labels"])
@pytest.mark.parametrize("generated", [False, True], ids=["resource", "config-map"])
@pytest.mark.parametrize("setting", ["enabled", "disabled"])
def test_secret_keys_overlay_substitution_per_consumer(tmp_path, field, generated, setting):
    key = "kustomize.toolkit.fluxcd.io/substitute"
    original = "disabled" if setting == "enabled" else "enabled"
    overlay = {"resources": ["../base"]}
    if field == "annotations":
        overlay["commonAnnotations"] = {key: setting}
    else:
        overlay["labels"] = [{"pairs": {key: setting}}]
    content = yaml.safe_load(SHARED_CONFIG)
    if generated:
        base = yaml.safe_load(SHARED_GENERATOR)
        base["configMapGenerator"][0]["options"] = {field: {key: original}}
    else:
        base = {"resources": ["../shared/nested/config.yaml"]}
        content["metadata"][field] = {key: original}
    manifests = {
        "shared/nested/config.yaml": yaml.safe_dump(content),
        "base/kustomization.yaml": yaml.safe_dump(base),
        "overlay/kustomization.yaml": yaml.safe_dump(overlay),
        "ks.yaml": (
            "kind: Kustomization\nspec:\n  path: ./kubernetes/base\n"
            "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n"
            "---\nkind: Kustomization\nspec:\n  path: ./kubernetes/overlay\n"
        ),
    }
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == (1 if setting == "enabled" else 0), result.stdout
    if setting == "enabled":
        assert "unknown cluster-secrets key SECRET_NEW" in result.stdout


def test_secret_keys_overlay_enabling_label_keeps_disabled_annotation(tmp_path):
    manifests = shared_generator_input(
        "resources: [../shared/nested/config.yaml]\n"
        "labels:\n  - pairs:\n      kustomize.toolkit.fluxcd.io/substitute: enabled\n",
        DISABLED_CONFIG,
    )
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("change", [
    "patch", "flux-patch", "implicit-flux-patch", "component", "merge", "remove-labels", "flux-remove-labels",
])
@pytest.mark.parametrize("setting", ["enabled", "disabled"])
def test_secret_keys_transformed_generator(tmp_path, change, setting):
    key = "kustomize.toolkit.fluxcd.io/substitute"
    original = "disabled" if setting == "enabled" else "enabled"
    base = yaml.safe_load(SHARED_GENERATOR.replace("../shared/", "../../shared/"))
    base["configMapGenerator"][0]["options"] = {"labels": {key: original}}
    overlay = {"resources": ["base"]}
    manifests = {
        "ks.yaml": (
            "kind: Kustomization\nspec:\n  path: ./kubernetes/overlay/base\n"
            "  postBuild:\n    substitute:\n      SECRET_NEW: demo\n"
            "---\nkind: Kustomization\nspec:\n  path: ./kubernetes/overlay\n"
        ),
        "shared/nested/config.yaml": SHARED_CONFIG,
    }
    if change.endswith(("patch", "remove-labels")):
        base["configMapGenerator"].append({
            "name": "other", "files": ["other.txt"], "options": {"labels": {key: "disabled"}},
        })
        manifests["overlay/base/other.txt"] = "${SECRET_OTHER}"
        patch = yaml.safe_dump({
            "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cfg", "labels": {key: setting}},
        })
        target = {}
        if change.endswith("remove-labels"):
            patch = "- op: remove\n  path: /metadata/labels\n"
            target = {"target": {"kind": "ConfigMap", "name": "cfg"}}
        if change in ("patch", "remove-labels"):
            manifests["overlay/patch.yaml"] = patch
            overlay["patches"] = [{"path": "patch.yaml", **target}]
        else:
            manifests["ks.yaml"] += indent(yaml.safe_dump({"patches": [{"patch": patch, **target}]}), "  ")
    elif change == "component":
        overlay["components"] = ["../first", "../second"]
        for name, value in [("first", original), ("second", setting)]:
            manifests[f"{name}/kustomization.yaml"] = yaml.safe_dump({
                "apiVersion": "kustomize.config.k8s.io/v1alpha1", "kind": "Component",
                "labels": [{"pairs": {key: value}}],
            })
    else:
        overlay["configMapGenerator"] = [{
            "name": "cfg", "behavior": "merge", "literals": ["extra=value"],
            "options": {"labels": {key: setting}},
        }]
    manifests["overlay/base/kustomization.yaml"] = yaml.safe_dump(base)
    if change != "implicit-flux-patch":
        manifests["overlay/kustomization.yaml"] = yaml.safe_dump(overlay)
    result = secret_keys(tmp_path, manifests)
    enabled = setting == "enabled" or change.endswith("remove-labels")
    assert result.returncode == int(enabled), result.stdout
    if enabled:
        assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout
        assert "SECRET_OTHER" not in result.stdout


@pytest.mark.parametrize("change", ["component", "patch", "flux-patch"])
@pytest.mark.parametrize("setting", ["enabled", "disabled"])
def test_secret_keys_transformed_resource(tmp_path, change, setting):
    key = "kustomize.toolkit.fluxcd.io/substitute"
    resource = yaml.safe_load(SHARED_CONFIG)
    resource["metadata"]["labels"] = {key: "disabled" if setting == "enabled" else "enabled"}
    overlay = {"resources": ["../shared/nested/config.yaml"]}
    manifests = shared_generator_input("", yaml.safe_dump(resource))
    if change == "component":
        overlay["components"] = ["../component"]
        manifests["component/kustomization.yaml"] = yaml.safe_dump({
            "apiVersion": "kustomize.config.k8s.io/v1alpha1", "kind": "Component",
            "labels": [{"pairs": {key: setting}}],
        })
    else:
        patch = yaml.safe_dump({
            "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "cfg", "labels": {key: setting}},
        })
        if change == "patch":
            manifests["second/patch.yaml"] = patch
            overlay["patches"] = [{"path": "patch.yaml"}]
        else:
            manifests["ks.yaml"] += "  patches:\n    - patch: |\n" + indent(patch, "        ")
    manifests["second/kustomization.yml"] = yaml.safe_dump(overlay)
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == (1 if setting == "enabled" else 0), result.stdout
    if setting == "enabled":
        assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout


@pytest.mark.parametrize("disabled_wrapper, item, expected", [
    (True, SHARED_CONFIG, 1),
    (False, DISABLED_CONFIG, 0),
], ids=["disabled-wrapper", "disabled-item"])
def test_secret_keys_list_substitution_per_item(tmp_path, disabled_wrapper, item, expected):
    wrapper = {"apiVersion": "v1", "kind": "List", "items": [yaml.safe_load(item)]}
    if disabled_wrapper:
        wrapper["metadata"] = {"annotations": {"kustomize.toolkit.fluxcd.io/substitute": "disabled"}}
    manifests = shared_generator_input("resources: [../shared/nested/config.yaml]\n", yaml.safe_dump(wrapper))
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == expected, result.stdout
    if expected:
        assert "unknown cluster-secrets key SECRET_NEW" in result.stdout


def flux_ks(name, path, namespace="flux-system", substitute=None):
    """A Flux Kustomization document as an app's ks.yaml declares it."""
    spec = {"path": path} if path is not None else {}
    if substitute is not None:
        spec["postBuild"] = {"substitute": substitute}
    return yaml.safe_dump({
        "apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization",
        "metadata": {"name": name, "namespace": namespace}, "spec": spec,
    })


def test_secret_keys_disabled_and_enabled_generator_in_one_kustomization(tmp_path):
    # One consumer, two generators over the same file: the disabled one must not hide it.
    disabled = "    options:\n      annotations:\n        kustomize.toolkit.fluxcd.io/substitute: disabled\n"
    both = SHARED_GENERATOR + disabled + SHARED_GENERATOR.split("\n", 1)[1].replace("name: cfg", "name: other")
    manifests = {
        "ks.yaml": flux_ks("app", "./kubernetes/app"),
        "app/kustomization.yaml": both,
        "shared/nested/config.yaml": SHARED_CONFIG,
    }
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/shared/nested/config.yaml" in result.stdout


@pytest.mark.parametrize("own", ["", "${SECRET_NEW}"], ids=["plain", "own-reference"])
def test_secret_keys_disabled_generator_hides_only_its_input(tmp_path, own):
    # The disabled generator's input is skipped; another consumer's own files are still checked.
    manifests = shared_generator_input("resources: [config.yaml]\n")
    manifests["second/config.yaml"] = f"apiVersion: v1\nkind: ConfigMap\nmetadata: {{name: x}}\ndata: {{v: '{own}'}}\n"
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == int(bool(own)), result.stdout
    if own:
        assert "used in kubernetes/second/config.yaml" in result.stdout
        assert "shared/nested" not in result.stdout


def test_secret_keys_app_without_helmrelease(tmp_path):
    # Plain manifests are checked like any HelmRelease values.
    deployment = "kind: Deployment\nspec:\n  host: ${SECRET_DOMAIN}\n  other: ${SECRET_NOPE}\n"
    manifests = {
        "apps/demo/plain/ks.yaml": flux_ks("plain", "./kubernetes/apps/demo/plain/app"),
        "apps/demo/plain/app/kustomization.yaml": "resources: [deployment.yaml]\n",
        "apps/demo/plain/app/deployment.yaml": deployment,
    }
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NOPE: used in kubernetes/apps/demo/plain/app/deployment.yaml" in result.stdout
    assert "SECRET_DOMAIN" not in result.stdout


@pytest.mark.parametrize("spec_path", [None, ""], ids=["missing", "empty"])
def test_secret_keys_ks_without_path_does_not_scope_names(tmp_path, spec_path):
    # Without a path the Kustomization is not treated as a consumer, so its substitute
    # names cannot excuse a reference anywhere. Real pathless ones build another source;
    # a pathless one on this repo's source is not modelled.
    manifests = {
        "apps/demo/app/ks.yaml": flux_ks("app", spec_path, substitute={"SECRET_NEW": "demo"}),
        "apps/demo/app/app/config.yaml": "x: ${SECRET_NEW}\n",
    }
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/apps/demo/app/app/config.yaml" in result.stdout


@pytest.mark.parametrize("substitute", [None, {}, "null"], ids=["absent", "empty", "null"])
def test_secret_keys_ks_with_empty_or_missing_substitute(tmp_path, substitute):
    ks = flux_ks("app", "./kubernetes/app", substitute=substitute if substitute != "null" else None)
    if substitute == "null":
        ks += "  postBuild:\n    substitute: null\n    substituteFrom: [{kind: Secret, name: cluster-secrets}]\n"
    # A second Kustomization over the same path sets SECRET_NOPE locally, so the failure
    # can only come from the one with the empty, absent or null substitute.
    other = flux_ks("other", "./kubernetes/app", substitute={"SECRET_NOPE": "x"})
    manifests = {"ks.yaml": ks, "other-ks.yaml": other, "app/a.yaml": "x: ${SECRET_DOMAIN} ${SECRET_NOPE}\n"}
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "SECRET_NOPE" in result.stdout and "SECRET_DOMAIN" not in result.stdout


def test_secret_keys_ks_path_to_missing_directory(tmp_path):
    manifests = {"ks.yaml": flux_ks("gone", "./kubernetes/apps/demo/gone/app"), "other/a.yaml": "x: 1\n"}
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout + result.stderr


def test_secret_keys_duplicate_app_names_across_namespaces(tmp_path):
    # Names are scoped by path, not by Kustomization name: same-named apps stay apart.
    manifests = {}
    for namespace, local in [("alpha", True), ("beta", False)]:
        folder = f"apps/{namespace}/same"
        manifests[f"{folder}/ks.yaml"] = flux_ks(
            "same", f"./kubernetes/{folder}/app", namespace=namespace,
            substitute={"SECRET_NEW": "demo"} if local else {"APP": "same"},
        )
        manifests[f"{folder}/app/kustomization.yaml"] = "resources: [config.yaml]\n"
        manifests[f"{folder}/app/config.yaml"] = "x: ${SECRET_NEW} ${APP}\n"
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 1, result.stdout
    assert "unknown cluster-secrets key SECRET_NEW: used in kubernetes/apps/beta/same/app/config.yaml" in result.stdout
    assert "alpha" not in result.stdout


def test_secret_keys_ks_file_with_empty_and_foreign_documents(tmp_path):
    ks = "---\n---\n- not\n- a mapping\n---\nkind: GitRepository\nspec: {path: ./kubernetes/app}\n---\n" + flux_ks(
        "app", "./kubernetes/app", substitute={"SECRET_NEW": "demo"})
    manifests = {"ks.yaml": ks, "app/a.yaml": "x: ${SECRET_NEW}\n"}
    result = secret_keys(tmp_path, manifests)
    assert result.returncode == 0, result.stdout
