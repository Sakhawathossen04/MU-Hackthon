#!/usr/bin/env bash
# Replay a representative set of scenarios through the running stack.
set -euo pipefail
URL="${URL:-http://127.0.0.1:8080}"
for f in corrected/scenario-A.compact.json corrected/scenario-E.compact.json corrected/scenario-G.compact.json \
         advanced/scenario-M.json advanced/scenario-N.json advanced/scenario-P.json advanced/scenario-Q.json; do
  curl -fs -X POST "$URL/incidents/replay" -H 'Content-Type: application/json' -H 'X-Actor: seed' -H 'X-Role: responder' \
    -d "{\"fixture\": \"$f\"}" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["id"], d["status"], d["severity"], d["title"])'
done
