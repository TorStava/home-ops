# Tool template

Copy these four files to `kubernetes/apps/tools/<tool>/` to add a tool (the full steps are in
`docs/tools-hosting.md`). They carry the extension `.tmpl` so Flux never reads them from here. Replace
`__TOOL__` with the tool's name (lowercase letters, digits, hyphens; it becomes the subdomain) and
`__OWNER_REPO__` with the tool's image repository name on ghcr, then drop the `.tmpl`:

| File | Goes to |
| --- | --- |
| `ks.yaml.tmpl` | `kubernetes/apps/tools/<tool>/ks.yaml`, listed in `kubernetes/apps/tools/kustomization.yaml` |
| `kustomization.yaml.tmpl` | `kubernetes/apps/tools/<tool>/app/kustomization.yaml` |
| `helmrelease.yaml.tmpl` | `kubernetes/apps/tools/<tool>/app/helmrelease.yaml` |
| `ocirepository.yaml.tmpl` | `kubernetes/apps/tools/<tool>/app/ocirepository.yaml` |
| `gatus.yaml.tmpl` | `kubernetes/apps/tools/<tool>/app/gatus.yaml` |

Also: one entry in `kubernetes/apps/tools/tools.yaml` (then `python3 scripts/render-tools-site.py`) and one line
in `scripts/external-routes.allowlist`.

The image is an unprivileged nginx built and pushed to ghcr by the tool's own repo CI, serving on port 8080 with
`GET /healthz` answering 200 and no writes outside `/tmp`. Pin it by tag and digest; the tool repo's pin PR
(or Renovate) is then the only edit a release needs.
