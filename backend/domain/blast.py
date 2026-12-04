"""R3: blast radius, internal amplification versus user-visible impact, and severity.

Severity follows measured impact and the burn rate, never how loud a symptom is
(Section 3: report count alone must not determine severity). The policy is explainable:
every decision carries its reason and the threshold it was compared with.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

from .evidence import metric_value
from .model import normalise_service


def dependency_path(ev, target: Optional[str]) -> list:
    """Edge path from the context, narrowed to the failing branch; extended with CLIENT spans."""
    path = ev.context.get("edge_path") or []
    flat = []
    for hop in path:
        if isinstance(hop, list):
            if target in hop:
                flat.append(target)
        else:
            flat.append(hop)
    if target and target not in flat:
        callers = {s.service for s in ev.spans if s.span_kind == "CLIENT" and normalise_service(s.attributes.get("server.address")) == target}
        flat = (flat or sorted(callers)) + [target]
    return flat


def blast_radius(ev, indicator: dict, requests: list, mechanism: dict, attribution: dict, rules: list = ()) -> dict:
    target = mechanism.get("target")
    kept_routes: Counter = Counter()
    err_routes: Counter = Counter()
    attempts = failed_attempts = 0
    for r in requests:
        attempts += 1
        failed_attempts += r.outcome != "success"
    # user-visible rows: those not removed by any configured exclusion rule
    for r in requests:
        if any(rule.matches(r) for rule in rules):
            continue
        kept_routes[r.route] += 1
        err_routes[r.route] += r.outcome != "success"
    user_total, user_err = indicator.get("total") or 0, indicator.get("errors") or 0
    rq_total, rq_ids = metric_value(ev, "envoy_cluster_upstream_rq_total")
    rq_retry, retry_ids = metric_value(ev, "envoy_cluster_upstream_rq_retry")
    internal_rate = (failed_attempts / attempts) if attempts else None
    user_rate = (user_err / user_total) if user_total else None
    amplification = None
    if rq_total is not None or any(r.attempt_number > 1 for r in requests):
        retries = rq_retry if rq_retry is not None else sum(1 for r in requests if r.attempt_number > 1)
        tot = rq_total if rq_total is not None else attempts
        amplification = {
            "counters": {"upstream_rq_total": tot, "upstream_rq_retry": retries, "evidence": rq_ids + retry_ids},
            "internal_error_rate": internal_rate, "user_visible_error_rate": user_rate,
            "rate_ratio_part1": (internal_rate / user_rate) if internal_rate and user_rate else None,
            "attempts_per_failed_request": (failed_attempts / user_err) if user_err else None,
            "load_amplification": (tot / (tot - retries)) if tot and tot != retries else None,
            "statement": "the budget is charged on the user-visible rate; retried attempts are the same user-visible failure",
        }
    canary_rows = [r for r in requests if r.is_canary]
    shed_rows = [r for r in requests if r.mesh_rejected]
    affected_routes = [{"route": rt, "requests": kept_routes[rt], "errors": err_routes[rt],
                        "error_rate": err_routes[rt] / kept_routes[rt] if kept_routes[rt] else None}
                       for rt in sorted(kept_routes) if err_routes[rt]]
    mech = mechanism.get("primary")
    scope, scope_detail = "edge_wide", None
    if mech == "canary_failure":
        scope, scope_detail = "canary_subset", f"{len(canary_rows):,} canary requests"
    elif mech == "pod_crash":
        pod = (attribution.get("cause") or {}).get("object_name")
        scope, scope_detail = "single_pod", pod
    elif mech == "rate_limited":
        scope, scope_detail = "edge_wide", "shed at the edge limiter"
    elif user_err == 0 and not ev.indicator.get("latency_breach"):
        scope = "none"
    elif ev.indicator.get("latency_breach") and not user_err:
        scope, scope_detail = "routes", ", ".join(ev.indicator.get("latency_routes") or [])
    path = dependency_path(ev, target)
    affected_services = [s for s in path if s] if scope not in ("none",) else []
    waypoint_callers = []
    for w in ev.context.get("waypoints") or []:
        if w.get("for") == target:
            waypoint_callers = w.get("callers", [])
            for c in waypoint_callers:
                if c not in affected_services:
                    affected_services.append(c)
    neighbours = []
    owners = {s["id"]: s.get("owner") for s in ev.context.get("services", [])}
    for sid, owner in owners.items():
        if sid in affected_services:
            continue
        same_team = any(owners.get(a) == owner for a in affected_services)
        neighbours.append({"service": sid, "owner": owner, "reason": ("shares a team with an affected service but sees no failures"
                                                                     if same_team else "not on the failing path")})
    return {
        "scope": scope, "scope_detail": scope_detail, "target": target,
        "dependency_path": path, "affected_services": affected_services, "affected_routes": affected_routes,
        "journeys": [f"merchant {rt['route'].rsplit('/', 1)[-1]} ({rt['route']})" for rt in affected_routes],
        "user_visible": {"requests": user_total, "failed": user_err, "error_rate": user_rate},
        "internal": {"attempts": attempts, "failed_attempts": failed_attempts, "error_rate": internal_rate},
        "amplification": amplification,
        "canary": {"requests": len(canary_rows), "failed": sum(r.outcome != "success" for r in canary_rows),
                   "error_rate": (sum(r.outcome != "success" for r in canary_rows) / len(canary_rows)) if canary_rows else None},
        "shed": {"requests": len(shed_rows), "rate": (len(shed_rows) / attempts) if attempts else None,
                 "note": "shed requests are real user failures (Section 17 erratum 9) but are not application failures"},
        "shared_waypoint_callers": waypoint_callers,
        "not_affected": neighbours,
    }


def severity(indicator: dict, ladder: list, projection: Optional[dict], blast: dict, attribution_status: str,
             policy: dict) -> dict:
    fired = [t for t in ladder if t.get("fires")]
    burn = indicator.get("burn") or 0
    scope = blast.get("scope")
    within = policy.get("project_page_within_minutes", 5)
    min_burn = policy.get("min_user_visible_burn", 1.0)
    if scope == "none" and not indicator.get("latency_breach"):
        level, reason = "SEV-3", "no measured user-visible impact; recorded as a configuration or health anomaly"
    elif fired:
        t = fired[0]
        level, reason = "SEV-1", (f"tier {t['tier']} fires: {t['windows']} burn {t['long']['burn']:.1f}x and {t['short']['burn']:.1f}x "
                                  f">= {t['threshold']}x on both windows")
    elif scope in ("canary_subset", "single_pod", "single_route", "routes"):
        level, reason = "SEV-2", f"degradation confined to {scope.replace('_', ' ')}" + (f" ({blast['scope_detail']})" if blast.get("scope_detail") else "")
    elif projection and projection["seconds_from_now"] <= within * 60 and scope == "edge_wide":
        level, reason = "SEV-1", (f"edge-wide user-visible burn {burn:.1f}x; tier {projection['tier']} ({projection['windows']}) "
                                  f"fires in {projection['seconds_from_now']} s if sustained "
                                  f"(missing long-window history: {projection['assumption'].replace('_', ' ')}; policy: within {within} min)")
    elif burn >= min_burn:
        level, reason = "SEV-2", f"user-visible burn {burn:.1f}x below every page threshold"
    else:
        level, reason = "SEV-3", f"user-visible burn {burn:.2f}x: no budget burn"
    out = {"impact_severity": level, "severity": level, "reason": reason,
           "page": level == "SEV-1", "thresholds": [{"tier": t["tier"], "threshold": t["threshold"], "windows": t["windows"]} for t in ladder]}
    if attribution_status in ("declined", "needs_review"):
        out["severity"] = "UNATTRIBUTED"
        out["reason"] = f"{reason}; evidence does not yet support a specific cause (impact severity {level})"
    return out
