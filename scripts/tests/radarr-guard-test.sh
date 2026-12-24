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
60 2600 delete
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
url= method=GET
while [ $# -gt 0 ]; do
  case $1 in -X) method=$2; shift ;; http*) url=$1 ;; esac
  shift
done
echo "$method $url" >>"$STUB_CALLS"
case $url in
  *history/movie*) printf '[{"id":41,"downloadId":"OLD","date":"2026-01-01"},{"id":42,"downloadId":"DL1","date":"2026-02-01"}]\n200\n' ;;
  */api/v3/movie/*) printf '{"runtime":110}\n200\n' ;;
  *) printf '{}\n200\n' ;;
esac
STUB
chmod +x "$tmp/bin/ffprobe" "$tmp/bin/curl"

run() { # duration dryrun [download id] -> calls file
  : >"$tmp/calls"
  PATH="$tmp/bin:$PATH" STUB_CALLS="$tmp/calls" STUB_DURATION=$1 RADARR_GUARD_DRYRUN=$2 \
    GUARD_STATE_DIR="$tmp/state" RADARR__AUTH__APIKEY=secret-key-value NTFY_TOKEN=secret-token \
    radarr_eventtype=Download radarr_movie_id=7 radarr_moviefile_id=9 radarr_moviefile_path="$tmp/movie.mkv" \
    radarr_download_id=${3-DL1} radarr_movie_title=Fake \
    RADARR_GUARD_SOURCE_ONLY=0 sh "$guard" 2>"$tmp/err"
}
ntfy_count() { grep -c ntfy "$tmp/calls"; }

if command -v jq >/dev/null 2>&1; then
  check "state dir starts absent" "no" "$([ -e "$tmp/state" ] && echo yes || echo no)"
  run 6000 1
  check "dry-run keep still writes guard.log" "1" "$(grep -c 'verdict keep' "$tmp/state/guard.log")"
  rm -rf "$tmp/state"
  run 1500.5 1
  check "dry run deletes nothing" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
  check "dry run sends one ntfy" "1" "$(ntfy_count)"
  check "dry run counter untouched" "" "$(find "$tmp/state" -name '*.count')"

  run 1500.5 0
  check "live deletes the file" "1" "$(grep -c 'DELETE .*/api/v3/moviefile/9$' "$tmp/calls")"
  check "live marks the matching grab failed" "1" "$(grep -c 'POST .*/api/v3/history/failed/42$' "$tmp/calls")"
  check "live sends one ntfy" "1" "$(ntfy_count)"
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
else
  echo "skip event flow: jq not installed"
fi

STUB_FFPROBE_FAIL=1 run "" 0
check "ffprobe failure: no calls" "0" "$(wc -l <"$tmp/calls" | tr -d ' ')"
run 1500 0 ""
check "empty download id: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
check "empty download id: one alert" "1" "$(ntfy_count)"
run 1500 0 NOMATCH
check "unmatched download id: nothing deleted" "0" "$(grep -c -e DELETE -e POST "$tmp/calls" | tr -d ' ')"
check "unmatched download id: one alert" "1" "$(ntfy_count)"
check "keys never logged" "0" "$(cat "$tmp/err" "$tmp/state/guard.log" "$tmp/calls" | grep -c -e secret-key-value -e secret-token)"

exit $fail
