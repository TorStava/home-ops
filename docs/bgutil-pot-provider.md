# bgutil PO token provider

YouTube increasingly requires a proof-of-origin (PO) token for downloads. The `bgutil-pot-provider` Deployment in the `downloads` namespace is a small Node HTTP server (upstream `bgutil-ytdlp-pot-provider`, port 4416) that mints those tokens. TubeArchivist's yt-dlp loads the matching yt-dlp plugin, which asks the server for a token before each download.

Manifests: `kubernetes/apps/downloads/bgutil-pot-provider/`. A CiliumNetworkPolicy admits only the TubeArchivist web pod on port 4416 (the server is unauthenticated).

## Pointing TubeArchivist at it

In TubeArchivist: **Settings > Application > Cookie > "PO Token Provider URL"**, value:

```text
http://bgutil-pot-provider.downloads.svc.cluster.local:4416
```

The UI saves it as `downloads.pot_provider_url`. The API equivalent (token from the TubeArchivist profile page):

```sh
curl -X POST "$TA_URL/api/appsettings/config/" \
  -H "Authorization: Token $TA_TOKEN" -H 'Content-Type: application/json' \
  -d '{"downloads.pot_provider_url": "http://bgutil-pot-provider.downloads.svc.cluster.local:4416"}'
```

This is a post-merge step: Flux deploys the server, but the setting lives in TubeArchivist's own config.

## Verify

```sh
kubectl -n downloads get pods -l app.kubernetes.io/name=bgutil-pot-provider   # 1/1 Ready
kubectl -n downloads rollout status deploy/bgutil-pot-provider
# verbose yt-dlp run from the TubeArchivist pod: the log must list `bgutil:http`
# among the PO token providers and show a token being fetched
kubectl -n downloads exec deploy/tubearchivist-web -- \
  yt-dlp -v --skip-download 'https://www.youtube.com/watch?v=<video id>' 2>&1 | grep -i -E 'bgutil|po token'
```

If `bgutil:http` is missing, the plugin is disabled or the URL is unset; if it is listed but no token arrives, check the server logs and the network policy.

## Rollback

Clear "PO Token Provider URL" in the TubeArchivist setting (downloads fall back to the behaviour before the provider), or revert the PR; Flux then removes the Deployment.

## Version coupling

The server tag must match the plugin bundled in the TubeArchivist image; a major mismatch makes the plugin refuse the server, silently. TubeArchivist v0.6.1 pins the plugin as a git commit of the bbilly1 fork, `bgutil-ytdlp-pot-provider@9b8f5e8`: upstream 2.0.2 plus 3 fork commits, including "add disable flag for http". The server tag is therefore 2.0.2.

On a TubeArchivist bump, find the plugin commit in that release's `backend/requirements.txt`, then compare the fork commit with the upstream tag (for example `git log --oneline 2.0.2..<commit>` in a clone of the fork with upstream added). Bump the server tag only if the base version moved. Renovate does not automerge either image (see `.renovaterc.json5`).
