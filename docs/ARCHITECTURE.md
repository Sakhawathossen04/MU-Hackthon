# Architecture

CHA-BAGAN OPS AI follows a **hexagonal architecture** (ports and adapters). The domain core in `backend/domain/` holds:

- SLO arithmetic
- exclusions
- attribution
- the safety chain
- guardrails
- the lifecycle state machine
- the audit model

The core imports no framework, database driver, HTTP client, LLM SDK, telemetry client, Git or Kubernetes library. `tests/unit/test_domain.py::test_domain_imports_no_frameworks_or_adapters` fails the build if it does.

Decisions are recorded as ADRs in [`adr/`](adr/).

## C4 level 1: system context

```mermaid
C4Context
  title CHA-BAGAN OPS AI - system context
  Person(responder, "On-call responder", "Replays/receives incidents, edits plans, executes allowed actions")
  Person(approver, "Approver / service owner", "Approves held actions, confirms or corrects attributions, closes incidents")
  Person(admin, "Platform admin", "SLO objectives, autonomy level, kill switch, failover drills")
  System(cb, "CHA-BAGAN OPS AI", "Measures, attributes, decides, acts (with approval), verifies and learns")
  System_Ext(mesh, "Kolapata Pay service mesh", "Istio/Envoy sidecars, services, GitOps-managed config")
  System_Ext(tel, "Telemetry backends", "Prometheus, Loki, Tempo behind an OpenTelemetry Collector (or replayed fixtures)")
  System_Ext(git, "Git repository + GitOps controller", "infra/mesh config; Argo CD / Flux self-heal")
  System_Ext(llm, "Gemini API", "Optional reasoning model; rules adapter when absent")
  Rel(responder, cb, "Uses", "HTTPS / browser")
  Rel(approver, cb, "Approves / closes", "HTTPS / browser")
  Rel(admin, cb, "Configures", "HTTPS / browser")
  Rel(mesh, tel, "Emits OTLP traces, logs, metrics")
  Rel(cb, tel, "Evidence queries", "PromQL / LogQL / TraceQL")
  Rel(cb, git, "Opens revert PRs (saga)", "git")
  Rel(git, mesh, "Syncs config")
  Rel(cb, llm, "Bounded tool-calling loop", "HTTPS, key in header")
```

## C4 level 2: containers

```mermaid
C4Container
  title CHA-BAGAN OPS AI - containers (R17 / 14A)
  Person(user, "Operator", "viewer / responder / approver / admin")
  System_Boundary(b, "CHA-BAGAN OPS AI") {
    Container(ui, "Web UI", "React 18 + Vite", "Incidents, evidence timeline, dependency graph, agent trajectory, approvals, platform health")
    Container(lb, "Load balancer", "nginx", "Round-robin over api-1/api-2; passive health; SSE passthrough")
    Container(api1, "API instance 1", "FastAPI / uvicorn", "IncidentCommand driving port; health + readiness; /metrics")
    Container(api2, "API instance 2", "FastAPI / uvicorn", "Identical, stateless")
    Container(worker, "Worker", "Python", "Claims outbox items with a lease; executes actions; verification; approval expiry; heartbeat")
    ContainerDb(db, "State store", "PostgreSQL 16 (SQLite single-host)", "Event store, incident projection, idempotency keys, outbox, kv")
    Container(gitrepo, "Local Git repository", "git", "Revert PR branches + commits (real), under var/")
    Container(otel, "OTel Collector", "otelcol-contrib", "otlp + prometheus receivers; memory_limiter, batch, resource, transform, tail_sampling")
  }
  System_Ext(backends, "Prometheus / Loki / Tempo", "One backend per signal")
  System_Ext(llm, "Gemini API", "Optional")
  Rel(user, ui, "Uses")
  Rel(ui, lb, "JSON + SSE")
  Rel(lb, api1, "HTTP")
  Rel(lb, api2, "HTTP")
  Rel(api1, db, "SQL (one transaction per command)")
  Rel(api2, db, "SQL")
  Rel(worker, db, "Claim / complete outbox, append events")
  Rel(worker, gitrepo, "Saga: branch, commit, open PR; compensate on failure")
  Rel(api1, backends, "Evidence queries (live adapter)")
  Rel(api1, otel, "Own spans (OTLP/HTTP)")
  Rel(otel, backends, "Export")
  Rel(api1, llm, "Reasoning (breaker, timeout)")
```

The diagrams use Mermaid C4 syntax, which GitHub renders.

The local equivalent of this topology is `scripts/start_stack.sh` (verified). The Docker equivalent is `deploy/docker-compose.yml`; its config validates, but the image build is blocked in the sandbox.

## Hexagon: ports and adapters

```mermaid
flowchart LR
  subgraph Driving
    API[FastAPI routes<br/>backend/api/main.py]
    UI[React UI] --> API
    W[Worker<br/>backend/app/worker.py]
  end
  subgraph Core["Domain core (backend/domain) - no frameworks"]
    direction TB
    SLO[slo.py / slo72.py<br/>SLI, exclusions, ladder, budget]
    ATT[attribution.py / evidence.py<br/>classify, rank, rule out]
    SAF[safety.py<br/>guard chain]
    GR[guardrails.py<br/>output/tool/policy/budget]
    AG[agent.py<br/>bounded loop]
    LC[lifecycle.py<br/>state machine]
    VER[verification.py<br/>cause vs symptom]
    LRN[learning.py<br/>calibration, corrections]
    P((ports.py))
  end
  subgraph Driven["Driven adapters (backend/adapters)"]
    FT[fixture telemetry]
    LT[live Prometheus/Loki/Tempo]
    FO[failover composite + breakers]
    RG[reasoning: gemini / rules / fault]
    GP[remediation: local Git PR saga]
    SC[remediation: simulated cluster]
    ST[store: SQLite / PostgreSQL<br/>events + outbox + idempotency]
    NT[notify: log]
  end
  API --> APP[IncidentService<br/>backend/app/service.py]
  W --> APP
  APP --> Core
  P -.-> FO --> FT & LT
  P -.-> RG
  P -.-> GP & SC
  P -.-> ST
  P -.-> NT
```

The required ports (Section 19) are declared in `backend/domain/ports.py`:

- `MetricsQuery`
- `LogQuery`
- `TraceQuery`
- `ChangeEventSource`
- `Remediation`
- `Reasoning`
- `Notification`
- `AuditStore`
- `Clock`
- `IncidentCommand` (the driving port)

| Port | Fixture / simulated adapter | Live adapter | Select by |
|---|---|---|---|
| Metrics, Logs, Traces, ChangeEvent | `adapters/fixture/telemetry.py` | `adapters/telemetry/live.py` (`LiveStackTelemetry`) | `CHABAGAN_TELEMETRY_PRIMARY` / `_SECONDARY` = `fixture` \| `live` |
| Reasoning | `rules.py`, `fault.py` | `gemini.py` | `config/agent.yaml reasoning.adapter`, or per replay |
| Remediation | `simulated.py` | `gitpr.py` (real local git) | Action type |
| AuditStore | SQLite | PostgreSQL | `DATABASE_URL` |
| Notification | `notify/log.py` | — | — |

## The eight-stage chain (Pipes and Filters)

```mermaid
flowchart LR
  M[measure<br/>SLI, exclusions, ladder] --> C[correlate<br/>queries, joins, gaps]
  C --> A[attribute<br/>mechanism, rank, rule out]
  A --> D[decide<br/>recovery ladder + safety chain]
  D --> X[act<br/>outbox -> worker -> saga]
  X --> V[verify<br/>cause removed / symptom resolved + hold]
  V --> CL[close<br/>human only]
  CL --> L[learn<br/>calibration, corrections, review]
```

Each stage writes a `stage_completed` event carrying a typed payload and its reason. Any stage can end the chain with a recorded reason. For example:

- `telemetry_unavailable` → read-only, ESCALATED
- `insufficient evidence` → NEEDS_REVIEW
- `self_heal` refusal → ESCALATED

The orchestration lives in `IncidentService._pipeline` (`backend/app/service.py`). Each stage runs inside a span (`stage.measure`, `stage.correlate_attribute`, `stage.decide_act`, `stage.act`, `stage.verify`).

## Lifecycle (State pattern)

```mermaid
stateDiagram-v2
  [*] --> DETECTED
  DETECTED --> ATTRIBUTING
  ATTRIBUTING --> ATTRIBUTED
  ATTRIBUTING --> NEEDS_REVIEW
  ATTRIBUTING --> ESCALATED
  ATTRIBUTED --> PLANNING
  ATTRIBUTED --> NEEDS_REVIEW
  NEEDS_REVIEW --> ATTRIBUTING
  PLANNING --> AWAITING_APPROVAL
  PLANNING --> EXECUTING
  AWAITING_APPROVAL --> EXECUTING
  AWAITING_APPROVAL --> PLANNING
  AWAITING_APPROVAL --> ESCALATED
  EXECUTING --> VERIFYING
  EXECUTING --> ESCALATED
  VERIFYING --> RESOLVED
  VERIFYING --> PLANNING
  VERIFYING --> ESCALATED
  RESOLVED --> ATTRIBUTING: reopen
```

`backend/domain/lifecycle.py` holds `TRANSITIONS`, the full table, which this diagram simplifies. `check_transition` rejects anything not in the table with `409 INVALID_TRANSITION`. `RESOLVED` is reachable only from `VERIFYING`, and a unit test asserts this.

## Required patterns: where they live

| Pattern | Required for | Where | Status |
|---|---|---|---|
| Pipes and Filters | Eight-stage chain | `app/service.py::_pipeline`, `stage_completed` events | Verified (tests read the stage events) |
| Strategy + Specification | Exclusions, budgeting method, ladder, autonomy | `domain/slo.py::build_rules`, `build_ladder`; `slo72.occurrences_vs_timeslices`; `config/*.yaml` | Verified ("removed N requests: rollout = canary") |
| Chain of Responsibility | Safety gate | `domain/safety.py`: HumanRecency → Emergency → TargetValue → SelfHeal → SyncWindow → Idempotency → BlastRadius → Autonomy → Budget → Approval | Verified. Each refusal names its guard |
| State | Lifecycle | `domain/lifecycle.py` | Verified |
| Command + Saga | Actions, Git remediation | `adapters/remediation/gitpr.py` (branch → commit → open_pr; `compensate` in reverse) | Verified with a real local git, including forced failure and compensation |
| Transactional Outbox | Action dispatch, notifications | `adapters/store/sql.py::append(..., outbox=...)` in one transaction; `claim` with a lease | Verified on SQLite and PostgreSQL |
| Event Sourcing + CQRS | History, audit, trajectories | Events in `events`; projection rebuilt per append; `/history`, `/dashboard` are projections | Verified (restart test) |
| Anti-Corruption Layer | Telemetry, model output | `adapters/fixture/loader.py`, `domain/evidence.normalise_attributes`, `domain/guardrails.validate_*` | Verified |
| Circuit Breaker, Retry Budget | Outbound adapters | `app/service.py::_BreakerRegistry` (LLM); `adapters/telemetry/live.py::_Breaker` per path; `app/resilience.py::RetryBudgetRegistry` sliding-window retry caps (`telemetry`, `reasoning`, `remediation`); worker retry limit and escalation | Verified (`test_retry_budget_window_and_exhaustion`, LLM 500 → breaker → review, telemetry failover) |
| Bulkhead | Outbound adapters | `app/resilience.py::BulkheadRegistry` dedicated `ThreadPoolExecutor` + bounded `Semaphore` per adapter pool (`telemetry`, `reasoning`, `remediation`), wired into `Container`, `IncidentService`, and `FailoverTelemetry`; exported via `/readyz`, `/dashboard`, `/metrics` | **Verified** (`test_bulkhead_concurrency_bound_and_rejection`, `test_dashboard_readyz_metrics_and_root_cache_headers`) |
| Observer / Domain Events | Stage completion, state changes, human decisions | `app/resilience.py::DomainEventBus` subscriber registry (`otel-log-subscriber`, `domain-metrics-subscriber`) invoked on every committed transaction in `service.py::_commit`, plus projection rebuild, outbox notifications, and SSE stream | Verified (`test_domain_event_bus_publishes_on_commit`) |

## Reliability (14A / 14C / R17)

- **Two API instances behind nginx.** Both are stateless. Idempotency keys, the outbox and the projection live in the shared store, so any instance can serve any request.
- **`/readyz` reports real dependency state:** store reachability, worker heartbeat age, and each telemetry path with its breaker. It returns 503 when the store is down, so nginx (`proxy_next_upstream`, `max_fails=1 fail_timeout=2s`) routes around that instance.
- **Fail closed.** When the store is unreachable, every write returns `503 STATE_STORE_UNAVAILABLE` and no action runs.
- **Read-only mode.** When both telemetry paths are down, the pipeline records `telemetry_unavailable`, plans nothing, escalates, and labels the result read-only.
- **Bounded amplification.** Each analysis has a query budget (`agent.budgets.max_queries_per_incident`, default 40). The count is shown on the attribution ("N telemetry queries for this analysis (budget 40)").
- **Rolling release.** `scripts/rolling_release.sh` replaces one instance at a time and waits until nginx serves the new `X-Version` from it. Two runs recorded 0 failed probes.

## Agent and guardrails (R15 / R16)

The agent (`domain/agent.py::run_agent`) is a bounded observe → plan → act → reflect loop. It works only through typed tools:

- `query_metrics`
- `query_logs`
- `get_trace`
- `list_changes`
- `propose_attribution`
- `propose_plan`
- `finish`

Every step is recorded in the trajectory: input digest, reasoning summary, tool, arguments, result, guardrail decisions, duration and tokens.

Guardrails are enforced in code outside the model (ADR-0003), in four layers:

| Layer | What it enforces |
|---|---|
| Output | Strict JSON schema; invented evidence IDs rejected; probability claims stripped |
| Tool | Allowlist and argument schema |
| Policy | Kill switch; the model cannot raise autonomy; write tools require level |
| Budget | Steps, tokens, wall time, identical-plan repetition |

Untrusted text (logs, commit messages, span attributes) is scanned for instructions and flagged as `injection_flagged`; it is never followed. The model never writes incident state: the state machine changes only through tool results and human decisions.

## Observability of the platform itself (R13)

- **`/metrics`.** Prometheus text: SLO gauges, budget, outbox depth and age, worker heartbeat age, HTTP request counts and durations by route, bulkhead pool active/rejected counts (`chabagan_bulkhead_*`), retry budget window consumption (`chabagan_retry_budget_used`), kill switch, controller reverts.
- **Spans & Logs.** One span per stage, tool call and model call (`/observability/spans`) plus structured domain/stage logs (`Tracer.log()`, `/observability/logs`). Both export over OTLP/HTTP JSON (`/v1/traces` and `/v1/logs`) when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (verified against an in-process test HTTP server; no external Collector run in sandbox).
- **Own SLO.** `own_slo()` reports per-instance non-5xx availability alongside request latency percentiles (`p50`, `p95`, `p99`) on `/dashboard`.
- **Alerts.** `/alerts` evaluates SLOBurnPage, WorkerStalled, ControllerRevertedPlatformAction and DeadMansSwitch, and keeps a firing/clearing log. The same rules exist as Prometheus rules in `deploy/alerts.yml` (not verified).
