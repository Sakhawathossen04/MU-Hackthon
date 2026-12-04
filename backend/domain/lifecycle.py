"""Section 9 lifecycle (State pattern) and the event-sourced incident aggregate.

State lives only in events. The aggregate is rebuilt by folding its event stream (Event
Sourcing); projections for lists and dashboards are derived from the same stream (CQRS).
Commands validate against the current state and return new events; they never mutate a
stored record, so prior history is never lost or rewritten.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Optional


class Status:
    DETECTED = "DETECTED"
    ATTRIBUTING = "ATTRIBUTING"
    ATTRIBUTED = "ATTRIBUTED"
    NEEDS_REVIEW = "NEEDS_REVIEW"
    PLANNING = "PLANNING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    ESCALATED = "ESCALATED"


TRANSITIONS = {
    Status.DETECTED: {Status.ATTRIBUTING},
    Status.ATTRIBUTING: {Status.ATTRIBUTED, Status.NEEDS_REVIEW, Status.ESCALATED},
    Status.ATTRIBUTED: {Status.PLANNING, Status.NEEDS_REVIEW, Status.ATTRIBUTING},
    Status.NEEDS_REVIEW: {Status.ATTRIBUTING, Status.ESCALATED},
    Status.PLANNING: {Status.AWAITING_APPROVAL, Status.EXECUTING, Status.ESCALATED, Status.NEEDS_REVIEW, Status.VERIFYING},
    Status.AWAITING_APPROVAL: {Status.EXECUTING, Status.NEEDS_REVIEW, Status.ESCALATED, Status.PLANNING},
    Status.EXECUTING: {Status.VERIFYING, Status.ESCALATED, Status.PLANNING},
    Status.VERIFYING: {Status.RESOLVED, Status.PLANNING, Status.ESCALATED},
    Status.RESOLVED: {Status.ATTRIBUTING},          # reopen
    Status.ESCALATED: {Status.PLANNING, Status.ATTRIBUTING},
}


class DomainError(Exception):
    code = "DOMAIN_ERROR"
    http = 409

    def __init__(self, message: str, detail: str = "", **extra):
        super().__init__(message)
        self.message, self.detail, self.extra = message, detail, extra


class InvalidTransition(DomainError):
    code = "INVALID_TRANSITION"


class VerificationRequired(DomainError):
    code = "VERIFICATION_REQUIRED"


class ApprovalRequired(DomainError):
    code = "APPROVAL_REQUIRED"


class RecentHumanChange(DomainError):
    code = "RECENT_HUMAN_CHANGE"


class ActionRefused(DomainError):
    code = "ACTION_REFUSED"


class NotPermitted(DomainError):
    code = "FORBIDDEN"
    http = 403


class NotFound(DomainError):
    code = "NOT_FOUND"
    http = 404


class InvalidInput(DomainError):
    code = "INVALID_INPUT"
    http = 422


def check_transition(current: str, target: str) -> None:
    if target not in TRANSITIONS.get(current, set()):
        allowed = ", ".join(sorted(TRANSITIONS.get(current, set()))) or "none"
        raise InvalidTransition(f"cannot move from {current} to {target}",
                                f"current status is {current}; allowed next: {allowed}", current=current)


# Event types written to history (Section 9 minimum set, plus the agentic ones of Section 20).
EVENT_TYPES = {
    "incident_detected", "telemetry_unavailable", "indicator_computed", "stage_completed", "agent_step", "cause_attributed", "cause_declined",
    "attribution_confirmed", "attribution_corrected", "severity_changed", "plan_proposed", "plan_edited",
    "approval_requested", "approval_granted", "approval_rejected", "action_queued", "action_executed",
    "action_replayed", "action_refused", "action_failed", "controller_reverted_platform_action", "saga_step",
    "recovery_verified", "recovery_failed", "incident_resolved", "incident_escalated", "incident_resumed",
    "incident_reopened", "autonomy_changed", "agent_takeover", "injection_flagged", "guardrail_rejected",
    "closure_refused", "status_changed", "review_requested", "recurrence_linked", "learning_recorded", "alert_coalesced",
    "operator_input_supplied",
}


@dataclass
class Incident:
    id: str
    version: int = 0
    status: str = Status.DETECTED
    title: str = ""
    service: str = ""
    source: dict = field(default_factory=dict)
    severity: Optional[str] = None
    impact_severity: Optional[str] = None
    severity_reason: str = ""
    indicator: dict = field(default_factory=dict)
    blast_radius: dict = field(default_factory=dict)
    attribution: dict = field(default_factory=dict)          # latest proposal (processing state)
    decision: dict = field(default_factory=dict)             # what a human decided (decision state)
    plan: dict = field(default_factory=dict)
    actions: dict = field(default_factory=dict)              # action_id -> latest record
    verification: dict = field(default_factory=dict)
    closure: dict = field(default_factory=dict)
    autonomy: Optional[str] = None
    ai_status: dict = field(default_factory=dict)
    injections: list = field(default_factory=list)
    alerts: list = field(default_factory=list)
    remediation_attempts: int = 0
    budget_consumed: float = 0.0
    escalation: dict = field(default_factory=dict)
    trajectory: list = field(default_factory=list)
    history: list = field(default_factory=list)
    links: list = field(default_factory=list)
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    taken_over_by: Optional[str] = None
    corrections: list = field(default_factory=list)

    # ------------------------------------------------------------------ folding
    def apply(self, ev: dict) -> "Incident":
        t, d = ev["type"], ev.get("data") or {}
        self.version = ev["seq"]
        self.updated_at = ev["ts"]
        self.created_at = self.created_at or ev["ts"]
        if ev.get("to_status"):
            self.status = ev["to_status"]
        if t == "incident_detected":
            self.title, self.service, self.source = d.get("title", ""), d.get("service", ""), d.get("source", {})
            self.autonomy = d.get("autonomy")
            if d.get("severity") and not self.severity:
                self.severity = d["severity"]
        elif t == "alert_coalesced":
            self.alerts.append(d)
            if isinstance(self.source, dict) and d.get("ts"):
                self.source = {**self.source, "last_alert_at": d["ts"]}
        elif t == "indicator_computed":
            self.indicator = d
            self.budget_consumed = d.get("budget", {}).get("consumed_by_this_window", self.budget_consumed)
        elif t in ("cause_attributed", "cause_declined"):
            self.attribution = d
            self.injections = d.get("injections", self.injections)
            self.ai_status = d.get("ai_status", self.ai_status)
        elif t == "attribution_confirmed":
            self.decision = {"kind": "confirmed", **d}
        elif t == "attribution_corrected":
            self.decision = {"kind": "corrected", **d}
            self.corrections.append(d)
        elif t == "operator_input_supplied":
            self.decision = {"kind": "input_supplied", **d}
        elif t == "severity_changed":
            self.severity, self.severity_reason = d.get("severity"), d.get("reason", "")
            self.impact_severity = d.get("impact_severity", self.impact_severity)
        elif t == "stage_completed" and d.get("stage") == "decide":
            self.blast_radius = d.get("blast_radius", self.blast_radius)
        elif t in ("plan_proposed", "plan_edited"):
            self.plan = d.get("plan", d)
        elif t in ("action_queued", "action_executed", "action_refused", "action_failed", "approval_granted",
                   "approval_rejected", "approval_requested", "action_replayed"):
            aid = d.get("action_id")
            if aid:
                rec = self.actions.setdefault(aid, {"action_id": aid, "events": []})
                rec["events"].append({"type": t, "ts": ev["ts"], "actor": ev.get("actor")})
                rec.update({k: v for k, v in d.items() if k not in ("events",)})
                rec["last"] = t
                if t == "action_executed":
                    self.remediation_attempts += 1
        elif t == "recovery_verified":
            self.verification = {"ok": True, **d}
        elif t == "recovery_failed":
            self.verification = {"ok": False, **d}
        elif t == "incident_resolved":
            self.closure = d
        elif t == "incident_escalated":
            self.escalation = d
        elif t == "incident_reopened":
            self.verification, self.closure = {}, {}
            self.links.append({"kind": "reopened", **d})
        elif t == "autonomy_changed":
            self.autonomy = d.get("level")
        elif t == "agent_step":
            self.trajectory.append(d)
        elif t == "agent_takeover":
            self.taken_over_by = d.get("by")
        elif t == "injection_flagged":
            self.injections = self.injections + [d]
        elif t == "recurrence_linked":
            self.links.append(d)
        self.history.append({k: ev.get(k) for k in ("seq", "type", "ts", "actor", "role", "from_status", "to_status")}
                            | {"note": ev.get("note", ""), "data": _brief(d)})
        return self

    @classmethod
    def rebuild(cls, incident_id: str, events: list) -> "Incident":
        inc = cls(incident_id)
        for e in events:
            inc.apply(e)
        return inc

    def snapshot(self) -> dict:
        d = copy.deepcopy(self.__dict__)
        d["allowed_next"] = sorted(TRANSITIONS.get(self.status, set()))
        return d


def _brief(d: dict) -> dict:
    """Keep the history row readable: large payloads stay in the event, not the row summary."""
    out = {}
    for k, v in (d or {}).items():
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, list) and len(v) <= 6 and all(isinstance(x, (str, int, float)) for x in v):
            out[k] = v
    return out


def new_event(incident: Incident, type_: str, actor: str, role: str, data: dict = None, to_status: Optional[str] = None,
              note: str = "", ts: str = "") -> dict:
    if type_ not in EVENT_TYPES:
        raise ValueError(f"unknown event type {type_}")
    if to_status and to_status != incident.status:
        check_transition(incident.status, to_status)
    return {"type": type_, "actor": actor, "role": role, "data": data or {}, "from_status": incident.status,
            "to_status": to_status if to_status and to_status != incident.status else None, "note": note, "ts": ts}
