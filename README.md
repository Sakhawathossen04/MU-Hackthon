# CHA-BAGAN OPS AI.....

**An agentic incident commander for the Kolapata Pay service mesh.**
BanglaShield AI (Team 08), AI Builders Hackathon 2026 finale.
....
CHA-BAGAN OPS AI replays mesh telemetry (requests, metrics, logs, traces, change events) and runs it through an eight-stage chain:

> measure → correlate → attribute → decide → act → verify → close → learn

Each stage records its reason and its evidence. A bounded AI agent proposes; code-enforced guardrails, a safety chain and a named human decide. Every action is idempotent, goes through a transactional outbox, and is verified before an incident can close.

| | |
|---|---|
| Status of every requirement | [`docs/REQUIREMENT_MATRIX.md`](docs/REQUIREMENT_MATRIX.md) (honest labels: VERIFIED / IMPLEMENTED BUT NOT VERIFIED / PARTIAL / MISSING / BLOCKED) |
| Architecture, C4, patterns | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`docs/adr/`](docs/adr/) |
| Test evidence (environment, steps, expected vs observed) | [`docs/TEST_EVIDENCE.md`](docs/TEST_EVIDENCE.md) |
| Sprint status, plan, handover, task board | [`docs/SPRINT_STATUS.md`](docs/SPRINT_STATUS.md), [`docs/IMPLEMENTATION_PLAN.md`](docs/IMPLEMENTATION_PLAN.md), [`docs/SPRINT_HANDOVER.md`](docs/SPRINT_HANDOVER.md), [`docs/TASK_BOARD.md`](docs/TASK_BOARD.md) |
| Live Demo Script & Judge Q&A | [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md) |
| Screenshots | [`docs/screenshots/`](docs/screenshots/) |
| Observation document format | [`docs/FIXTURE_FORMAT.md`](docs/FIXTURE_FORMAT.md) |
| HTTP API | [`docs/API.md`](docs/API.md) |

![Incident overview: blast radius with the cause flagged, user impact, burn-rate ladder and attribution](docs/screenshots/incident-overview.png)

---

## Quick start (single host, SQLite)

Requirements: Python 3.11+, Node 18+ (only to build the UI), and git (used by the revert-PR saga).

```bash
python -m pip install -r requirements.txt
```

```bash
(cd frontend && npm ci && npm run build)
```

```bash
uvicorn backend.api.main:app --port 8080
```

In a second terminal, start the worker. It executes approved actions from the outbox.

```bash
python -m backend.app.worker
```

Open http://127.0.0.1:8080. Choose **Replay** and pick `corrected/scenario-A.compact.json`. Then follow the [demo script](#demo-script-3-minutes).

## Full local stack (R17: PostgreSQL, two API instances, nginx, worker)

```bash
bash scripts/setup_postgres.sh
```

The script initialises a UTF-8 cluster under `var/pg` on port 55432 and prints the `DATABASE_URL` to export.

```bash
export DATABASE_URL=postgresql://chabagan@127.0.0.1:55432/chabagan
```

```bash
bash scripts/start_stack.sh
```

This starts api-1 (:8001), api-2 (:8002), worker-1, and nginx on :8080. Pids go to `var/run/` and logs to `var/log/`.

```bash
bash scripts/seed.sh
```

```bash
bash scripts/rolling_release.sh 1.0.1
```

`rolling_release.sh` replaces one instance at a time while a probe loop counts failed requests.

```bash
bash scripts/stop_stack.sh
```

Docker (same topology plus the R7 telemetry pipeline) is described in `deploy/docker-compose.yml`:

```bash
docker compose -f deploy/docker-compose.yml up --build
```

> The Docker image build could not be run in the build sandbox (no DNS for apt inside the build), so it is **BLOCKED** there. `docker compose config` passes. See the matrix.

## Tests

```bash
python -m pytest
```

```bash
ruff check .
```

The integration suite can also run against PostgreSQL:

```bash
CHABAGAN_TEST_DATABASE_URL=postgresql://chabagan@127.0.0.1:55432/chabagan python -m pytest tests/integration
```

Fixture sanity checks:

```bash
python tools/check_fixtures.py
```

```bash
python tests/check_cases.py
```

Last recorded run (2026-12-04): **94 passed, 7 skipped** on SQLite, and **36 passed** for integration on PostgreSQL 16. Ruff is clean. The 7 skips are Part I cases whose `cases-part1.json` entry has no attribution values to compare against; only A has them. Details are in [`docs/TEST_EVIDENCE.md`](docs/TEST_EVIDENCE.md).

## Configuration

Every objective, window, exclusion, threshold, budget and autonomy level lives in `config/*.yaml`. None of it is in code.

| File | What it holds |
|---|---|
| `config/slo.yaml` | Objective, window, budgeting method, R1 exclusions, four-tier burn-rate ladder, missing-history policy, counter SLI, latency and merchant SLIs |
| `config/mechanisms.yaml` | Failure mechanisms, their distinguishing signals, and field families |
| `config/safety.yaml` | Safety chain: human-recency window, emergency pattern, self-heal owners, sync windows, blast-radius scopes |
| `config/agent.yaml` | Reasoning adapter, breaker, autonomy levels, budgets (steps, tokens, queries, remediation attempts), approval timeout |

Environment variables are listed in [`.env.example`](.env.example). Copy it to `.env`, which is git-ignored, and never commit real values. **Secrets are read only from the environment.** `GEMINI_API_KEY` is optional. Without it, the deterministic rules adapter runs and the UI says the AI is unavailable.

### Swap an adapter by configuration only (Section 19)

| Port | Adapters | Select with |
|---|---|---|
| Reasoning | `gemini`, `rules`, `fault` (replays `fixtures/agentic/llm-faults.json`) | `config/agent.yaml: reasoning.adapter`, or `"reasoning"` per replay |
| Metrics / Logs / Traces | fixture (default) or live Prometheus / Loki / Tempo | `CHABAGAN_TELEMETRY_PRIMARY=live` plus `PROMETHEUS_URL`, `LOKI_URL`, `TEMPO_URL` |
| Remediation | simulated cluster, local Git pull-request saga | Both run: config changes go through the Git saga, runtime actions through the simulated cluster |
| AuditStore | SQLite or PostgreSQL | `DATABASE_URL` |

## Roles

The caller identity comes from headers: `X-Actor: <name>` and `X-Role: viewer | responder | approver | admin`. The UI sets them from **Settings → Identity**.

| Role | Can |
|---|---|
| viewer | Read everything |
| responder | Replay, attribute, edit plans, execute actions the safety chain allows, verify, close, reopen, take over |
| approver | Everything a responder can, plus approve held actions |
| admin | Everything, plus change the SLO, autonomy and kill switch, run the telemetry failover drill, reset |

Permissions are defined in `backend/app/service.py` (`ROLES`). Any other role is rejected with 403. The agent works only through typed tools and has no approval permission.

## Honesty labels

- The UI and API label every result as **Real** or **Simulated**:
  - The Git revert PR is a **real commit** in a local repository under `var/`. It is not pushed anywhere.
  - Runtime actions (roll back, quarantine, load shed) run against a **simulated cluster**.
  - Telemetry is **replayed fixture data** unless the live adapters are selected.
- No confidence percentages are invented. Probability claims in model output are stripped by a guardrail.
- Every claim in an attribution links to evidence IDs (metric series, log lines, spans, change events) and to the query that produced them.

## Demo script (3 minutes)

Full presenter notes + 2-minute judge Q&A live in [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md). Key interactive endpoints and UI controls:

1. **Bilingual FinTech UI (`EN | বাংলা`) & Replay A.** Switch between English and Bangla in the sidebar footer (Kolapata Pay BDT payment rails, timestamps in `BST, UTC+6`). On **Incidents**, choose **New investigation** and pick `corrected/scenario-A.compact.json`. The incident opens at SEV-1, `AWAITING_APPROVAL`.
2. **Overview.** Burn rate and windows, exclusions ("removed N requests: rollout = canary"), and the blast-radius dependency graph with the `CAUSE` flag on `ledger-service`.
3. **Evidence.** The timeline, the distinguishing metric (`pending_overflow` vs `cx_overflow`), the ruled-out older revision, and every query that was run.
4. **Agent.** The trajectory step by step: tool, arguments, result, guardrail decisions, tokens.
5. **Plan.** The safety chain explains why the platform did not revert on its own (recent human change, blast radius, Git remediation at L1). Switch the role to approver and **Approve**.
6. **Verify.** The worker opens the revert PR. The real diff is shown. Verification separates *cause removed* from *symptom resolved* over a hold period. **Close.**
7. **History and review.** The event-sourced history and the generated post-incident review (`BST, UTC+6`, Copy/Download PIR).
8. **Platform & AI Log Classifier.** Budget, worker and queue, alert rules, calibration, cross-service alert coalescing (`POST /alerts/ingest`), and the interactive **AI Log Classifier** (`POST /ai/classify-log`) testing Gemini + deterministic cross-check and `<untrusted>` prompt-injection isolation.
9. **Settings.** Kill switch, telemetry failover drill (`primary` / `secondary` down -> read-only mode), and 1-click **Demo data reset** (`POST /admin/reset`, admin only).

## Known limitations

- **Serverless SQLite on Vercel:** When deployed to serverless environments without `DATABASE_URL` configured, SQLite state is stored under `/tmp` per warm instance; configure PostgreSQL (`DATABASE_URL`) for durable shared persistence across instances.
- **GitOps PR push & CI gate:** Local remediation creates real commits in a local GitOps repository under `var/`, without pushing to a remote GitHub/GitLab CI pipeline (`R11`/`R12` in [`docs/REQUIREMENT_MATRIX.md`](docs/REQUIREMENT_MATRIX.md)).
- **Live Gemini key:** Without `GEMINI_API_KEY` in the server environment, `/ai/classify-log` and agent reasoning automatically use the deterministic rules adapter (`rules_classifier`) and contract-tested fallback path.

## Repository layout

```
backend/
  domain/        framework-free core: SLO maths, attribution, safety chain, guardrails, lifecycle, ports
  app/           application services: IncidentService (driving port), investigation, worker, observability
  adapters/      fixture/live telemetry, reasoning (gemini/rules/fault), remediation (git saga/simulated),
                 store (SQLite/PostgreSQL, outbox), notify
  api/main.py    FastAPI: HTTP contract, SSE stream, metrics, health/readiness; serves the built UI
frontend/        React 18 + Vite UI (iOS-inspired; light/dark; keyboard accessible)
config/          all thresholds and policy (YAML)
fixtures/        Part I (A-H), corrected readings, Part II (I-Q + variants), agentic faults (R)
tests/           unit, integration (HTTP, workflows, live-adapter contracts), acceptance (A-R, variants, R8/R14)
deploy/          nginx (local + docker), Dockerfile, docker-compose, OTel Collector, Prometheus/Tempo/alerts
scripts/         setup_postgres, start/stop stack, rolling_release, seed; drills/ (kill instance, worker/store outage, alert)
tools/           fixture generator/checker, OTLP replay, counters -> OpenMetrics
docs/            sprint docs, requirement matrix, architecture + C4, ADRs, test evidence, API, fixture format
```

## Security

- Keys come only from the environment (`GEMINI_API_KEY`). They are sent in the `x-goog-api-key` header, never in a URL, and never logged.
- `.env`, `var/` and build output are git-ignored.
- Logs, commit messages, span attributes and model output are treated as **untrusted data**. Instructions found in them are flagged (`injection_flagged`) and never followed.
- Fixture names are resolved inside `fixtures/` only, so path traversal is rejected.
- Scenario IDs, record IDs, commit SHAs and expected answers are **never hard-coded** in `backend/`; an architecture test enforces this. Expected values appear only in `tests/acceptance/`.
