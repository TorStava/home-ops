# bgutil PO token provider

YouTube increasingly requires a proof-of-origin (PO) token for downloads. The `bgutil-pot-provider` Deployment in the `downloads` namespace is a small Node HTTP server (upstream `bgutil-ytdlp-pot-provider`, port 4416) that mints those tokens. TubeArchivist's yt-dlp loads the matching yt-dlp plugin, which asks the server for a token before each download.

Manifests: `kubernetes/apps/downloads/bgutil-pot-provider/`. A CiliumNetworkPolicy admits only the TubeArchivist web pod on port 4416 (the server is unauthenticated).

## Pointing TubeArchivist at it

In TubeArchivist: **Settings > Application > Cookie > "PO Token Provider URL"**, value:

```text
http://bgutil-pot-provider.downloads.svc.cluster.local:4416
```

The UI saves it as `downloads.pot_provider_url`. The API equivalent (token under **Settings > Application > Integrations > API token**):

```sh
curl -X POST "$TA_URL/api/appsettings/config/" \
  -H "Authorization: Token $TA_TOKEN" -H 'Content-Type: application/json' \
  -d '{"downloads": {"pot_provider_url": "http://bgutil-pot-provider.downloads.svc.cluster.local:4416"}}'
```

Rollback form (clears the setting):

```sh
curl -X POST "$TA_URL/api/appsettings/config/" \
  -H "Authorization: Token $TA_TOKEN" -H 'Content-Type: application/json' \
  -d '{"downloads": {"pot_provider_url": null}}'
```

The API takes nested JSON; a dotted key such as `"downloads.pot_provider_url"` is rejected with 400 "Unknown fields".

This is a post-merge step: Flux deploys the server, but the setting lives in TubeArchivist's own config.

## Verify

```sh
kubectl -n downloads get pods -l app.kubernetes.io/name=bgutil-pot-provider   # 1/1 Ready
kubectl -n downloads rollout status deploy/bgutil-pot-provider
# verbose yt-dlp run from the TubeArchivist pod, with the server URL given explicitly: the log must
# list `bgutil:http` among the PO token providers and show a token being fetched. This proves the pod
# can reach the server through the network policy.
kubectl -n downloads exec deploy/tubearchivist-web -- \
  yt-dlp -v --skip-download \
  --extractor-args "youtubepot-bgutilhttp:base_url=http://bgutil-pot-provider.downloads.svc.cluster.local:4416" \
  'https://www.youtube.com/watch?v=<video id>' 2>&1 | grep -i -E 'bgutil|po token'
# TubeArchivist's own setting is checked separately: downloads.pot_provider_url in the response
curl -H "Authorization: Token $TA_TOKEN" "$TA_URL/api/appsettings/config/"
```

Without the `--extractor-args` the plugin uses its default `http://127.0.0.1:4416` and reports `/ping` errors even when everything is fine. If `bgutil:http` is missing from this run, the plugin is not installed. If it is listed but no token arrives, check the server logs and the network policy. A CLI run never gets the disable flag TubeArchivist sets when the URL is empty, so it cannot show whether TubeArchivist's setting is in effect; use the config call above.

## Rollback

Clear "PO Token Provider URL" in the TubeArchivist setting (downloads fall back to the behaviour before the provider), or revert the PR; Flux then removes the Deployment.

## Version coupling

The server tag must match the plugin bundled in the TubeArchivist image; the plugin's `_check_version` logs a warning on any version difference, and on a major mismatch it warns and then rejects the request. TubeArchivist may not surface the yt-dlp log, so a mismatch can go unnoticed. TubeArchivist v0.6.1 pins the plugin as a git commit of the bbilly1 fork, `bgutil-ytdlp-pot-provider@9b8f5e8`: upstream 2.0.2 plus 3 fork commits, including "add disable flag for http". The server tag is therefore 2.0.2.

On a TubeArchivist bump, find the plugin commit in that release's `backend/requirements.txt`, then compare the fork commit with the upstream tag (for example `git log --oneline 2.0.2..<commit>` in a clone of the fork with upstream added). Bump the server tag only if the base version moved. Renovate does not automerge either image (see `.renovaterc.json5`).
