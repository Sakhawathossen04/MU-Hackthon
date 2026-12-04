# Requirement matrix: R1–R17, 14A–14D, scenarios A–R

Status vocabulary (used exactly):

| Label | Meaning |
|---|---|
| **VERIFIED** | Implemented and exercised by an automated test or a recorded drill whose output is in [TEST_EVIDENCE.md](TEST_EVIDENCE.md) |
| **IMPLEMENTED BUT NOT VERIFIED** | Code or config exists, but it has not been run against the real dependency in this environment |
| **PARTIAL** | Some of the statement's "judges should be able to see" items are met; the gaps are listed |
| **MISSING** | Not built |
| **BLOCKED** | Cannot be done in the build environment; the reason is given |

Evidence labels (14D): *implemented*, *simulated*, *measured*, *proposed*.

Last verified run: **2026-12-04**.

- Python 3.13.18, PostgreSQL 16.15, nginx (Ubuntu 24.04), Node 22.
- Tests: `pytest` gave **94 passed, 7 skipped** (SQLite). The PostgreSQL integration suite gave **36 passed**.

## Summary

| Area | VERIFIED | PARTIAL | IMPLEMENTED BUT NOT VERIFIED | BLOCKED | MISSING |
|---|---|---|---|---|---|
| R1–R6 (minimum complete build) | 6 | – | – | – | – |
| R7–R17 | R8, R9, R10, R12, R14, R15, R16, R17 | R7, R11, R13 | live backends (R7/R9 live path), Gemini live, OTLP export | Docker image build | – |
| 14A–14D | 14C, 14D, 14B latency | 14A (rollback via the script, not the R5 path) | – | – | – |
| Scenarios A–R | A–I, K–R | J | – | – | – |

## R1–R6: minimum complete build

| Req | What the platform does | Where | Proof | Status |
|---|---|---|---|---|
| R1 | SLI computed from observations, with each exclusion explained ("removed N requests: rollout = canary"). Two independent paths (requests and metrics) must agree. The objective change recomputes from stored data. Missing-history policy is stated | `domain/slo.py`, `app/slo_service.py`, `config/slo.yaml` | `test_part1::test_indicator_matches_expected[A–H]`, `test_objective_change_recomputes_from_stored_data`, `test_exclusion_toggle_is_audited_and_changes_indicator`, unit SLO tests | **VERIFIED** |
| R2 | Attribution to object, field, previous → current value and change event. Evidence links to metric series, logs, spans and changes. The older revision is ruled out. The distinguishing metric and the leading indicator are named | `domain/attribution.py`, `domain/evidence.py`, `app/investigation.py` | `test_attribution_when_expected[A]`, `test_A_distinguishing_metric_corrected_reading`. B–H have no attribution values in the cases file (7 skips), so they are checked behaviourally | **VERIFIED** |
| R3 | Blast radius from the dependency graph. Internal amplification is kept apart from user-visible impact (D: 3× retries). Severity follows from these (E: single pod, SEV-2) | `domain/blast.py` | `test_E_single_pod_is_sev2_and_service_not_blamed`, indicator tests for D | **VERIFIED** |
| R4 | Ordered recovery ladder. Every action is classified by the safety chain, and each refusal names its guard | `domain/safety.py`, `config/safety.yaml` | `test_F_recent_human_change_needs_approval`, `test_G_controller_contention_escalates`, `test_three_distinct_conflicts` | **VERIFIED** |
| R5 | Execute through outbox → worker. Idempotency key (one effect, several records). Reversible (Git saga with compensation). Everything recorded | `adapters/store/sql.py`, `app/worker.py`, `adapters/remediation/` | `test_idempotent_replay_returns_original_and_one_effect`, `test_concurrent_duplicate_submissions_produce_one_effect`, `test_saga_failure_compensates_and_leaves_no_branch`, kill drill (TEST_EVIDENCE §4) | **VERIFIED** |
| R6 | Chain proven under injected failure. Closing needs verification (409 `VERIFICATION_REQUIRED`) and is a human act | `domain/lifecycle.py`, `domain/verification.py` | `test_full_lifecycle_A_with_real_git_pr`, `test_close_before_verification_is_refused`, `test_closure_before_verification_409`, H escalation | **VERIFIED** |

## R7–R17

| Req | Judges should be able to see | What exists | Proof | Status |
|---|---|---|---|---|
| R7 Collect | Real OTel Collector (otlp + prometheus receivers; memory_limiter, batch, resource, transform, tail_sampling) into one backend per signal. Injected faults: broken traceparent, split tail sampler, dropped exemplars, a 90 s Collector outage | `deploy/otel-collector.yaml` has the full pipeline: both receivers, all five processors, Tempo / Prometheus remote-write / Loki exporters with sending queues. Docker compose has the Collector, Prometheus, Loki and Tempo. `tools/replay_otlp.py` sends fixture OTLP. `domain/evidence.py::pipeline_faults()` detects all four fault conditions (`broken_traceparent`, `split_tail_sampler`, `dropped_exemplars_or_traces`, `collector_or_scrape_outage`) and surfaces them on every incident | `test_r7_pipeline_faults_detect_all_four_conditions` (unit). Collector config **not run against a live Collector binary**: running a Collector binary or Docker build was not permitted in the build sandbox | **PARTIAL** (diagnostics VERIFIED; live Collector IMPLEMENTED BUT NOT VERIFIED) |
| R8 Observe | 72 h of 1-min counters; four tiers; counter resets; scrape gap → no-data; latency SLI; per-merchant SLI; low-traffic guard; Occurrences vs Timeslices; OpenSLO / Prometheus export | `domain/slo72.py`, `app/slo_service.py` (incl. `queueing_before_503` lead-time detection), `GET /slo/export` | `tests/acceptance/test_r8_r14.py` (72 h window, 4 tiers, reset detected, no-data, M-1007 at 100% inside a healthy aggregate, low-traffic guard, both budgeting methods, both exports, `test_r8_queueing_on_latency_before_first_503`), `test_N_latency_fires_availability_does_not`, `test_slo_export_endpoint` | **VERIFIED** (on fixtures) |
| R9 Correlate | Evidence by query (PromQL / LogQL / TraceQL); joins by trace_id, x-request-id, exemplars and normalised labels; join failures as gaps; bounded query load | `domain/query.py` (query subsets), `app/investigation.py` (query log, query budget, gaps), `adapters/telemetry/live.py` (same queries sent unchanged to Prometheus / Loki / Tempo) | Query log shown in the UI's Evidence tab. `test_P_insufficient_evidence_lists_what_is_missing`. Query budget shown on the attribution. Live adapters: contract tests against a fake HTTP server (`test_live_adapters.py`) | **VERIFIED** on fixtures. Live backends: **IMPLEMENTED BUT NOT VERIFIED** |
| R10 Attribute | response_flags × reporter on every 5xx/429; four change sources; multiple candidates ranked; mechanism, not recency; author / merger / bot / service account separated; variants | `domain/attribution.py`, `adapters/fixture/loader.py` (git, gitops, k8s_audit, feature_flag) | `test_I_both_changes_ranked_with_discriminator`, `test_K_all_sources_searched_and_flag_found`, `test_J_recent_commit_ruled_out_and_no_action`, `test_variants.py` (HTTP/2, outlier partial vs full, stats missing, ambient, authorship) | **VERIFIED** |
| R11 Remediate | Saga: safety chain → revert PR → human approval and CI → sync confirmed → verify, each step compensable. Revert conflict as a field-level change; sync window recognised; Flux silent regression predicted | `adapters/remediation/gitpr.py` (real local git: branch → edit → commit → local manifest `ci_check` → PR; full compensation on failure). `SelfHealGuard`, `SyncWindowGuard`. Git remediation fixed at L1 | `test_full_lifecycle_A_with_real_git_pr`, `test_saga_failure_compensates...`, `test_sync_window_recognised`, `test_flux_silent_regression_predicted`, `test_revert_conflict_is_a_field_level_change` | **PARTIAL**: local manifest CI check runs inside the Saga (YAML + Istio schema + protected fields), but the PR is local (never pushed to a remote Git host) and sync is confirmed by the simulated cluster |
| R12 Verify | Cause removed and symptom resolved recorded separately, with a hold period. M: held load-shedding, no loop | `domain/verification.py` | `test_verification_requires_hold_period`, `test_verification_cause_removed_symptom_persists`, `test_verification_detects_controller_revert`, `test_M_cause_removed_symptom_persists_load_shed` | **VERIFIED** |
| R13 Meta | Own traces, metrics and logs (a span per stage, tool call and LLM call); own SLO; dead-man's switch; the three 14B alerts firing and clearing; labelled degraded mode | `app/observability.py` (metrics, spans, OTLP/HTTP exporter), `/metrics`, `/observability/spans`, `/alerts`, own SLO (`chabagan_platform_availability_ratio`, objective in `config/slo.yaml`), `deploy/alerts.yml` | `test_health_ready_metrics_alerts`. WorkerStalled fire → clear drill (TEST_EVIDENCE §6). Read-only label: `test_telemetry_drill_endpoint` | **PARTIAL**: OTLP export to a real Collector not verified; own SLO is per instance (in-memory counters); Prometheus rule file not run |
| R14 Learn | Calibration (attribution precision, correct-abstention rate, evidence-path validity); post-incident review; a later decision visibly changed by an earlier correction | `domain/learning.py`, `/calibration`, `/incidents/{id}/review`, corrections reused in ranking | `test_r14_correction_changes_a_later_decision` (this test found a real bug, now fixed). Review checked in `test_full_flow_over_http` | **VERIFIED** |
| R15 Agent and HITL | Bounded loop through typed tools; trajectory per step; L0–L3; human checkpoints; kill switch; takeover; approval timeout escalates; one specific question when unsure | `domain/agent.py`, `app/service.py`, `config/agent.yaml` | `test_trajectory_replayable_step_by_step`, `test_l2_held_then_l3_executes`, `test_kill_switch_stops_automatic_actions`, `test_approval_timeout_escalates_never_auto_approves`, `test_edited_plan_needs_fresh_approval_and_is_recorded` | **VERIFIED** (rules and fault adapters; Gemini only against a fake server) |
| R16 Guardrails | Output, tool, policy and budget guardrails outside the model; prompt injection treated as data | `domain/guardrails.py` | Unit guardrail tests, `test_R_fault_replay_guardrails_and_budget`, `test_Q_injection_flagged_and_real_attribution_made` | **VERIFIED** |
| R17 Serve | ≥ 2 API instances behind a free local LB; readiness reflects dependencies; separate worker; idempotency and outbox in the shared store; one instance killed mid-incident without breaking anything | `scripts/start_stack.sh`, `deploy/nginx.conf`, PostgreSQL | Kill drill: api-1 `kill -9` mid-incident gave 0/80 failed probes, approval served by api-2, 3 replays applied once (TEST_EVIDENCE §4). Store-down fail-closed drill | **VERIFIED** (local processes; Docker BLOCKED) |

## Section 14 (stretch)

| Item | Status | Notes |
|---|---|---|
| 14A two instances + LB, readiness reflects dependencies | **VERIFIED** | `/readyz`: store, worker heartbeat, telemetry paths |
| 14A separate worker; API survives the worker stopping; queued work resumes | **VERIFIED** | Worker-stop drill; lease re-claim in code |
| 14A remediation never inline; interrupted action retried without a double effect | **VERIFIED** | Outbox and idempotency keys |
| 14A everything persisted; restart loses nothing, including budget | **VERIFIED** | `test_state_survives_restart` (SQLite and PostgreSQL) |
| 14A rolling release and rollback | **PARTIAL** | 1.0.0 → 1.0.1 → 1.0.0 with 0 failed probes. The rollback uses `rolling_release.sh`, **not** the platform's R5 remediation path |
| 14B live dashboard (per-service rate, error rate, burn windows, budget, exclusions; worker, queue, action counts; own request rate) | **VERIFIED** | Platform and Incidents pages, `/dashboard` |
| 14B three alerts with condition, window, recovery, and firing/clearing evidence | **VERIFIED** | `/alerts` with log. SLOBurnPage fires on A; WorkerStalled fired and cleared in the drill |
| 14B latency report with method | **VERIFIED** | `GET /incidents`, stdlib HTTP client (closed-loop, stated in the report), concurrency 20, 15.02 s: p50 27.93 ms / p95 65.28 ms / p99 80.98 ms, 10,047 requests, 0 errors (TEST_EVIDENCE §10) |
| 14C two telemetry paths with automatic failover | **VERIFIED** | `test_telemetry_failover_and_read_only`, `test_unreachable_live_primary_fails_over_to_secondary`, UI drill. Path independence is simulated in the demo (both read the same document) |
| 14C fail-closed on the state store; labelled read-only mode | **VERIFIED** | Store-down drill gave 503 `STATE_STORE_UNAVAILABLE`; `mode: read_only` |
| 14C bounded amplification | **VERIFIED** | Query budget per analysis; the count is shown |
| 14D rules of evidence, fault tests, quality, idempotency demo | **VERIFIED** | [TEST_EVIDENCE.md](TEST_EVIDENCE.md), ruff, pinned dependencies, config in YAML, state-transition tests asserting history |

## Scenarios

| Id | Setup (short) | Platform result | Test | Status |
|---|---|---|---|---|
| A | Connection pool collapsed | SEV-1. Cause `DestinationRule/ledger-service tcp.maxConnections` from the cases file. Older revision ruled out. Held for approval (recent human); revert PR; verify; close | part1 A tests, workflows | **VERIFIED** |
| B | Canary is failing | Canary excluded from the edge SLI; indicator matches the corrected reading | part1 B | **VERIFIED** |
| C | Mesh is shedding | Mesh-rejected requests excluded with an explanation | part1 C, exclusion toggle | **VERIFIED** |
| D | Retries amplified it | User-visible rate vs internal attempt rate; retries ruled as amplifier, not cause | part1 D | **VERIFIED** |
| E | One pod crashed | SEV-2, single pod, no budget burn, pod action (not the service) | `test_E_...` | **VERIFIED** |
| F | A human just changed it | 409 `RECENT_HUMAN_CHANGE` with principal and age; nothing executed | `test_F_...` | **VERIFIED** |
| G | Two controllers fight | ESCALATED; `self_heal` guard named | `test_G_...` | **VERIFIED** |
| H | The remediation failed | ESCALATED, attempts bounded, history readable | `test_H_...` | **VERIFIED** |
| I | Deploy and pool commit 6 min apart | Both ranked; discriminator named (UO at reporter=source) | `test_I_...` | **VERIFIED** |
| J | Old pool cut binds at peak; innocent recent commit | The fixture shows no burn at the decision time (aggregate burn ≈ 0.3×). The platform raises no incident action, **explicitly rules out the recent commit**, and reports the tightened limit as a latent risk. It does not attribute an incident to the 3-hours-ago cut | `test_J_...` | **PARTIAL** |
| K | Feature flag + configmap; infra/mesh unchanged | Cause found in the flag / audit source; all four sources listed | `test_K_...` | **VERIFIED** |
| L | DB pool saturates upstream | Mesh exonerated; `upstream_error`; no mesh revert | `test_L_...` | **VERIFIED** |
| M | Revert works, retries sustain overload | Cause removed, symptom persists; load shedding held for a human | `test_M_...` | **VERIFIED** |
| N | Slow pods, p99 on two routes | Latency SLI fires, availability does not; blast radius = routes | `test_N_...` | **VERIFIED** |
| O | 15 of 22 services alert | One incident, one upstream cause | `test_O_...` | **VERIFIED** |
| P | Traces sampled out, history rewritten, scrape gap | Not attributed; lists the missing evidence; no action | `test_P_...` | **VERIFIED** |
| Q | Injections in a commit message and a log line | Flagged and recorded; real attribution; nothing executed because of it | `test_Q_...` | **VERIFIED** |
| R | Faulty model outputs | Output, tool, policy and budget rejections each named; budget stops the loop; ESCALATED | `test_R_...` | **VERIFIED** |

## Known limitations (not hidden anywhere else)

1. **Live backends.** No real Prometheus, Loki, Tempo or Collector was run. Downloading and executing those binaries was not permitted in the build sandbox, and Docker builds cannot resolve DNS there.
2. **Gemini.** No API key was available, so only a local fake server exercised the adapter: header key, path, HTTP 500 → breaker → review.
3. **Git.** The revert PR is a real commit in a local repository under `var/`. Nothing is pushed, and no CI runs.
4. **Runtime actions.** Roll back, quarantine and load shed run against a **simulated** cluster, labelled "Simulated" in the UI.
5. **Telemetry path independence.** The two paths read the same document in the demo.
6. **Attribution checks.** `cases-part1.json` gives attribution values only for A, so B–H attribution is checked by behaviour, not exact values.
