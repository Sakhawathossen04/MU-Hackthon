# Implementation plan

The plan the sprint followed, with the outcome of each phase. Owners are as in [TASK_BOARD.md](TASK_BOARD.md).

## Principles

1. **R1–R6 first.** They are the minimum complete build. Stretch scope (14A–14D, R7–R17) is credit where built, and is never claimed where not built.
2. **No scenario knowledge in code.** Expected values live only in `tests/acceptance/*.json`. An architecture test enforces it.
3. **Every decision is an event.** UI, audit, history and trajectory are projections of one stream.
4. **The model proposes; code and humans decide.** Guardrails and the safety chain sit outside the model.
5. **Honest labels.** Real / Simulated in the UI; VERIFIED / PARTIAL / … in the docs.

## Phases

| Phase | Scope | Owner | Exit criteria | Outcome |
|---|---|---|---|---|
| 0. Read and decide | Statement Part I + II, errata (Section 17), corrected fixtures; architecture decisions (ADR-0001…0005) | M1 | ADRs written | Done |
| 1. Domain core | Ports, lifecycle, SLO maths, exclusions, ladder, evidence model | M3 | Unit tests; architecture test | Done |
| 2. Measure → attribute (R1–R3) | Fixture loader (ACL), SLI on two paths, mechanism classification, ranking, ruled-out list, blast radius, severity | M3, M4 | A–H indicators and A attribution match the cases | Done |
| 3. Decide → act → verify → close (R4–R6) | Safety chain, recovery ladder, outbox, worker, idempotency, Git saga, simulated cluster, verification, closure | M3 | Full A lifecycle with a real PR; three distinct 409s; idempotency and concurrency | Done |
| 4. Agent (R15, R16) | Bounded loop, typed tools, trajectory, autonomy L0–L3, kill switch, guardrails, Gemini / rules / fault adapters | M4 | Q and R behaviours; AI failure → review | Done (Gemini against a fake server) |
| 5. Part II (R8–R12, R14) | 72 h counter evaluator, query subsets, four change sources, variants, cause vs symptom, calibration and corrections | M3, M4 | I–Q behaviours; variants; R8 / R14 tests | Done except J (PARTIAL) |
| 6. Serve and observe (R13, R17, 14A–C) | PostgreSQL store, two instances + nginx, readiness, failover, read-only, fail-closed, metrics, alerts, own SLO, rolling release | M1 | Drills with 0 failures | Done (rollback via script; latency report missing) |
| 7. UI | iOS-inspired React UI: incidents, dependency graph, evidence timeline, agent trajectory, approvals, platform, settings | M2 | Browser E2E: approve → verify → close; mobile without overflow | Done |
| 8. Collect (R7) | Collector pipeline, backends, OTLP replay, injected faults | M1 | Signals in three backends; faults noticed | Config only (not run): PARTIAL |
| 9. Evidence and docs | Matrix, evidence, handover, README | M1 | Every claim linked to a test or a drill output | Done |

## Remaining work, in priority order

The detailed list is in [SPRINT_HANDOVER.md](SPRINT_HANDOVER.md#next-tasks).

1. Run the compose stack on a machine with Docker and network access; validate the Collector config; verify R7 and the live R9 path.
2. Run the R7 injected faults.
3. Run against real Gemini with a team key.
4. R11: CI and remote PR; rollback through the R5 path.
5. J: mechanism attribution of a latent limit at peak.
6. 14B latency report.
