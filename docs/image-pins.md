# Image version pins

With `latest@sha256:…`, Renovate shows only a digest change. Use
`<version>@sha256:…` when a release tag identifies the same image so reviewers
can tell a patch from a major upgrade.

## Verify a version tag

Compare the top-level digest in the HelmRelease on the current `main` branch
with the first `Digest:` line from the registry. For a multi-platform image,
use the digest of the entire image index.

```sh
docker buildx imagetools inspect jgraph/drawio:33.0.3
```

If the digests match, replace only the tag before `@`. Otherwise, keep the
existing pin and explain why in a comment. Repeat the comparison after a
rebase because both the pin on `main` and the registry tag can change.

## Image audit on 21 Dec 2026

- Drawio `33.0.3` matches the digest from #1761,
  `sha256:f9ef8906a8079f5f87fe0ccdf26a15af323d6e41988cc03f768d2b939a9e6933`.
- Ollama `0.40.23`, Tdarr server and node `3.13.00`, and both Gluetun
  references (`v3.41.3`) already match their pinned digests.
- Excalidraw, Mermaid and Tdarr Inform have no release tags. They keep
  `latest@sha256:…`.
- The qBittorrent SOCKS5 proxy keeps `latest@sha256:…`. Its moving `master`
  tag matches the pin, but releases `v0.0.1` through `v0.0.4` all differ.

The Renovate `tdarr` rule groups the server and node in one PR. Both Gluetun
references use the same image dependency. Validate the configuration with
`npx --package renovate renovate-config-validator --strict`.
