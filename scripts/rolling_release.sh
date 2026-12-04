#!/usr/bin/env bash
# Rolling release (Statement 14C): replace api-1 then api-2 with a new version while nginx keeps
# serving from the other instance. A probe hits the entry point throughout and reports every
# failed request, so "zero failed requests" is measured, not claimed.
#   scripts/rolling_release.sh 1.1.0
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8080}"
NEW="${1:?usage: rolling_release.sh NEW_VERSION}"
cd "$ROOT"
[ -f .env ] && set -a && . ./.env && set +a
PROBE_LOG="var/log/rolling-probe.log"
: > "$PROBE_LOG"

( while [ ! -f var/run/probe.stop ]; do
    code=$(curl -s -o /dev/null -w '%{http_code}' -H 'X-Role: viewer' "http://127.0.0.1:$PORT/incidents" || echo 000)
    ver=$(curl -s -D - -o /dev/null "http://127.0.0.1:$PORT/healthz" | tr -d '\r' | awk -F': ' 'tolower($1)=="x-version"{print $2}')
    echo "$(date +%s.%N) $code ${ver:-?}" >> "$PROBE_LOG"
    sleep 0.1
  done ) &
PROBE=$!
rm -f var/run/probe.stop

replace() {   # $1 = instance, $2 = port
  echo "draining $1"
  kill "$(cat "var/run/$1.pid")" 2>/dev/null || true
  for _ in $(seq 1 50); do curl -fs "http://127.0.0.1:$2/healthz" >/dev/null 2>&1 || break; sleep 0.1; done
  CHABAGAN_VERSION="$NEW" CHABAGAN_INSTANCE="$1" nohup python3 -m uvicorn backend.api.main:app --host 127.0.0.1 --port "$2" \
    > "var/log/$1.log" 2>&1 &
  echo $! > "var/run/$1.pid"
  for _ in $(seq 1 60); do
    if curl -fs "http://127.0.0.1:$2/readyz" >/dev/null 2>&1; then echo "$1 ready on $NEW"; return 0; fi
    sleep 0.25
  done
  echo "$1 failed to become ready; stopping the rollout (api on the other port keeps serving)" >&2
  return 1
}

back_in_rotation() {   # $1 = instance: wait until nginx routes real traffic to it on the new version
  for _ in $(seq 1 100); do
    hdr=$(curl -s -D - -o /dev/null "http://127.0.0.1:$PORT/healthz" | tr -d '\r')
    if echo "$hdr" | grep -qi "^x-instance: $1$" && echo "$hdr" | grep -qi "^x-version: $NEW$"; then
      echo "$1 is back in the nginx rotation"; return 0
    fi
    sleep 0.2
  done
  echo "$1 never re-entered the rotation; stopping before touching the other instance" >&2
  return 1
}

replace api-1 8001
back_in_rotation api-1
replace api-2 8002
back_in_rotation api-2
touch var/run/probe.stop
wait "$PROBE" 2>/dev/null || true
rm -f var/run/probe.stop

total=$(wc -l < "$PROBE_LOG")
failed=$(awk '$2 !~ /^2/' "$PROBE_LOG" | wc -l)
echo "rolling release to $NEW: $total probe requests, $failed failed"
echo "versions seen by the probe: $(awk '{print $3}' "$PROBE_LOG" | sort | uniq -c | tr '\n' ' ')"
[ "$failed" -eq 0 ]
