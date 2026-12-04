# ADR-0001: Hexagonal core with event sourcing and CQRS projections

- **Status:** Accepted
- **Date:** 2026-12-03
- **Owner:** Member 1 (Lead)

## Context

Section 19 requires a domain core that imports no framework, driver, HTTP client, LLM SDK, telemetry, Git or Kubernetes library. It also requires:

- each port to have a fixture adapter and a live adapter, swappable by configuration only;
- history, audit and agent trajectories rebuildable from an event stream.

Judges regenerate fixtures with a different seed and renamed IDs, so no scenario knowledge may live in the code.

## Decision

- **Domain core.** `backend/domain/` is pure Python: dataclasses, functions and `Protocol` ports in `ports.py`.
- **Driving side.** `backend/app/service.py` (`IncidentService`) implements the `IncidentCommand` driving port. It is the only place where adapters and the core meet.
- **Wiring.** `backend/app/container.py` picks adapters from configuration and environment.
- **Event-sourced state.** Every command appends events to an event store with an expected version (optimistic concurrency, which yields `409 CONCURRENT_MODIFICATION`).
- **Projections.** The incident projection is written in the same transaction. Read models are projections of the event stream: `/incidents`, `/dashboard`, `/history`, `/calibration`.
- **Architecture test.** `tests/unit/test_domain.py` parses every core module and fails on any import of frameworks, adapters, `backend.app` or `backend.api`.
- **No scenario IDs in code.** A second test fails if scenario IDs or SHAs appear in `backend/`.

## Consequences

- **Gains:**
  - Adapters (fixture/live telemetry, gemini/rules/fault reasoning, SQLite/PostgreSQL) swap without touching the core.
  - State survives restarts, and a restarted process on the same database sees identical versions (tested).
  - The trajectory and the history are the same stream, so a step-by-step replay is a read.
- **Costs:**
  - Every write rebuilds the projection.
  - Large histories cost more to load. This is acceptable at hackathon scale; snapshots would be the next step.
