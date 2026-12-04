"""Live telemetry adapters (Prometheus, Loki, Tempo HTTP APIs) and the failover composite.

The live adapters send the same PromQL / LogQL / TraceQL strings the fixture adapter
evaluates, so evidence links stay identical whichever adapter served them. They are thin
(urllib, no SDK) and bounded: every call has a timeout and a per-call result limit.

FailoverTelemetry (Statement 14B): two telemetry paths behind one port. Each path has its own
circuit breaker. A call goes to the first path whose breaker is closed; on error it falls
over to the next. When every path is unavailable, TelemetryUnavailable is raised, and the
service switches to read-only degraded mode: analysis that already ran stays visible,
no remediation is executed (fail-closed).
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Optional

from backend.domain.model import LogLine, MetricSample, Span


class TelemetryUnavailable(RuntimeError):
    pass


class _Http:
    def __init__(self, base: str, timeout: float = 5.0, headers: dict = None):
        self.base, self.timeout, self.headers = base.rstrip("/"), timeout, headers or {}

    def get(self, path: str, params: dict) -> dict:
        url = f"{self.base}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"Accept": "application/json", **self.headers})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:      # noqa: S310 (configured URL)
            return json.loads(r.read().decode())


class PrometheusHTTP:
    def __init__(self, base: str, name: str = "prometheus", timeout: float = 5.0, max_series: int = 500):
        self.http, self.name, self.max_series = _Http(base, timeout), name, max_series

    def health(self) -> dict:
        try:
            self.http.get("/api/v1/query", {"query": "vector(1)"})
            return {"adapter": self.name, "ok": True}
        except Exception as e:
            return {"adapter": self.name, "ok": False, "error": str(e)[:120]}

    def query(self, promql: str, at: Optional[datetime] = None) -> list:
        params = {"query": promql}
        if at:
            params["time"] = at.timestamp()
        body = self.http.get("/api/v1/query", params)
        if body.get("status") != "success":
            raise RuntimeError(body.get("error", "query failed"))
        out = []
        for i, r in enumerate(body["data"].get("result", [])[: self.max_series]):
            labels = dict(r.get("metric", {}))
            name = labels.pop("__name__", promql.split("{")[0].split("(")[-1])
            ts, val = r.get("value", [time.time(), "nan"])
            when = datetime.fromtimestamp(float(ts), timezone.utc)
            out.append(MetricSample(f"{self.name}:{i}", name, labels, when, when, float(val), query=promql, source=self.name))
        return out


class LokiHTTP:
    def __init__(self, base: str, name: str = "loki", timeout: float = 5.0):
        self.http, self.name = _Http(base, timeout), name

    def query_logs(self, logql: str, limit: int = 100, since: datetime = None, until: datetime = None) -> list:
        params = {"query": logql, "limit": min(limit, 1000), "direction": "forward"}
        if since:
            params["start"] = int(since.timestamp() * 1e9)
        if until:
            params["end"] = int(until.timestamp() * 1e9)
        body = self.http.get("/loki/api/v1/query_range", params)
        out = []
        for stream in body.get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            for ts, line in stream.get("values", []):
                try:
                    doc = json.loads(line)
                except ValueError:
                    doc = {"msg": line}
                out.append(LogLine(id=f"loki:{ts}", ts=datetime.fromtimestamp(int(ts) / 1e9, timezone.utc),
                                   service=labels.get("service_name") or labels.get("service", "?"),
                                   level=labels.get("level") or doc.get("level", "info"), message=doc.get("msg", line),
                                   trace_id=doc.get("trace_id"), attributes=doc))
        return out[:limit]


class TempoHTTP:
    def __init__(self, base: str, name: str = "tempo", timeout: float = 5.0):
        self.http, self.name = _Http(base, timeout), name

    def query_traces(self, traceql: str, limit: int = 20) -> list:
        body = self.http.get("/api/search", {"q": traceql, "limit": limit})
        out = []
        for t in body.get("traces", [])[:limit]:
            for ss in t.get("spanSets") or [t.get("spanSet") or {}]:
                for s in ss.get("spans", []):
                    out.append(_span_from_search(t, s))
        return out

    def get_trace(self, trace_id: str) -> list:
        body = self.http.get(f"/api/traces/{urllib.parse.quote(trace_id)}", {})
        out = []
        for b in body.get("batches", []):
            svc = next((a["value"].get("stringValue") for a in b.get("resource", {}).get("attributes", [])
                        if a["key"] == "service.name"), "?")
            for scope in b.get("scopeSpans", []):
                for s in scope.get("spans", []):
                    start = int(s.get("startTimeUnixNano", 0))
                    end = int(s.get("endTimeUnixNano", start))
                    out.append(Span(id=f"tempo:{s.get('spanId')}", trace_id=trace_id, span_id=s.get("spanId"), parent_span_id=s.get("parentSpanId"), service=svc,
                                    name=s.get("name"), span_kind=str(s.get("kind", "")).replace("SPAN_KIND_", ""),
                                    start=datetime.fromtimestamp(start / 1e9, timezone.utc), duration_ms=(end - start) / 1e6,
                                    status_code=(s.get("status") or {}).get("code", "UNSET").replace("STATUS_CODE_", ""),
                                    attributes={a["key"]: next(iter(a["value"].values())) for a in s.get("attributes", [])}))
        return out


def _span_from_search(t: dict, s: dict) -> Span:
    start = int(s.get("startTimeUnixNano", 0))
    return Span(id=f"tempo:{s.get('spanID')}", trace_id=t.get("traceID"), span_id=s.get("spanID"), parent_span_id=None, service=t.get("rootServiceName", "?"),
                name=s.get("name"), span_kind="", start=datetime.fromtimestamp(start / 1e9, timezone.utc),
                duration_ms=int(s.get("durationNanos", 0)) / 1e6, status_code="UNSET",
                attributes={a["key"]: next(iter(a["value"].values())) for a in s.get("attributes", [])})


class _Breaker:
    def __init__(self, threshold: int = 3, reset_s: float = 30):
        self.threshold, self.reset_s, self.failures, self.opened = threshold, reset_s, 0, None

    def allow(self) -> bool:
        return self.opened is None or (time.monotonic() - self.opened) >= self.reset_s    # half-open after reset_s

    def ok(self):
        self.failures, self.opened = 0, None

    def fail(self):
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened = time.monotonic()

    def state(self) -> str:
        if self.opened is None:
            return "closed"
        return "half_open" if self.allow() else "open"


class FailoverTelemetry:
    """Implements the four telemetry ports over an ordered list of paths."""

    def __init__(self, paths: list, threshold: int = 3, reset_s: float = 30, bulkhead=None, retry_budget=None):
        if not paths:
            raise ValueError("at least one telemetry path is required")
        self.paths = paths
        self.breakers = [_Breaker(threshold, reset_s) for _ in paths]
        self.bulkhead = bulkhead
        self.retry_budget = retry_budget
        self.name = "failover(" + ",".join(getattr(p, "name", "?") for p in paths) + ")"
        self.served_by: list = []

    def _call(self, method: str, *args, **kw):
        errors = []
        for p, b in zip(self.paths, self.breakers):
            if not hasattr(p, method) or not b.allow():
                continue
            if errors and self.retry_budget is not None and not self.retry_budget.try_consume():
                errors.append("telemetry retry budget exhausted")
                break
            try:
                fn = getattr(p, method)
                out = self.bulkhead.run(fn, *args, **kw) if self.bulkhead is not None else fn(*args, **kw)
                b.ok()
                self.served_by.append(getattr(p, "name", "?"))
                return out
            except Exception as e:      # any adapter failure is a path failure
                b.fail()
                errors.append(f"{getattr(p, 'name', '?')}: {str(e)[:100]}")
        raise TelemetryUnavailable("all telemetry paths unavailable: " + "; ".join(errors or ["every breaker open"]))

    def health(self) -> dict:
        rows = []
        for p, b in zip(self.paths, self.breakers):
            try:
                h = p.health() if hasattr(p, "health") else {"ok": True}
            except Exception as e:
                h = {"ok": False, "error": str(e)[:100]}
            rows.append({"name": getattr(p, "name", "?"), "breaker": b.state(), "ok": bool(h.get("ok")) and b.allow()})
        return {"adapter": self.name, "ok": any(r["ok"] for r in rows), "paths": rows,
                "serving": next((r["name"] for r in rows if r["ok"]), None)}

    def query(self, promql, at=None):
        return self._call("query", promql, at)

    def query_logs(self, logql, limit=100):
        return self._call("query_logs", logql, limit)

    def query_traces(self, traceql, limit=20):
        return self._call("query_traces", traceql, limit)

    def get_trace(self, trace_id):
        return self._call("get_trace", trace_id)

    def list_changes(self, since, until, sources=None):
        return self._call("list_changes", since, until, sources)

    def request_observations(self):
        return self._call("request_observations")

    def counters(self):
        return self._call("counters")

    @property
    def bundle(self):
        return next((p.bundle for p in self.paths if hasattr(p, "bundle")), None)


class LiveStackTelemetry:
    """One telemetry path served by a live local stack: metrics from Prometheus, logs from Loki,
    traces from Tempo. Request observations, 72 h counters and change events still come from the
    observation document (`base`), because those are inputs, not queries; the evidence queries
    (PromQL / LogQL / TraceQL) go to the live backends unchanged. Selected by configuration:
    CHABAGAN_TELEMETRY_PRIMARY=live (or _SECONDARY) with PROMETHEUS_URL, LOKI_URL, TEMPO_URL."""

    def __init__(self, base, prometheus: str, loki: str, tempo: str, name: str = "live", timeout: float = 5.0):
        self.base, self.name = base, name
        self.prom = PrometheusHTTP(prometheus, f"{name}:prometheus", timeout)
        self.loki = LokiHTTP(loki, f"{name}:loki", timeout)
        self.tempo = TempoHTTP(tempo, f"{name}:tempo", timeout)

    @property
    def bundle(self):
        return self.base.bundle

    def health(self) -> dict:
        h = self.prom.health()
        return {"adapter": self.name, "ok": bool(h.get("ok")), "metrics": h, "label": "Real (live Prometheus/Loki/Tempo)"}

    def query(self, promql, at=None):
        return self.prom.query(promql, at)

    def query_logs(self, logql, limit=100):
        return self.loki.query_logs(logql, limit)

    def query_traces(self, traceql, limit=20):
        return self.tempo.query_traces(traceql, limit)

    def get_trace(self, trace_id):
        return self.tempo.get_trace(trace_id)

    def list_changes(self, since, until, sources=None):
        return self.base.list_changes(since, until, sources)

    def request_observations(self):
        return self.base.request_observations()

    def counters(self):
        return self.base.counters()
