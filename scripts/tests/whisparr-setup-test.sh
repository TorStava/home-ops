#!/bin/sh
# Tests for kubernetes/apps/downloads/whisparr/app/whisparr-setup.sh with a stub curl that serves
# canned API answers from files and logs every call. Needs jq (fails without it). Run: sh scripts/tests/whisparr-setup-test.sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
script=$here/../../kubernetes/apps/downloads/whisparr/app/whisparr-setup.sh
fail=0
check() { # name want got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: want '$2' got '$3'"; fail=1; fi
}
command -v jq >/dev/null 2>&1 || { echo "FAIL whisparr-setup: jq missing (the tests need it)"; exit 1; }

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"
# Every argv word of curl or jq holding a test secret is recorded in $LEAK (outside $FIX, which setup wipes).
LEAK=$tmp/argv-leak
export LEAK
# Stub: fixture file $FIX/<METHOD>_<path with / and ? as _>; code file with the same name + .code (default 200).
cat >"$tmp/bin/curl" <<'STUB'
#!/bin/sh
for w in "$@"; do case $w in *wkey* | *pkey* | *skey* | *qpass*) printf 'curl: %s\n' "$w" >>"$LEAK" ;; esac; done
method=GET
data=
url=
while [ $# -gt 0 ]; do
  case $1 in
    -X) method=$2; shift ;;
    -d) echo 'curl: request body in -d' >>"$LEAK"; data=$2; shift ;;
    --data-binary) data=$(cat "${2#@}"); shift ;;
    -K) cfg=$(cat); case $cfg in url*) url=${cfg#*\"}; url=${url%\"*} ;; esac ;;
    -m | -H | -w) shift ;;
    http*) url=$1 ;;
  esac
  shift
done
path=${url#http://*.svc.cluster.local}
path=${path#:*/api}; case $url in *'/api?'*) path=/api?${url#*/api?} ;; esac
path=$(printf '%s' "$path" | sed 's/&apikey=.*//')
key=$(printf '%s_%s' "$method" "$path" | tr '/?' '__')
echo "$method $path" >>"$FIX/calls"
[ -z "$data" ] || printf '%s\n' "$data" >>"$FIX/body.$key"
if [ -f "$FIX/$key" ]; then cat "$FIX/$key"; else echo '[]'; fi
printf '\n%s\n' "$(cat "$FIX/$key.code" 2>/dev/null || echo 200)"
STUB
chmod +x "$tmp/bin/curl"
# jq wrapper: records secret argv words, then runs the real jq.
real_jq=$(command -v jq)
cat >"$tmp/bin/jq" <<STUB
#!/bin/sh
for w in "\$@"; do case \$w in *wkey* | *pkey* | *skey* | *qpass*) printf 'jq: %s\\n' "\$w" >>"\$LEAK" ;; esac; done
exec "$real_jq" "\$@"
STUB
chmod +x "$tmp/bin/jq"
cat >"$tmp/bin/sleep" <<'STUB'
#!/bin/sh
exit 0
STUB
chmod +x "$tmp/bin/sleep"

setup() { # fresh fixtures
  FIX=$tmp/fix
  rm -rf "$FIX"
  mkdir -p "$FIX"
  export FIX
  echo '{"categories":["*","tv"]}' >"$FIX/GET__api_mode=get_cats&output=json"
  echo '{"status":true}' >"$FIX/GET__api_mode=set_config&section=categories&name=whisparr&output=json"
  echo '{}' >"$FIX/GET__api_v3_system_status"
  echo '{}' >"$FIX/GET__api_v1_system_status"
  echo '[{"implementation":"QBittorrent","fields":[{"name":"host"},{"name":"port"},{"name":"username"},{"name":"password"},{"name":"tvCategory"},{"name":"tvImportedCategory"}],"removeCompletedDownloads":false},{"implementation":"Sabnzbd","fields":[{"name":"host"},{"name":"port"},{"name":"apiKey"},{"name":"tvCategory"}]}]' >"$FIX/GET__api_v3_downloadclient_schema"
  echo '[{"implementation":"Whisparr","fields":[{"name":"prowlarrUrl"},{"name":"baseUrl"},{"name":"apiKey"},{"name":"syncCategories","value":[6000]}]}]' >"$FIX/GET__api_v1_applications_schema"
}
run() {
  PATH="$tmp/bin:$PATH" WAIT_TRIES=2 WAIT_SECONDS=0 WHISPARR_API_KEY=wkey PROWLARR_API_KEY=pkey SABNZBD_API_KEY=skey QBITTORRENT_USERNAME=quser QBITTORRENT_PASSWORD=qpass \
    sh "$script" >"$tmp/out" 2>&1
  rc=$?
}

# 1. Empty Whisparr and Prowlarr: everything is created, sync runs once.
setup
run
check "fresh: exit 0" 0 "$rc"
check "fresh: two root folders posted" 2 "$(grep -c '^POST /api/v3/rootfolder$' "$FIX/calls")"
check "fresh: root folder paths (no parent)" "/mnt/whisparr/Sites /mnt/whisparr/JAV" "$(jq -sr 'map(.path) | join(" ")' "$FIX/body.POST__api_v3_rootfolder")"
check "fresh: two clients posted" 2 "$(grep -c '^POST /api/v3/downloadclient$' "$FIX/calls")"
check "fresh: app posted" 1 "$(grep -c '^POST /api/v1/applications$' "$FIX/calls")"
check "fresh: sync posted" 1 "$(grep -c '^POST /api/v1/command$' "$FIX/calls")"
check "fresh: qbit category" whisparr "$(jq -sr '[.[] | select(.implementation == "QBittorrent")][0].fields[] | select(.name == "tvCategory") | .value' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: imported category untouched" null "$(jq -sr '[.[] | select(.implementation == "QBittorrent")][0].fields[] | select(.name == "tvImportedCategory") | .value' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: qbit removes completed" true "$(jq -sr '[.[] | select(.implementation == "QBittorrent")][0].removeCompletedDownloads' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: sab key" skey "$(jq -sr '[.[] | select(.implementation == "Sabnzbd")][0].fields[] | select(.name == "apiKey") | .value' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: app sync level" fullSync "$(jq -r .syncLevel "$FIX/body.POST__api_v1_applications")"
check "fresh: app whisparr url" http://whisparr.downloads.svc.cluster.local "$(jq -r '.fields[] | select(.name == "baseUrl") | .value' "$FIX/body.POST__api_v1_applications")"
check "fresh: sab category created" 1 "$(grep -c '^GET /api?mode=set_config&section=categories&name=whisparr&output=json$' "$FIX/calls")"
check "fresh: category before clients" 1 "$(grep -n -E 'set_config|POST /api/v3/downloadclient' "$FIX/calls" | head -n 1 | grep -c set_config)"
check "fresh: qbit user" quser "$(jq -sr '[.[] | select(.implementation == "QBittorrent")][0].fields[] | select(.name == "username") | .value' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: qbit password" qpass "$(jq -sr '[.[] | select(.implementation == "QBittorrent")][0].fields[] | select(.name == "password") | .value' "$FIX/body.POST__api_v3_downloadclient")"
check "fresh: keys not logged" 0 "$(grep -c 'wkey\|pkey\|skey\|quser\|qpass' "$tmp/out")"

# 1b. SABnzbd already has the category: it is not created again.
setup
echo '{"categories":["*","tv","whisparr"]}' >"$FIX/GET__api_mode=get_cats&output=json"
run
check "sab category present: exit 0" 0 "$rc"
check "sab category present: not created" 0 "$(grep -c 'set_config' "$FIX/calls")"
# 1c. SABnzbd refuses the category: setup fails before any client is written.
setup
echo 500 >"$FIX/GET__api_mode=set_config&section=categories&name=whisparr&output=json.code"
run
check "sab category error: exit 1" 1 "$rc"
check "sab category error: no client posted" 0 "$(grep -c '^POST /api/v3/downloadclient$' "$FIX/calls")"

# 2. Everything present (renamed client; the old parent root folder is left alone): no write at all, no delete.
setup
echo '[{"path":"/mnt/whisparr/Sites/"},{"path":"/mnt/whisparr/JAV"},{"path":"/mnt/whisparr"}]' >"$FIX/GET__api_v3_rootfolder"
echo '[{"implementation":"QBittorrent","name":"My qbit"},{"implementation":"Sabnzbd","name":"SABnzbd"}]' >"$FIX/GET__api_v3_downloadclient"
echo '[{"implementation":"Whisparr","name":"Whisparr"}]' >"$FIX/GET__api_v1_applications"
run
check "present: exit 0" 0 "$rc"
check "present: no writes" 0 "$(grep -c '^\(POST\|PUT\|DELETE\)' "$FIX/calls")"

# 3. Only the Prowlarr entry missing: it is added and synced, nothing else written.
echo '[]' >"$FIX/GET__api_v1_applications"
run
check "prowlarr only: exit 0" 0 "$rc"
check "prowlarr only: writes" "POST /api/v1/applications
POST /api/v1/command" "$(grep '^\(POST\|PUT\|DELETE\)' "$FIX/calls")"

# 4. Failures exit non-zero with one reason line.
setup
echo 503 >"$FIX/GET__api_v3_system_status.code"
run
check "whisparr down: exit 1" 1 "$rc"
check "whisparr down: reason" 1 "$(grep -c 'FAILED: Whisparr did not answer' "$tmp/out")"
setup
echo 500 >"$FIX/POST__api_v3_rootfolder.code"
run
check "root folder error: exit 1" 1 "$rc"
check "root folder error: says the directory must exist" 1 "$(grep -c 'directory must exist' "$tmp/out")"
# One of the two present: only the other is posted.
setup
echo '[{"path":"/mnt/whisparr/JAV"}]' >"$FIX/GET__api_v3_rootfolder"
run
check "one root folder present: one post" 1 "$(grep -c '^POST /api/v3/rootfolder$' "$FIX/calls")"
check "one root folder present: Sites posted" /mnt/whisparr/Sites "$(jq -sr '.[0].path' "$FIX/body.POST__api_v3_rootfolder")"
setup
echo '[]' >"$FIX/GET__api_v1_applications_schema"
run
check "no Whisparr type in Prowlarr: exit 1" 1 "$rc"
PATH="$tmp/bin:$PATH" WHISPARR_API_KEY='' PROWLARR_API_KEY=p SABNZBD_API_KEY=s QBITTORRENT_USERNAME=u QBITTORRENT_PASSWORD=p sh "$script" >"$tmp/out" 2>&1
check "empty key: exit 1" 1 "$?"
PATH="$tmp/bin:$PATH" WHISPARR_API_KEY=w PROWLARR_API_KEY=p SABNZBD_API_KEY=s QBITTORRENT_USERNAME='' QBITTORRENT_PASSWORD='' sh "$script" >"$tmp/out" 2>&1
check "empty qbit login: exit 1" 1 "$?"

check "no secret or request body in curl or jq argv" "" "$(cat "$LEAK" 2>/dev/null)"

exit $fail
