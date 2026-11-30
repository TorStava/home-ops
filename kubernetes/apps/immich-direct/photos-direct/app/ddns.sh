#!/bin/sh
# Keeps the DNSEndpoint photos-direct pointed at the home line's public IPv4 (dynamic; residential). It runs every
# 5 minutes from the photos-direct-ddns CronJob, asks Cloudflare which address this cluster's traffic leaves from,
# and patches that one object's target when it differs. cloudflare-dns then updates the public record.
# Its RBAC allows get and patch on that one object and nothing else, and validatingadmissionpolicy.yaml lets the patch
# change only the record's target. It never prints the address.
set -eu

sa=/var/run/secrets/kubernetes.io/serviceaccount
url="https://kubernetes.default.svc/apis/externaldns.k8s.io/v1alpha1/namespaces/$(cat "$sa/namespace")/dnsendpoints/photos-direct"

kube() {
  curl -fsS --max-time 10 --cacert "$sa/ca.crt" -H "Authorization: Bearer $(cat "$sa/token")" "$@"
}

# The address our traffic leaves from, as Cloudflare sees it; the second anycast address if the first fails.
public_ip() {
  for resolver in 1.1.1.1 1.0.0.1; do
    if trace=$(curl -fsS --max-time 10 "https://$resolver/cdn-cgi/trace"); then
      printf '%s\n' "$trace" | sed -n 's/^ip=//p'
      return 0
    fi
  done
  return 1
}

# A public, unicast IPv4 only: a private, shared (CGNAT), loopback, link-local, documentation, benchmark or
# multicast/reserved answer means something is wrong, and publishing it would break the record.
valid_public_ipv4() {
  case "$1" in
    '' | *[!0-9.]* | .* | *. | *..*) return 1 ;;
  esac
  IFS=. read -r a b c d rest <<EOF
$1
EOF
  [ -n "$d" ] && [ -z "$rest" ] || return 1
  for o in "$a" "$b" "$c" "$d"; do
    case "$o" in 0?*) return 1 ;; esac
    [ "$o" -le 255 ] || return 1
  done
  [ "$a" -eq 0 ] || [ "$a" -eq 10 ] || [ "$a" -eq 127 ] || [ "$a" -ge 224 ] && return 1
  [ "$a" -eq 100 ] && [ "$b" -ge 64 ] && [ "$b" -le 127 ] && return 1
  [ "$a" -eq 169 ] && [ "$b" -eq 254 ] && return 1
  [ "$a" -eq 172 ] && [ "$b" -ge 16 ] && [ "$b" -le 31 ] && return 1
  [ "$a" -eq 192 ] && [ "$b" -eq 168 ] && return 1
  [ "$a" -eq 192 ] && [ "$b" -eq 0 ] && { [ "$c" -eq 0 ] || [ "$c" -eq 2 ]; } && return 1
  [ "$a" -eq 198 ] && { [ "$b" -eq 18 ] || [ "$b" -eq 19 ]; } && return 1
  [ "$a" -eq 198 ] && [ "$b" -eq 51 ] && [ "$c" -eq 100 ] && return 1
  [ "$a" -eq 203 ] && [ "$b" -eq 0 ] && [ "$c" -eq 113 ] && return 1
  return 0
}

if ! ip=$(public_ip); then
  echo "photos-direct-ddns: could not ask Cloudflare for the public address; record left as it is" >&2
  exit 1
fi
if ! valid_public_ipv4 "$ip"; then
  echo "photos-direct-ddns: the answer was not a public IPv4 address; record left as it is" >&2
  exit 1
fi

# The API server pretty-prints JSON for curl, so compare without whitespace.
current=$(kube "$url" | tr -d ' \t\n')
case "$current" in
  *"\"targets\":[\"$ip\"]"*)
    echo "photos-direct-ddns: record already up to date"
    exit 0
    ;;
esac

# test: refuse to touch the object if its first endpoint is not the A record this job owns.
kube -X PATCH -H 'Content-Type: application/json-patch+json' --data "[
  {\"op\": \"test\", \"path\": \"/spec/endpoints/0/recordType\", \"value\": \"A\"},
  {\"op\": \"replace\", \"path\": \"/spec/endpoints/0/targets\", \"value\": [\"$ip\"]}
]" "$url" >/dev/null
echo "photos-direct-ddns: record target changed to the current public address"
