# CI lint checks

The path-scoped lint workflow checks tracked YAML with yamllint and shell scripts
under `scripts/` and `bootstrap/` with ShellCheck. It also runs when its YAML
configuration or the ShellCheck configuration changes. Run the same checks locally:

```sh
git ls-files -z '*.yaml' '*.yml' | xargs -0 -r yamllint -c .yamllint.yaml
git ls-files -z 'scripts/*.sh' 'bootstrap/*.sh' | xargs -0 -r shellcheck
```

The YAML configuration relaxes rules that conflict with existing files while
retaining syntax, duplicate-key, indentation and whitespace checks. Flux Local
renders Kustomizations and Helm releases and checks chart values, but does not
validate custom-resource field types; use the server-side validation in
`CLAUDE.md` for custom resources.
