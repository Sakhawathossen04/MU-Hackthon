# ADR-0005: Two telemetry paths with breakers, read-only mode, and fail-closed writes

- **Status:** Accepted
- **Date:** 2026-12-03
- **Owner:** Member 1 (Lead)

## Context

14C requires three things:

- telemetry queried through at least two independent paths, with automatic failover;
- a labelled read-only mode when both fail;
- remediation refused unless the state store and audit trail are reachable.

14A requires a readiness signal that reflects dependency state.

## Decision

- **Failover composite.** `FailoverTelemetry` (`adapters/telemetry/live.py`) wraps an ordered list of paths: primary, then secondary.
  - Each path has its own circuit breaker (threshold 3, reset 30 s).
  - Each call tries the first healthy path and falls through on error.
  - `health()` reports every path and which one is serving.
- **Path selection by configuration.**
  - The default on both paths is the fixture adapter.
  - `CHABAGAN_TELEMETRY_PRIMARY=live` selects `LiveStackTelemetry` (Prometheus, Loki and Tempo over HTTP) for that path.
  - An unreachable live primary fails over to the secondary (tested).
- **Both paths down.**
  - The pipeline records `telemetry_unavailable`.
  - It completes `measure` as read-only, plans nothing, escalates, and `/readyz` shows `mode: read_only`.
  - `PUT /admin/telemetry` is an audited, admin-only drill that marks paths down (`SwitchablePath`).
- **Store unreachable.**
  - Every command fails with `503 STATE_STORE_UNAVAILABLE` before any side effect.
  - `/readyz` returns 503, so the load balancer drains the instance.
  - The worker cannot claim work, so nothing executes unrecorded.

## Consequences

- The failover is visible and recorded, not just two arrows (tested at service and HTTP level, and drilled from the UI).
- In the demo both paths read the same observation document, so the "independence" of the two paths is simulated. A real deployment points them at two backend stacks.
- The live adapters are contract-tested against a fake HTTP server only. They have not been run against real Prometheus, Loki or Tempo in this environment.
