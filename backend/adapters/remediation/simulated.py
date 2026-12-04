"""Remediation adapter: a simulated cluster (R5, R6, R11, R12).

No real cluster exists in this environment, so actions are applied to a simulated cluster
whose state is stored in the shared database (so both API instances and the worker see it).
The behaviour of what happens AFTER an action is derived from the incident's own evidence,
never from a scenario name:
  * a self-healing GitOps controller that owns the object reverts an out-of-band change within
    its revert time (the error rate flaps, with the controller's growing back-off);
  * a polling controller (interval) silently restores Git state at its next reconcile;
  * a deny sync window stops both, and delays a merged Git fix until the window ends;
  * if the attributed cause was already removed and the symptom persists (metastable retry
    storm), undoing the cause again changes nothing; shedding load for a hold period does;
  * a value the target-value guard knows to be broken never reaches this adapter.
Every sample produced here is labelled Simulated in the API and the UI.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.domain.model import digest, iso, parse_ts
from backend.domain.safety import GuardContext, _duration, active_deny_window, window_end


class SimulatedCluster:
    name = "simulated-cluster"

    def __init__(self, store, git=None, notify=None):
        self.store, self.git, self.notify = store, git, notify

    # ---------------------------------------------------------------- state
    def _key(self, incident_id: str) -> str:
        return f"sim:{incident_id}"

    def state(self, incident_id: str) -> dict:
        return self.store.kv_get(self._key(incident_id), {"applied": [], "live": {}})

    def _save(self, incident_id: str, st: dict) -> None:
        self.store.kv_set(self._key(incident_id), st)

    # ---------------------------------------------------------------- Remediation port
    def execute(self, action: dict, idempotency_key: str, incident: dict, dry_run: bool = False) -> dict:
        t = action["type"]
        diff = [{"field": c.get("field"), "from": c.get("from"), "to": c.get("to")} for c in (action.get("changes") or [])] or \
            ([{"field": action.get("field"), "to": action.get("to_value")}] if action.get("field") else [])
        if dry_run:
            return {"ok": True, "dry_run": True, "type": t, "target": action["target"], "diff": diff,
                    "would": _describe(action), "label": "Simulated"}
        inc_id = incident["id"]
        st = self.state(inc_id)
        now = datetime.now(timezone.utc)
        rec = {"action_id": action["action_id"], "type": t, "target": action["target"], "mode": action.get("mode"),
               "at": iso(now), "idempotency_key": idempotency_key, "diff": diff}
        if t == "open_revert_pr":
            if self.git is None:
                raise RuntimeError("git adapter not configured")
            pr = self.git.open_revert_pr(action, incident, idempotency_key)
            rec["pr"] = pr
            result = {"ok": True, "type": t, "pr": pr, "label": "Real (local Git repository)",
                      "summary": f"opened {pr['id']} on branch {pr['branch']}: {pr['title']}"}
        elif t == "escalate":
            if self.notify:
                self.notify.notify("escalation", {"incident": inc_id, "target": action["target"], "rationale": action.get("rationale")})
            result = {"ok": True, "type": t, "summary": f"escalated to the owner of {action['target']} with the evidence bundle"}
        else:
            for c in diff:
                if c.get("field"):
                    st["live"][f"{action['target']}#{c['field']}"] = c.get("to")
            result = {"ok": True, "type": t, "summary": _describe(action), "label": "Simulated"}
        st["applied"].append(rec)
        self._save(inc_id, st)
        result["record"] = rec
        return result

    def compensate(self, action: dict, step: str, incident: dict) -> dict:
        if action["type"] == "open_revert_pr" and self.git:
            return self.git.compensate(action, step)
        st = self.state(incident["id"])
        st["applied"] = [a for a in st["applied"] if a["action_id"] != action["action_id"]]
        self._save(incident["id"], st)
        return {"ok": True, "compensated": step}

    # ---------------------------------------------------------------- post-action observations
    def observe_after(self, incident: dict, action: dict, samples: int = 8, step_seconds: int = 60) -> list:
        """Post-action indicator samples for R12 verification (Simulated)."""
        a = incident.get("attribution") or {}
        ind = incident.get("indicator") or {}
        objective = (ind.get("indicator") or {}).get("objective") or ind.get("objective") or 0.999
        allowed = 1 - objective
        before = (ind.get("indicator") or {}).get("error_rate") or allowed * 50
        healthy = allowed * 0.15
        ctx = (incident.get("source") or {}).get("context") or {}
        cause = a.get("cause") or {}
        st = a.get("cause_state") or {}
        decision_time = parse_ts(ctx.get("decision_time")) or datetime.now(timezone.utc)
        t0 = decision_time + timedelta(minutes=2)
        typ, mode = action["type"], action.get("mode")
        target_value = action.get("to_value")
        ctrls = _controllers(ctx, action)
        out = []

        def sample(i, rate, live=None, mech=0, reverted_by=None, note=""):
            out.append({"ts": iso(t0 + timedelta(seconds=step_seconds * i)), "error_rate": rate, "requests": 6000,
                        "mechanism_count": mech, "live_value": live, "reverted_by": reverted_by, "note": note, "label": "Simulated"})

        metastable = st.get("cause_removed") and typ in ("open_revert_pr", "roll_back")
        if typ == "load_shed":
            for i in range(samples):   # shedding drains the retry storm, then holds
                sample(i, before * (0.5 ** (i + 1)) if i < 3 else healthy, note="load shed active; retries capped")
            return out
        if metastable:
            for i in range(samples):
                sample(i, before, live=cause.get("previous_value"), mech=0,
                       note="cause already removed; retries sustain the overload")
            return out
        if typ in ("roll_back",) and mode == "out_of_band":
            for c in ctrls:
                gctx = _guard_ctx(incident, action, decision_time)
                if c.get("self_heal") and not active_deny_window(gctx, c.get("name")):
                    backoff = c.get("self_heal_backoff_seconds") or [2, 6, 18, 54, 162, 300]
                    for i in range(samples):
                        fixed = i % 2 == 0
                        sample(i, healthy * 4.7 if fixed else before, live=target_value if fixed else cause.get("current_value"),
                               mech=0 if fixed else 1, reverted_by=None if fixed else f"{c['name']} self-heal",
                               note=f"self-heal back-off {backoff[min(i // 2, len(backoff) - 1)]} s")
                    return out
                if c.get("interval") and not c.get("self_heal"):
                    interval = _duration(c["interval"]).total_seconds()
                    for i in range(samples):
                        regressed = (i * step_seconds) >= interval - 120
                        sample(i, before if regressed else healthy, live=cause.get("current_value") if regressed else target_value,
                               mech=1 if regressed else 0, reverted_by=f"{c['name']} reconcile ({c['interval']})" if regressed else None,
                               note="looked fixed, then the controller restored Git state" if regressed else "")
                    return out
        if typ == "open_revert_pr":
            # a PR is not a fix until it is merged and synced; a deny window delays the sync
            for c in ctrls:
                w = active_deny_window(_guard_ctx(incident, action, decision_time), c.get("name"))
                if w:
                    end = window_end(w, decision_time)
                    for i in range(samples):
                        sample(i, before, live=cause.get("current_value"), mech=1,
                               note=f"PR merged; sync blocked by deny window until {end.isoformat() if end else '?'}")
                    return out
        if typ in ("circuit_break_single_route",):
            for i in range(samples):
                sample(i, before * 0.9, note="retries capped; the upstream still fails")
            return out
        if typ == "escalate":
            return []
        for i in range(samples):
            sample(i, before * 0.3 if i == 0 else healthy, live=target_value, mech=0)
        return out


def _controllers(ctx: dict, action: dict) -> list:
    repo = action.get("repo") or ("infra/mesh" if (action.get("target") or "").split("/")[0] in
                                  ("DestinationRule", "VirtualService", "EnvoyFilter") else None)
    return [c for c in ctx.get("controllers") or [] if repo and c.get("path") and repo.startswith(c["path"])]


def _guard_ctx(incident: dict, action: dict, decision_time) -> GuardContext:
    ctx = (incident.get("source") or {}).get("context") or {}
    return GuardContext(action=action, incident=incident, changes=[], bundle_context=ctx, decision_time=decision_time,
                        safety_cfg={}, agent_cfg={})


def _describe(a: dict) -> str:
    t = a["type"]
    if a.get("changes"):
        ch = "; ".join(f"{c['field']}: {c.get('from')} -> {c.get('to')}" for c in a["changes"])
        return f"{t} on {a['target']} ({ch})"
    if a.get("field"):
        return f"{t} on {a['target']} ({a['field']} -> {a.get('to_value')})"
    return f"{t} on {a['target']}"


def action_key(incident_id: str, action: dict) -> str:
    return "IDEM-" + digest(incident_id, action["action_id"], action.get("changes") or action.get("to_value"), n=16)
