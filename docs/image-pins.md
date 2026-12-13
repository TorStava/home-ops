# Image version pins

An image pinned as `latest@sha256:…` gives Renovate a digest bump with no
version, so a reviewer cannot tell a patch from a major. Pin
`<version>@sha256:…` where upstream publishes a tag for the same digest.

## Check that a tag matches a digest

Compare the digest of the candidate tag with the pinned one. The pinned digest
must not change, so the pin is a no-behaviour-change edit:

```sh
docker buildx imagetools inspect docker.io/example/app:1.2.3 | grep Digest
```

Use the digest of the manifest list (the one the pin holds). If no release tag
prints the pinned digest, keep `latest@sha256:…` and leave a comment saying why.

## Result of the `latest@sha256` audit (13 Dec 2026)

- Drawio: `32.8.3` matches the pinned digest, so it is pinned to that version.
- Excalidraw, Mermaid and tdarr inform publish no version tags (Excalidraw
  only `latest`). They stay on `latest@sha256:…`, each with a comment.
- The SOCKS5 proxy digest matches only the moving `master` tag, not `v0.0.4`,
  so it stays on `latest@sha256:…` with a comment.
- Ollama, tdarr server and node, and Gluetun were already pinned to version
  tags.

Renovate: `npx --package renovate renovate-config-validator --strict`. The
`tdarr` rule groups server and node; both Gluetun references share one image
dependency.
