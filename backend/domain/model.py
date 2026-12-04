"""Domain records (Section 10). Pure data: no framework, database, HTTP or LLM imports.

Every record keeps the identifier it arrived with. Identifiers that are not supplied by
the source (Part II OTLP spans, counters, change events) are derived from content, so the
same telemetry always produces the same evidence IDs and a regenerated fixture produces
new ones: nothing here depends on a particular record ID.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from dataclasses import field as dc_field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

BST = timezone(timedelta(hours=6))


def parse_ts(value: Any) -> Optional[datetime]:
    """Offset-aware ISO 8601 -> aware datetime normalised to UTC (Section 3)."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError(f"timestamp without UTC offset is ambiguous: {value!r}")
    return dt.astimezone(timezone.utc)


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if dt else None


def bst(dt: Optional[datetime]) -> Optional[str]:
    return dt.astimezone(BST).isoformat() if dt else None


def digest(*parts: Any, n: int = 8) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:n]


@dataclass(frozen=True)
class RequestObservation:
    id: str
    ts: datetime
    route: str
    service: str
    outcome: str
    attempt_number: int
    is_canary: bool
    mesh_rejected: bool
    latency_ms: float

    def as_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = iso(self.ts)
        return d


@dataclass
class MetricSample:
    """One series aggregated over a window (Part I) or the result of a query (Part II)."""
    id: str
    name: str
    labels: dict
    window_start: Optional[datetime]
    window_end: Optional[datetime]
    value: Optional[float]
    query: str = ""
    source: str = "fixture"

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": "metric", "name": self.name, "labels": self.labels,
                "window_start": iso(self.window_start), "window_end": iso(self.window_end),
                "value": self.value, "query": self.query, "source": self.source}


@dataclass
class LogLine:
    id: str
    ts: Optional[datetime]
    service: str
    level: str
    message: str
    trace_id: Optional[str]
    attributes: dict = dc_field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": "log", "ts": iso(self.ts), "service": self.service, "level": self.level,
                "message": self.message, "trace_id": self.trace_id, "attributes": self.attributes}


@dataclass
class Span:
    id: str
    trace_id: str
    span_id: str
    parent_span_id: Optional[str]
    service: str
    span_kind: str
    status_code: str
    attributes: dict
    name: str = ""
    start: Optional[datetime] = None
    duration_ms: Optional[float] = None

    def as_dict(self) -> dict:
        return {"id": self.id, "kind": "span", "trace_id": self.trace_id, "span_id": self.span_id,
                "parent_span_id": self.parent_span_id, "service": self.service, "span_kind": self.span_kind,
                "status_code": self.status_code, "attributes": self.attributes, "name": self.name,
                "start": iso(self.start), "duration_ms": self.duration_ms}


@dataclass
class ChangeEvent:
    """A change from any of the four sources (git, gitops, k8s_audit, feature_flag) or the
    platform itself. One event changes at most one field; a commit touching two fields is
    two events sharing change_id."""
    id: str
    source: str
    at: Optional[datetime]
    change_id: str                       # commit SHA, audit event id, flag event id
    object_kind: Optional[str] = None
    object_name: Optional[str] = None
    field: Optional[str] = None
    previous: Optional[str] = None
    current: Optional[str] = None
    repo: Optional[str] = None
    path: Optional[str] = None
    author: Optional[str] = None
    merged_by: Optional[str] = None
    signed: Optional[bool] = None
    message: str = ""
    is_emergency: Optional[bool] = None
    change_record: Optional[str] = None
    merged_at: Optional[datetime] = None
    synced_at: Optional[datetime] = None
    extra: dict = dc_field(default_factory=dict)

    @property
    def effective_at(self) -> Optional[datetime]:
        """When the change reached the cluster: sync time if recorded, else merge, else commit."""
        return self.synced_at or self.merged_at or self.at

    @property
    def target(self) -> Optional[str]:
        return f"{self.object_kind}/{self.object_name}" if self.object_kind and self.object_name else None

    def as_dict(self) -> dict:
        d = asdict(self)
        for k in ("at", "merged_at", "synced_at"):
            d[k] = iso(getattr(self, k))
        d["kind"] = "change"
        d["target"] = self.target
        d["effective_at"] = iso(self.effective_at)
        return d


@dataclass
class CounterSeries:
    """Cumulative counter or gauge at fixed resolution (Part II, R8). None marks a scrape gap."""
    name: str
    labels: dict
    kind: str                       # counter | gauge
    start: datetime
    step_seconds: int
    values: list

    @property
    def id(self) -> str:
        return "SER-" + digest(self.name, self.labels)

    def time_at(self, index: int) -> datetime:
        return self.start + timedelta(seconds=self.step_seconds * index)


@dataclass
class TelemetryBundle:
    """Everything one replay or live collection produced for one analysis window."""
    source: str                      # e.g. "fixture:corrected/scenario-A.compact.json" or "live"
    reading: str                     # "corrected" | "part1" | "advanced"
    title: str
    window_start: datetime
    window_end: datetime
    context: dict
    requests: list = dc_field(default_factory=list)
    metrics: list = dc_field(default_factory=list)
    logs: list = dc_field(default_factory=list)
    spans: list = dc_field(default_factory=list)
    changes: list = dc_field(default_factory=list)
    counters: list = dc_field(default_factory=list)
    notes: list = dc_field(default_factory=list)

    @property
    def decision_time(self) -> datetime:
        return parse_ts(self.context.get("decision_time")) or self.window_end

    def evidence_index(self) -> dict:
        idx: dict = {}
        for m in self.metrics:
            idx[m.id] = m
        for l in self.logs:
            idx[l.id] = l
        for s in self.spans:
            idx[s.id] = s
        for c in self.changes:
            idx[c.id] = c
            idx.setdefault(c.change_id, c)
        return idx

    def summary(self) -> dict:
        return {"source": self.source, "reading": self.reading, "title": self.title,
                "window_start": iso(self.window_start), "window_end": iso(self.window_end),
                "counts": {"requests": len(self.requests), "metrics": len(self.metrics), "logs": len(self.logs),
                           "spans": len(self.spans), "changes": len(self.changes), "counters": len(self.counters)}}


def service_from_cluster(cluster: Optional[str]) -> Optional[str]:
    """Anti-corruption: 'outbound|8080||ledger-service.payments.svc.cluster.local' -> 'ledger-service'.
    Exact parsing, never name similarity (the fx-rates-service / fx-rates-cache trap)."""
    if not cluster:
        return None
    host = cluster.split("|")[-1]
    return host.split(".")[0] or None


def normalise_service(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    n = str(name).strip()
    if "|" in n:
        return service_from_cluster(n)
    return n.split(".")[0].lower()
