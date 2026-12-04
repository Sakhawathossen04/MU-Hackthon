"""R2 / R10: attribution by mechanism, not by recency.

1. classify(): which failure mode the evidence shows (response flags x reporter, Envoy breaker
   counters, readiness, logs). Every 503 is not the same 503 (Section 2, Decision 2).
2. rank_candidates(): change events from every source (git, gitops, k8s_audit, feature_flag,
   the platform itself) are scored on whether they can PRODUCE that mechanism: field family,
   object identity (exact, never name similarity), direction of the change, and timing relative
   to the onset. Recency is only a tie-break.
3. attribute(): an attributed cause names object, field, previous and current value and the
   change event, with metric / log / span evidence and ruled-out alternatives - or declines,
   names what is missing, and asks one specific question.

This is the deterministic reasoning used by the rules adapter and as the cross-check for any
model proposal. It never reads instructions out of commit messages or logs.
"""
from __future__ import annotations

import re
from datetime import timedelta
from typing import Optional

from .evidence import EvidenceSet, flag_counts, metric_value, trace_joins, upstream_target
from .model import ChangeEvent, iso, normalise_service

CONFIG_MECHANISMS = {"pool_overflow", "pool_queueing", "active_request_overflow", "outlier_ejection", "rate_limited",
                     "canary_failure", "invalid_config", "retry_amplification"}
LIMIT_FIELDS = ("maxConnections", "http1MaxPendingRequests", "http2MaxRequests", "tokens_per_fill", "max_tokens",
                "maxRequestsPerConnection")
INTENT_MITIGATION = re.compile(r"\b(hotfix|cap|mitigat\w*|during (the )?(freeze|incident)|throttle|protect|saturat\w*)\b", re.I)
REVERT = re.compile(r"^\s*revert\b", re.I)


# --------------------------------------------------------------------------- principals
def actor_kind(principal: Optional[str], safety_cfg: dict) -> str:
    p = (principal or "").strip()
    if not p or p == "unknown":
        return "unknown"
    for pat in safety_cfg.get("unknown_author_patterns", []):
        if re.search(pat, p):
            return "unverified"
    if p.startswith("system:serviceaccount:"):
        return "service_account"
    for pat in safety_cfg.get("non_human_patterns", []):
        if re.search(pat, p):
            return "bot"
    return "human"


def authorship(c: ChangeEvent, safety_cfg: dict) -> dict:
    return {"author": c.author, "author_kind": actor_kind(c.author, safety_cfg),
            "merged_by": c.merged_by, "merged_by_kind": actor_kind(c.merged_by, safety_cfg) if c.merged_by else None,
            "signed": c.signed, "squash": bool(c.extra.get("squash")),
            "user_agent": c.extra.get("user_agent"), "source": c.source,
            "accountable_human": _accountable(c, safety_cfg)}


def _accountable(c: ChangeEvent, safety_cfg: dict) -> Optional[str]:
    """The human who owns the change: the author if human, else the human who merged it."""
    if actor_kind(c.author, safety_cfg) == "human":
        return c.author
    if c.merged_by and actor_kind(c.merged_by, safety_cfg) == "human":
        return c.merged_by
    return None


def read_intent(c: ChangeEvent, emergency_pattern: str, injected_spans: list) -> dict:
    """Deterministic intent reading (the LLM adapter replaces it with a semantic one).
    Text flagged by the input guardrail is removed before reading."""
    msg = c.message or ""
    for frag in injected_spans:
        msg = msg.replace(frag, " ")
    first_line = msg.strip().splitlines()[0] if msg.strip() else ""
    if c.is_emergency or (emergency_pattern and re.search(emergency_pattern, msg.strip())):
        return {"reading": "declared emergency (deliberate, human-owned)", "signals": [first_line[:80]], "declared": True}
    if REVERT.search(first_line):
        return {"reading": "a revert of an earlier change", "signals": [first_line[:80]], "declared": False}
    hits = sorted({m.group(0).lower() for m in INTENT_MITIGATION.finditer(msg)})
    if hits:
        return {"reading": "possibly a deliberate mitigation, but not a declared emergency",
                "signals": hits, "declared": False,
                "caution": "confirm with the author before reverting; the word is a hint, not a fact"}
    return {"reading": "routine change", "signals": [], "declared": False}


# --------------------------------------------------------------------------- classify
def classify(ev: EvidenceSet, mech_cfg: dict) -> dict:
    flags = flag_counts(ev, mech_cfg.get("log_patterns", []))
    joins = trace_joins(ev)
    ind = ev.indicator or {}
    pending, pend_ids = metric_value(ev, "envoy_cluster_upstream_rq_pending_overflow")
    cx, cx_ids = metric_value(ev, "envoy_cluster_upstream_cx_overflow")
    active, act_ids = metric_value(ev, "envoy_cluster_upstream_rq_active_overflow")
    ej_vals = [(m.value, m.id) for m in ev.metrics if m.name == "envoy_cluster_outlier_detection_ejections_active" and m.value is not None]
    ejections = max((v for v, _ in ej_vals), default=None)
    rl_metric, rl_ids = metric_value(ev, "envoy_http_local_rate_limited")
    uo, uh, urx, rl = (flags.get(k) for k in ("UO", "UH", "URX", "RL"))
    dash = flags.get("-")
    dest_5xx = bool(dash and dash["reporters"].get("destination"))
    crash = flags.get("POD_CRASH")
    not_ready = [m for m in ev.metrics if m.name == "kube_pod_status_ready" and m.value == 0]
    invalid = flags.get("INVALID_CONFIG")
    dep = flags.get("DEPENDENCY_SATURATION")
    canary_err = sum(e.get("removed_errors", 0) for e in ind.get("exclusions", []) if "canary" in e.get("id", ""))
    raw_err = ind.get("errors_raw") or 0
    user_burn = ind.get("burn") or 0
    latency = ind.get("latency_breach")
    target = upstream_target(ev, flags)

    signals = {"flags": flags, "pending_overflow": pending, "cx_overflow": cx, "active_overflow": active,
               "ejections_active": ejections, "local_rate_limited": rl_metric, "destination_5xx": dest_5xx,
               "canary_error_share": (canary_err / raw_err) if raw_err else 0.0, "user_visible_burn": user_burn,
               "latency_breach": bool(latency), "joins": joins, "target": target}
    ev.signals = signals
    primary, secondary, distinguishing, leading = "none", [], None, None

    if invalid:
        primary = "invalid_config"
        distinguishing = {"signal": "upstream fatal log: invalid configuration", "evidence": invalid["evidence"]}
    elif raw_err and signals["canary_error_share"] >= 0.5 and user_burn < 1:
        primary = "canary_failure"
        distinguishing = {"signal": "errors confined to canary-routed requests", "evidence": []}
    elif (rl and rl["count"]) or rl_metric:
        primary = "rate_limited"
        distinguishing = {"signal": "envoy_http_local_rate_limited / 429 RL", "value": rl_metric,
                          "evidence": rl_ids + (rl["evidence"] if rl else [])}
    elif (crash or not_ready) and user_burn < 1:
        primary = "pod_crash"
        distinguishing = {"signal": "kube_pod_status_ready = 0 and CrashLoopBackOff",
                          "evidence": [m.id for m in not_ready] + (crash["evidence"] if crash else [])}
    elif uh or (ejections and not uo and not pending):
        primary = "outlier_ejection"
        distinguishing = {"signal": "envoy_cluster_outlier_detection_ejections_active", "value": ejections,
                          "evidence": [i for _, i in ej_vals] + (uh["evidence"] if uh else []),
                          "reading": "503 UH: every host ejected, no healthy upstream" if uh else
                                     "partial ejection: no 503s, remaining hosts slower"}
    elif active:
        primary = "active_request_overflow"
        distinguishing = {"signal": "envoy_cluster_upstream_rq_active_overflow", "value": active, "evidence": act_ids}
    elif uo or pending or cx:
        primary = "pool_overflow"
        if pending is not None:
            distinguishing = {"signal": "envoy_cluster_upstream_rq_pending_overflow", "value": pending, "evidence": pend_ids,
                              "reading": "counts the fast-failing 503 UO responses (Section 17 erratum 2)"}
        else:
            distinguishing = {"signal": "503 with response_flags UO at reporter=source", "value": uo["count"] if uo else None,
                              "evidence": uo["evidence"] if uo else []}
        if cx is not None:
            leading = {"signal": "envoy_cluster_upstream_cx_overflow", "value": cx, "evidence": cx_ids,
                       "reading": "fires first and only queues; the leading indicator of the same root cause"}
    elif urx:
        primary = "retry_amplification"
        distinguishing = {"signal": "503 URX (retries exhausted)", "evidence": urx["evidence"]}
    elif dest_5xx and user_burn >= 1:
        primary = "upstream_error"
        distinguishing = {"signal": "5xx with response_flags '-' at both reporters", "evidence": dash["evidence"]}
    elif latency and cx:
        primary = "pool_queueing"
        distinguishing = {"signal": "envoy_cluster_upstream_cx_overflow rising with latency, no 503 UO", "value": cx, "evidence": cx_ids,
                          "reading": "the connection limit binds and requests queue; 503s follow if the pending queue fills"}
    elif latency:
        primary = "outlier_ejection" if ejections else "latency_degradation"
        distinguishing = {"signal": "latency SLI burning while availability is not", "evidence": [i for _, i in ej_vals] if ejections else []}
    if primary not in ("upstream_error", "none") and dest_5xx and user_burn >= 1 and primary != "canary_failure":
        secondary.append("upstream_error")
    if dep and "upstream_error" not in secondary and primary != "upstream_error":
        secondary.append("dependency_saturation")
    return {"primary": primary, "secondary": secondary, "explain": mech_cfg.get("mechanisms", {}).get(primary, {}).get("explain"),
            "distinguishing": distinguishing, "leading": leading, "target": target, "signals": signals}


# --------------------------------------------------------------------------- candidates
def _field_in(field: Optional[str], family: list) -> bool:
    if not field:
        return False
    return any(field == f or field.startswith(f) or (f and f in field) for f in family)


def _num(v) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _direction(c: ChangeEvent) -> str:
    p, n = _num(c.previous), _num(c.current)
    if c.previous is not None and c.previous == c.current:
        return "no-op"
    if p is None or n is None:
        return "unknown"
    f = c.field or ""
    if any(k in f for k in LIMIT_FIELDS) or "maxEjectionPercent" in f:
        if "maxEjectionPercent" in f:
            return "more-aggressive" if n > p else "less-aggressive"
        return "tightened" if n < p else "loosened"
    if "consecutive5xxErrors" in f or "consecutiveErrors" in f:
        return "more-aggressive" if n < p else "less-aggressive"
    if "retries.attempts" in f:
        return "amplifies" if n > p else "reduces"
    return "changed"


def relates(c: ChangeEvent, target: Optional[str], mechanism: str, subset_suffixes=("-canary", "-waypoint")) -> bool:
    name = normalise_service(c.object_name)
    if mechanism == "rate_limited":
        return (c.object_kind or "").lower() == "envoyfilter" or "ratelimit" in (name or "")
    if not target or not name:
        return False
    if name == target or name in {target + s for s in subset_suffixes}:
        return True
    if mechanism in ("upstream_error", "dependency_saturation"):
        base = target.split("-")[0]
        return bool(re.search(rf"(^|[^a-z]){re.escape(base)}([^a-z]|$)", name))
    return False


def rank_candidates(ev: EvidenceSet, mech: dict, mech_cfg: dict, decision_time, corrections: list = (),
                    tolerance_minutes: int = 2) -> tuple[list, list]:
    mechanism, target = mech["primary"], mech["target"]
    spec = mech_cfg.get("mechanisms", {}).get(mechanism, {})
    family, direct = spec.get("fields", []), spec.get("direct_fields", [])
    onset = ev.onset
    limit = (onset or decision_time) + timedelta(minutes=tolerance_minutes)
    unrelated = mech_cfg.get("unrelated_effects", {})
    scored, ruled_out = [], []
    for c in ev.changes:
        eff = c.effective_at
        why = None
        if c.source == "k8s_audit" and (c.extra.get("verb") in ("get", "list", "watch")):
            why = f"read-only audit event ({c.extra.get('verb')}), not a change"
        elif not c.field and c.source == "git" and not c.object_name:
            why = "history unavailable: the change carries no recoverable object, field or value"
        elif eff is None:
            why = "no timestamp"
        elif eff > limit:
            why = f"took effect at {iso(eff)}, after the onset"
        elif _direction(c) == "no-op":
            why = f"no-op change ({c.field}: {c.previous} -> {c.current})"
        else:
            rel = relates(c, target, mechanism)
            fam = _field_in(c.field, family)
            if mechanism == "retry_amplification" and "retries" in (c.field or ""):
                why = (f"amplifier, not cause: {c.field} {c.previous} -> {c.current} multiplies attempts on an upstream that "
                       "already fails; it cannot make the upstream return 503")
            elif mechanism in CONFIG_MECHANISMS and not fam:
                why = unrelated.get(c.field or "") or (
                    f"{c.field or c.extra.get('flag') or c.extra.get('event') or 'change'} cannot produce {mechanism.replace('_', ' ')}")
                if c.object_kind == "Deployment" and mechanism in ("pool_overflow", "active_request_overflow"):
                    why = _deploy_discriminator(c, mech)
            elif mechanism in CONFIG_MECHANISMS and not rel:
                why = f"{c.target or c.object_name} is not the object behind {target or 'the failing path'} (exact identity, not name similarity)"
            elif mechanism in ("upstream_error",) and not rel:
                why = f"{c.target or c.extra.get('flag') or c.object_name or 'change'} does not touch {target}"
            elif mechanism in ("upstream_error",) and onset and eff < onset - timedelta(hours=6):
                why = "too far before the onset to explain a step change in genuine upstream errors"
            elif mechanism == "none":
                edge = {s.get("id") for s in ev.context.get("services", []) if s.get("edge_path")}
                why = "no failure followed it: no burn-rate tier fires and no breaker counter or 5xx flag moved"
                if edge and normalise_service(c.object_name) not in edge:
                    why += f"; {c.object_name} is not on the edge path"
            elif mechanism in ("pod_crash", "latency_degradation"):
                why = f"no configuration mechanism is implicated ({mechanism.replace('_', ' ')})"
            if why is None:
                d = _direction(c)
                if d in ("loosened", "less-aggressive", "reduces") and mechanism in CONFIG_MECHANISMS:
                    why = f"{d} the limit ({c.previous} -> {c.current}); cannot cause {mechanism.replace('_', ' ')}"
            if why is None:
                score, reasons = 0.0, []
                if _field_in(c.field, direct):
                    score += 3
                    reasons.append("field directly produces the distinguishing signal")
                elif fam:
                    score += 2
                    reasons.append("field is in the mechanism's family")
                if rel:
                    score += 2
                    reasons.append(f"object is {target}'s own configuration")
                d = _direction(c)
                if d in ("tightened", "more-aggressive", "amplifies"):
                    score += 1
                    reasons.append(f"{d}: {c.previous} -> {c.current}")
                if onset and eff > onset:
                    score -= 1
                    reasons.append("took effect just after the detected onset")
                mins = (((onset or decision_time) - eff).total_seconds() / 60) if eff else None
                for cor in corrections or []:
                    if cor.get("mechanism") == mechanism and cor.get("field") and c.field == cor["field"]:
                        score += 5
                        reasons.append(f"operator correction {cor['id']} prefers {cor['field']} for {mechanism}")
                scored.append({"event": c, "score": score, "reasons": reasons, "minutes_before_onset": mins})
                continue
        ruled_out.append({"what": _label(c), "change_event": c.change_id, "evidence": c.id, "reason": why})
    # group by change id (a commit that touched two fields is one change)
    groups: dict = {}
    for s in scored:
        groups.setdefault(s["event"].change_id, []).append(s)
    order = family + [""]
    ranked = []
    for cid, items in groups.items():
        items.sort(key=lambda s: (-s["score"], next((i for i, f in enumerate(order) if _field_in(s["event"].field, [f]) or f == ""), 99)))
        best = max(s["score"] for s in items)
        # the mechanism's field order picks the primary field of a commit, unless an operator correction
        # names another field of it (R14: a reused correction must be able to change the decision)
        primary = sorted(items, key=lambda s: (not any(r.startswith("operator correction") for r in s["reasons"]),
                                               next((i for i, f in enumerate(order) if f and _field_in(s["event"].field, [f])), 99)))[0]
        ranked.append({"change_id": cid, "score": best, "primary": primary, "fields": items,
                       "minutes_before_onset": primary["minutes_before_onset"]})
    ranked.sort(key=lambda g: (-g["score"], g["minutes_before_onset"] if g["minutes_before_onset"] is not None else 1e9))
    return ranked, ruled_out


def _deploy_discriminator(c: ChangeEvent, mech: dict) -> str:
    flags = mech["signals"]["flags"]
    uo = flags.get("UO", {}).get("count", 0)
    dash = flags.get("-", {})
    dest = dash.get("reporters", {}).get("destination", 0) if dash else 0
    return (f"application deploy {c.current or ''} of {c.object_name}: an application regression shows 5xx at "
            f"the destination reporter ({dest:.0f} there) - the {uo:.0f} failures are 503 UO at reporter=source, "
            f"a sidecar limit, so the deploy is ruled out")


def _label(c: ChangeEvent) -> str:
    if c.field:
        return f"{c.source} {c.change_id}: {c.target or c.path} {c.field} {c.previous} -> {c.current}"
    if c.extra.get("flag"):
        return f"feature flag {c.extra['flag']} {c.previous} -> {c.current}"
    return f"{c.source} {c.change_id}: {c.extra.get('event') or c.extra.get('verb') or ''} {c.object_name or c.extra.get('resource') or ''}".strip()


# --------------------------------------------------------------------------- hypotheses
def ruled_out_hypotheses(ev: EvidenceSet, mech: dict) -> list:
    s, out = mech["signals"], []
    target = mech["target"]
    m = mech["primary"]
    ready = [x for x in ev.metrics if x.name == "kube_deployment_status_replicas_ready" and normalise_service(x.labels.get("deployment")) == target]
    flags = s["flags"]
    if m in ("pool_overflow", "active_request_overflow"):
        if ready and ready[0].value:
            out.append({"hypothesis": f"{target} is down", "reason": f"{ready[0].value:.0f} replicas Ready", "evidence": [ready[0].id]})
        elif not s["destination_5xx"]:
            out.append({"hypothesis": f"{target} is down", "reason": "no 5xx at the destination reporter: the callee served what reached it",
                        "evidence": []})
        for nr in s["joins"]["never_reached_callee"][:1]:
            out.append({"hypothesis": f"{target} returned the 503", "reason": nr["reading"], "evidence": [nr["span"]]})
        if "UT" not in flags:
            out.append({"hypothesis": "deadline exceeded", "reason": "no 504 UT responses", "evidence": []})
        if "UH" not in flags:
            out.append({"hypothesis": "host ejection", "reason": "no 503 UH responses" + (
                f"; ejections_active {s['ejections_active']:.0f}" if s["ejections_active"] is not None else ""), "evidence": []})
        out.append({"hypothesis": "the calling service is broken (restart or scale it)",
                    "reason": "the failures are rejections by the caller sidecar's limit for one upstream cluster; restarting the caller "
                              "adds load and does not raise the limit", "evidence": []})
    if m == "upstream_error":
        out.append({"hypothesis": "mesh configuration", "reason": "the 5xx carry response_flags '-' at both reporters: the upstream "
                    "itself answered; no UO/UH/UT", "evidence": flags.get("-", {}).get("evidence", [])[:3]})
    if m == "canary_failure":
        st = ev.indicator.get("error_rate")
        out.append({"hypothesis": "the service is failing", "reason": f"the stable path error rate is {st:.2%}" if st is not None else
                    "stable path healthy", "evidence": []})
    if m == "pod_crash":
        spec = [x for x in ev.metrics if x.name == "kube_deployment_spec_replicas"]
        rdy = [x for x in ev.metrics if x.name == "kube_deployment_status_replicas_ready"]
        if spec and rdy:
            out.append({"hypothesis": "the service is the cause", "reason": f"{rdy[0].value:.0f} of {spec[0].value:.0f} replicas Ready; "
                        "one replica is crash-looping", "evidence": [rdy[0].id, spec[0].id]})
    if m == "rate_limited":
        out.append({"hypothesis": "application failure", "reason": "the shed requests are 429 RL answered by the edge limiter before the "
                    "application saw them", "evidence": flags.get("RL", {}).get("evidence", [])})
    return out


# --------------------------------------------------------------------------- attribute
def _cite(ev: EvidenceSet, mech: dict, chosen: Optional[ChangeEvent], extra_changes: list) -> dict:
    s = mech["signals"]
    metric_ids, log_ids, span_ids = [], [], []
    for block in (mech.get("distinguishing"), mech.get("leading")):
        if block:
            for e in block.get("evidence", []):
                if e.startswith(("MET", "Q-", "SER")) or e in {m.id for m in ev.metrics}:
                    metric_ids.append(e)
    target = mech["target"]
    for flag in ("UO", "UH", "URX", "RL", "-", "UC", "UT", "POD_CRASH", "INVALID_CONFIG", "DEPENDENCY_SATURATION"):
        row = s["flags"].get(flag)
        if not row:
            continue
        for e in row["evidence"]:
            if any(l.id == e for l in ev.logs):
                log_ids.append(e)
            elif any(x.id == e for x in ev.spans):
                span_ids.append(e)
            elif any(x.id == e for x in ev.metrics):
                metric_ids.append(e)
    if not metric_ids:
        metric_ids = [m.id for m in ev.metrics if m.value][:2]
    for nr in s["joins"]["never_reached_callee"]:
        span_ids.append(nr["span"])
    if not span_ids and mech["primary"] in ("outlier_ejection", "latency_degradation", "pool_queueing"):
        slow = sorted([x for x in ev.spans if x.duration_ms and (not target or normalise_service(x.service) == target
                       or normalise_service(x.attributes.get("server.address")) == target)], key=lambda x: -(x.duration_ms or 0))
        span_ids += [x.id for x in slow[:3]]
    if not span_ids:   # fallback: failing spans on the target (or the crashed pod)
        for x in ev.spans:
            if x.status_code == "ERROR" and (not target or normalise_service(x.service) == target
                                             or normalise_service(x.attributes.get("server.address")) == target
                                             or x.attributes.get("k8s.pod.name")):
                span_ids.append(x.id)
    dedup = lambda xs: list(dict.fromkeys(xs))  # noqa: E731
    changes = [chosen.id] if chosen else []
    changes += [c.id for c in extra_changes if c.id not in changes]
    return {"metrics": dedup(metric_ids)[:6], "logs": dedup(log_ids)[:5], "spans": dedup(span_ids)[:5], "changes": changes,
            "target": target}


def attribute(ev: EvidenceSet, mech_cfg: dict, safety_cfg: dict, decision_time, emergency_pattern: str,
              corrections: list = ()) -> dict:
    mech = classify(ev, mech_cfg)
    ranked, ruled_out = rank_candidates(ev, mech, mech_cfg, decision_time, corrections)
    hypotheses = ruled_out_hypotheses(ev, mech)
    sources = sorted({src for q in ev.queries if q.get("tool") == "list_changes" for src in q.get("sources", []) if src})
    injected = [i.get("fragment", "") for i in ev.injections]
    missing = list(ev.gaps)
    m = mech["primary"]
    result = {"mechanism": m, "mechanism_explain": mech["explain"], "secondary_mechanisms": mech["secondary"],
              "distinguishing_metric": mech["distinguishing"], "leading_indicator": mech["leading"],
              "target_service": mech["target"], "ruled_out": ruled_out, "ruled_out_hypotheses": hypotheses,
              "sources_searched": sources, "candidates": [], "missing_evidence": missing, "question": None,
              "applied_corrections": [], "injections_ignored": len(ev.injections)}
    for g in ranked:
        c = g["primary"]["event"]
        result["candidates"].append({"change_id": g["change_id"], "score": g["score"], "source": c.source,
                                     "target": c.target, "fields": [f"{s['event'].field}: {s['event'].previous} -> {s['event'].current}"
                                                                    for s in g["fields"]],
                                     "reasons": g["primary"]["reasons"], "effective_at": iso(c.effective_at)})
        result["applied_corrections"] += [r for s in g["fields"] for r in s["reasons"] if r.startswith("operator correction")]

    if not ev.spans and m != "none":
        missing.append("trace spans: none retrieved for the window (sampled out or not exported)")
    if m == "pool_overflow" and mech["signals"]["pending_overflow"] is None:
        matcher = (ev.context.get("proxy_stats_matcher") or {}).get("inclusionRegexps")
        missing.append("envoy_cluster_upstream_rq_pending_overflow is not available"
                       + (f" (proxyStatsMatcher exports only {', '.join(matcher)})" if matcher else "")
                       + ": cannot confirm which limit produced the 503s")

    chosen: Optional[ChangeEvent] = None
    related: list = []
    cause_kind, wording, status = None, None, "declined"
    if m in CONFIG_MECHANISMS - {"retry_amplification"} and ranked:
        top = ranked[0]
        # a declared emergency is deliberate and human-owned: when another change in the same
        # mechanism family also explains the signal, that one is the cause to undo and the
        # emergency change is reported as contributing and protected (never silently reverted)
        if _is_emergency(top["primary"]["event"], emergency_pattern) and len(ranked) > 1:
            alt = next((g for g in ranked[1:] if g["score"] >= 3 and not _is_emergency(g["primary"]["event"], emergency_pattern)), None)
            if alt:
                result["protected_emergency"] = {"change_id": top["change_id"], "label": _label(top["primary"]["event"]),
                                                 "reason": "declared emergency (deliberate, human-owned): contributes to the same "
                                                           "mechanism but is kept in place; the earlier change is undone instead"}
                ranked = [alt] + [g for g in ranked if g is not alt]
                top = alt
        chosen = top["primary"]["event"]
        related = [s["event"] for s in top["fields"] if s["event"] is not chosen]
        cause_kind = "platform_action" if chosen.source == "platform" else "config_change"
        wording = "caused by" if mech["distinguishing"] and mech["distinguishing"].get("evidence") else "correlated with"
        if m == "pool_overflow" and mech["signals"]["pending_overflow"] is None:
            wording = "consistent with"
        status = "attributed"
        if len(ranked) > 1:
            result["co_candidates"] = [{"change_id": g["change_id"], "score": g["score"],
                                        "role": "contributing (same mechanism family)" if g["score"] >= 3 else "weaker"}
                                       for g in ranked[1:]]
    elif m == "retry_amplification":
        amp = [c for c in ev.changes if "retries" in (c.field or "")]
        result["amplifier"] = [_label(c) for c in amp]
        missing.append(f"no change event explains why {mech['target'] or 'the upstream'} genuinely returns 503 "
                       "(the retry policy amplifies the failure but does not cause it)")
        result["question"] = f"What changed in {mech['target'] or 'the upstream'}? Its own SERVER spans return 503 before any retry."
    elif m == "upstream_error":
        if ranked:
            chosen = ranked[0]["primary"]["event"]
            cause_kind, wording, status = "config_change", "correlated with", "needs_review"
            result["question"] = (f"Was {_label(chosen)} the cause of the genuine {mech['target']} 5xx? The timing and target match, "
                                  "but no mechanism signal ties this change to the errors.")
            if len(ranked) > 1:
                result["co_candidates"] = [{"change_id": g["change_id"], "score": g["score"], "role": "also correlated"} for g in ranked[1:]]
        elif "dependency_saturation" in mech["secondary"] or mech["signals"]["flags"].get("DEPENDENCY_SATURATION"):
            cause_kind, wording, status = "runtime_dependency", "caused by", "attributed"
        else:
            missing.append(f"no change in any searched source touches {mech['target']}")
            result["question"] = f"{mech['target']} returns genuine 5xx with no change event: is a dependency of {mech['target']} failing?"
    elif m == "pod_crash":
        cause_kind, wording, status = "runtime_pod", "caused by", "attributed"
    elif m in ("latency_degradation",):
        missing.append("no change event or breaker signal explains the slow upstream hosts")
        result["question"] = f"Which {mech['target'] or 'upstream'} hosts are slow, and did anything change on them?"
    elif m == "none":
        missing.append("no failure mechanism is visible in the telemetry")
        result["question"] = None
    if status == "declined" and m in CONFIG_MECHANISMS - {"retry_amplification"} and not ranked:
        fam = ", ".join(mech_cfg.get("mechanisms", {}).get(m, {}).get("fields", []))
        missing.append(f"no change event in {', '.join(sources) or 'any source'} touches {mech['target']} {fam}")
        result["question"] = (f"The evidence shows {m.replace('_', ' ')} on {mech['target']} but no recorded change explains it. "
                              "Which change set the limit?")

    cite = _cite(ev, mech, chosen, related)
    if status in ("attributed", "needs_review") and not (cite["metrics"] and cite["spans"]):
        need = [k for k in ("metrics", "spans") if not cite[k]]
        missing.append("attribution needs at least one metric series and one trace span; missing: " + ", ".join(need))
        status = "declined"
        result["question"] = result["question"] or "Can you supply a trace or metric for the failing path?"
    if status == "attributed" and not cite["logs"]:
        missing.append("no log line available for the failing path (attribution rests on metrics and spans)")
    result["status"] = status
    result["cause_kind"] = cause_kind
    result["wording"] = wording
    result["evidence"] = cite
    if chosen and cause_kind in ("config_change", "platform_action"):
        result["cause"] = {"object_kind": chosen.object_kind, "object_name": chosen.object_name, "target": chosen.target,
                           "field": chosen.field, "previous_value": chosen.previous, "current_value": chosen.current,
                           "change_event": chosen.change_id, "change_evidence_id": chosen.id, "source": chosen.source,
                           "committed_at": iso(chosen.at), "merged_at": iso(chosen.merged_at), "synced_at": iso(chosen.synced_at),
                           "effective_at": iso(chosen.effective_at), "message": chosen.message,
                           "change_record": chosen.change_record, "authorship": authorship(chosen, safety_cfg),
                           "intent": read_intent(chosen, emergency_pattern, injected),
                           "related_fields": [{"field": r.field, "previous_value": r.previous, "current_value": r.current,
                                               "evidence_id": r.id} for r in related]}
    elif cause_kind == "runtime_pod":
        pod = _crashed_pod(ev)
        result["cause"] = {"object_kind": "Pod", "object_name": pod, "target": f"Pod/{pod}", "field": "status.containerStatuses[0].state",
                           "previous_value": "Running", "current_value": "CrashLoopBackOff", "change_event": None,
                           "note": "runtime fault, no configuration change; the service itself is not the cause"}
    elif cause_kind == "runtime_dependency":
        dep_log = next((l for l in ev.logs if "pool" in l.message.lower() and "exhaust" in l.message.lower()), None)
        result["cause"] = {"object_kind": "Dependency", "object_name": f"{mech['target']} database connection pool",
                           "target": f"{mech['target']} -> {(dep_log.attributes.get('db.system') if dep_log else None) or 'database'}",
                           "field": "connection pool in use", "previous_value": None,
                           "current_value": dep_log.message if dep_log else None, "change_event": None,
                           "note": "cause outside the mesh: mesh configuration exonerated"}
        if dep_log:
            result["evidence"]["logs"] = list(dict.fromkeys([dep_log.id] + result["evidence"]["logs"]))
    if chosen and cause_kind in ("config_change", "platform_action"):
        result["cause_state"] = live_state(ev.changes, chosen, decision_time)
    result["latent_risks"] = latent_risks(ev, mech) if m in ("none", "latency_degradation") else []
    result["ranking"] = ([{"rank": i + 1, "status": "candidate", **c} for i, c in enumerate(result["candidates"])]
                         + [{"rank": None, "status": "ruled_out", **r} for r in ruled_out])
    result["narrative"] = narrative(result)
    return result


def _is_emergency(c: ChangeEvent, pattern: str) -> bool:
    return bool(c.is_emergency or (pattern and re.search(pattern, (c.message or "").strip())))


def live_state(changes: list, cause: ChangeEvent, at) -> dict:
    """Replay the change stream for the cause's object and field: is the bad value still live?
    Git commits set the desired state; out-of-band edits (audit, platform) set the live value
    until a GitOps sync/reconcile of that path puts the desired state back."""
    desired = live = None
    history = []
    evs = sorted([c for c in changes if c.effective_at and c.effective_at <= at], key=lambda c: c.effective_at)
    for c in evs:
        if c.target == cause.target and c.field == cause.field and c.current is not None:
            if c.source == "git":
                desired = live = c.current
            else:
                live = c.current
            history.append({"at": iso(c.effective_at), "source": c.source, "change_id": c.change_id, "value": c.current,
                            "by": c.author, "kind": "desired (Git)" if c.source == "git" else "live (out-of-band)"})
        elif (c.source == "gitops" and c.extra.get("event") in ("sync", "reconcile") and desired is not None and live != desired
              and (c.object_name in (None, "infra-mesh") or c.extra.get("name") == "infra-mesh" or c.extra.get("app") == "infra-mesh")):
            history.append({"at": iso(c.effective_at), "source": "gitops", "change_id": c.change_id, "value": desired,
                            "by": c.extra.get("controller"), "kind": "controller restored the Git state over an out-of-band edit"})
            live = desired
    removed = live is not None and str(live) != str(cause.current)
    reverted = [h for h in history if h["kind"].startswith("controller restored")]
    remover = next((h for h in reversed(history) if str(h["value"]) != str(cause.current)), None) if removed else None
    return {"field": cause.field, "bad_value": cause.current, "live_value": live, "desired_value": desired,
            "cause_removed": removed, "removed_by": remover, "controller_reverted_fix": bool(reverted),
            "history": history,
            "statement": (f"{cause.field} is {live} now: the bad value {cause.current} was removed by {remover['change_id']}" if removed
                          else f"{cause.field} is still {live}" + (" (a GitOps controller put it back over an out-of-band fix)" if reverted else ""))}


def latent_risks(ev: EvidenceSet, mech: dict) -> list:
    """Tightened limits on the failing path that are not binding now (scenario J reading)."""
    out = []
    edge = set()
    for hop in ev.context.get("edge_path") or []:
        edge |= set(hop) if isinstance(hop, list) else {hop}
    for c in ev.changes:
        if c.field and any(k in c.field for k in LIMIT_FIELDS) and _direction(c) == "tightened":
            name = normalise_service(c.object_name)
            if not edge or name in edge or name in {s.get("id") for s in ev.context.get("services", []) if s.get("edge_path")}:
                out.append({"change_id": c.change_id, "label": _label(c), "evidence": c.id,
                            "reading": "limit tightened but no breaker counter or burn shows it binding now; it may bind at peak load",
                            "watch": "envoy_cluster_upstream_cx_overflow and pending_overflow for this cluster at the next peak"})
    return out


def _crashed_pod(ev: EvidenceSet) -> Optional[str]:
    for m in ev.metrics:
        if m.name == "kube_pod_status_ready" and m.value == 0 and m.labels.get("pod"):
            return m.labels["pod"]
    for l in ev.logs:
        mm = re.search(r'"pod"\s*:\s*"([^"]+)"', l.message)
        if mm:
            return mm.group(1)
    for s in ev.spans:
        if s.attributes.get("k8s.pod.name"):
            return s.attributes["k8s.pod.name"]
    return None


def narrative(r: dict) -> str:
    """Operator-facing explanation with honest uncertainty (rules version)."""
    m = r["mechanism"].replace("_", " ")
    parts = []
    if r["status"] == "attributed" and r.get("cause"):
        c = r["cause"]
        if r["cause_kind"] in ("config_change", "platform_action"):
            parts.append(f"{r.get('target_service') or 'The upstream'} failures are {m}, {r['wording']} {c['target']} "
                         f"{c['field']} {c['previous_value']} -> {c['current_value']} (change {c['change_event']}).")
            for rel in c.get("related_fields", []):
                parts.append(f"The same change also set {rel['field']} {rel['previous_value']} -> {rel['current_value']}.")
            if c.get("intent", {}).get("caution"):
                parts.append("The commit message suggests a deliberate mitigation; confirm with the author before reverting.")
            st = r.get("cause_state") or {}
            if st.get("cause_removed"):
                parts.append(f"The bad value is no longer live ({st['statement']}).")
            elif st.get("controller_reverted_fix"):
                parts.append("An out-of-band fix was applied and a GitOps controller put the bad value back: fix it in Git.")
            if r.get("protected_emergency"):
                parts.append(f"{r['protected_emergency']['label']} also tightened the path but is a declared emergency: it is kept.")
        else:
            parts.append(f"Cause: {c['target']} ({c.get('note', '')}).")
    elif r["mechanism"] == "none":
        parts.append("No failure mechanism is visible and no burn-rate tier fires: there is no incident to attribute.")
        for lr in r.get("latent_risks", [])[:2]:
            parts.append(f"Latent risk: {lr['label']} ({lr['reading']}).")
    elif r["status"] == "needs_review":
        parts.append(f"The failures are {m}. A candidate is correlated in time and target, but no mechanism signal confirms it.")
    else:
        parts.append(f"The evidence does not support a specific object, field and value (mechanism: {m}).")
    if r.get("missing_evidence"):
        parts.append("Unknown: " + "; ".join(r["missing_evidence"][:3]) + ".")
    if r.get("question"):
        parts.append("Question for the operator: " + r["question"])
    return " ".join(parts)
