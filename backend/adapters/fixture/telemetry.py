"""Fixture adapters for the telemetry ports (MetricsQuery, LogQuery, TraceQuery, ChangeEventSource).

They evaluate the same PromQL / LogQL / TraceQL subset the live adapters send to Prometheus,
Loki and Tempo, so evidence links always carry a real query string. Part I metric series are
window totals: a matching series is returned as-is with its original ID. Part II counters are
cumulative: increase() handles counter resets and scrape gaps exactly like the R8 evaluator.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from backend.domain.model import LogLine, MetricSample, Span, TelemetryBundle, digest, iso
from backend.domain.query import QueryError, parse_logql, parse_promql, parse_traceql
from backend.domain.slo72 import increases


class FixtureTelemetry:
    """One object implements the four telemetry ports over one loaded bundle."""

    def __init__(self, bundle: TelemetryBundle, name: str = "fixture"):
        self.bundle = bundle
        self.name = name
        self.queries_served = 0

    # ---------------------------------------------------------------- MetricsQuery
    def health(self) -> dict:
        return {"adapter": self.name, "ok": True, "source": self.bundle.source}

    def request_observations(self) -> list:
        return self.bundle.requests

    def counters(self) -> list:
        return self.bundle.counters

    def query(self, promql: str, at: Optional[datetime] = None) -> list:
        self.queries_served += 1
        q = parse_promql(promql)
        at = at or self.bundle.window_end
        if self.bundle.metrics and not self.bundle.counters:
            out = []
            for m in self.bundle.metrics:
                if q.selector.matches(m.name, m.labels):
                    out.append(MetricSample(m.id, m.name, m.labels, m.window_start, m.window_end, m.value, query=q.text,
                                            source=self.name))
            return out
        rng = q.range_s or 60
        groups: dict = {}
        for c in self.bundle.counters:
            if not q.selector.matches(c.name, c.labels):
                continue
            end_i = int((at - c.start).total_seconds() // c.step_seconds)
            end_i = max(0, min(end_i, len(c.values)))
            start_i = max(0, end_i - rng // c.step_seconds)
            if c.kind == "gauge" or q.func in ("max_over_time", "avg_over_time") or not q.func:
                vals = [v for v in c.values[start_i:end_i] if v is not None]
                if not vals:
                    continue
                val = max(vals) if q.func != "avg_over_time" else sum(vals) / len(vals)
                if not q.func:
                    val = vals[-1]
            else:
                inc, _ = increases(c)
                window = [v for v in inc[start_i:end_i] if v is not None]
                val = sum(window)
                if q.func == "rate":
                    val = val / rng
            key = tuple((k, c.labels.get(k)) for k in q.by) if q.agg else tuple(sorted(c.labels.items()))
            g = groups.setdefault(key, {"labels": dict(key) if q.agg else dict(c.labels), "values": [], "series": []})
            g["values"].append(val)
            g["series"].append(c.id)
        out = []
        for key, g in groups.items():
            vals = g["values"]
            if q.agg == "max":
                v = max(vals)
            elif q.agg == "min":
                v = min(vals)
            else:
                v = sum(vals)
            out.append(MetricSample("Q-" + digest(q.text, key, iso(at), n=10), q.selector.name or "", g["labels"],
                                    at - timedelta(seconds=rng), at, v, query=q.text, source=self.name))
        return out

    # ---------------------------------------------------------------- LogQuery
    def query_logs(self, logql: str, limit: int = 100) -> list:
        self.queries_served += 1
        q = parse_logql(logql)
        import re
        out = []
        for l in self.bundle.logs:
            labels = {"service": l.service, "level": l.level, **{k.replace(".", "_"): v for k, v in l.attributes.items()}}
            if l.trace_id:
                labels["trace_id"] = l.trace_id
            if not q.selector.matches(None, labels):
                continue
            if any(c.lower() not in l.message.lower() for c in q.contains):
                continue
            if any(not re.search(r, l.message, re.I) for r in q.regexes):
                continue
            out.append(l)
            if len(out) >= limit:
                break
        return out

    # ---------------------------------------------------------------- TraceQuery
    def query_traces(self, traceql: str, limit: int = 20) -> list:
        self.queries_served += 1
        q = parse_traceql(traceql)
        out = []
        for s in self.bundle.spans:
            if all(_span_cond(s, k, op, v) for k, op, v in q.conditions):
                out.append(s)
                if len(out) >= limit:
                    break
        return out

    def get_trace(self, trace_id: str) -> list:
        self.queries_served += 1
        return [s for s in self.bundle.spans if s.trace_id == trace_id]

    # ---------------------------------------------------------------- ChangeEventSource
    def list_changes(self, since: datetime, until: datetime, sources: Optional[list] = None) -> list:
        self.queries_served += 1
        out = []
        for c in self.bundle.changes:
            when = c.effective_at or c.at
            if when is None or since <= when <= until:
                if not sources or c.source in sources:
                    out.append(c)
        return sorted(out, key=lambda c: (c.at or until))


def _span_cond(s: Span, key: str, op: str, val: str) -> bool:
    if key == "status":
        actual = {"ERROR": "error", "OK": "ok"}.get(s.status_code, "unset")
    elif key in ("resource.service.name", "service.name"):
        actual = s.service
    elif key == "kind":
        actual = (s.span_kind or "").lower()
    elif key == "name":
        actual = s.name
    else:
        k = key.split(".", 1)[1] if key.startswith(("span.", ".")) else key
        actual = s.attributes.get(k)
    eq = str(actual) == str(val)
    return eq if op == "=" else not eq


__all__ = ["FixtureTelemetry", "QueryError", "LogLine", "MetricSample"]
