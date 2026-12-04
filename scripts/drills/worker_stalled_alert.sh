#!/usr/bin/env bash
# 14B drill: stop the worker first (kill $(cat var/run/worker-1.pid)); this waits for WorkerStalled to fire, restarts the worker, and waits for it to clear.
cd "$(dirname "$0")/../.."
: "${DATABASE_URL:?export DATABASE_URL first}"
O=var/log/alert-drill.log
st() { curl -s localhost:8080/alerts | python3 -c 'import json,sys;d=json.load(sys.stdin);print({x["id"]:x["firing"] for x in d["alerts"]}["WorkerStalled"])'; }
until [ "$(st)" = True ]; do sleep 3; done
echo "$(date -u +%T) WorkerStalled firing (worker down)" >> $O
CHABAGAN_INSTANCE=worker-1 nohup python3 -m backend.app.worker > var/log/worker-1.log 2>&1 &
echo $! > var/run/worker-1.pid
echo "$(date -u +%T) worker restarted" >> $O
until [ "$(st)" = False ]; do sleep 1; done
echo "$(date -u +%T) WorkerStalled cleared" >> $O
curl -s localhost:8080/alerts | python3 -c '
import json,sys;d=json.load(sys.stdin)
for e in (d.get("log") or d.get("history") or [])[:6]: print("  log:", json.dumps(e)[:200])' >> $O
