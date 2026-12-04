# Task board: BanglaShield AI (Team 08)

| Member | Role | Owns |
|---|---|---|
| M1 | Team Lead (Rasidul Hoque Chowdhury) | Architecture, R7, R13, R17, infrastructure, integration, docs |
| M2 | Frontend | Dashboard, investigation, evidence, approval, history |
| M3 | Backend | SLO, domain model, state machine, safety, persistence, remediation |
| M4 | AI/ML | Root-cause reasoning, evidence correlation, Gemini, agent tools, guardrails |

Commits should be made by the member who owns, and can explain, the work.

Status uses the [requirement-matrix vocabulary](REQUIREMENT_MATRIX.md). The test results come from the 2026-12-04 run.

## Done

| # | Deliverable | Owner | Depends on | Acceptance criteria | Test result | Status |
|---|---|---|---|---|---|---|
| 1 | Hexagonal core, ports, architecture test | M1 | – | Core imports no framework or adapter; no scenario IDs in `backend/` | `test_domain_imports_no_frameworks_or_adapters`, `test_no_scenario_ids_hard_coded...` pass | VERIFIED |
| 2 | SLI, exclusions, ladder, budget (R1) | M3 | 1 | A–H indicators match the corrected cases; recompute from stored data | 8 indicator cases + recompute + toggle pass | VERIFIED |
| 3 | Attribution, evidence, ruled-out list (R2, R10) | M4 | 1, 2 | A's cause matches the cases file; I, K, L, J behaviours; variants | part1 A, part2 I/J/K/L, 9 variant tests pass | VERIFIED |
| 4 | Blast radius and severity (R3) | M3 | 2 | E = SEV-2 single pod; D amplification separated | E and D pass | VERIFIED |
| 5 | Safety chain and recovery ladder (R4) | M3 | 3 | Each refusal names its guard; three distinct 409s | F, G, conflicts pass | VERIFIED |
| 6 | Event store, outbox, idempotency, worker (R5, 14A) | M3 | 1 | One effect for N replays; concurrent duplicates give one effect; restart keeps everything | Workflow tests pass on SQLite and PostgreSQL | VERIFIED |
| 7 | Lifecycle and closure (R6) | M3 | 6 | Close before verify gives 409; RESOLVED only from VERIFYING | Pass | VERIFIED |
| 8 | 72 h counter SLO (R8) and exports | M3 | 2 | 4 tiers, resets, no-data, merchant, low-traffic, both budgeting methods, OpenSLO / Prometheus | `test_r8_r14.py` + `test_slo_export_endpoint` pass | VERIFIED |
| 9 | Query-based correlation and query budget (R9) | M4 | 3 | Queries logged and linked; gaps reported; budget enforced | P, query log, budget pass | VERIFIED (fixture) |
| 10 | Live Prometheus / Loki / Tempo adapters, selected by config | M1 | 9 | Contract tests; failover from an unreachable live primary | 5 tests pass (fake server) | IMPLEMENTED BUT NOT VERIFIED against real backends |
| 11 | Git revert-PR saga with compensation (R11) | M3 | 6 | Real commit; failure compensates; sync window; Flux prediction | Pass | PARTIAL (no CI, no push) |
| 12 | Verification: cause vs symptom, hold, controller revert (R12) | M3 | 11 | M held load-shed; controller revert detected | Pass | VERIFIED |
| 13 | Bounded agent, trajectory, autonomy, kill switch, takeover (R15) | M4 | 3 | Trajectory replayable; L2 → L3; kill switch gives L0; timeout escalates | Pass | VERIFIED |
| 14 | Guardrails, injection handling, fault adapter (R16, Q, R) | M4 | 13 | Output, tool, policy and budget rejections named; injection flagged | Pass | VERIFIED |
| 15 | Gemini adapter (header key, breaker, fallback to review) | M4 | 13 | Key never in the URL; 500 opens the breaker and routes to review | Pass against a fake server | IMPLEMENTED BUT NOT VERIFIED with real Gemini |
| 16 | Calibration, review, correction reuse (R14) | M4 | 3 | A later decision changed by an earlier correction | `test_r14_...` pass (bug found and fixed) | VERIFIED |
| 17 | Metrics, spans, alerts, own SLO (R13, 14B) | M1 | 6 | 3 alerts + dead-man's switch fire and clear; `/metrics` | API tests; WorkerStalled drill fired and cleared | PARTIAL (OTLP export to a real Collector not verified) |
| 18 | Two instances + nginx + separate worker on PostgreSQL (R17) | M1 | 6 | Kill one instance mid-incident: no failures, replay applied once | Kill drill 0/80 failed; 3 replays gave 1 effect | VERIFIED |
| 19 | Rolling release and rollback | M1 | 18 | 0 failed probes | 0/52 and 0/48 | PARTIAL (rollback is the script, not the R5 path) |
| 20 | Telemetry failover, read-only, fail-closed (14C) | M1 | 6 | Primary down: secondary serves. Both down: read-only. Store down: 503 | Tests + drills pass | VERIFIED |
| 21 | OTel Collector pipeline config (R7) | M1 | – | otlp + prometheus receivers; 5 processors; 3 exporters | Not run | IMPLEMENTED BUT NOT VERIFIED |
| 22 | Docker compose topology | M1 | 18, 21 | `docker compose config` passes; image builds | Config passes; build blocked (no DNS in the build sandbox) | BLOCKED |
| 23 | Web UI: incidents, dependency graph, evidence timeline, agent trajectory, approvals, platform, settings | M2 | API | Responsive, light and dark, keyboard accessible; full approve → verify → close flow | Browser E2E run recorded (TEST_EVIDENCE §8) | VERIFIED |
| 24 | Docs: ADRs, C4, matrix, evidence, handover | M1 | all | Five ADRs (GitOps, guardrails); C4 context + container | Present in `docs/` | VERIFIED (review by the team) |
| 25 | 14B latency report: route, percentile, concurrency, duration, method | M1 | 17 | Measured table in TEST_EVIDENCE | p50 27.93 ms / p95 65.28 ms / p99 80.98 ms at concurrency 20 | VERIFIED |

## Next (proposed)

| # | Task | Owner | Depends on | Acceptance criteria |
|---|---|---|---|---|
| N1 | Run the compose stack on a team laptop (6–8 GB RAM); validate the Collector config; replay I with `tools/replay_otlp.py` | M1 | 21, 22 | Traces in Tempo, logs in Loki, counters in Prometheus. Re-run replay with `CHABAGAN_TELEMETRY_PRIMARY=live` |
| N2 | R7 injected faults: broken traceparent, split tail sampler (`--split`), dropped exemplars, 90 s Collector outage | M1 | N1 | Each noticed and labelled as a gap or degraded mode, without double counting |
| N3 | Real Gemini run with a team key in `.env` | M4 | 15 | A, Q and R replayed with `reasoning: gemini`; trajectory and tokens recorded |
| N4 | R11: push the revert branch to a test remote and run CI; confirm sync from the GitOps controller | M3 | 11 | PR in a sandbox repo with CI green; sync event recorded |
| N5 | Rollback through the platform's own R5 path (revert PR on the platform's deployment repo) | M3 | N4 | Same code path as R5 |
| N6 | J: attribute by mechanism when the old limit binds at peak (needs a peak window in the fixture, or reading the 72 h series) | M4 | 8 | J attributed to the 3-hours-ago cut; recent commit ruled out |
| N8 | Presentation and demo rehearsal (3 min + 2 min Q&A) | M2 + all | 23 | Demo script in the README runs end to end within 3 min |
