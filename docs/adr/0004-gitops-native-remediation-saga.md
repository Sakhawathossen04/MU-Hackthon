# ADR-0004: Remediate through Git as a Saga so the platform never fights the GitOps controller

- **Status:** Accepted
- **Date:** 2026-12-03
- **Owner:** Member 3 (Backend)

## Context

`infra/mesh` is owned by a self-healing GitOps controller. Scenario G and the GitOps variants show what happens to an out-of-band `kubectl` fix:

- **Argo CD** reverts it within about 30 s.
- **Flux** reverts it within up to 10 minutes. The error rate looks fixed and then silently regresses.
- **Deny sync windows** stop even a merged revert from syncing.

Verification must therefore detect a controller revert rather than declare victory.

## Decision

1. **Config fixes are Git changes.** A configuration fix is never applied to the cluster directly. `open_revert_pr` (`adapters/remediation/gitpr.py`) is a saga in a real local Git repository: create branch → commit a field-level change → open PR.
   - The diff is a **field-level change**, not a whole-file revert, so a conflicting later edit to the same file is preserved (revert-conflict variant).
   - On failure at any step, compensations run in reverse: discard the working-tree edits, return to `main`, delete the branch (with any commit on it). Nothing is left behind (tested with `CHABAGAN_GIT_FAIL_AT=commit`).
2. **The safety chain knows the controller** (`domain/safety.py`, Chain of Responsibility, `config/safety.yaml`):

   | Guard | Behaviour |
   |---|---|
   | `SelfHealGuard` | Refuses an out-of-band change on a path a controller self-heals, and says which controller and how fast it reverts. For Flux, it predicts the silent regression time |
   | `SyncWindowGuard` | Recognises an active deny window and holds the action, saying when the revert would sync |
   | `HumanRecencyGuard`, `EmergencyGuard` | A recent human change, or an emergency tied to a change record, requires a named approver (scenario F) |
   | `AutonomyGuard` | Every Git remediation runs at L1, so a human confirms it |

3. **Verification compares samples** after the action (`domain/verification.py`). If the live value returns to the bad value, or the mechanism counter comes back with `reverted_by`, the result is `controller_reverted`: the incident escalates and the `ControllerRevertedPlatformAction` alert fires.
4. **Bounded attempts.** Remediation attempts are bounded (`agent.budgets.max_remediation_attempts`), so a fight cannot become a loop (scenario H).

## Consequences

- G escalates with the `self_heal` guard named (tested).
- The Flux variant escalates with the predicted regression (tested).
- The sync-window variant holds the action (tested).
- The PR is real and inspectable (`/prs` shows the diff and the saga steps), but it is local: nothing is pushed to a remote, and CI is not run. That step of R11 (human approval plus CI, then sync confirmed) is **partial**. Sync is confirmed only through the simulated cluster.
