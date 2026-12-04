#!/usr/bin/env bash
# Stop nginx, both API instances and the worker started by start_stack.sh.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
[ -f var/run/nginx.pid ] && nginx -c "$ROOT/var/run/nginx.conf" -p "$ROOT/var/run" -s quit 2>/dev/null
for f in var/run/api-1.pid var/run/api-2.pid var/run/worker-1.pid; do
  [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null; rm -f "$f"
done
echo "stopped"
