#!/usr/bin/env bash
# Manual only. Run from the checkout root, with public test images only.
set -euo pipefail
set +x
ns=actions-runners-docker
src=kubernetes/apps/actions-runners/scale-sets/docker-source/helmrelease.yaml
cache=runner-cache.runner-cache.svc.cluster.local
mode=${1-matrix}
if (( $# > 1 )) || [[ $mode != matrix && $mode != hub ]]; then
  echo "Usage: bash $0 [matrix|hub]" >&2
  exit 2
fi
[[ ${RUNNERS_MCR_DOMAIN:?} =~ ^[a-z0-9][a-z0-9.-]+$ ]] || exit 2
if [[ $mode == matrix ]]; then
  hosts=("${RUNNERS_MCR_DOMAIN:?}" "${RUNNERS_GHCR_DOMAIN:?}" "${RUNNERS_QUAY_DOMAIN:?}")
  refs=("${MCR_IMAGE:?}" "${GHCR_IMAGE:?}" "${QUAY_IMAGE:?}")
  prefixes=(mcr ghcr quay)
  for i in 0 1 2; do
    [[ ${hosts[i]} =~ ^[a-z0-9][a-z0-9.-]+$ && ${refs[i]} =~ ^[a-z0-9][a-z0-9._/-]*:[a-zA-Z0-9._-]+$ ]] || exit 2
  done
fi

runner() { kubectl -n "$ns" "$@"; }
image=$(runner get autoscalingrunnersets -o json | jq -er '
  [.items[].spec.template.spec.containers[] | select(.name=="dind").image]
  | unique | select(length==1) | .[0]')
client() { runner exec "$pod" -- docker -H unix:///runner-docker/docker.sock "$@"; }
bytes() {
  kubectl -n runner-cache exec deploy/runner-cache -c public-pulls -- cat /sys/class/net/eth0/statistics/tx_bytes
}
pod=
cleanup() {
  if [[ -n ${pod:-} ]]; then
    runner delete "$pod" --ignore-not-found --timeout=90s
    pod=
  fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP

start_probe() {
  pod=$(yq -o=json '.spec.values.template' "$src" |
    jq --arg image "$image" --arg setup "${1:-}" --arg store "${2:-}" --arg mcr "$RUNNERS_MCR_DOMAIN" '
      .apiVersion="v1" | .kind="Pod" | .metadata.generateName="daemon-probe-" |
      .spec |= (del(.initContainers) | .restartPolicy="Never" | .activeDeadlineSeconds=600 |
        .containers |= map(select(.name=="dind") |
          .image=$image | .resources.limits.cpu="1" | .resources.limits.memory="1Gi" |
          .args[0] |= (
            if $store == "" then split("${RUNNERS_MCR_DOMAIN}") | join($mcr)
            else
              # Remove the production mirror so it cannot mask a negative case.
              sub("mcr_dir=.*?\\nTOML\\n"; ""; "m") |
              if contains("hosts.toml") then error("unexpected production mirror") else . end |
              sub("containerd-snapshotter=true"; "containerd-snapshotter=" + $store) |
              "set -e\n" + $setup + "\n" + .
            end)))' |
    runner create -f - -o name)
  runner wait --for=condition=Ready "$pod" --timeout=90s
  for _ in {1..30}; do
    if client info >/dev/null 2>&1; then break; fi
    sleep 1
  done
  client info --format '{{.ServerVersion}} {{.Driver}} {{json .DriverStatus}}'
}

if [[ $mode == hub ]]; then
  start_probe
  echo "Use POD=${pod#pod/} in a second terminal. Press Enter here to delete it."
  read -r _
  exit 0
fi

failed=0
for store in true false; do
  for dir in /etc/docker/certs.d /home/rootless/.config/docker/certs.d; do
    echo "containerd-snapshotter=$store directory=$dir"
    setup=$(for i in 0 1 2; do
      cat <<EOF
mkdir -p "$dir/${hosts[i]}"
cat > "$dir/${hosts[i]}/hosts.toml" <<TOML
[host."http://$cache:5001/v2/${prefixes[i]}"]
  capabilities = ["pull", "resolve"]
  override_path = true
TOML
touch -a -t 200001010000 "$dir/${hosts[i]}/hosts.toml"
EOF
    done)
    if [[ $dir == /home/* ]]; then
      setup+=$'\nchown -R rootless /home/rootless/.config/docker'
    fi
    start_probe "$setup" "$store"
    for i in 0 1 2; do
      before=$(bytes)
      result=ok
      if ! client pull "${hosts[i]}/${refs[i]}" >/dev/null 2>&1; then
        result=failed
        failed=1
      fi
      after=$(bytes)
      accessed=$(runner exec "$pod" -- stat -c %x "$dir/${hosts[i]}/hosts.toml")
      echo "${prefixes[i]} pull=$result hosts_atime=$accessed cache_tx_bytes=$((after - before))"
    done
    cleanup
  done
done
exit "$failed"
