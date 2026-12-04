#!/usr/bin/env bash
# Start the full local topology (Statement 14A):
#   nginx :8080  ->  api-1 :8001, api-2 :8002   (uvicorn, same code, shared state store)
#   worker       (separate process: executes approved actions from the outbox)
# State store: $DATABASE_URL (PostgreSQL recommended: scripts/setup_postgres.sh) or SQLite in var/.
# Logs in var/log, pids in var/run. Stop with scripts/stop_stack.sh.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PORT="${PORT:-8080}"
cd "$ROOT"
mkdir -p var/log var/run
[ -f .env ] && set -a && . ./.env && set +a
export CHABAGAN_VERSION="${CHABAGAN_VERSION:-$(cat VERSION 2>/dev/null || echo 1.0.0)}"

if [ ! -f frontend/dist/index.html ] && command -v npm >/dev/null; then
  (cd frontend && npm install --no-audit --no-fund >/dev/null && npm run build >/dev/null)
fi

start_api() {   # $1 = instance name, $2 = port
  CHABAGAN_INSTANCE="$1" nohup python3 -m uvicorn backend.api.main:app --host 127.0.0.1 --port "$2" \
    > "var/log/$1.log" 2>&1 &
  echo $! > "var/run/$1.pid"
}

start_api api-1 8001
start_api api-2 8002
CHABAGAN_INSTANCE=worker-1 nohup python3 -m backend.app.worker > var/log/worker-1.log 2>&1 &
echo $! > var/run/worker-1.pid

sed -e "s#__ROOT__#$ROOT#g" -e "s#__PORT__#$PORT#g" deploy/nginx.conf > var/run/nginx.conf
nginx -c "$ROOT/var/run/nginx.conf" -p "$ROOT/var/run"

for i in $(seq 1 40); do
  if curl -fs "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1; then
    echo "CHA-BAGAN OPS AI is up: http://127.0.0.1:$PORT  (state store: $( [ -n "${DATABASE_URL:-}" ] && echo "${DATABASE_URL%%:*}" || echo "sqlite var/chabagan.db"))"
    exit 0
  fi
  sleep 0.5
done
echo "stack did not become ready; see var/log/" >&2
exit 1
