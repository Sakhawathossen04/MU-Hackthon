"""Ports (Section 19). The domain core owns these interfaces; adapters implement them.

Driven ports: MetricsQuery, LogQuery, TraceQuery, ChangeEventSource, Remediation, Reasoning,
Notification, AuditStore, Clock. Driving port: IncidentCommand (implemented by the application
service, used by the API and the UI).
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional, Protocol, runtime_checkable

from .agent import ReasoningReply


@runtime_checkable
class MetricsQuery(Protocol):
    name: str

    def query(self, promql: str, at: datetime) -> list: ...            # -> [MetricSample]

    def request_observations(self) -> list: ...                         # raw request path (R1)

    def counters(self) -> list: ...                                     # 1-minute counters (R8)

    def health(self) -> dict: ...


@runtime_checkable
class LogQuery(Protocol):
    name: str

    def query_logs(self, logql: str, limit: int = 100) -> list: ...     # -> [LogLine]

    def health(self) -> dict: ...


@runtime_checkable
class TraceQuery(Protocol):
    name: str

    def query_traces(self, traceql: str, limit: int = 20) -> list: ...  # -> [Span]

    def get_trace(self, trace_id: str) -> list: ...

    def health(self) -> dict: ...


@runtime_checkable
class ChangeEventSource(Protocol):
    name: str

    def list_changes(self, since: datetime, until: datetime, sources: Optional[list] = None) -> list: ...


@runtime_checkable
class Remediation(Protocol):
    name: str

    def execute(self, action: dict, idempotency_key: str, dry_run: bool = False) -> dict: ...

    def observe_after(self, incident: dict, action: dict) -> list: ...   # post-action samples for verification

    def compensate(self, action: dict, step: str) -> dict: ...


@runtime_checkable
class Reasoning(Protocol):
    name: str

    def next_step(self, goal: str, transcript: list, context: dict) -> ReasoningReply: ...


@runtime_checkable
class Notification(Protocol):
    def notify(self, kind: str, payload: dict) -> None: ...


@runtime_checkable
class AuditStore(Protocol):
    def append(self, stream: str, expected_version: int, events: list, outbox: list = ()) -> list: ...

    def load(self, stream: str) -> list: ...

    def health(self) -> dict: ...


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime: ...


@runtime_checkable
class IncidentCommand(Protocol):
    def replay(self, source: str, actor: str, role: str) -> dict: ...

    def confirm_attribution(self, incident_id: str, body: dict, actor: str, role: str) -> dict: ...

    def approve(self, incident_id: str, body: dict, actor: str, role: str) -> dict: ...

    def execute(self, incident_id: str, body: dict, actor: str, role: str) -> dict: ...

    def verify(self, incident_id: str, actor: str, role: str) -> dict: ...

    def close(self, incident_id: str, body: dict, actor: str, role: str) -> dict: ...
