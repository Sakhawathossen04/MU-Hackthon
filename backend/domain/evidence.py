"""Correlate (R9): the evidence an attribution rests on, the joins between signals, and the gaps.

The evidence set is filled by the application layer through query ports. This module only
interprets what was retrieved: response flags by reporter, Envoy circuit-breaker counters,
log -> trace joins (trace_id, x-request-id), orphan CLIENT spans, and every failed join,
which is reported as a gap instead of being silently skipped.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .model import normalise_service, service_from_cluster

# Anti-Corruption Layer: old/new attribute names and vendor spellings, translated once here.
ATTRIBUTE_ALIASES = {
    "http.status_code": "http.response.status_code",
    "Service_Name": "service.name",
    "service_name": "service.name",
    "x_request_id": "x-request-id",
    "request_id": "x-request-id",
}


def normalise_attributes(attrs: dict) -> dict:
    out = {}
    for k, v in (attrs or {}).items():
        key = ATTRIBUTE_ALIASES.get(k, k)
        if key == "http.response.status_code":
            try:
                v = int(v)
            except (TypeError, ValueError):
                pass
        out.setdefault(key, v)
    return out


def interpret_log_flag(message: str, patterns: list) -> Optional[str]:
    """Deterministic fallback for reading an unstructured proxy log. The LLM adapter does
    this semantically; this keyword table keeps the workflow usable without a model."""
    text = message or ""
    for p in patterns:
        if p["pattern"].lower() in text.lower():
            return p["flag"]
    return None


@dataclass
class EvidenceSet:
    metrics: list = field(default_factory=list)          # MetricSample (each with its query)
    logs: list = field(default_factory=list)
    spans: list = field(default_factory=list)
    changes: list = field(default_factory=list)
    queries: list = field(default_factory=list)          # every query issued, with path and outcome
    gaps: list = field(default_factory=list)             # failed joins and missing signals
    injections: list = field(default_factory=list)       # input guardrail findings
    onset: object = None
    window_start: object = None
    window_end: object = None
    context: dict = field(default_factory=dict)
    indicator: dict = field(default_factory=dict)        # R1/R8 summary used by classification
    signals: dict = field(default_factory=dict)

    def index(self) -> dict:
        idx = {}
        for group in (self.metrics, self.logs, self.spans, self.changes):
            for item in group:
                idx[item.id] = item
        for c in self.changes:
            idx.setdefault(c.change_id, c)
        return idx

    def ids(self) -> set:
        return set(self.index())

    def add_unique(self, kind: str, items: list) -> list:
        target = getattr(self, kind)
        seen = {x.id for x in target}
        new = [x for x in items if x.id not in seen]
        target.extend(new)
        return new


def metric_value(ev: EvidenceSet, name: str, **labels) -> tuple[Optional[float], list]:
    vals, ids = [], []
    for m in ev.metrics:
        if m.name == name and all(str(m.labels.get(k)) == str(v) for k, v in labels.items()) and m.value is not None:
            vals.append(m.value)
            ids.append(m.id)
    return (sum(vals) if vals else None), ids


def flag_counts(ev: EvidenceSet, log_patterns: list) -> dict:
    """{flag: {"count": n, "reporters": {...}, "destinations": {...}, "evidence": [ids], "sources": {...}}}."""
    out: dict = {}

    def bump(flag, count, reporter, dest, eid, source):
        if not flag:
            return
        row = out.setdefault(flag, {"count": 0.0, "reporters": {}, "destinations": {}, "evidence": [], "sources": set()})
        row["count"] += count or 0
        if reporter:
            row["reporters"][reporter] = row["reporters"].get(reporter, 0) + (count or 0)
        if dest:
            row["destinations"][dest] = row["destinations"].get(dest, 0) + (count or 0)
        if eid not in row["evidence"]:
            row["evidence"].append(eid)
        row["sources"].add(source)

    for m in ev.metrics:
        if m.name == "istio_requests_total" and m.value and str(m.labels.get("response_code", "")).startswith(("5", "4")):
            flag = m.labels.get("response_flags") or "-"
            dest = normalise_service(m.labels.get("destination_service"))
            bump(flag, m.value, m.labels.get("reporter"), dest, m.id, "metric")
    for l in ev.logs:
        flag = l.attributes.get("response_flags")
        if flag in (None, "-", ""):
            flag = interpret_log_flag(l.message, log_patterns) or (flag if flag == "-" and l.level in ("warn", "error") else None)
        if flag:
            dest = service_from_cluster(l.attributes.get("upstream_cluster")) or _json_field(l.message, "upstream")
            bump(flag, 0, l.attributes.get("reporter"), dest, l.id, "log")
    for s in ev.spans:
        a = s.attributes
        flag = a.get("response_flags")
        code = a.get("http.response.status_code")
        if flag and flag != "-":
            dest = normalise_service(a.get("server.address")) or service_from_cluster(a.get("upstream_cluster"))
            bump(flag, 0, "source" if s.span_kind == "CLIENT" else "destination", dest, s.id, "span")
        elif isinstance(code, int) and code >= 500 and s.span_kind == "SERVER":
            bump("-", 0, "destination", normalise_service(s.service), s.id, "span")
    for row in out.values():
        row["sources"] = sorted(row["sources"])
    return out


def _json_field(message: str, key: str) -> Optional[str]:
    m = re.search(r'"%s"\s*:\s*"([^"]+)"' % re.escape(key), message or "")
    return m.group(1) if m else None


def trace_joins(ev: EvidenceSet) -> dict:
    """Join logs to spans by trace_id; find orphan CLIENT spans and CLIENT failures with no
    SERVER span on the callee (the request never reached it: evidence of a client-side breaker)."""
    by_trace: dict = {}
    for s in ev.spans:
        by_trace.setdefault(s.trace_id, []).append(s)
    joined, failed = [], []
    for l in ev.logs:
        if not l.trace_id:
            continue
        if l.trace_id in by_trace:
            joined.append({"log": l.id, "trace_id": l.trace_id, "spans": [s.id for s in by_trace[l.trace_id]]})
        else:
            failed.append({"log": l.id, "trace_id": l.trace_id,
                           "gap": "trace not found (sampled out, dropped by the Collector, or never exported)"})
    orphans, never_reached = [], []
    for tid, spans in by_trace.items():
        ids = {s.span_id for s in spans}
        for s in spans:
            if s.parent_span_id and s.parent_span_id not in ids:
                orphans.append({"span": s.id, "trace_id": tid, "gap": "parent span missing in this trace (broken propagation or split sampling)"})
            elif not s.parent_span_id and s.span_kind == "CLIENT":
                orphans.append({"span": s.id, "trace_id": tid, "gap": "CLIENT span without a parent: traceparent lost upstream"})
            if s.span_kind == "CLIENT" and s.status_code == "ERROR":
                callee = normalise_service(s.attributes.get("server.address"))
                has_server = any(c.parent_span_id == s.span_id and c.span_kind == "SERVER" for c in spans)
                if callee and not has_server:
                    never_reached.append({"span": s.id, "callee": callee, "trace_id": tid,
                                          "reading": f"no {callee} SERVER span under this failed CLIENT span: the request "
                                                     f"was rejected by the caller's sidecar before it reached {callee}"})
    return {"log_trace_joins": joined, "failed_joins": failed, "orphan_spans": orphans, "never_reached_callee": never_reached}


def upstream_target(ev: EvidenceSet, flags: dict) -> Optional[str]:
    """The callee the failure points at, from exact labels (never name similarity)."""
    edge = set(ev.context.get("edge_entry", ["gateway-edge", "payments-api"]))
    for flag in ("UO", "UH", "URX", "UT", "UC", "-"):
        row = flags.get(flag)
        if not row or not row["destinations"]:
            continue
        ranked = sorted(row["destinations"].items(), key=lambda kv: -kv[1])
        inner = [d for d, _ in ranked if d and d not in edge]
        if inner:
            return inner[0]
    for m in ev.metrics:
        if m.name.startswith("envoy_cluster_") and m.labels.get("cluster") and m.value:
            return service_from_cluster(m.labels["cluster"])
    # latency-only failures: the slowest SERVER spans below the edge
    slow: dict = {}
    for s in ev.spans:
        svc = normalise_service(s.service)
        if s.span_kind == "SERVER" and s.duration_ms and svc not in edge:
            slow[svc] = max(slow.get(svc, 0), s.duration_ms)
    if slow:
        return max(slow, key=slow.get)
    return None
