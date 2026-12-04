# Sprint status

**As of 2026-12-04 08:35 UTC.** Labels follow [REQUIREMENT_MATRIX.md](REQUIREMENT_MATRIX.md).

## Headline

- **R1–R6 (the minimum complete build): all VERIFIED.**
- Of R7–R17:
  - 8 VERIFIED: R8, R9, R10, R12, R14, R15, R16, R17.
  - 3 PARTIAL: R7, R11, R13.
- Scenarios: 17 of 18 VERIFIED (A–I, K–R); J is PARTIAL.
- Tests: 94 passed, 7 skipped (SQLite); 36 passed (PostgreSQL integration). Ruff is clean.
- Live drills on PostgreSQL + nginx + 2 API instances + worker:

  | Drill | Result |
  |---|---|
  | Kill an instance mid-incident | 0/80 failed |
  | Rolling release | 0/52 failed |
  | Rollback | 0/48 failed |
  | WorkerStalled | Fired and cleared |
  | Store down | Fail-closed 503, then recovery |

## Status table

| Requirement | Status | One-line reason |
|---|---|---|
| R1 SLI and exclusions | VERIFIED | A–H indicators match the corrected cases; two paths agree |
| R2 Attribution with evidence | VERIFIED | A matches the cases file exactly; evidence links to queries |
| R3 Blast radius and severity | VERIFIED | E SEV-2 single pod; D amplification |
| R4 Ladder and safety | VERIFIED | Each refusal names its guard |
| R5 Safe execution | VERIFIED | Outbox, idempotency, saga compensation |
| R6 Proof and closure | VERIFIED | Closure needs verification (409) |
| R7 Collector ingest | PARTIAL | Full Collector config written but not run; fault injections not shown |
| R8 72 h SLO evaluation | VERIFIED | 4 tiers, resets, no-data, merchant, low-traffic, both budgeting methods, exports |
| R9 Query-based evidence | VERIFIED (fixture) | Live adapters IMPLEMENTED BUT NOT VERIFIED against real backends |
| R10 Classification and four change sources | VERIFIED | I, K, L, J and all variants |
| R11 Git saga | PARTIAL | Real local PR and compensation; no CI or remote; sync simulated |
| R12 Cause vs symptom | VERIFIED | M held load-shedding; hold period |
| R13 Self-observability | PARTIAL | Metrics, alerts, own SLO and spans work; OTLP export to a real Collector not verified |
| R14 Learning | VERIFIED | A later decision changed by an earlier correction |
| R15 Agent and HITL | VERIFIED | Rules / fault adapters; Gemini only against a fake server |
| R16 Guardrails | VERIFIED | Q and R |
| R17 Two instances + LB | VERIFIED | Kill drill |
| 14A | PARTIAL | Everything except "rollback via the R5 path" |
| 14B | VERIFIED | Dashboard, alerts and a measured latency report (p50/p95/p99, method, concurrency, duration) |
| 14C | VERIFIED | Failover, read-only, fail-closed, bounded queries |
| 14D | VERIFIED | Evidence doc, lint, pinned dependencies, history-asserting tests |
| Docker image build | BLOCKED | No DNS inside `docker build` in the sandbox |
| Real Gemini | IMPLEMENTED BUT NOT VERIFIED | No key available |

## What changed in the final stretch (2026-12-04)

- **R8 export.** Added `GET /slo/export` (OpenSLO or Prometheus rules).
- **R8 resets.** Counter resets are now detected on every series. Before this, per-pod resets were missed.
- **R14.** Fixed the bug where operator corrections were stored but never changed the decision, and added a test.
- **Section 19 "swap live".** Live Prometheus / Loki / Tempo telemetry can now be selected by configuration (`LiveStackTelemetry`), with contract tests and failover.
- **R13 own SLO.** Added the platform's own SLO (`/metrics`, `/dashboard`, UI Platform page).
- **R7 config.** The full R7 Collector config replaces the stub. Compose gains Prometheus, Loki and Tempo, plus `deploy/alerts.yml`.
- **Portability.** Fixed two Python 3.11 syntax incompatibilities.
- **New tests:** variants (9), R8/R14 (7), live adapters (5), renamed identifiers (1), SLO export (1).
- **Drill scripts** in `scripts/drills/`, with outputs recorded in TEST_EVIDENCE.
- **Docs:** README, API, fixture format, architecture + C4, five ADRs, matrix, evidence, task board, plan, handover, screenshots.
