#!/usr/bin/env bash
# Start a local PostgreSQL for CHA-BAGAN OPS (no Docker needed). Data lives in var/pg.
# Prints the DATABASE_URL to export. Safe to re-run.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PGBIN="${PGBIN:-$(ls -d /usr/lib/postgresql/*/bin 2>/dev/null | sort -V | tail -1)}"
DATA="$ROOT/var/pg"
PORT="${PGPORT:-55432}"
mkdir -p "$ROOT/var"
RUNAS=""
if [ "$(id -u)" = "0" ]; then
  id postgres >/dev/null 2>&1 || useradd -r -m postgres
  chown -R postgres "$ROOT/var"
  RUNAS="runuser -u postgres --"
fi
if [ ! -f "$DATA/PG_VERSION" ]; then
  $RUNAS "$PGBIN/initdb" -D "$DATA" -U chabagan --auth=trust -E UTF8 --locale=C.UTF-8 >/dev/null
fi
if ! $RUNAS "$PGBIN/pg_ctl" -D "$DATA" status >/dev/null 2>&1; then
  $RUNAS "$PGBIN/pg_ctl" -D "$DATA" -o "-p $PORT -k /tmp -c listen_addresses=127.0.0.1" -l "$DATA/server.log" start >/dev/null
  sleep 2
fi
psql -h 127.0.0.1 -p "$PORT" -U chabagan -d postgres -tc "SELECT 1 FROM pg_database WHERE datname='chabagan'" | grep -q 1 \
  || psql -h 127.0.0.1 -p "$PORT" -U chabagan -d postgres -c "CREATE DATABASE chabagan" >/dev/null
echo "export DATABASE_URL=postgresql://chabagan@127.0.0.1:$PORT/chabagan"
