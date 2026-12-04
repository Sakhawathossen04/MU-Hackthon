# ADR-0002: Transactional outbox, separate worker, shared store for two API instances

- **Status:** Accepted
- **Date:** 2026-12-03
- **Owner:** Member 1 (Lead), Member 3 (Backend)

## Context

14A and R17 require the following:

- at least two API instances behind a local load balancer;
- analysis and remediation outside the request handler;
- no lost or duplicated decision when a worker or instance dies;
- idempotency that works whichever instance receives the request.

## Decision

- **One transaction per command.** An approved action is written as three things in the same transaction: an `action_queued` event, the projection, and an outbox row (`adapters/store/sql.py::append(..., outbox=[...])`). Either all three exist or none do.
- **Separate worker.** A separate process (`backend/app/worker.py`):
  - claims outbox rows with a lease (`claim(worker, lease_seconds=60)`);
  - executes them through the Remediation port;
  - marks them done.
- **Lease expiry.** A crashed worker's lease expires and the item is claimed again. The remediation adapters are idempotent per key, so the side effect is applied once.
- **Idempotency keys** are stored in the shared database:
  - A repeat request with the same key returns `200` with the original result and `"replayed": true`.
  - Concurrent duplicates race on the version check, and exactly one wins (tested with 6 threads).
- **Worker duties beyond the outbox.** The worker writes a heartbeat (read by `/readyz` and the `WorkerStalled` alert). It also expires approvals: a timeout escalates and never auto-approves.
- **Stores.**
  - PostgreSQL is the shared store for multi-instance runs.
  - SQLite is for single-host development and tests.
  - The PostgreSQL adapter refuses a non-UTF8 server encoding.
- **Load balancer.** nginx balances `api-1:8001` and `api-2:8002` with `proxy_next_upstream error timeout http_502 http_503 http_504` and `max_fails=1 fail_timeout=2s`. A stopping instance's `/readyz` turns 503 and traffic moves away.

## Consequences

- Rolling release with 0 failed probes in two recorded runs (56 and 49 probes). See TEST_EVIDENCE.
- Store down means writes fail closed with 503, and nothing runs that is not recorded.
- The outbox is at-least-once, so every outbox handler must be idempotent. The Git saga and the simulated cluster key their effects on the idempotency key.
