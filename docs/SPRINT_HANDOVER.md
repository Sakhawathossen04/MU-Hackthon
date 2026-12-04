# Sprint handover

For whoever picks this up next, whether a team member or a later session. Read this first, then [REQUIREMENT_MATRIX.md](REQUIREMENT_MATRIX.md).

## State of the tree

- The code, tests and docs are complete for everything marked VERIFIED.
- **Nothing has been committed or pushed.** The team uploads this tree to `therash08/Bangla-ShieldAI`.
  - Commit by owner, as in [TASK_BOARD.md](TASK_BOARD.md).
  - Record the first commit SHA in `TEST_EVIDENCE.md §1`.
- Runtime state lives in `var/` (git-ignored): the SQLite DB, the PostgreSQL cluster, the local GitOps repository for revert PRs, logs and pids. `var/` is safe to delete; it is recreated on start.
- `.env` is git-ignored; copy it from `.env.example`. **Never commit keys.** The GitHub token pasted in an earlier session must be revoked and never used.

## How to run (5 minutes)

```bash
python -m pip install -r requirements.txt
```

```bash
(cd frontend && npm ci && npm run build)
```

```bash
python -m pytest
```

```bash
bash scripts/setup_postgres.sh
```

```bash
export DATABASE_URL=postgresql://chabagan@127.0.0.1:55432/chabagan
```

```bash
bash scripts/start_stack.sh
```

Then open http://127.0.0.1:8080 and follow the demo script in the README.

When the integration tests run against PostgreSQL, use a database the live stack is **not** using, because the tests reset it.

## Where things are

| Need | Look at |
|---|---|
| The eight-stage pipeline | `backend/app/service.py::_pipeline` |
| Why something was attributed | `backend/domain/attribution.py::rank_candidates`, `attribute` |
| Why an action was refused | `backend/domain/safety.py` (one class per guard) and `config/safety.yaml` |
| Agent loop and guardrails | `backend/domain/agent.py`, `backend/domain/guardrails.py`, `config/agent.yaml` |
| 72 h evaluation | `backend/domain/slo72.py`, `backend/app/slo_service.py::_counter_slo` |
| Store, outbox, idempotency | `backend/adapters/store/sql.py`, `backend/app/worker.py` |
| Git saga | `backend/adapters/remediation/gitpr.py` |
| Telemetry adapters and failover | `backend/adapters/fixture/telemetry.py`, `backend/adapters/telemetry/live.py`, `backend/app/container.py` |
| UI | `frontend/src/components/*.jsx`, `frontend/src/styles.css` |

## Decisions already made (do not re-litigate)

- **Corrected reading.** The platform uses the Section 17 corrected reading (`fixtures/corrected/`). Part I files still replay.
- **Missing history.** The default is `assume_clean`, which is stated in every output. Switch it in Settings or with `PUT /slo {"missing_history": "assume_sustained"}`.
- **Git remediation** always runs at L1: a human confirms it.
- **No invented confidence numbers.** Calibration shows n/a until humans review attributions.

## Next tasks

| # | Task | Owner | Done when |
|---|---|---|---|
| 1 | `docker compose -f deploy/docker-compose.yml up --build` on a laptop with ~8 GB RAM. Then `otelcol-contrib validate --config deploy/otel-collector.yaml` | M1 | All services healthy; the Collector config is valid. Fix any exporter or processor option the validator rejects (the config was not validated in the sandbox) |
| 2 | `python tools/replay_otlp.py I --shift-to-now`. Then convert counters with `tools/counters_to_openmetrics.py I`, backfill Prometheus with promtool, and replay I with `CHABAGAN_TELEMETRY_PRIMARY=live` | M1, M4 | Same attribution as the fixture path; queries visible in the Prometheus / Loki / Tempo UIs |
| 3 | R7 faults: `replay_otlp.py --split`, a broken traceparent, dropped exemplars, `docker compose stop otel-collector` for 90 s | M1 | Each shows as a labelled gap or degraded mode; no double count |
| 4 | Gemini: put `GEMINI_API_KEY` in `.env`; replay A, Q and R with `reasoning: gemini` | M4 | Trajectory shows model steps and tokens; guardrails still hold |
| 5 | R11: push the saga's branch to a sandbox remote with CI; record the sync from the controller | M3 | PR with CI status; `sync_confirmed` from a real controller |
| 6 | 14A rollback through the R5 path (revert PR on the platform's own deployment manifest) | M3 | Same code path as R5 |
| 7 | J: use the 72 h series to find the peak at which the old limit binds | M4 | J attributed to the old cut; recent commit ruled out |
| 8 | 14B latency: measure `/incidents` p50/p95/p99 at a stated concurrency and duration | M1 | Table in TEST_EVIDENCE with the method |
| 9 | Rehearse the 3-minute demo; prepare Q&A on the ADRs | All | Under 3 minutes |

## Open questions for the team

- Confirm with the organisers that AI assistants are allowed (see the note in the team's CLAUDE.md).
- Decide `missing_history` for the demo. `assume_clean` gives A a 1 h burn of 11.8×, so no tier fires. `assume_sustained` pages (SEV-1 either way, from the 5 m window and the policy).
