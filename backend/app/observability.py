"""R13 self-observability: Prometheus metrics, one span per stage / tool / model call, and the
health of the platform's own dependencies. Stdlib only; spans are kept in a ring buffer
(served at /observability/spans) and, when OTEL_EXPORTER_OTLP_ENDPOINT is set, exported to an
OpenTelemetry Collector as OTLP/HTTP JSON in a background thread (best effort, never blocking)."""
from __future__ import annotations

import json
import os
import queue
import random
import threading
import time
import urllib.request
from collections import deque
from contextlib import contextmanager

_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30)


class Metrics:
    def __init__(self):
        self.lock = threading.Lock()
        self.counters: dict = {}
        self.gauges: dict = {}
        self.hists: dict = {}
        self.help: dict = {}

    def _k(self, name, labels):
        return name, tuple(sorted((labels or {}).items()))

    def inc(self, name, labels=None, value=1.0, help=""):
        with self.lock:
            k = self._k(name, labels)
            self.counters[k] = self.counters.get(k, 0.0) + value
            self.help.setdefault(name, (help, "counter"))

    def set(self, name, value, labels=None, help=""):
        with self.lock:
            self.gauges[self._k(name, labels)] = float(value)
            self.help.setdefault(name, (help, "gauge"))

    def observe(self, name, seconds, labels=None, help=""):
        with self.lock:
            k = self._k(name, labels)
            h = self.hists.setdefault(k, {"buckets": [0] * len(_BUCKETS), "sum": 0.0, "count": 0})
            for i, b in enumerate(_BUCKETS):
                if seconds <= b:
                    h["buckets"][i] += 1
            h["sum"] += seconds
            h["count"] += 1
            self.help.setdefault(name, (help, "histogram"))

    def render(self, extra_gauges: dict = None) -> str:
        lines = []
        with self.lock:
            for name, labels_v in extra_gauges.items() if extra_gauges else []:
                for labels, v in labels_v:
                    self.gauges[self._k(name, labels)] = float(v)
                    self.help.setdefault(name, ("", "gauge"))
            seen = set()
            for store, kind in ((self.counters, "counter"), (self.gauges, "gauge")):
                for (name, labels), v in sorted(store.items()):
                    if name not in seen:
                        h = self.help.get(name, ("", kind))
                        lines += [f"# HELP {name} {h[0] or name}", f"# TYPE {name} {kind}"]
                        seen.add(name)
                    lines.append(f"{name}{_fmt(labels)} {v}")
            for (name, labels), h in sorted(self.hists.items()):
                if name not in seen:
                    lines += [f"# HELP {name} {self.help.get(name, ('',))[0] or name}", f"# TYPE {name} histogram"]
                    seen.add(name)
                for i, b in enumerate(_BUCKETS):
                    lines.append(f"{name}_bucket{_fmt(labels + (('le', str(b)),))} {h['buckets'][i]}")
                lines.append(f"{name}_bucket{_fmt(labels + (('le', '+Inf'),))} {h['count']}")
                lines.append(f"{name}_sum{_fmt(labels)} {h['sum']}")
                lines.append(f"{name}_count{_fmt(labels)} {h['count']}")
        return "\n".join(lines) + "\n"


def _fmt(labels) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{str(v)}"' for k, v in labels) + "}"


class Tracer:
    def __init__(self, service: str, metrics: Metrics, keep: int = 2000):
        self.service, self.metrics = service, metrics
        self.spans = deque(maxlen=keep)
        self.endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/")
        self.q: queue.Queue = queue.Queue(maxsize=5000)
        self.local = threading.local()
        if self.endpoint:
            threading.Thread(target=self._export_loop, daemon=True, name="otlp-export").start()

    @contextmanager
    def span(self, name: str, attrs: dict = None, trace_id: str = None):
        parent = getattr(self.local, "stack", [])
        tid = trace_id or (parent[-1]["traceId"] if parent else "%032x" % random.getrandbits(128))
        sp = {"traceId": tid, "spanId": "%016x" % random.getrandbits(64), "parentSpanId": parent[-1]["spanId"] if parent else None,
              "name": name, "service": self.service, "start": time.time(), "attributes": dict(attrs or {}), "status": "OK"}
        self.local.stack = parent + [sp]
        t0 = time.monotonic()
        try:
            yield sp
        except Exception as e:
            sp["status"] = "ERROR"
            sp["attributes"]["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            raise
        finally:
            sp["duration_ms"] = round((time.monotonic() - t0) * 1000, 2)
            self.local.stack = parent
            self.spans.append(sp)
            self.metrics.observe("chabagan_stage_duration_seconds", sp["duration_ms"] / 1000, {"stage": name},
                                 help="Duration of pipeline stages, tool calls and model calls")
            if self.endpoint:
                try:
                    self.q.put_nowait(sp)
                except queue.Full:
                    self.metrics.inc("chabagan_spans_dropped_total", help="Spans dropped because the export queue was full")

    def event(self, name: str, attrs: dict) -> None:
        with self.span(name, attrs):
            pass

    def recent(self, limit: int = 200, trace_id: str = None) -> list:
        items = [s for s in self.spans if not trace_id or s["traceId"] == trace_id]
        return list(items)[-limit:]

    def _export_loop(self):
        while True:
            batch = [self.q.get()]
            try:
                while len(batch) < 100:
                    batch.append(self.q.get_nowait())
            except queue.Empty:
                pass
            body = {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": self.service}}]},
                                       "scopeSpans": [{"scope": {"name": "chabagan"}, "spans": [_otlp(s) for s in batch]}]}]}
            try:
                req = urllib.request.Request(self.endpoint + "/v1/traces", data=json.dumps(body).encode(),
                                             headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=3).read()
                self.metrics.inc("chabagan_spans_exported_total", value=len(batch), help="Spans exported over OTLP")
            except Exception:
                self.metrics.inc("chabagan_span_export_failures_total", help="Failed OTLP span exports")


def _otlp(s: dict) -> dict:
    start = int(s["start"] * 1e9)
    return {"traceId": s["traceId"], "spanId": s["spanId"], **({"parentSpanId": s["parentSpanId"]} if s.get("parentSpanId") else {}),
            "name": s["name"], "kind": 1, "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(start + int(s.get("duration_ms", 0) * 1e6)),
            "attributes": [{"key": k, "value": {"stringValue": str(v)}} for k, v in s["attributes"].items()],
            "status": {"code": 2 if s["status"] == "ERROR" else 1}}
