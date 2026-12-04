# HTTP API

The base URL is `http://127.0.0.1:8080` behind nginx, or a single instance on its own port. Every response carries two headers: `X-Instance` (which API instance served it) and `X-Version`.

## Identity

Send these two headers with each request:

- `X-Actor: <name>`
- `X-Role: viewer | responder | approver | admin`

Read endpoints accept any role. Each write needs a specific permission; the permission table is in the [README](../README.md#roles).

## Error contract (Section 12)

Every error has the same JSON shape:

```json
{"error": "RECENT_HUMAN_CHANGE", "message": "human-readable reason", "detail": {"principal": "...", "age_minutes": 3}}
```

The API validates in a fixed order. The first failing step decides the response:

1. **Fields** → `422 INVALID_INPUT`. This check runs before identity or role.
2. **Identifiers** → `404 NOT_FOUND`. Identifiers are never substituted or guessed.
3. **Idempotency** → `200` with the original result and `"replayed": true`.
4. **Authorisation and approval:**
   - `403 NOT_PERMITTED`
   - `409 APPROVAL_REQUIRED`
   - `409 RECENT_HUMAN_CHANGE`
   - `409 ACTION_REFUSED`
5. **State:**
   - `409 INVALID_TRANSITION`
   - `409 VERIFICATION_REQUIRED`
   - `409 CONCURRENT_MODIFICATION`

Two infrastructure errors fall outside that order:

- `503 STATE_STORE_UNAVAILABLE`: the store cannot be reached. The API fails closed, and no action runs.
- `503 READ_ONLY_MODE`: both telemetry paths are down.

## Endpoints

### Health and platform

| Method | Path | Notes |
|---|---|---|
| GET | `/healthz` | Process liveness |
| GET | `/readyz` | Dependency state: store, worker heartbeat, telemetry paths (`mode: normal / degraded / read_only`). Returns 503 when not ready |
| GET | `/metrics` | Prometheus text: SLO, budget, outbox depth and age, worker heartbeat age, HTTP request counts and latency, kill switch |
| GET | `/alerts` | The three 14B alerts and DeadMansSwitch: condition, window, recovery, firing, and the firing/clearing log |
| GET | `/dashboard` | One projection for the UI's Platform page |
| GET | `/observability/spans?trace_id=` | The platform's own spans (ring buffer). They are also exported over OTLP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set |
| GET | `/budget` | Error budget consumed and remaining |
| GET | `/calibration` | R14: attribution precision, correct-abstention rate, evidence-path validity, corrections |
| GET | `/notifications` | Notifications dispatched through the outbox |
| GET | `/prs` | Revert pull requests opened by the Git saga (local repository), with the diff and saga steps |

### SLO

| Method | Path | Notes |
|---|---|---|
| GET | `/services` | Services, the dependency graph and edge path |
| GET | `/slo` | Objective, window, exclusions, ladder, overrides, audit |
| PUT | `/slo` | Admin. `{"objective": 0.99}`, `{"exclusions": {"canary-route": false}}`, `{"missing_history": "assume_sustained"}`. Audited. Recomputes from stored observations |
| POST | `/slo/recompute` | Recomputes every open incident from stored data |
| GET | `/slo/export?format=openslo\|prometheus` | R8 export: OpenSLO YAML, or Prometheus recording and alerting rules |

### Incidents

| Method | Path | Body / notes |
|---|---|---|
| GET | `/fixtures` | Replayable observation documents |
| POST | `/incidents/replay` | `{"fixture": "corrected/scenario-A.compact.json", "reasoning": "rules\|gemini\|fault", "async": false}` → 201 |
| POST | `/incidents/upload` | `{"document": {...}, "label": "..."}`. The shape is in [FIXTURE_FORMAT.md](FIXTURE_FORMAT.md) |
| GET | `/incidents` | List view: status, severity, burn, error rate, cause |
| GET | `/incidents/{id}` | The full projection: indicator, attribution, plan, safety, verification, trajectory, history |
| PATCH | `/incidents/{id}` | `{"severity": "SEV-2", "reason": "..."}`. A reason is required |
| GET | `/incidents/{id}/observations?kind=&limit=&offset=` | The original observations, paged |
| POST | `/incidents/{id}/attribution` | `{"decision": "confirm\|correct\|decline\|confirm_abstention", "change_event", "field", "rationale"}` |
| POST | `/incidents/{id}/plans` | Re-plans → 201 |
| PATCH | `/incidents/{id}/plans/actions/{action_id}` | `{"edits": {"to_value": "150"}, "rationale": "..."}`. Stored as a correction; needs fresh approval |
| POST | `/incidents/{id}/approvals` | `{"action_id": "...", "decision": "approve\|reject\|escalate", "reason"}`. Approver or admin |
| POST | `/incidents/{id}/actions` | `{"action_id"}` plus the `Idempotency-Key` header. Returns 202 when queued, 200 when replayed, or a 409 |
| POST | `/incidents/{id}/actions/auto` | Re-runs the safety chain at the current autonomy level |
| POST | `/incidents/{id}/verification` | Re-runs verification while VERIFYING. `{"result": "return_to_planning"}` sends it back to planning |
| POST | `/incidents/{id}/closure` | `{"note"}`. 409 `VERIFICATION_REQUIRED` until verified |
| POST | `/incidents/{id}/reopen` | Only from RESOLVED |
| POST | `/incidents/{id}/escalate` | `{"reason"}` |
| POST | `/incidents/{id}/takeover` | A human takes over from the agent |
| GET | `/incidents/{id}/review` | Post-incident review (Markdown text) |
| GET | `/incidents/{id}/trajectory` | Agent steps: input digest, reasoning summary, tool, arguments, result, guardrails, duration, tokens |
| GET | `/incidents/{id}/stream` | Server-sent events, one per version change |

### History and control

| Method | Path | Notes |
|---|---|---|
| GET | `/history?after=&limit=` | Global event feed (event-sourced) |
| GET | `/history/{entity_id}` | Events for one incident or entity |
| GET | `/revisions` | Configuration revisions |
| GET | `/autonomy` | Global level, kill switch, per-incident overrides |
| PUT | `/autonomy` | Admin. `{"level": "L2"}`, `{"kill_switch": true}`, `{"level": "L3", "incident": "INC-..."}` |
| PUT | `/admin/telemetry` | Admin, audited drill. `{"down": ["primary"]}`, `{"down": ["primary", "secondary"]}`, `{"down": []}` |
| POST | `/admin/reset` | Admin. Clears demo state |

## Example

```bash
curl -s -X POST localhost:8080/incidents/replay -H 'Content-Type: application/json' -H 'X-Actor: alice' -H 'X-Role: responder' -d '{"fixture":"corrected/scenario-A.compact.json"}'
```
