#!/bin/sh
# Radarr import guard: a Custom Script connection runs this after each import.
# It measures the imported file with ffprobe. A file far shorter than the movie's
# runtime is a fake (stills, a trailer, a sample): delete it, blocklist the
# release so Radarr grabs the next one, and send one ntfy message.
#
#   radarr-guard.sh                    run as the Radarr custom script (event env vars)
#   radarr-guard.sh ensure-connection  create or update the Radarr connection (hourly Job)
#
# Fail-safe: any doubt (no ffprobe, no duration, no API key) means do nothing and log.
# RADARR_GUARD_DRYRUN: anything but "0" is a dry run (read-only lookups, ntfy only).
# Never prints the API key or the ntfy token. Runbook: docs/runbooks/radarr-import-guard.md.

: "${RADARR_URL:=http://127.0.0.1:80}"
: "${GUARD_STATE_DIR:=/config/radarr-guard}"
: "${GUARD_MAX_DELETES:=3}"
: "${GUARD_FFPROBE_TIMEOUT:=60}"
: "${GUARD_CONNECTION_NAME:=Radarr Guard}"
: "${GUARD_SCRIPT_PATH:=/scripts/radarr-guard.sh}"
: "${NTFY_URL:=http://ntfy.self-hosted.svc.cluster.local:8080}"
: "${NTFY_TOPIC:=downloads}"

log() {
  line="$(date -u +%Y-%m-%dT%H:%M:%SZ) radarr-guard: $*"
  printf '%s\n' "$line" >&2
  if [ -d "$GUARD_STATE_DIR" ] && [ -w "$GUARD_STATE_DIR" ]; then
    printf '%s\n' "$line" >>"$GUARD_STATE_DIR/guard.log" 2>/dev/null
  fi
  return 0
}

# guard_decide EXPECTED_MINUTES ACTUAL_SECONDS -> prints "delete" or "keep".
# Delete when the file is under 70% of the expected runtime. Unknown or tiny (<20 min) runtimes keep.
guard_decide() {
  _exp=$1
  _act=$2
  case $_exp in '' | *[!0-9]*) echo keep; return 0 ;; esac
  case $_act in '' | *[!0-9]*) echo keep; return 0 ;; esac
  if [ "$_exp" -lt 20 ]; then
    echo keep
  elif [ $((_act * 100)) -lt $((_exp * 60 * 70)) ]; then
    echo delete
  else
    echo keep
  fi
}

# probe_seconds FILE -> whole seconds of container duration, empty on any failure.
probe_seconds() {
  _ff=$(command -v ffprobe 2>/dev/null || true)
  [ -n "$_ff" ] || [ ! -x /app/bin/ffprobe ] || _ff=/app/bin/ffprobe
  [ -n "$_ff" ] || return 1
  if command -v timeout >/dev/null 2>&1; then
    _out=$(timeout "$GUARD_FFPROBE_TIMEOUT" "$_ff" -v error -show_entries format=duration \
      -of default=noprint_wrappers=1:nokey=1 "$1" 2>/dev/null) || return 1
  else
    _out=$("$_ff" -v error -show_entries format=duration \
      -of default=noprint_wrappers=1:nokey=1 "$1" 2>/dev/null) || return 1
  fi
  _out=${_out%%.*}
  case $_out in '' | *[!0-9]*) return 1 ;; esac
  printf '%s\n' "$_out"
}

# api METHOD PATH [JSON]: sets API_CODE and API_BODY. The key goes through stdin, not argv.
api() {
  _m=$1
  _p=$2
  _d=${3:-}
  API_BODY=
  API_CODE=000
  [ -n "${RADARR__AUTH__APIKEY:-}" ] || return 1
  if [ -n "$_d" ]; then
    _r=$(printf 'header = "X-Api-Key: %s"\n' "$RADARR__AUTH__APIKEY" |
      curl -sS -m 30 -K - -X "$_m" -H 'Content-Type: application/json' -d "$_d" \
        -w '\n%{http_code}' "$RADARR_URL$_p" 2>/dev/null) || return 1
  else
    _r=$(printf 'header = "X-Api-Key: %s"\n' "$RADARR__AUTH__APIKEY" |
      curl -sS -m 30 -K - -X "$_m" -w '\n%{http_code}' "$RADARR_URL$_p" 2>/dev/null) || return 1
  fi
  API_CODE=$(printf '%s\n' "$_r" | tail -n 1)
  API_BODY=$(printf '%s\n' "$_r" | sed '$d')
  case $API_CODE in 2??) return 0 ;; *) return 1 ;; esac
}

# notify TITLE MESSAGE: one ntfy message; never fails the script.
notify() {
  _auth=
  [ -z "${NTFY_TOKEN:-}" ] || _auth=$(printf 'header = "Authorization: Bearer %s"\n' "$NTFY_TOKEN")
  printf '%s\n' "$_auth" |
    curl -fsS -m 15 -K - -H "Title: $1" -H 'Tags: warning' --data-raw "$2" "$NTFY_URL/$NTFY_TOPIC" >/dev/null 2>&1 ||
    log "ntfy send failed"
  return 0
}

state_count() {
  _c=$(cat "$GUARD_STATE_DIR/movie-$1.count" 2>/dev/null || true)
  case $_c in '' | *[!0-9]*) _c=0 ;; esac
  printf '%s\n' "$_c"
}

# state_bump MOVIE: raises the counter and reads it back. Fails when the counter did not go up,
# so the caller can refuse to delete (an uncounted delete would let the retry cap fail open).
state_bump() {
  _old=$(state_count "$1")
  mkdir -p "$GUARD_STATE_DIR" 2>/dev/null || return 1
  printf '%s\n' "$((_old + 1))" >"$GUARD_STATE_DIR/movie-$1.count" 2>/dev/null || return 1
  [ "$(state_count "$1")" -gt "$_old" ]
}

# The "grabbed" history record with exactly this download id, printed as "ID SOURCE" (SOURCE is the
# record's data.releaseSource, empty when absent); empty id or no match gives nothing.
grabbed_history_record() {
  api GET "/api/v3/history/movie?movieId=$1&eventType=1" || return 1
  command -v jq >/dev/null 2>&1 || return 1
  [ -n "$2" ] || return 1
  printf '%s' "$API_BODY" | jq -r --arg d "$2" \
    'map(select((.downloadId // "") == $d)) | sort_by(.date) | last
     | if (.id // null) == null then empty else "\(.id) \(.data.releaseSource // "")" end'
}

# redownload_problem SOURCE MONITORED: prints why Radarr would not fetch a replacement after a delete,
# empty when it would. Radarr unmonitors a movie whose file is deleted through the API when
# autoUnmonitorPreviouslyDownloadedMovies is on, never searches an unmonitored movie, and skips the
# search after a failed download when autoRedownloadFailed is off, or, for a release grabbed by
# interactive search (SOURCE InteractiveSearch), when autoRedownloadFailedFromInteractiveSearch is off.
# An unknown SOURCE is treated as interactive. Unreadable settings count as a problem (fail-safe).
redownload_problem() {
  _src=$1
  _mon=$2
  command -v jq >/dev/null 2>&1 || { echo "jq missing, cannot read the Radarr settings"; return 0; }
  api GET /api/v3/config/mediamanagement || { echo "cannot read Media Management settings (HTTP $API_CODE)"; return 0; }
  _un=$(printf '%s' "$API_BODY" | jq -r '.autoUnmonitorPreviouslyDownloadedMovies | if . == null then empty else tostring end')
  api GET /api/v3/config/downloadclient || { echo "cannot read Download Client settings (HTTP $API_CODE)"; return 0; }
  _re=$(printf '%s' "$API_BODY" | jq -r '.autoRedownloadFailed | if . == null then empty else tostring end')
  _ri=$(printf '%s' "$API_BODY" | jq -r '.autoRedownloadFailedFromInteractiveSearch | if . == null then empty else tostring end')
  _prob=
  [ "$_un" = false ] || _prob="Unmonitor Deleted Movies is on or unknown (the movie would stay unmonitored and never be searched)"
  [ "$_re" = true ] || _prob="${_prob:+$_prob; }Redownload Failed is off or unknown (no new search would start)"
  [ "$_mon" != false ] || _prob="${_prob:+$_prob; }the movie is unmonitored (no new search would start)"
  case $_src in
    '' | InteractiveSearch)
      [ "$_ri" = true ] ||
        _prob="${_prob:+$_prob; }Redownload Failed from Interactive Search is off or unknown and the release came from interactive search or an unknown source (no new search would start)"
      ;;
  esac
  printf '%s\n' "$_prob"
}

guard_run() {
  case ${radarr_eventtype:-} in
    Test) log "test event ok"; return 0 ;;
    Download) ;;
    *) return 0 ;;
  esac
  mid=${radarr_movie_id:-}
  fid=${radarr_moviefile_id:-}
  path=${radarr_moviefile_path:-}
  title=${radarr_movie_title:-movie $mid}
  expected=${GUARD_TEST_RUNTIME:-} # test override only: Radarr sets no runtime variable
  monitored= # the movie's .monitored from the API, empty when not fetched
  dry=1
  [ "${RADARR_GUARD_DRYRUN:-1}" != 0 ] || dry=0
  pfx="Radarr guard"
  [ "$dry" = 0 ] || pfx="Radarr guard (dry run)"
  mkdir -p "$GUARD_STATE_DIR" 2>/dev/null || true

  if [ -z "$mid" ] || [ -z "$path" ] || [ -z "$fid" ]; then
    log "missing event data (movie $mid file $fid); doing nothing"
    return 0
  fi
  if [ ! -f "$path" ]; then
    log "$title: file not found at the event path; doing nothing"
    return 0
  fi
  actual=$(probe_seconds "$path") || actual=
  if [ -z "$actual" ] || [ "$actual" -le 0 ]; then
    log "$title: ffprobe gave no duration; doing nothing"
    return 0
  fi
  case $expected in '' | *[!0-9]*)
    # Radarr's event has no runtime: ask the API
    if api GET "/api/v3/movie/$mid" && command -v jq >/dev/null 2>&1; then
      expected=$(printf '%s' "$API_BODY" | jq -r '.runtime // empty')
      monitored=$(printf '%s' "$API_BODY" | jq -r '.monitored | if . == null then empty else tostring end')
    fi
    ;;
  esac
  verdict=$(guard_decide "$expected" "$actual")
  log "$title: file $((actual / 60)) min, expected ${expected:-unknown} min, verdict $verdict, dry-run $dry"
  [ "$verdict" = delete ] || return 0

  summary="$title: file is $((actual / 60)) min, expected $expected min"
  case $GUARD_MAX_DELETES in
    '' | *[!0-9]*)
      notify "$pfx: short file, not removed" "$summary. GUARD_MAX_DELETES is not a number, so nothing was deleted. Check it by hand."
      log "$title: GUARD_MAX_DELETES is not a number; nothing deleted"
      return 0
      ;;
  esac
  count=$(state_count "$mid")
  if [ "$count" -ge "$GUARD_MAX_DELETES" ]; then
    notify "$pfx: keeping a short file" "$summary. Already deleted $count releases for this movie; keeping this one. Check it by hand."
    log "$title: retry cap reached ($count); kept"
    return 0
  fi
  grab=$(grabbed_history_record "$mid" "${radarr_download_id:-}") || grab=
  hid=${grab%% *}
  src=${grab#* }
  if [ -z "$hid" ]; then
    notify "$pfx: short file, not removed" "$summary. No grab record found to blocklist, so nothing was deleted. Check it by hand."
    log "$title: no grabbed history record; nothing deleted"
    return 0
  fi
  problem=$(redownload_problem "$src" "$monitored")
  if [ "$dry" = 1 ]; then
    if [ -n "$problem" ]; then
      notify "$pfx: short file, would not remove" "$summary. Would NOT delete: $problem. Fix the setting or monitor the movie before going live."
      log "$title: dry run, live mode would refuse: $problem"
    else
      notify "$pfx: fake release found" "$summary. Would delete the file, blocklist the release and search again."
      log "$title: dry run, would delete file $fid and mark history $hid failed"
    fi
    return 0
  fi
  if [ -n "$problem" ]; then
    notify "$pfx: short file, not removed" "$summary. Not deleted: $problem. Fix the setting, monitor the movie, or handle the file by hand."
    log "$title: not deleted, $problem"
    return 0
  fi
  if ! state_bump "$mid"; then
    notify "$pfx: short file, not removed" "$summary. The retry counter could not be written, so nothing was deleted. Check it by hand."
    log "$title: retry counter not writable; nothing deleted"
    return 0
  fi
  if ! api DELETE "/api/v3/moviefile/$fid"; then
    notify "$pfx: delete failed" "$summary. Deleting the file failed (HTTP $API_CODE). Nothing else was done."
    log "$title: delete file $fid failed (HTTP $API_CODE)"
    return 0
  fi
  if api POST "/api/v3/history/failed/$hid"; then
    notify "$pfx: fake release removed" "$summary. Deleted and blocklisted; Radarr searches the next release ($((count + 1)) of $GUARD_MAX_DELETES)."
    log "$title: deleted file $fid and blocklisted history $hid"
  else
    notify "$pfx: blocklist failed" "$summary. The file is deleted but blocklisting failed (HTTP $API_CODE). Blocklist the release by hand."
    log "$title: file $fid deleted, mark-failed on $hid failed (HTTP $API_CODE)"
  fi
  return 0
}

# Create or update the Custom Script connection (On File Import and On File Upgrade).
ensure_connection() {
  command -v jq >/dev/null 2>&1 || { log "jq missing"; return 1; }
  [ -n "${RADARR__AUTH__APIKEY:-}" ] || { log "no API key"; return 1; }
  if ! api GET /api/v3/notification/schema; then
    # 000: no HTTP answer at all (Radarr scaled to 0, restarting); the next hourly run retries
    [ "$API_CODE" != 000 ] || { log "Radarr unreachable, skipping"; return 0; }
    log "schema read failed (HTTP $API_CODE)"
    return 1
  fi
  base=$(printf '%s' "$API_BODY" | jq -c '[.[] | select(.implementation == "CustomScript")] | first')
  api GET /api/v3/notification || { log "connection list failed (HTTP $API_CODE)"; return 1; }
  have=$(printf '%s' "$API_BODY" | jq -c --arg n "$GUARD_CONNECTION_NAME" '[.[] | select(.name == $n)] | first // empty')
  [ -n "$have" ] || have=$base
  want=$(printf '%s' "$have" | jq -c --arg n "$GUARD_CONNECTION_NAME" --arg p "$GUARD_SCRIPT_PATH" '
    . + {name: $n, onGrab: false, onDownload: true, onUpgrade: true, onRename: false,
         onMovieAdded: false, onMovieDelete: false, onMovieFileDelete: false,
         onMovieFileDeleteForUpgrade: false, onHealthIssue: false,
         onHealthRestored: false, onApplicationUpdate: false, onManualInteractionRequired: false,
         includeHealthWarnings: false}
    | .fields |= map(if .name == "path" then .value = $p else . end)')
  id=$(printf '%s' "$have" | jq -r '.id // empty')
  if [ -z "$id" ]; then
    api POST /api/v3/notification "$want" || { log "connection create failed (HTTP $API_CODE)"; return 1; }
    log "connection created"
    return 0
  fi
  _norm='{d: .onDownload, u: .onUpgrade, g: .onGrab, p: (.fields[] | select(.name == "path") | .value)}'
  [ "$(printf '%s' "$have" | jq -c "$_norm")" != "$(printf '%s' "$want" | jq -c "$_norm")" ] || { log "connection up to date"; return 0; }
  api PUT "/api/v3/notification/$id" "$want" || { log "connection update failed (HTTP $API_CODE)"; return 1; }
  log "connection updated"
}

if [ "${RADARR_GUARD_SOURCE_ONLY:-0}" = 1 ]; then
  # shellcheck disable=SC2317
  return 0 2>/dev/null || exit 0
fi

case ${1:-} in
  ensure-connection) ensure_connection ;;
  *) guard_run ;;
esac
exit $?
