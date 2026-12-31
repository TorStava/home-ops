#!/bin/sh
# Tests for kubernetes/apps/downloads/radarr/app/radarr-guard.sh: the decision table, then the
# whole event flow with stub ffprobe, curl and jq-free paths. Plain sh, no bats.
# Run: sh scripts/tests/radarr-guard-test.sh
set -u
here=$(cd "$(dirname "$0")" && pwd)
guard=$here/../../kubernetes/apps/downloads/radarr/app/radarr-guard.sh
fail=0
check() { # name want got
  if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: want '$2' got '$3'"; fail=1; fi
}

RADARR_GUARD_SOURCE_ONLY=1
export RADARR_GUARD_SOURCE_ONLY
# shellcheck source=../../kubernetes/apps/downloads/radarr/app/radarr-guard.sh
. "$guard"

# expected minutes, actual seconds, verdict
while read -r exp act want; do
  [ "$exp" != - ] || exp=
  [ "$act" != - ] || act=
  check "decide $exp min / $act s" "$want" "$(guard_decide "$exp" "$act")"
done <<'TABLE'
110 1500 delete
173 5160 delete
173 10320 keep
None 5000 keep
- 5000 keep
15 60 keep
19 60 keep
20 600 delete
60 2800 keep
100 4200 keep
100 4199 delete
110 abc keep
110 - keep
TABLE

# Event flow with stubs.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"
: >"$tmp/movie.mkv"
cat >"$tmp/bin/ffprobe" <<'STUB'
#!/bin/sh
echo "${STUB_DURATION:-}"
[ -z "${STUB_FFPROBE_FAIL:-}" ]
STUB
cat >"$tmp/bin/curl" <<'STUB'
#!/bin/sh
# Log method and URL (never the config on stdin), answer by URL.
cat >/dev/null
url= method=GET data= fflag=0 title=
while [ $# -gt 0 ]; do
  case $1 in
    -X) method=$2; shift ;;
    -d | --data-raw) data=$2; shift ;;
    -H) case $2 in Title:*) title=${2#Title: } ;; esac; shift ;;
    -fsS) fflag=1 ;;
    http*) url=$1 ;;
  esac
  shift
done
echo "$method $url${data:+ $data}${title:+ [title: $title]}" >>"$STUB_CALLS"
[ -z "${STUB_DOWN:-}" ] || exit 7
case $url in
  *ntfy*) [ -z "${STUB_NTFY_FAIL:-}" ] || [ "$fflag" = 0 ] || exit 22 ;;
esac
case $url in
  *config/mediamanagement*) printf '{"autoUnmonitorPreviouslyDownloadedMovies":%s}\n200\n' "${STUB_UNMONITOR:-false}" ;;
  *config/downloadclient*) printf '{"autoRedownloadFailed":%s,"autoRedownloadFailedFromInteractiveSearch":%s}\n200\n' "${STUB_REDOWNLOAD:-true}" "${STUB_INTERACTIVE:-true}" ;;
  */notification/schema) [ -z "${STUB_SCHEMA_500:-}" ] || { printf '{}\n500\n'; exit 0; }
    printf '[{"implementation":"Webhook","fields":[]},{"implementation":"CustomScript","name":"","fields":[{"name":"path","value":""}]}]\n200\n' ;;
  */notification) if [ "$method" = GET ]; then cat "$STUB_NOTIF"; else printf '{}\n'; fi; printf '200\n' ;;
  */notification/*) printf '{}\n200\n' ;;
  *history/movie*) src=
    [ -z "${STUB_SOURCE:-}" ] || src=",\"data\":{\"releaseSource\":\"$STUB_SOURCE\"}"
    printf '[{"id":41,"downloadId":"OLD","date":"2026-01-01"},{"id":42,"downloadId":"DL1","date":"2026-02-01"%s}]\n200\n' "$src" ;;
  */api/v3/movie/*) printf '{"runtime":110,"monitored":%s}\n200\n' "${STUB_MONITORED:-true}" ;;
  *) printf '{}\n200\n' ;;
esac
STUB
chmod +x "$tmp/bin/ffprobe" "$tmp/bin/curl"

run() { # duration dryrun [download id] -> calls file
  : >"$tmp/calls"
  PATH="$tmp/bin:$PATH" STUB_CALLS="$tmp/calls" STUB_NOTIF="$tmp/notif.json" STUB_DURATION=$1 RADARR_GUARD_DRYRUN=$2 \
    GUARD_STATE_DIR="${T_STATE:-$tmp/state}" RADARR__AUTH__APIKEY=secret-key-value NTFY_TOKEN=secret-token \
    radarr_eventtype=Download radarr_movie_id=7 radarr_moviefile_id=9 radarr_moviefile_path="$tmp/movie.mkv" \
    radarr_download_id=${3-DL1} radarr_movie_title=Fake \
    RADARR_GUARD_SOURCE_ONLY=0 sh "$guard" 2>"$tmp/err"
}
ntfy_count() { grep -c ntfy "$tmp/calls"; }
dry_titles() { grep ntfy "$tmp/calls" | grep -c '\[title: Radarr guard (dry run): '; }

if command -v jq >/dev/null 2>&1; then
  check "state dir starts absent" "no" "$([ -e "$tmp/state" ] && echo yes || echo no)"
  run 6000 1
  check "dry-run keep still writes guard.log" "1" "$(grep -c 'verdict keep' "$tmp/state/guard.log")"
  rm -rf "$tmp/state"
  run 1500.5 1
  check "dry run deletes nothing" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "dry run sends one ntfy" "1" "$(ntfy_count)"
  check "dry run: title says dry run" "1" "$(dry_titles)"
  check "dry run counter untouched" "" "$(find "$tmp/state" -name '*.count')"

  run 1500.5 0
  check "live deletes the file" "1" "$(grep -c 'DELETE .*/api/v3/moviefile/9$' "$tmp/calls")"
  check "live marks the matching grab failed" "1" "$(grep -c 'POST .*/api/v3/history/failed/42$' "$tmp/calls")"
  check "live sends one ntfy" "1" "$(ntfy_count)"
  check "live: title has no dry run" "0" "$(dry_titles)"
  check "counter is 1" "1" "$(cat "$tmp/state/movie-7.count")"

  run 6000 0
  check "good file: no delete" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "good file: no ntfy" "0" "$(ntfy_count)"

  run 1500 0; run 1500 0
  check "counter is 3" "3" "$(cat "$tmp/state/movie-7.count")"
  run 1500 0
  check "4th time keeps the file" "0" "$(grep -c DELETE "$tmp/calls")"
  check "4th time alerts once" "1" "$(ntfy_count)"
  check "counter stays 3" "3" "$(cat "$tmp/state/movie-7.count")"
  run 1500 1
  check "dry run, retry cap: one alert" "1" "$(ntfy_count)"
  check "dry run, retry cap: title says dry run" "1" "$(dry_titles)"
  # Reset the retry counter so the runs below reach the grab lookup and settings checks.
  rm -rf "$tmp/state"
  run 1500 1 NOMATCH
  check "dry run, no grab record: title says dry run" "1" "$(dry_titles)"
  run 1500 0 ""
  check "empty download id: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "empty download id: one alert" "1" "$(ntfy_count)"
  run 1500 0 NOMATCH
  check "unmatched download id: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "unmatched download id: one alert" "1" "$(ntfy_count)"

  STUB_UNMONITOR=true run 1500 0
  check "unmonitor on: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "unmonitor on: one alert" "1" "$(ntfy_count)"
  STUB_REDOWNLOAD=false run 1500 0
  check "redownload off: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  rm -rf "$tmp/state"
  STUB_REDOWNLOAD=false run 1500 1
  check "dry run warns about settings" "1" "$(grep -c 'would refuse' "$tmp/state/guard.log")"
  check "dry run with bad settings deletes nothing" "0" "$(grep -c -e DELETE -e 'POST .*history' "$tmp/calls")"

  STUB_INTERACTIVE=false run 1500 0
  check "interactive redownload off: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "interactive redownload off: one alert" "1" "$(ntfy_count)"
  STUB_INTERACTIVE=false STUB_SOURCE=InteractiveSearch run 1500 0
  check "interactive grab, interactive redownload off: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "interactive grab, interactive redownload off: alert names it" "1" "$(grep -c 'ntfy.*Interactive Search' "$tmp/calls")"
  STUB_MONITORED=false STUB_SOURCE=Rss run 1500 0
  check "unmonitored movie: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "unmonitored movie: alert names it" "1" "$(grep -c 'ntfy.*the movie is unmonitored' "$tmp/calls")"
  STUB_MONITORED=false run 1500 1
  check "dry run, unmonitored movie: would refuse" "1" "$(grep -c 'would refuse: the movie is unmonitored' "$tmp/state/guard.log")"
  check "settings refusals left the counter alone" "" "$(find "$tmp/state" -name '*.count')"
  STUB_INTERACTIVE=false STUB_SOURCE=Rss run 1500 0
  check "RSS grab, interactive redownload off: deleted" "1" "$(grep -c 'DELETE .*/api/v3/moviefile/9$' "$tmp/calls")"
  check "RSS grab, interactive redownload off: blocklisted" "1" "$(grep -c 'POST .*/api/v3/history/failed/42$' "$tmp/calls")"
  rm -rf "$tmp/state"

  # The counter cannot be written (its parent is a regular file): nothing may be deleted.
  : >"$tmp/notadir"
  n=0
  for _i in 1 2 3 4 5; do
    (T_STATE="$tmp/notadir/state"; run 1500 0)
    n=$((n + $(grep -c DELETE "$tmp/calls")))
  done
  check "unwritable counter: 5 fakes, 0 deletes" "0" "$n"
  check "unwritable counter: one alert per run" "1" "$(ntfy_count)"
  # A non-numeric cap means do not delete.
  rm -rf "$tmp/state"
  (GUARD_MAX_DELETES=abc; export GUARD_MAX_DELETES; run 1500 0)
  check "non-numeric GUARD_MAX_DELETES: nothing deleted" "0" "$(grep -c -e "DELETE http" -e "POST http.*history" "$tmp/calls")"
  check "non-numeric GUARD_MAX_DELETES: one alert" "1" "$(ntfy_count)"

  STUB_NTFY_FAIL=1 run 1500 1
  check "ntfy failure is logged" "1" "$(grep -c 'ntfy send failed' "$tmp/err")"

  # ensure_connection through the real script, stub API
  conn() { : >"$tmp/calls"; PATH="$tmp/bin:$PATH" STUB_CALLS="$tmp/calls" STUB_NOTIF="$tmp/notif.json" \
    GUARD_STATE_DIR="$tmp/state" RADARR__AUTH__APIKEY=secret-key-value GUARD_SCRIPT_PATH=/scripts/radarr-guard.sh \
    RADARR_GUARD_SOURCE_ONLY=0 sh "$guard" ensure-connection 2>"$tmp/err"; }
  echo '[]' >"$tmp/notif.json"
  conn
  check "connection: created" "1" "$(grep -c 'POST .*/api/v3/notification .*"onDownload":true' "$tmp/calls")"
  echo '[{"id":5,"name":"Radarr Guard","implementation":"CustomScript","onGrab":false,"onDownload":true,"onUpgrade":true,"fields":[{"name":"path","value":"/scripts/radarr-guard.sh"}]}]' >"$tmp/notif.json"
  conn
  check "connection: up to date, no write" "0" "$(grep -c -e POST -e PUT "$tmp/calls")"
  check "connection: up to date logged" "1" "$(grep -c 'up to date' "$tmp/err")"
  echo '[{"id":5,"name":"Radarr Guard","implementation":"CustomScript","onGrab":false,"onDownload":true,"onUpgrade":true,"fields":[{"name":"path","value":"/old/path.sh"}]}]' >"$tmp/notif.json"
  conn
  check "connection: repaired after path change" "1" "$(grep -c 'PUT .*/api/v3/notification/5 .*/scripts/radarr-guard.sh' "$tmp/calls")"
  rc=0; (STUB_DOWN=1; export STUB_DOWN; conn) || rc=$?
  check "radarr unreachable: exit 0 (rc)" "0" "$rc"
  check "radarr unreachable: logged" "1" "$(grep -c 'Radarr unreachable, skipping' "$tmp/err")"
  rc=0; (STUB_SCHEMA_500=1; export STUB_SCHEMA_500; conn) || rc=$?
  check "real API error: exit 1" "1" "$rc"
else
  echo "skip event flow: jq not installed"
fi

STUB_FFPROBE_FAIL=1 run "" 0
check "ffprobe failure: no calls" "0" "$(wc -l <"$tmp/calls" | tr -d ' ')"
check "keys never logged" "0" "$(cat "$tmp/err" "$tmp/state/guard.log" "$tmp/calls" | grep -c -e secret-key-value -e secret-token)"

exit $fail
