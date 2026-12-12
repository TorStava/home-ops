# CI lint checks

The path-scoped lint workflow checks tracked YAML with yamllint and shell scripts
under `scripts/` and `bootstrap/` with ShellCheck. It also runs when its YAML
configuration or the ShellCheck configuration changes. Run the same checks locally:

```sh
git ls-files -z '*.yaml' '*.yml' | xargs -0 -r yamllint -c .yamllint.yaml
while IFS= read -r -d '' file; do
  if [[ "$file" == *.sh ]] || head -n 1 "$file" | grep -Eq '^#!.*/(env +)?(ba|da|k|z)?sh([[:space:]]|$)'; then
    shellcheck "$file" || exit 1
  fi
done < <(git ls-files -z scripts/ bootstrap/)
```

Run the shell check in Bash. It includes `.sh` files and shell scripts with a
shebang, including extensionless scripts.

The YAML configuration relaxes rules that conflict with existing files while
retaining syntax, duplicate-key, indentation and whitespace checks. Flux Local
renders Kustomizations and Helm releases and checks chart values, but does not
validate custom-resource field types; the Kubeconform workflow
([kubeconform.md](kubeconform.md)) does, and the server-side validation in
`CLAUDE.md` checks what the schemas cannot.

## Verify an image version pin

When replacing `latest@sha256:…` with a version, run
`crane digest "$IMAGE:$VERSION"` against the upstream registry and compare the
result with the digest in the HelmRelease. Compare the full manifest digest,
which can identify a multi-platform index. For Drawio, `32.8.3` resolves to
the same digest as the existing pin. If no version tag matches, keep the
digest and record the reason next to the tag.

Run `npx --package renovate renovate-config-validator --strict` to validate
the Renovate configuration. The `tdarr` rule groups the server and node
images so their versions advance together. The other images are updated
independently, and both Gluetun references use the same image dependency.
