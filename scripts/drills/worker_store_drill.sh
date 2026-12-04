#!/usr/bin/env bash
set -u
cd "$(dirname "$0")/../.."
: "${DATABASE_URL:?export DATABASE_URL first (scripts/setup_postgres.sh prints it)}"
U=http://127.0.0.1:8080; R=(-H 'X-Actor: alice' -H 'X-Role: responder'); AP=(-H 'X-Actor: carol' -H 'X-Role: approver')
j() { python3 -c "import json,sys;d=json.load(sys.stdin);print($1)"; }
echo "== 14A worker outage: API stays up, queued work resumes ($(date -u +%T))"
kill "$(cat var/run/worker-1.pid)"; echo "worker stopped"
inc=$(curl -s -X POST $U/incidents/replay -H 'Content-Type: application/json' "${R[@]}" -d '{"fixture":"corrected/scenario-A.compact.json"}')
id=$(echo "$inc" | j 'd["id"]'); act=$(echo "$inc" | j 'd["plan"]["actions"][0]["action_id"]')
echo "approve $id -> $(curl -s -X POST $U/incidents/$id/approvals -H 'Content-Type: application/json' "${AP[@]}" -d "{\"action_id\":\"$act\"}" | j 'd["status"]')"
echo "incident list while worker down: HTTP $(curl -s -o /dev/null -w '%{http_code}' $U/incidents "${R[@]}")"
echo "queue depth: $(curl -s $U/metrics | awk '/^chabagan_outbox_depth/{print $2}')  readyz: $(curl -s $U/readyz | j 'd["dependencies"]["worker"]')"
CHABAGAN_INSTANCE=worker-1 nohup python3 -m backend.app.worker > var/log/worker-1.log 2>&1 & echo $! > var/run/worker-1.pid
echo "worker restarted ($(date -u +%T))"
for i in $(seq 1 60); do s=$(curl -s $U/incidents/$id "${R[@]}" | j 'd["status"]'); [ "$s" = VERIFYING ] && break; sleep 0.5; done
echo "after restart: $s, queue depth $(curl -s $U/metrics | awk '/^chabagan_outbox_depth/{print $2}') ($(date -u +%T))"
echo
echo "== 14C store down: fail closed ($(date -u +%T))"
runuser -u postgres -- /usr/lib/postgresql/16/bin/pg_ctl -D var/pg stop -m fast >/dev/null && echo "postgres stopped"
echo "readyz: HTTP $(curl -s -o var/run/drill-rz -w '%{http_code}' $U/readyz) $(head -c 160 var/run/drill-rz)"
echo "replay (write): HTTP $(curl -s -o var/run/drill-w -w '%{http_code}' -X POST $U/incidents/replay -H 'Content-Type: application/json' "${R[@]}" -d '{"fixture":"corrected/scenario-A.compact.json"}') $(head -c 160 var/run/drill-w)"
runuser -u postgres -- /usr/lib/postgresql/16/bin/pg_ctl -D var/pg -l var/log/pg.log -o "-p 55432 -k /tmp -c listen_addresses=127.0.0.1" start -w >/dev/null && echo "postgres started ($(date -u +%T))"
for i in $(seq 1 40); do c=$(curl -s -o /dev/null -w '%{http_code}' $U/readyz); [ "$c" = 200 ] && break; sleep 0.5; done
echo "readyz after recovery: HTTP $c; incident $id still $(curl -s $U/incidents/$id "${R[@]}" | j 'd["status"]')"
