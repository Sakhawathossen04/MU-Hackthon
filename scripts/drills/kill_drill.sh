#!/usr/bin/env bash
# R17 drill: kill api-1 mid-incident; UI/API keep working through nginx; a replayed action applies once.
: "${DATABASE_URL:?export DATABASE_URL first (scripts/setup_postgres.sh prints it)}"
set -u
cd "$(dirname "$0")/../.."
U=http://127.0.0.1:8080; R=(-H 'X-Actor: alice' -H 'X-Role: responder'); AP=(-H 'X-Actor: carol' -H 'X-Role: approver')
echo "start $(date -u +%FT%TZ)"
inc=$(curl -s -X POST $U/incidents/replay -H 'Content-Type: application/json' "${R[@]}" -d '{"fixture":"corrected/scenario-A.compact.json"}')
id=$(echo "$inc" | python3 -c 'import json,sys;print(json.load(sys.stdin)["id"])')
act=$(echo "$inc" | python3 -c 'import json,sys;print(json.load(sys.stdin)["plan"]["actions"][0]["action_id"])')
echo "incident $id status $(echo "$inc" | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])') action $act"
: > var/log/kill-probe.log
( for i in $(seq 1 80); do c=$(curl -s -o /dev/null -w '%{http_code}' -H 'X-Role: viewer' -H 'X-Actor: v' $U/incidents/$id); echo "$(date +%s.%N) $c" >> var/log/kill-probe.log; sleep 0.1; done ) &
P=$!
sleep 1
echo "killing api-1 (pid $(cat var/run/api-1.pid)) at $(date -u +%T.%N)"
kill -9 "$(cat var/run/api-1.pid)"
sleep 0.5
out=$(curl -s -X POST $U/incidents/$id/approvals -H 'Content-Type: application/json' "${AP[@]}" -d "{\"action_id\":\"$act\"}" -D var/run/drill-h1)
echo "approve -> $(echo "$out" | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])') via $(grep -i x-instance var/run/drill-h1 | tr -d '\r')"
key=$(curl -s $U/incidents/$id "${R[@]}" | python3 -c '
import json,sys;h=json.load(sys.stdin)["history"]
print(next(e["data"]["idempotency_key"] for e in reversed(h) if e["data"].get("idempotency_key")))')
for n in 1 2 3; do
  code=$(curl -s -o var/run/drill-r$n -w '%{http_code}' -X POST $U/incidents/$id/actions -H 'Content-Type: application/json' "${AP[@]}" -H "Idempotency-Key: $key" -d "{\"action_id\":\"$act\"}")
  echo "replay $n -> HTTP $code replayed=$(python3 -c 'import json;print(json.load(open("var/run/drill-r'$n'")).get("replayed"))')"
done
wait $P
echo "probe: $(wc -l < var/log/kill-probe.log) requests, $(awk '$2!=200' var/log/kill-probe.log | wc -l) failed"
for i in $(seq 1 40); do s=$(curl -s $U/incidents/$id "${R[@]}" | python3 -c 'import json,sys;print(json.load(sys.stdin)["status"])'); [ "$s" = VERIFYING ] && break; sleep 0.5; done
curl -s $U/incidents/$id "${R[@]}" | python3 -c '
import json,sys;d=json.load(sys.stdin);t=[e["type"] for e in d["history"]]
print("status", d["status"], "| action_queued", t.count("action_queued"), "| action_executed", t.count("action_executed"), "| action_replayed", t.count("action_replayed"))'
echo "PRs for $id: $(curl -s $U/prs "${R[@]}" | python3 -c 'import json,sys;print(sum(1 for p in json.load(sys.stdin)["pull_requests"] if "('"$id"')" in p.get("title","")))')"
echo "end $(date -u +%FT%TZ)"
