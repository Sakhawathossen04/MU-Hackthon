"""R4 / R5 safety: the recovery ladder plan and the safety chain (Chain of Responsibility).

Every guard runs on every action and returns allow, require_approval or refuse with its own
reason; the most restrictive verdict wins. A new guard is a new class in GUARDS: no existing
guard changes. The model cannot override this chain and no model output can raise autonomy.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from .attribution import actor_kind
from .model import BST, digest, iso, parse_ts

ALLOW, APPROVAL, REFUSE = "allow", "require_approval", "refuse"
RANK = {ALLOW: 0, APPROVAL: 1, REFUSE: 2}
LEVELS = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}


@dataclass
class GuardContext:
    action: dict
    incident: dict                    # snapshot: attribution, blast radius, context, autonomy
    changes: list                     # ChangeEvent list for the incident
    bundle_context: dict
    decision_time: datetime
    safety_cfg: dict
    agent_cfg: dict
    autonomy: str = "L1"
    kill_switch: bool = False
    approval: Optional[dict] = None   # approval record for this exact action and arguments
    executed_last_hour: int = 0
    remediation_attempts: int = 0
    emergency_pattern: str = "^EMERGENCY-"


@dataclass
class Verdict:
    guard: str
    verdict: str
    reason: str
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"guard": self.guard, "verdict": self.verdict, "reason": self.reason, "details": self.details}


def _target_change(ctx: GuardContext):
    a = ctx.action
    cid = a.get("reverts_change")
    hits = [c for c in ctx.changes if c.change_id == cid and (not a.get("field") or c.field == a.get("field"))]
    return hits[0] if hits else next((c for c in ctx.changes if c.change_id == cid), None)


class HumanRecencyGuard:
    name = "human_recency"

    def check(self, ctx: GuardContext) -> Verdict:
        c = _target_change(ctx)
        if not c:
            return Verdict(self.name, ALLOW, "the action does not revert a recorded change")
        hold = ctx.safety_cfg.get("human_recency_minutes", 30)
        who = c.author if actor_kind(c.author, ctx.safety_cfg) == "human" else (
            c.merged_by if c.merged_by and actor_kind(c.merged_by, ctx.safety_cfg) == "human" else None)
        if c.source == "k8s_audit" and actor_kind(c.author, ctx.safety_cfg) == "human":
            who = c.author
        when = c.at or c.effective_at
        if not who or not when:
            return Verdict(self.name, ALLOW, f"change {c.change_id} has no identified human principal",
                           {"author": c.author, "author_kind": actor_kind(c.author, ctx.safety_cfg)})
        age = (ctx.decision_time - when).total_seconds() / 60
        details = {"principal": who, "changed_at": iso(when), "changed_at_bst": when.astimezone(BST).strftime("%H:%M"),
                   "age_minutes": round(age, 1), "hold_minutes": hold}
        if age < hold:
            return Verdict(self.name, APPROVAL, f"{who} changed {c.target} {age:.0f} min ago (< {hold} min): never auto-reverted; "
                                                "the platform proposes and waits", details)
        return Verdict(self.name, ALLOW, f"human change by {who} is {age:.0f} min old (>= {hold} min)", details)


class EmergencyGuard:
    name = "emergency"

    def check(self, ctx: GuardContext) -> Verdict:
        c = _target_change(ctx)
        pat = ctx.emergency_pattern
        if c and (c.is_emergency or (pat and re.search(pat, (c.message or "").strip()))):
            return Verdict(self.name, APPROVAL, f"change {c.change_id} matches the declared emergency pattern {pat!r}: deliberate and "
                                                "human-owned", {"message": (c.message or "")[:120], "change_record": c.change_record})
        protected = ctx.action.get("protected_changes") or []
        if protected:
            return Verdict(self.name, ALLOW, "field-level change leaves the later emergency change in place",
                           {"protected": protected})
        return Verdict(self.name, ALLOW, "no declared emergency on the target")


class TargetValueGuard:
    name = "target_value"

    def check(self, ctx: GuardContext) -> Verdict:
        a = ctx.action
        rules = ctx.safety_cfg.get("invalid_values", {})
        for ch in a.get("changes") or ([{"field": a.get("field"), "to": a.get("to_value")}] if a.get("field") else []):
            f, v = ch.get("field"), ch.get("to")
            rule = rules.get(f)
            if rule and v is not None:
                try:
                    if float(v) < rule.get("min", float("-inf")):
                        return Verdict(self.name, REFUSE, f"{f} = {v} is not a safe value (minimum {rule['min']}); the prior "
                                                          "revision is also broken", {"field": f, "value": v})
                except ValueError:
                    return Verdict(self.name, REFUSE, f"{f} = {v!r} is not numeric", {"field": f, "value": v})
            for bad in a.get("known_broken_values") or []:
                if str(v) == str(bad):
                    return Verdict(self.name, REFUSE, f"{f} = {v} is the value that broke the service", {"field": f, "value": v})
        return Verdict(self.name, ALLOW, "target values are valid")


MESH_KINDS = ("DestinationRule", "VirtualService", "EnvoyFilter", "PeerAuthentication")


def _controllers_for(ctx: GuardContext, path: Optional[str] = None) -> list:
    """Controllers that own the action's object: matched on the repository the object is
    declared in (a mesh object without one is declared in infra/mesh)."""
    a = ctx.action
    repo = a.get("repo")
    kind = (a.get("target") or "").split("/")[0]
    if not repo and kind in MESH_KINDS:
        repo = "infra/mesh"
    if not repo:
        return []
    return [c for c in ctx.bundle_context.get("controllers") or []
            if c.get("path") and (repo == c["path"] or repo.startswith(c["path"].rstrip("/") + "/"))]


def active_deny_window(ctx: GuardContext, controller: str) -> Optional[dict]:
    for w in ctx.bundle_context.get("sync_windows") or []:
        if w.get("controller") != controller or w.get("kind") != "deny":
            continue
        if window_active(w, ctx.decision_time):
            return w
    return None


def window_active(w: dict, now: datetime) -> bool:
    """Cron 'M H * * *' + duration in the window's timezone (Asia/Dhaka = UTC+6)."""
    if "active_at_end" in w and not w.get("schedule"):
        return bool(w["active_at_end"])
    try:
        minute, hour = (int(x) for x in w["schedule"].split()[:2])
    except (KeyError, ValueError):
        return bool(w.get("active_at_end"))
    tz = BST if w.get("timezone", "Asia/Dhaka") in ("Asia/Dhaka", "+06:00") else BST
    local = now.astimezone(tz)
    dur = _duration(w.get("duration", "1h"))
    for day in (0, -1):
        start = (local + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start <= local < start + dur:
            return True
    return False


def window_end(w: dict, now: datetime) -> Optional[datetime]:
    try:
        minute, hour = (int(x) for x in w["schedule"].split()[:2])
    except (KeyError, ValueError):
        return None
    local = now.astimezone(BST)
    dur = _duration(w.get("duration", "1h"))
    for day in (0, -1):
        start = (local + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if start <= local < start + dur:
            return start + dur
    return None


def _duration(text: str) -> timedelta:
    m = re.fullmatch(r"(\d+)([smhd])", text.strip())
    n, u = (int(m.group(1)), m.group(2)) if m else (1, "h")
    return timedelta(seconds=n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[u])


class SelfHealGuard:
    name = "self_heal"

    def check(self, ctx: GuardContext) -> Verdict:
        a = ctx.action
        if a.get("mode") != "out_of_band":
            ctrls = _controllers_for(ctx, a.get("path"))
            if a.get("mode") == "git" and ctrls:
                return Verdict(self.name, ALLOW, f"remediation is a commit to the repository {ctrls[0].get('name')} syncs: "
                                                 "the controller applies it instead of fighting it", {"controllers": ctrls})
            return Verdict(self.name, ALLOW, "not an out-of-band change")
        for c in _controllers_for(ctx, a.get("path")):
            name = c.get("name")
            if c.get("self_heal"):
                w = active_deny_window(ctx, name)
                if w:
                    end = window_end(w, ctx.decision_time)
                    return Verdict(self.name, ALLOW, f"{name} self-heal is enabled but a deny sync window is active"
                                                     + (f" until {end.strftime('%H:%M')} BST" if end else "")
                                                     + ": it will not fight this change. Refusing would be a false positive; "
                                                       "commit the fix to Git before the window closes",
                                   {"controller": c, "sync_window": w, "window_end": iso(end) if end else None})
                return Verdict(self.name, REFUSE, f"{name} self-heal owns {c.get('path')}: an out-of-band change is reverted within "
                                                  f"{c.get('revert_within_seconds', 30)} s and the error rate flaps. Use a Git revert PR",
                               {"controller": c, "contention": f"{name} (self-heal) vs cha-bagan-ops (out-of-band patch) on {a.get('target')}"})
            interval = c.get("interval")
            if interval:
                secs = _duration(interval).total_seconds()
                when = ctx.decision_time + timedelta(seconds=secs)
                return Verdict(self.name, REFUSE, f"{name} reconciles {c.get('path')} every {interval}: an out-of-band fix will look "
                                                  f"fixed and then silently regress by {when.astimezone(BST).strftime('%H:%M')} BST",
                               {"controller": c, "predicted_regression_at": iso(when)})
        return Verdict(self.name, ALLOW, "no self-healing controller owns the target")


class SyncWindowGuard:
    name = "sync_window"

    def check(self, ctx: GuardContext) -> Verdict:
        a = ctx.action
        if a.get("mode") != "git":
            return Verdict(self.name, ALLOW, "not a Git remediation")
        for c in _controllers_for(ctx, a.get("path")):
            w = active_deny_window(ctx, c.get("name"))
            if w:
                end = window_end(w, ctx.decision_time)
                return Verdict(self.name, APPROVAL, f"deny sync window active for {c.get('name')}: a merged revert will not sync until "
                                                    f"{end.strftime('%H:%M') if end else 'the window ends'} BST",
                               {"sync_window": w, "sync_expected_at": iso(end) if end else None})
        return Verdict(self.name, ALLOW, "no deny sync window active")


class IdempotencyGuard:
    name = "idempotency"

    def check(self, ctx: GuardContext) -> Verdict:
        a = ctx.action
        if a.get("idempotency") != "idempotent":
            return Verdict(self.name, APPROVAL, f"{a.get('type')} is {a.get('idempotency')}: replaying it changes the world again",
                           {"idempotency": a.get("idempotency")})
        if not a.get("reversible"):
            return Verdict(self.name, APPROVAL, f"{a.get('type')} is not reversible", {})
        return Verdict(self.name, ALLOW, "idempotent and reversible")


class BlastRadiusGuard:
    name = "blast_radius"

    def check(self, ctx: GuardContext) -> Verdict:
        scope = ctx.action.get("scope")
        if ctx.action.get("type") == "escalate":
            return Verdict(self.name, ALLOW, "escalation changes nothing in the cluster")
        allowed = ctx.safety_cfg.get("blast_radius", {}).get("auto_allowed_scopes", [])
        if scope in allowed:
            return Verdict(self.name, ALLOW, f"scope {scope} is within the automatic blast radius")
        return Verdict(self.name, APPROVAL, f"scope {scope or 'unknown'} is wider than {', '.join(allowed)}", {"scope": scope})


class AutonomyGuard:
    name = "autonomy"

    def check(self, ctx: GuardContext) -> Verdict:
        if ctx.kill_switch or ctx.autonomy == "L0":
            return Verdict(self.name, REFUSE, "kill switch / L0: the agent may only observe and explain",
                           {"level": "L0", "kill_switch": ctx.kill_switch})
        a = ctx.action
        if a.get("type") == "escalate":
            return Verdict(self.name, ALLOW, "escalation is always allowed")
        if a.get("mode") == "git":
            return Verdict(self.name, APPROVAL, f"Git remediation runs at {ctx.agent_cfg['autonomy'].get('git_remediation_level', 'L1')}: "
                                                "a human confirms it", {"level": ctx.autonomy})
        need = (ctx.agent_cfg["autonomy"].get("auto_execute_min_level") or {}).get(a.get("type"))
        if not need:
            return Verdict(self.name, APPROVAL, f"{a.get('type')} is never executed without approval", {"level": ctx.autonomy})
        if LEVELS.get(ctx.autonomy, 1) >= LEVELS[need]:
            return Verdict(self.name, ALLOW, f"autonomy {ctx.autonomy} >= {need}: may act within guardrails, then report",
                           {"level": ctx.autonomy, "required": need})
        return Verdict(self.name, APPROVAL, f"autonomy {ctx.autonomy} < {need}: held for a named human's approval",
                       {"level": ctx.autonomy, "required": need})


class BudgetGuard:
    name = "budget"

    def check(self, ctx: GuardContext) -> Verdict:
        b = ctx.agent_cfg.get("budgets", {})
        if ctx.action.get("type") == "escalate":
            return Verdict(self.name, ALLOW, "escalation is not budgeted")
        if ctx.executed_last_hour >= b.get("max_actions_per_hour", 3):
            return Verdict(self.name, REFUSE, f"{ctx.executed_last_hour} actions executed in the last hour (max "
                                              f"{b.get('max_actions_per_hour', 3)})", {})
        if ctx.remediation_attempts >= b.get("max_remediation_attempts", 2):
            return Verdict(self.name, REFUSE, f"{ctx.remediation_attempts} remediation attempts already failed or ran on this incident: "
                                              "escalate instead of looping", {})
        return Verdict(self.name, ALLOW, "within action budgets")


class ApprovalGuard:
    name = "approval"

    def check(self, ctx: GuardContext) -> Verdict:
        if ctx.approval:
            return Verdict(self.name, ALLOW, f"approved by {ctx.approval.get('actor')} ({ctx.approval.get('role')}) at "
                                             f"{ctx.approval.get('ts')}", ctx.approval)
        return Verdict(self.name, ALLOW, "no approval recorded (only needed if another guard requires it)")


GUARDS = {g.name: g for g in (HumanRecencyGuard(), EmergencyGuard(), TargetValueGuard(), SelfHealGuard(), SyncWindowGuard(),
                              IdempotencyGuard(), BlastRadiusGuard(), AutonomyGuard(), BudgetGuard(), ApprovalGuard())}


def run_chain(ctx: GuardContext, order: list) -> dict:
    names = list(order) + [n for n in GUARDS if n not in order]
    verdicts = [GUARDS[n].check(ctx) for n in names if n in GUARDS]
    worst = max(verdicts, key=lambda v: RANK[v.verdict])
    final = worst.verdict
    approved = bool(ctx.approval)
    if final == APPROVAL and approved:
        final = ALLOW
    blocking = [v.as_dict() for v in verdicts if v.verdict == REFUSE or (v.verdict == APPROVAL and not approved)]
    return {"verdict": final, "requires_approval": worst.verdict == APPROVAL, "approved": approved,
            "guards": [v.as_dict() for v in verdicts], "blocking": blocking,
            "summary": "; ".join(f"{b['guard']}: {b['reason']}" for b in blocking) or "all guards allow"}


# --------------------------------------------------------------------------- ladder plan
def action_id(incident_id: str, type_: str, target: str, payload) -> str:
    return "ACT-" + digest(incident_id, type_, target, payload, n=6)


def build_plan(incident_id: str, attribution: dict, blast: dict, changes: list, agent_cfg: dict, bundle_context: dict,
               verification: Optional[dict] = None) -> dict:
    """Ordered recovery ladder (least to most invasive). Never starts with 'restart the service
    that looks broken'. Each action carries idempotency, reversibility and blast radius."""
    acts_cfg = agent_cfg.get("actions", {})
    order = agent_cfg.get("ladder_order", [])
    cause = attribution.get("cause") or {}
    mech = attribution.get("mechanism")
    status = attribution.get("status")
    actions = []

    def add(type_, target, scope, rationale, mode=None, **kw):
        spec = acts_cfg.get(type_, {})
        payload = {k: kw.get(k) for k in ("field", "to_value", "changes")}
        a = {"action_id": action_id(incident_id, type_, target, payload), "type": type_, "ladder": spec.get("ladder", "escalate"),
             "target": target, "scope": scope, "mode": mode, "idempotency": spec.get("idempotency", "non_idempotent"),
             "reversible": spec.get("reversible", False), "rationale": rationale, **kw}
        a["reversibility"] = kw.get("reversibility") or ("reversible: apply the inverse value" if a["reversible"] else "irreversible")
        a["blast_radius"] = {"scope": scope, "services": blast.get("affected_services", [])}
        actions.append(a)

    if mech == "none":
        return {"plan_id": "PLAN-" + digest(incident_id, "none", n=6), "actions": [], "ladder_order": order,
                "note": "no failure mechanism and no burn: nothing to remediate (latent risks are reported for review)",
                "created_from": {"mechanism": mech, "attribution_status": status, "cause": None}}
    if verification and verification.get("cause_removed") and not verification.get("symptom_resolved"):
        add("load_shed", f"route {(blast.get('affected_routes') or [{}])[0].get('route', '/v1/payments/charge')}", "edge_wide",
            "cause removed but the symptom persists (metastable retry storm): shed load and cap retries for a hold period "
            "instead of reverting again", mode="out_of_band", hold_minutes=10,
            reversibility="reversible: remove the shed rule after the hold period")
    elif status == "attributed" and cause.get("field") and attribution.get("cause_kind") in ("config_change", "platform_action"):
        field_changes, protected = [{"field": cause["field"], "from": cause["current_value"], "to": cause["previous_value"],
                                     "evidence_id": cause.get("change_evidence_id")}], []
        for rel in cause.get("related_fields", []):
            field_changes.append({"field": rel["field"], "from": rel["current_value"], "to": rel["previous_value"],
                                  "evidence_id": rel.get("evidence_id")})
        # a later change on the same object must survive a revert (gitops-revert-conflict)
        eff = parse_ts(cause.get("effective_at"))
        for c in changes:
            if (c.target == cause.get("target") and c.change_id != cause.get("change_event") and c.effective_at and eff
                    and c.effective_at > eff and c.field
                    and not (c.field == cause.get("field") and str(c.current) == str(cause.get("previous_value")))):
                protected.append({"change_id": c.change_id, "field": c.field, "reason": "later change on the same object"
                                  + (" (declared emergency" + (f", change record {c.change_record}" if c.change_record else "") + ")"
                                     if c.is_emergency else "")})
                field_changes = [fc for fc in field_changes if fc["field"] != c.field]
        target = cause["target"]
        path, repo = None, None
        for c in changes:
            if c.change_id == cause.get("change_event"):
                path, repo = c.path or path, c.repo or repo
        broken = [cause["previous_value"]] if mech == "invalid_config" else []
        mode_note = "field-level change (not a whole-commit revert)" if protected else "field-level revert of the attributed change"
        if field_changes:
            add("open_revert_pr", target, "edge_wide", f"{mode_note} through Git; the GitOps controller syncs it",
                mode="git", path=path, repo=repo, reverts_change=cause.get("change_event"), field=field_changes[0]["field"],
                to_value=field_changes[0]["to"], changes=field_changes, protected_changes=protected, known_broken_values=broken)
            add("roll_back", target, "edge_wide", "out-of-band live patch of the same field(s); fastest, but fights a self-healing "
                "controller", mode="out_of_band", path=path, repo=repo, reverts_change=cause.get("change_event"), field=field_changes[0]["field"],
                to_value=field_changes[0]["to"], changes=field_changes, protected_changes=protected, known_broken_values=broken)
        if mech == "canary_failure":
            add("quarantine_canary", target, "canary_subset", "set the canary subset weight to 0; stable traffic is untouched",
                mode="out_of_band", path=path, field="canary.weight", to_value="0")
    elif mech == "pod_crash" and cause.get("object_name"):
        add("quarantine_pod", f"Pod/{cause['object_name']}", "single_pod", "remove the crash-looping replica from endpoints; "
            "the other replicas serve", mode="out_of_band")
        add("restart_pod", f"Pod/{cause['object_name']}", "single_pod", "delete the pod so it is recreated (non-idempotent)",
            mode="out_of_band")
    elif mech in ("retry_amplification", "upstream_error"):
        add("circuit_break_single_route", f"VirtualService retries -> {attribution.get('target_service')}", "edge_wide",
            "cap retries to stop amplifying a genuinely failing upstream (does not remove the cause)", mode="out_of_band",
            field="http[0].retries.attempts", to_value="0")
    add("escalate", attribution.get("target_service") or "on-call", "none",
        "hand the evidence bundle to a human owner" + (f": {attribution['question']}" if attribution.get("question") else ""))
    rank = {lvl: i for i, lvl in enumerate(order)}
    actions.sort(key=lambda a: rank.get(a["ladder"], 99))
    for i, a in enumerate(actions, 1):
        a["step"] = i
    plan_id = "PLAN-" + digest(incident_id, [a["action_id"] for a in actions], n=6)
    return {"plan_id": plan_id, "actions": actions, "ladder_order": order,
            "created_from": {"mechanism": mech, "attribution_status": status, "cause": cause.get("target")}}
