"""R6 / R12: recovery is verified, not assumed. Cause removed and symptom resolved are recorded
separately, over a hold period, with the same SLI arithmetic as R1/R8."""
from __future__ import annotations

from typing import Optional


def verify(samples: list, objective: float, hold_samples: int, mechanism_signal: Optional[str],
           target_field: Optional[str], target_value: Optional[str]) -> dict:
    """samples: post-action observations in time order, each
       {"ts", "error_rate", "requests", "mechanism_count", "live_value", "reverted_by"}."""
    allowed = 1 - objective
    window = samples[-hold_samples:] if hold_samples else samples
    if not window:
        return {"result": "no_data", "cause_removed": None, "symptom_resolved": None,
                "reason": "no post-action observations yet; keep VERIFYING (a successful action is not a recovery)"}
    live_ok = None
    if target_field and target_value is not None:
        live_ok = all(str(s.get("live_value")) == str(target_value) for s in window if s.get("live_value") is not None)
    mech_zero = all((s.get("mechanism_count") or 0) == 0 for s in window) if mechanism_signal else None
    cause_removed = bool((live_ok if live_ok is not None else True) and (mech_zero if mech_zero is not None else True))
    burns = [(s["error_rate"] / allowed) if s.get("error_rate") is not None else None for s in window]
    symptom_resolved = all(b is not None and b < 1.0 for b in burns)
    reverted = [s for s in samples if s.get("reverted_by")]
    if reverted:
        result = "controller_reverted"
        reason = (f"{reverted[0]['reverted_by']} reverted the platform's change at {reverted[0]['ts']}; the error rate returned "
                  f"(flapping between {min(s['error_rate'] for s in samples):.2%} and {max(s['error_rate'] for s in samples):.2%})")
    elif cause_removed and symptom_resolved:
        result, reason = "verified", f"indicator back within objective for {len(window)} consecutive samples (hold period)"
    elif cause_removed and not symptom_resolved:
        result, reason = "cause_removed_symptom_persists", ("the attributed cause is gone but the user-visible error rate is still "
                                                           "above objective: a metastable state (e.g. a retry storm) sustains it")
    elif symptom_resolved and not cause_removed:
        result, reason = "symptom_resolved_cause_present", "errors stopped but the cause is still present: recovery not attributable"
    else:
        result, reason = "not_recovered", "neither the cause nor the symptom is gone"
    return {"result": result, "cause_removed": cause_removed, "symptom_resolved": symptom_resolved,
            "live_value_restored": live_ok, "mechanism_signal": mechanism_signal, "mechanism_zero": mech_zero,
            "hold_samples": len(window), "burns": burns, "samples": samples, "reason": reason,
            "objective": objective}
