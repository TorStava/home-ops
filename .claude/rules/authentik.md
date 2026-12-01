---
paths:
  - "kubernetes/apps/security/**"
  - "scripts/check-authentik-blueprints.py"
  - "docs/adr/**"
---

# Authentik lessons

- A new blueprint ConfigMap may not be discovered: check the BlueprintInstance via `ak shell`, and run `blueprints_discovery.send()` if it is absent. A `metaapplyblueprint` with `required: true` to a file added in the same change fails the sync until discovery has run: list the discovery step and a re-run of the sync after merge.
- Validate blueprint attributes against the pod's `/blueprints/schema.json`, and check the UI behaviour in the web bundle: a schema-valid field can do nothing (`show_source_labels` is ignored for a `promoted` source).
- Blueprints create and update but never remove: removal needs an explicit `state: absent` entry.
- `is_superuser` is a property of the group, not a user field. `ak shell -c` through `docker` mangles quoting: put the code in a mounted file and `exec(open(...).read())`.
- Brand CSS goes into every shadow root; PatternFly's `.pf-c-button.pf-m-primary` beats a single-class override, so repeat the classes. Measure dark mode contrast too.
- A proxy provider's outpost also accepts an app password as Basic auth (no MFA), whatever `intercept_header_auth` says.
