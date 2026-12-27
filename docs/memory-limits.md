# Container memory limits

Every long-running container sets `resources.limits.memory`, so a leak or a spike is OOM-killed in that
container instead of starving its neighbours on the single node. Tracked in #1327.

## The rule

- `limits.memory` is about 1.5x the 30-day peak working set of the container.
- Set `requests.memory` explicitly: a limit alone becomes the request.
- No CPU limits (they throttle without protecting anything on one node).
- Operator-generated pods (CNPG, Dragonfly) are sized through their custom resources, not here.

## Provisional limits

Part 1 was written without access to the metrics store, so there was no 30-day peak behind the numbers.
Each limit comes from the app's existing request (about 2-4x) or, where it had none, an estimate for the
app type, and errs high on purpose. Tighten each to 1.5x its real peak once the data is read. The table of
every limit and its basis is in the PR that added them (#1863).

The DNS controllers (`cloudflare-dns`, `cloudflare-dns-brtest`) are not covered yet: the WP public zone
safety check allows only a reviewed set of keys in their values, so adding `resources` there needs that
check widened first.

## 24-hour OOM check

After a change that adds or lowers limits, wait 24 hours and look for containers killed for memory:

```sh
kubectl get pods -A -o json | jq -r '.items[] | . as $p | .status.containerStatuses[]?
  | select(.lastState.terminated.reason == "OOMKilled")
  | "\($p.metadata.namespace)/\($p.metadata.name) \(.name)"'
```

Raise any hit to 1.5x its observed peak, in a PR of its own.
