# Test evidence (rules of evidence, 14D)

Every result here is labelled with one of these words:

| Label | Meaning |
|---|---|
| **measured** | Run, with the raw output kept below |
| **implemented** | Code exercised by an automated test |
| **simulated** | Run against the simulated cluster or replayed fixtures |
| **proposed** | Not run |

A screenshot is shown only as an illustration and is not used as proof of a recovery.

## 1. Environment

| Item | Value |
|---|---|
| Date | 2026-12-04 (UTC) |
| Host | Cloud Linux container, kernel 6.18, Ubuntu 24.04 userland |
| Python | 3.13.18 (project supports ≥ 3.11; ruff targets py311) |
| Pinned dependencies | fastapi 0.115.6, uvicorn 0.32.1, PyYAML 6.0.2, psycopg[binary] 3.2.3, pytest 8.3.4, httpx 0.28.1, ruff 0.8.4 (`requirements.txt`) |
| UI | Node 22, React 18.3.1, Vite 5.4.11 (`frontend/package-lock.json`) |
| Database | PostgreSQL 16.15, UTF8, local cluster in `var/pg`, port 55432 (`scripts/setup_postgres.sh`); SQLite for unit and acceptance tests |
| Load balancer | nginx 1.24.0 (`deploy/nginx.conf`) |
| Fixtures | `fixtures/`, generated with seed **20261203** (`fixtures/index.json`); corrected readings in `fixtures/corrected/` |
| Commit | Not frozen. The team commits and pushes this tree; record the SHA here after the first push |
| Browser | Chromium (Playwright), 1440×1000 and 390×844 |

## 2. Automated test suite (measured)

### Steps

```bash
python -m pytest
```

```bash
CHABAGAN_TEST_DATABASE_URL=postgresql://chabagan@127.0.0.1:55432/chabagan python -m pytest tests/integration
```

```bash
ruff check .
```

```bash
python tools/check_fixtures.py
```

```bash
python tests/check_cases.py
```

```bash
(cd frontend && npm run build)
```

> **Warning.** The test suite resets the database named in `CHABAGAN_TEST_DATABASE_URL`. Point it at a dedicated database, and do not run it while the live stack's worker uses the same database. One run did exactly that: the stack's worker kept the heartbeat fresh, so `test_health_ready_metrics_alerts` (which expects WorkerStalled to fire) failed. After `scripts/stop_stack.sh`, the same suite passed 36/36.

### Observed (2026-12-04T08:30:51Z)

| Suite | Result |
|---|---|
| `pytest` (SQLite) | **94 passed, 7 skipped**, 0 failed (40.7 s) |
| Integration on PostgreSQL | **36 passed**, 0 failed (27.7 s) |
| `ruff check .` | All checks passed |
| `check_fixtures.py`, `check_cases.py` | OK, OK |
| UI build | Built, no errors |

Raw tail of the run:

```
94 passed, 7 skipped in 40.69s
36 passed in 27.70s
All checks passed!
OK
OK
✓ built in 757ms
```

### Skips

All seven skips are `test_attribution_when_expected[B–H]`. `tests/acceptance/cases-part1.json` gives attribution values only for A. B–H are covered by behavioural tests instead (E, F, G and H in `test_part1.py`; indicator values for all eight).

### Test inventory

| File | Tests | What it proves |
|---|---|---|
| `tests/unit/test_domain.py` | 18 | Guardrails per layer, lifecycle (RESOLVED only from VERIFYING), SLO maths, verification (hold, controller revert, cause vs symptom), architecture boundary, no hard-coded scenario IDs |
| `tests/integration/test_workflows.py` | 18 | The full A lifecycle with a real git commit, closure refusal, idempotent replay, 6-thread concurrent duplicates (one effect), three distinct 409s, permissions, restart persistence, objective recompute, exclusion audit, AI failure → review, L2 → L3, edited plan, kill switch, saga compensation, telemetry failover and read-only mode, trajectory, approval timeout, renamed IDs |
| `tests/integration/test_api.py` | 13 | HTTP error body and validation order, the Idempotency-Key header, closure 409, full HTTP flow, health / ready / metrics / alerts / own SLO, SLO admin-only, SLO export, kill switch, telemetry drill, unknown fixture, path traversal, Gemini adapter against a fake server (key in the header; 500 → review) |
| `tests/integration/test_live_adapters.py` | 5 | Prometheus / Loki / Tempo HTTP contracts (fake server); the live path selected by configuration queries all three; an unreachable live primary fails over |
| `tests/acceptance/test_part1.py` | 21 (14 run + 7 skipped) | A–H against `cases-part1.json` (corrected reading) |
| `tests/acceptance/test_part2.py` | 10 | I–R behaviour from `cases-part2.json` |
| `tests/acceptance/test_variants.py` | 9 | Part II variants: HTTP/2, outlier partial vs full, stats missing, sync window, Flux regression, revert conflict, authorship, ambient, latency queueing |
| `tests/acceptance/test_r8_r14.py` | 7 | R8 72 h evaluator (window, tiers, reset, gap, merchant, low traffic, latency, exports) and R14 correction reuse |

### Defects found by tests in this sprint (and fixed)

- **R14.** A stored operator correction never changed a later decision. The field order within a commit ignored the correction bonus. Fixed in `domain/attribution.py`; covered by `test_r14_correction_changes_a_later_decision`.
- **R8.** Counter resets on per-pod series, which the SLI excludes, were never reported (`reset_count` was always 0). They are now detected on every series.
- **Portability.** Two f-strings used Python 3.12-only nested quotes, so the code would not import on 3.11. Fixed; ruff now checks this with `target-version = "py311"`.

## 3. Scenario replay (simulated, measured)

### Steps

Each scenario was replayed with the rules adapter, by `pytest tests/acceptance` and through the UI. Observed results and statuses are in [REQUIREMENT_MATRIX.md, "Scenarios"](REQUIREMENT_MATRIX.md#scenarios).

### J limitation

At the fixture's decision time the aggregate burn is about 0.3×. The platform reports no incident action, rules out the recent commit, and lists the tightened limit as a latent risk. It does not attribute an incident to the older cut. Status: **PARTIAL**.

### Regenerated fixtures (seed 7)

`tools/make_fixtures.py --seed 7` passes `check_fixtures.py`. A, E, G, I, P and Q replay to the same decisions. The generator keeps commit SHAs between seeds, so renamed identifiers are tested separately: `test_renamed_identifiers_change_the_answer` renames A's causing SHA and the target service, and the attribution follows the new names.

## 4. R17: one API instance killed mid-incident (measured)

### Environment

`scripts/start_stack.sh` on PostgreSQL: api-1 :8001, api-2 :8002, worker-1, nginx :8080.

### Steps

From `scripts/drills/kill_drill.sh`:

1. Replay A through nginx.
2. Start a probe: 80 GETs of the incident at 10 Hz.
3. `kill -9` api-1.
4. Approve the action through nginx.
5. Send the same `Idempotency-Key` three more times.
6. Wait for the worker.

### Expected

- No failed probe.
- The approval is served by api-2.
- One queued action, one executed action, three replay records, one PR.

### Observed

```
start 2026-12-04T08:27:29Z
incident INC-0001 status AWAITING_APPROVAL action ACT-18e4e9
killing api-1 (pid 14674) at 08:27:31.024985456
approve -> EXECUTING via x-instance: api-2
replay 1 -> HTTP 200 replayed=True
replay 2 -> HTTP 200 replayed=True
replay 3 -> HTTP 200 replayed=True
probe: 80 requests, 0 failed
status VERIFYING | action_queued 1 | action_executed 1 | action_replayed 3
PRs: 1
end 2026-12-04T08:27:39Z
```

**Result: as expected.** This also demonstrates 14D "two identical submissions → one effect, several records".

## 5. 14A: rolling release and rollback (measured)

### Steps

```bash
bash scripts/rolling_release.sh 1.0.1
```

```bash
bash scripts/rolling_release.sh 1.0.0
```

A probe GETs `/incidents` every 100 ms and records the HTTP code and `X-Version`. Each instance is replaced in turn, and the script waits until nginx serves the new version from that instance.

### Expected

0 failed probes, with both versions observed during each rollout.

### Observed

```
2026-12-04T08:27:44Z
rolling release to 1.0.1: 52 probe requests, 0 failed
versions seen by the probe:      24 1.0.0      28 1.0.1
2026-12-04T08:27:50Z
rolling release to 1.0.0: 48 probe requests, 0 failed
versions seen by the probe:      27 1.0.0      21 1.0.1
2026-12-04T08:27:56Z
```

Earlier runs on 2026-12-03 gave 0/56 and 0/49 failed.

### Limitation

The rollback uses the release script. It does not use the platform's own R5 remediation path, so the 14A clause "the rollback path is the same code path the platform uses for R5" is **not met**.

## 6. 14B / R13: WorkerStalled fires and clears (measured)

### Steps

Script: `scripts/drills/worker_stalled_alert.sh`.

1. Stop the worker.
2. Poll `/alerts` until WorkerStalled fires.
3. Restart the worker.
4. Poll until it clears.

### Expected

It fires once the heartbeat is older than 60 s, and clears when the heartbeat is fresh again.

### Observed

```
08:28:02 before: WorkerStalled False SLOBurnPage True ControllerReverted False
08:28:02 worker stopped
08:29:03 WorkerStalled firing (worker down)
08:29:03 worker restarted
08:29:05 WorkerStalled cleared
  log: {"alert": "WorkerStalled", "state": "resolved", "at": "2026-12-04T08:29:05.025468+00:00", "evidence": {"heartbeat_age_s": 0.318637, ...}}
  log: {"alert": "WorkerStalled", "state": "firing",   "at": "2026-12-04T08:29:03.973856+00:00", "evidence": {"heartbeat_age_s": 61.767328, ...}}
```

The other three alerts:

- **SLOBurnPage** fires while an incident with a 142× burn is open, and clears when it resolves (`test_health_ready_metrics_alerts`).
- **ControllerRevertedPlatformAction** is driven by verification detecting `controller_reverted` (`test_verification_detects_controller_revert`). It was not fired in a live drill.
- **DeadMansSwitch** is always firing.

## 7. 14A / 14C: worker outage and state-store outage (measured)

### Steps

Script: `scripts/drills/worker_store_drill.sh`.

1. Stop the worker. Replay A, approve it, read the list, read the queue depth, restart the worker.
2. Then stop PostgreSQL. Call `/readyz` and a write. Restart PostgreSQL.

### Expected

- The API stays up while the worker is down, and the queued action runs once the worker returns.
- With the store down, readiness is 503 and writes fail closed with `STATE_STORE_UNAVAILABLE`. Everything recovers on restart.

### Observed

```
== 14A worker outage: API stays up, queued work resumes (08:29:47)
worker stopped
approve INC-0002 -> EXECUTING
incident list while worker down: HTTP 200
queue depth: 1.0
worker restarted (08:29:48)
after restart: VERIFYING, queue depth 0.0 (08:29:49)

== 14C store down: fail closed (08:29:49)
postgres stopped
readyz: HTTP 503 {"ready":false,...,"state_store":{"ok":false,"kind":"postgres","error":"consuming input failed: terminating con...
replay (write): HTTP 503 {"error":"STATE_STORE_UNAVAILABLE","message":"the platform's state store is unreachable","detail":"read-only degraded mode: no remediation is executed until the...
postgres started (08:29:49)
readyz after recovery: HTTP 200; incident INC-0002 still VERIFYING
```

The platform's own SLO panel then showed 98.21% availability over 56 requests, below its 99% objective. The 503s from this drill are counted honestly.

## 8. UI end-to-end (measured, browser)

### Steps

Playwright, against the live stack:

1. Settings → Approver.
2. Open the replayed A incident.
3. Plan → Approve.
4. Verify tab → Close incident.
5. Open the Platform page.
6. Load a 390 px mobile viewport.

### Observed

```
status at open: Awaiting approval
status after approve: Verifying
status after close: Resolved
own SLO row: ... API availability (own SLO 99%) 98.21% of 56
mobile scrollWidth 390
elapsed ms 11913
no page errors
```

The mobile viewport has no horizontal page scroll. The dependency graph scrolls inside its own card.

### Illustrations

- `docs/screenshots/incident-overview.png`
- `docs/screenshots/incident-verify.png` (the real PR diff and the simulated verification)
- `docs/screenshots/platform.png`
- `docs/screenshots/mobile-incident.png`

## 9. Telemetry failover (implemented, measured in tests)

| Case | Result |
|---|---|
| `CHABAGAN_TELEMETRY_DOWN=primary` | The secondary serves; incident AWAITING_APPROVAL |
| Both paths down | `telemetry_unavailable` event, no actions, ESCALATED, `/readyz` `mode: read_only` |
| Live primary at an unreachable address | Fails over to the fixture secondary; attribution unchanged |
| Live primary at a fake stack returning unrelated data | All three backends queried; the agent declines and asks for review instead of guessing |

Sources: `test_telemetry_failover_and_read_only`, `test_telemetry_drill_endpoint`, `test_live_adapters.py`.

## 10. 14B: latency report (measured)

No load-test binary (`hey`/`wrk`/`ab`) is installed in this environment, so `scripts/drills/latency_report.py` is a small, dependency-free HTTP/1.1 client (stdlib `http.client`, one persistent connection per worker thread, closed-loop: each thread issues its next request only after the previous one completes). It states its own method in its output.

### Steps

```bash
python3 scripts/drills/latency_report.py --url http://127.0.0.1:8080 --route /incidents --concurrency 20 --duration 15
```

Run against the two-instance stack (api-1, api-2) behind nginx, with the worker running and one open incident (so `/incidents` returns a non-trivial list). The script also sums `chabagan_http_requests_total` from **each API instance directly** (not through nginx), because a single `/metrics` call through the load balancer only reflects whichever instance happens to answer it — querying the balanced URL would have undercounted by roughly half.

### Expected

A measured p50/p95/p99 in milliseconds, the route, method, concurrency and duration, and a check that the platform's own request count during the run matches what the client actually sent (bounded amplification, 14C).

### Observed (2026-12-04)

| Field | Value |
|---|---|
| Route | `GET /incidents` |
| Method | `scripts/drills/latency_report.py`: stdlib `http.client`, closed-loop per worker thread |
| Concurrency | 20 |
| Duration | 15.02 s |
| Requests | 10,047 |
| Errors | 0 |
| Throughput | 669.1 req/s |
| p50 | 27.93 ms |
| p95 | 65.28 ms |
| p99 | 80.98 ms |
| max | 150.62 ms |
| Platform's own request count during the run | 10,049 (client sent 10,047 plus the 2 `/metrics` calls that measured it — matches exactly) |

**Result: as expected.** The platform's own count matches the client's, so its request handling is not amplifying load on itself.

### Limitation

This measures the API's own `/incidents` list endpoint on an otherwise idle stack, not a telemetry backend under load. It has not been run against the live Prometheus/Loki/Tempo path (not available in this environment) or at a stated production-like concurrency.

## 11. Not run (proposed), with reasons

| Item | Reason |
|---|---|
| OTel Collector, Prometheus, Loki, Tempo processes (R7, the live R9 path, OTLP export of the platform's spans, `deploy/alerts.yml`) | In the build sandbox, downloading and executing these binaries was not permitted, and the Docker build cannot resolve DNS. The configs are written; validating them is the first item in the handover |
| R7 injected pipeline faults (broken traceparent, split tail sampler, dropped exemplars, 90 s Collector outage) | Depend on the item above |
| Real Gemini | No API key in the environment. Only the fake-server contract was exercised |
| Docker image build | **BLOCKED**: apt inside `docker build` cannot resolve DNS here. `docker compose config` passes |
