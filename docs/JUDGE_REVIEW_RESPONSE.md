# CHA-BAGAN OPS AI · judge note (self-audit against two independent reviews)

**Date** 2026-12-04 · **Team** BanglaShield AI, Team 08
**Baseline reviewed** [`c2f1a4c`](https://github.com/therash08/CHA-BAGAN-OPS-AI/commit/c2f1a4c) on `main`
**This note's author** an engineering session working directly in the project's own checkout, not
a judge on the organizer's panel — "judge" here means: verify every claim against the real code,
accept nothing on a review's word alone, and label every result the way this project always has
(VERIFIED / PARTIAL / IMPLEMENTED BUT NOT VERIFIED / MISSING / BLOCKED).

Two independent review documents were supplied. Both were read in full and checked line by line
against the actual repository — not summarized back uncritically. This note is the result.

## Verdict

The platform is a genuine, working incident-command demo: a React console, a real event-sourced
incident lifecycle, evidence-backed attribution, a bounded agent with guardrails, a real (local)
Git remediation saga, two API instances behind nginx with a separate worker on PostgreSQL, and
102 passing tests plus recorded live drills. That was already true at `c2f1a4c`.

Both reviews found four real, demonstrable defects underneath that demo. All four were reproduced
in this tree, fixed, and covered by a new regression test. They are described below with the exact
commits. A fifth category — genuine architectural gaps that need infrastructure this build sandbox
does not have (a real Git host with CI, a live Prometheus/Loki/Tempo/Collector stack, a real identity
provider) — remains open, exactly as both reviews said, and is listed honestly rather than faked.

## What was actually broken, and what was done about it

### 1. The error-budget ledger double-charged a repeated replay (R1/R8) — P0

**The bug.** The ledger was a flat `{incident_id: consumed}` dict. `consumed_before` for a new
incident was `sum(every other incident's charge)`. Replaying the identical recording — the same
5-minute window, the same counts — under a new incident ID was indistinguishable from genuinely new
traffic: it stacked a second permanent charge on top of the first, forever, with no expiry and no
way to tell "this is the same window again" from "this is new data." Observation identity made it
worse: the dedup key hashed `label + len(json.dumps(document))`, so two different recordings of the
same byte length could alias onto the same observation ID.

**The fix** (`9f11c02`). The ledger is now keyed by `(service, window)`, not by incident:
`merge_ledger()` in `backend/app/slo_service.py` removes any existing entry whose window overlaps
the new one before adding the new charge, so a repeat or overlap *replaces* its charge instead of
stacking a second one; entries older than the budgeting window (30 days) expire; two genuinely
distinct, non-overlapping windows each keep their own entry. The read-modify-write is now one
atomic transaction (`SqlStore.kv_update`, `SELECT ... FOR UPDATE` on PostgreSQL), so two API
instances charging the same service concurrently can't lose one of their updates. Observation ID
now hashes the actual document content, not its length.

**Proof.** `test_duplicate_replay_does_not_double_charge_the_budget` and
`test_two_distinct_equally_sized_recordings_each_keep_their_history` in
`tests/integration/test_workflows.py`.

### 2. The dashboard paged on the wrong burn window (R13/14B) — P0

**The bug.** The domain's `evaluate_ladder()` correctly checks *both* windows of each tier (e.g.
1h long / 5m short at 14.4x) — that is the whole point of multi-window burn-rate alerting. But
`/alerts`' `SLOBurnPage` and the bundled Prometheus rule both compared the raw single 5-minute
window burn to 14.4 directly. Scenario A shows a 142x short-window burn and only an 11.83x
long-window burn under the project's own documented `assume_clean` policy — meaning no ladder tier
should fire — yet the dashboard paged anyway, contradicting the platform's own domain logic and an
existing test (`test_health_ready_metrics_alerts`) that had baked the wrong behavior in as the
expected result.

**The fix** (`ad54a35`, "fix(R13/14B)"). `platform_state()` now also computes
`any_tier_firing` from each open incident's *own stored ladder* (already evaluated at measure time
under the configured `missing_history` policy). `SLOBurnPage` fires on that. The raw single-window
value (`max_open_burn`) is kept, not deleted — it's exposed as a distinct "projected risk" signal,
both in the API and as a separate `SLOBurnProjectedRisk` (ticket-severity) Prometheus rule, so the
142x is still visible without causing a false page.

**Proof.** `test_health_ready_metrics_alerts` now asserts `SLOBurnPage` stays clear on A (with the
142x still visible via `/dashboard`); a new `test_slo_burn_page_fires_only_when_both_windows_breach`
confirms it *does* fire once both windows actually breach (toggling `missing_history` to
`assume_sustained`).

### 3. The worker dispatched on a stale decision and could strand its own audit trail (R5/14A) — P0

**The bug.** `run_action()` executed a queued action purely on the approval recorded when it was
queued — with no re-check of the safety chain or the kill switch immediately before dispatch. An
operator could approve an action, someone could flip the kill switch (or a new human change on the
target could arrive, which the `human_recency` guard exists specifically to catch), and the worker
would still execute minutes later on the stale decision. Separately, `idempotency_finish(key,
"done", ...)` was a transaction of its own, committed *before* the `action_executed`/`saga_step`
events and the verify-task enqueue in a second, separate transaction. A crash between the two left
the idempotency table saying "done" — so a retry would never re-run the real side effect, which is
correct — but with no `action_executed` event ever recorded and no verification task ever queued:
the incident would sit in `EXECUTING` forever, invisibly, with its audit trail silently incomplete.

**The fix** (`a47e28f`, "fix(R5/14A)"). `run_action()` re-runs `self._evaluate()` — the same safety chain used
at approval and at immediate HTTP execution — right before calling the remediation adapter. A
verdict other than `allow` refuses the dispatch (records `action_refused`, `stage: dispatch`)
instead of executing on a decision that may no longer hold; this also means a kill switch flipped
on after approval now stops a queued dispatch, not just new agent proposals. `SqlStore.append()`
gained an `idempotency_update` parameter so marking the key done/failed, writing the audit events,
and enqueuing verification are one transaction: a failure partway through rolls back all of it.

**Proof.** `test_kill_switch_stops_work_already_queued_before_dispatch` (approve → flip kill switch
→ worker tick → refused, not executed, nothing silently stuck) and
`test_dispatch_completion_is_all_or_nothing` (a forced failure mid-commit leaves the idempotency key
`queued`, not stranded `done`; a clean retry then applies the effect exactly once).

### 4. Evidence-path validity always read 100%, by construction (R14) — P1

**The bug.** `calibration()`'s `evidence_path_validity` metric was meant to check whether cited
evidence IDs actually resolve to real records. The code was
`valid += sum(1 for x in ids if x in set(a.get("resolvable_ids") or ids))` — when `resolvable_ids`
was absent, the comparison set defaulted to `ids` itself, so every cited ID trivially "resolved."
`resolvable_ids` was never set anywhere in the codebase. The metric was not approximately right; it
was unconditionally 1.0 for every incident, always, regardless of whether a citation was real.

**The fix** (`13fe9f1`, "fix(R14)"). `analyse()` in `backend/app/investigation.py` now records
`attribution["resolvable_ids"] = sorted(ev.ids())` — the real set of evidence (metrics, logs, spans,
changes) this investigation actually collected. `calibration()` checks each cited ID against that
real set, and — critically — contributes nothing to the cited/valid counts for an incident that has
no resolution index at all, instead of inflating the ratio.

**Proof.** `test_calibration_evidence_path_validity_checks_real_resolvability` in
`tests/unit/test_domain.py`: a fabricated citation now measurably lowers the ratio; an incident with
no index no longer counts toward it at all.

## What both reviews flagged that is still genuinely open

These are not disputed — both documents independently raised them, and checking the code confirms
they're real. None of them were faked or worked around; where the fix needs infrastructure this
sandbox does not have, that's stated plainly rather than papered over:

- **R11/R12 — real GitOps completion.** The Git saga opens a real local branch and commit with a
  real diff and real compensation on failure. What it does *not* have: CI, a named human merge, and
  a controller-confirmed sync of the exact resulting revision before recovery telemetry is trusted.
  The post-action verification samples are explicitly labelled `"Simulated post-action observations"`
  in the code and the API response — this was already honest, not a new finding — but it means R12's
  "independent recovery telemetry" claim is not yet backed by a real external system.
- **R9 — live correlation provenance.** `LiveStackTelemetry` has passing contract tests against a
  fake Prometheus/Loki/Tempo server and a working failover test, but request-ID/exemplar joins and
  an end-to-end investigation run through the *live* path (as opposed to the fixture path) are not
  demonstrated.
- **Approver identity.** The server trusts the `X-Role` header the browser sends; there is no
  server-verified identity. This is fine for a local demo with labelled roles and unsafe for any
  shared deployment — the fix is a real auth integration, out of scope for this sandbox.
- **Scenario O (alert storm).** One fixture file bundles everything and replays as one incident with
  one attributed cause — that part is real and tested. What is *not* demonstrated, and is not
  implemented: several independently submitted alert inputs being coalesced by the platform into one
  incident. There is no cross-incident grouping/correlation logic in `IncidentService` today.
- **Scenario J (delayed effect).** The shipped recording correctly rules out the recent, innocent
  commit and reports the tightened limit as a latent risk — but it does not contain a labelled
  recording where the old limit is shown actually binding at a measured 72-hour peak. That needs a
  new, separately generated fixture, not a code fix.
- **Out of this sandbox entirely, as before:** real Gemini (no API key), the Docker image build (no
  DNS inside `docker build` here), and a CI-verified push to a real remote (GitHub push from this
  session needs the team's own GitHub account linked — see below).

## On the second review document's "judge-hardening" branch

The second review ("Final judge re-review") describes a local candidate at commit `2637fa5` on a
branch `judge-hardening`, and lists several fixes beyond the four above (R9 request-ID/exemplar
joins, a hosted inline-worker/Vercel entry point, Loki structured metadata, a skip-link fix). That
branch and commit do not exist anywhere in this repository's history that this session can see —
`git ls-remote` against the real GitHub repository shows only `main` at `c2f1a4c`, and no local
clone here has ever held a commit `2637fa5`. The document's test counts (102 passed, 7 skipped) do
match this tree's real, current result, which suggests it saw genuine work at some point — but
its specific additional claims could not be independently verified against anything this session
has access to, so they are **not** represented as done anywhere in this tree. Only the four fixes
above, each with a real commit and a real test in this checkout, are claimed.

## Where this leaves the repository

- All 102 tests + 7 intentional skips pass; `ruff check .` is clean; nothing above changed any
  scenario's organizer-expected attribution value.
- The fixes are committed locally in this session's checkout, on top of `c2f1a4c`
  (`therash08/CHA-BAGAN-OPS-AI`, branch `main`). They are **not yet pushed**: this session's GitHub
  access is read-only until the team links its GitHub account to Claude (the earlier session already
  walked through this — same blocker, unchanged). The team can either link the account and ask this
  session to push, or pull/cherry-pick these commits from the session's working tree themselves.
- `docs/REQUIREMENT_MATRIX.md` has been updated to reflect all of the above, including correcting
  two rows (`SLOBurnPage`, scenario O) that were overclaiming before these reviews.
