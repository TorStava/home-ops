#!/bin/sh
# Whisparr setup guard: creates what Whisparr and Prowlarr keep in their databases and Git cannot hold.
# Idempotent. It only ADDS what is missing and never changes or deletes anything a user set:
#   1. root folders /mnt/whisparr/Sites and /mnt/whisparr/JAV (not the parent; the directories must already exist)
#   2. category "whisparr" in SABnzbd (Whisparr tests a client before saving it, and SABnzbd rejects an
#      unknown category), then the download clients qBittorrent (with its login) and SABnzbd,
#      matched by implementation or name
#   3. Whisparr registered in Prowlarr Apps (full sync); an application sync runs only when it was added
# Every failure exits non-zero with one line saying why (the Job then fails and KubeJobFailed fires).
# The keys come from the environment (secretRef). They reach curl through stdin and jq through its environment:
# never a process argv, never a log.
# Runbook: docs/runbooks/whisparr-library.md.

: "${WHISPARR_URL:=http://whisparr.downloads.svc.cluster.local}"
: "${PROWLARR_URL:=http://prowlarr.downloads.svc.cluster.local}"
: "${QBITTORRENT_HOST:=qbittorrent.downloads.svc.cluster.local}"
: "${QBITTORRENT_PORT:=80}"
: "${SABNZBD_HOST:=sabnzbd.downloads.svc.cluster.local}"
: "${SABNZBD_PORT:=80}"
: "${WHISPARR_ROOT_FOLDERS:=/mnt/whisparr/Sites /mnt/whisparr/JAV}" # space-separated, no spaces inside a path
: "${WHISPARR_CATEGORY:=whisparr}"
: "${WAIT_TRIES:=30}"
: "${WAIT_SECONDS:=10}"

log() { printf '%s whisparr-setup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
die() { log "FAILED: $*"; exit 1; }

# api BASE_URL KEY METHOD PATH [JSON]: sets API_CODE and API_BODY. The key goes through stdin, a body through a 0600 file.
api() {
  _b=$1
  _k=$2
  _m=$3
  _p=$4
  _d=${5:-}
  API_BODY=
  API_CODE=000
  if [ -n "$_d" ]; then
    # The body can hold passwords and keys: a 0600 file, never curl's argv.
    _f=$(umask 077 && mktemp) || return 1
    printf '%s' "$_d" >"$_f"
    _r=$(printf 'header = "X-Api-Key: %s"\n' "$_k" |
      curl -sS -m 30 -K - -X "$_m" -H 'Content-Type: application/json' --data-binary "@$_f" \
        -w '\n%{http_code}' "$_b$_p" 2>/dev/null) || {
      rm -f "$_f"
      return 1
    }
    rm -f "$_f"
  else
    _r=$(printf 'header = "X-Api-Key: %s"\n' "$_k" |
      curl -sS -m 30 -K - -X "$_m" -w '\n%{http_code}' "$_b$_p" 2>/dev/null) || return 1
  fi
  API_CODE=$(printf '%s\n' "$_r" | tail -n 1)
  API_BODY=$(printf '%s\n' "$_r" | sed '$d')
  case $API_CODE in 2??) return 0 ;; *) return 1 ;; esac
}
# sabapi QUERY: SABnzbd answers on /api?...; the key is part of the URL, so it goes through stdin
# (curl config), never argv. Sets API_CODE and API_BODY.
sabapi() {
  API_BODY=
  API_CODE=000
  _r=$(printf 'url = "http://%s:%s/api?%s&output=json&apikey=%s"\n' "$SABNZBD_HOST" "$SABNZBD_PORT" "$1" "$SABNZBD_API_KEY" |
    curl -sS -m 30 -K - -w '\n%{http_code}' 2>/dev/null) || return 1
  API_CODE=$(printf '%s\n' "$_r" | tail -n 1)
  API_BODY=$(printf '%s\n' "$_r" | sed '$d')
  case $API_CODE in 2??) return 0 ;; *) return 1 ;; esac
}
wapi() { api "$WHISPARR_URL" "$WHISPARR_API_KEY" "$@"; }
papi() { api "$PROWLARR_URL" "$PROWLARR_API_KEY" "$@"; }

check_env() {
  command -v curl >/dev/null 2>&1 || die "curl missing in the image"
  command -v jq >/dev/null 2>&1 || die "jq missing in the image"
  [ -n "${WHISPARR_API_KEY:-}" ] || die "WHISPARR_API_KEY is empty"
  [ -n "${PROWLARR_API_KEY:-}" ] || die "PROWLARR_API_KEY is empty"
  [ -n "${SABNZBD_API_KEY:-}" ] || die "SABNZBD_API_KEY is empty"
  [ -n "${QBITTORRENT_USERNAME:-}" ] || die "QBITTORRENT_USERNAME is empty"
  [ -n "${QBITTORRENT_PASSWORD:-}" ] || die "QBITTORRENT_PASSWORD is empty"
  case $WAIT_TRIES in '' | *[!0-9]*) die "WAIT_TRIES is not a number" ;; esac
}

wait_for() { # name, then the api function
  _n=$1
  _f=$2
  _i=0
  while :; do
    if [ "$_f" = wapi ]; then wapi GET /api/v3/system/status && return 0; else papi GET /api/v1/system/status && return 0; fi
    _i=$((_i + 1))
    [ "$_i" -lt "$WAIT_TRIES" ] || die "$_n did not answer (last HTTP $API_CODE)"
    sleep "$WAIT_SECONDS"
  done
}

ensure_root_folder() {
  wapi GET /api/v3/rootfolder || die "cannot list root folders (HTTP $API_CODE)"
  _list=$API_BODY
  for _rf in $WHISPARR_ROOT_FOLDERS; do
    _n=$(printf '%s' "$_list" | jq --arg p "$_rf" '[.[] | select((.path | rtrimstr("/")) == $p)] | length') ||
      die "cannot read the root folder list"
    if [ "$_n" -gt 0 ]; then log "root folder $_rf present"; continue; fi
    # Whisparr refuses a path that does not exist, so a fresh NAS dataset needs the directory first.
    wapi POST /api/v3/rootfolder "$(jq -cn --arg p "$_rf" '{path: $p}')" ||
      die "cannot add root folder $_rf (HTTP $API_CODE); the directory must exist on the library dataset (create it on the NAS, see docs/runbooks/whisparr-library.md)"
    log "root folder $_rf added"
  done
}

# Creates the SABnzbd category when it is not listed (idempotent).
ensure_sab_category() {
  sabapi "mode=get_cats" || die "cannot list SABnzbd categories (HTTP $API_CODE)"
  _n=$(printf '%s' "$API_BODY" | jq --arg c "$WHISPARR_CATEGORY" '[(.categories // [])[] | select(. == $c)] | length') ||
    die "cannot read the SABnzbd category list"
  if [ "$_n" -gt 0 ]; then log "SABnzbd category $WHISPARR_CATEGORY present"; return 0; fi
  sabapi "mode=set_config&section=categories&name=$WHISPARR_CATEGORY" ||
    die "cannot add SABnzbd category $WHISPARR_CATEGORY (HTTP $API_CODE)"
  log "SABnzbd category $WHISPARR_CATEGORY added"
}

# ensure_client IMPLEMENTATION NAME HOST PORT [APIKEY] [USER PASSWORD]: adds the client when none with that
# implementation or name exists. Its category field gets WHISPARR_CATEGORY.
ensure_client() {
  _impl=$1
  _name=$2
  _host=$3
  _port=$4
  _key=${5:-}
  _user=${6:-}
  _pass=${7:-}
  _have=$(printf '%s' "$CLIENTS" | jq --arg i "$_impl" --arg n "$_name" \
    '[.[] | select(.implementation == $i or .name == $n)] | length') || die "cannot read the download client list"
  if [ "$_have" -gt 0 ]; then log "download client $_name present"; return 0; fi
  _base=$(printf '%s' "$SCHEMA" | jq -c --arg i "$_impl" '[.[] | select(.implementation == $i)] | first // empty')
  [ -n "$_base" ] || die "Whisparr has no $_impl download client type"
  # Key, user and password reach jq through its environment (env.NAME), not its argv.
  _want=$(printf '%s' "$_base" | WS_KEY=$_key WS_USER=$_user WS_PASS=$_pass jq -c --arg n "$_name" --arg h "$_host" \
    --argjson p "$_port" --arg c "$WHISPARR_CATEGORY" '
    env.WS_KEY as $k | env.WS_USER as $u | env.WS_PASS as $pw
    | . + {name: $n, enable: true}
    | (if has("removeCompletedDownloads") then .removeCompletedDownloads = true else . end)
    | .fields |= map(
        if .name == "host" then .value = $h
        elif .name == "port" then .value = $p
        elif .name == "apiKey" and $k != "" then .value = $k
        elif .name == "username" and $u != "" then .value = $u
        elif .name == "password" and $pw != "" then .value = $pw
        elif (.name | test("[cC]ategory$")) and (.name | test("[iI]mported") | not) then .value = $c
        else . end)') || die "cannot build the $_name download client"
  wapi POST /api/v3/downloadclient "$_want" || die "cannot add download client $_name (HTTP $API_CODE)"
  log "download client $_name added (category $WHISPARR_CATEGORY)"
}

ensure_download_clients() {
  wapi GET /api/v3/downloadclient || die "cannot list download clients (HTTP $API_CODE)"
  CLIENTS=$API_BODY
  wapi GET /api/v3/downloadclient/schema || die "cannot read the download client schema (HTTP $API_CODE)"
  SCHEMA=$API_BODY
  ensure_sab_category
  ensure_client QBittorrent qBittorrent "$QBITTORRENT_HOST" "$QBITTORRENT_PORT" "" "$QBITTORRENT_USERNAME" "$QBITTORRENT_PASSWORD"
  ensure_client Sabnzbd SABnzbd "$SABNZBD_HOST" "$SABNZBD_PORT" "$SABNZBD_API_KEY"
}

ensure_prowlarr_app() {
  papi GET /api/v1/applications || die "cannot list Prowlarr applications (HTTP $API_CODE)"
  _have=$(printf '%s' "$API_BODY" | jq '[.[] | select(.implementation == "Whisparr" or .name == "Whisparr")] | length') ||
    die "cannot read the Prowlarr application list"
  if [ "$_have" -gt 0 ]; then log "Whisparr already in Prowlarr Apps"; return 0; fi
  papi GET /api/v1/applications/schema || die "cannot read the Prowlarr application schema (HTTP $API_CODE)"
  _base=$(printf '%s' "$API_BODY" | jq -c '[.[] | select(.implementation == "Whisparr")] | first // empty')
  [ -n "$_base" ] || die "Prowlarr has no Whisparr application type"
  _want=$(printf '%s' "$_base" | WS_KEY=$WHISPARR_API_KEY jq -c --arg w "$WHISPARR_URL" --arg p "$PROWLARR_URL" '
    env.WS_KEY as $k
    | . + {name: "Whisparr", syncLevel: "fullSync"}
    | .fields |= map(
        if .name == "prowlarrUrl" then .value = $p
        elif .name == "baseUrl" then .value = $w
        elif .name == "apiKey" then .value = $k
        else . end)') || die "cannot build the Prowlarr application"
  papi POST /api/v1/applications "$_want" || die "cannot add Whisparr to Prowlarr Apps (HTTP $API_CODE)"
  log "Whisparr added to Prowlarr Apps (full sync)"
  papi POST /api/v1/command '{"name":"ApplicationIndexerSync"}' || die "Whisparr added, but the application sync did not start (HTTP $API_CODE)"
  log "application sync started"
}

main() {
  check_env
  wait_for Whisparr wapi
  wait_for Prowlarr papi
  ensure_root_folder
  ensure_download_clients
  ensure_prowlarr_app
  log "done"
}

if [ "${WHISPARR_SETUP_SOURCE_ONLY:-0}" = 1 ]; then
  # shellcheck disable=SC2317
  return 0 2>/dev/null || exit 0
fi
main
