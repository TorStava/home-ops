#!/usr/bin/env bash
# Run the pinned flux-local image with the workspace mounted at /github/workspace, as the
# docker:// action does, and retry when the output shows a transient fetch failure (a 5xx
# or a dropped connection while a Helm chart index is downloaded). Any other failure, such
# as a real test or render error, is returned at once. Usage: flux-local-retry.sh <flux-local args...>
# HOME and the XDG dirs point at a container-local path: helm needs a writable cache, and a bare
# docker run has none ("mkdir /.cache: permission denied").
# Env: FLUX_LOCAL_IMAGE (required), ATTEMPTS (default 3), BACKOFF seconds (default 20).
set -uo pipefail

image="${FLUX_LOCAL_IMAGE:?FLUX_LOCAL_IMAGE is required}"
attempts="${ATTEMPTS:-3}"
backoff="${BACKOFF:-20}"
workspace="${GITHUB_WORKSPACE:-$PWD}"
transient='(HTTP|status|code)[ :=]*50[234]|50[234] (Bad Gateway|Service Unavailable|Gateway Time-?out)|Service Unavailable|Bad Gateway|Gateway Time-?out|connection reset by peer|i/o timeout|TLS handshake timeout|unexpected EOF'

log="$(mktemp)"
trap 'rm -f "$log"' EXIT

for ((i = 1; i <= attempts; i++)); do
  docker run --rm -v "$workspace:/github/workspace" -w /github/workspace \
    -e HOME=/tmp/flux-local-home -e XDG_CACHE_HOME=/tmp/flux-local-home/.cache \
    -e XDG_CONFIG_HOME=/tmp/flux-local-home/.config "$image" "$@" 2>&1 | tee "$log"
  rc="${PIPESTATUS[0]}"
  [ "$rc" -eq 0 ] && exit 0
  if ! grep -Eiq "$transient" "$log"; then
    echo "flux-local failed (exit $rc) without a fetch error; not retrying" >&2
    exit "$rc"
  fi
  if [ "$i" -lt "$attempts" ]; then
    echo "flux-local hit a fetch error (attempt $i of $attempts); retrying in ${backoff}s" >&2
    sleep "$backoff"
  fi
done
echo "flux-local still failing on a fetch error after $attempts attempts" >&2
exit "$rc"
