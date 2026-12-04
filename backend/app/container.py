"""Composition root: wires adapters to ports from the environment. The only module that knows
which concrete adapters exist (hexagonal architecture)."""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from backend.adapters.fixture.telemetry import FixtureTelemetry
from backend.adapters.notify.log import StoreNotifier
from backend.adapters.remediation.gitpr import LocalGitPR
from backend.adapters.remediation.simulated import SimulatedCluster
from backend.adapters.store.sql import SqlStore
from backend.adapters.telemetry.chaos import SwitchablePath
from backend.adapters.telemetry.live import FailoverTelemetry, LiveStackTelemetry
from backend.app.config import FIXTURES_DIR, ROOT, load_config
from backend.app.observability import Metrics, Tracer
from backend.app.resilience import BulkheadRegistry, DomainEventBus, RetryBudgetRegistry
from backend.app.service import IncidentService


class Container:
    def __init__(self, database_url: str = None, instance: str = None, var_dir: Path = None, fixtures_dir: Path = None):
        self.instance = instance or os.environ.get("CHABAGAN_INSTANCE", "api-1")
        default_var = Path(tempfile.gettempdir()) / "chabagan-var" if os.environ.get("VERCEL") else ROOT / "var"
        self.var = Path(var_dir or os.environ.get("CHABAGAN_VAR_DIR", default_var))
        try:
            self.var.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.var = Path(tempfile.gettempdir()) / "chabagan-var"
            self.var.mkdir(parents=True, exist_ok=True)
        url = (
            database_url
            or os.environ.get("DATABASE_URL")
            or os.environ.get("POSTGRES_URL")
            or os.environ.get("POSTGRES_URL_NON_POOLING")
            or os.environ.get("POSTGRES_PRISMA_URL")
            or f"sqlite:///{self.var / 'chabagan.db'}"
        )
        self.cfg = load_config()
        self.store = SqlStore(url)
        self.metrics = Metrics()
        self.tracer = Tracer(f"cha-bagan-{self.instance}", self.metrics)
        self.notifier = StoreNotifier(self.store)
        self.bulkheads = BulkheadRegistry()
        self.retry_budgets = RetryBudgetRegistry()
        self.event_bus = DomainEventBus()
        self._wire_event_subscribers()
        self.git = LocalGitPR(self.var / "gitops-repo")
        self.remediation = SimulatedCluster(self.store, git=self.git, notify=self.notifier)
        self.service = IncidentService(
            self.store,
            self.cfg,
            Path(fixtures_dir or FIXTURES_DIR),
            self.remediation,
            self.notifier,
            self.metrics,
            self.tracer,
            telemetry_factory=self.telemetry,
            instance=self.instance,
            bulkheads=self.bulkheads,
            retry_budgets=self.retry_budgets,
            event_bus=self.event_bus,
        )

    def _wire_event_subscribers(self) -> None:
        def _otel_log_subscriber(entity_id: str, ev: dict) -> None:
            etype = ev.get("type", "event")
            sev = "WARN" if etype in ("guardrail_rejected", "injection_flagged", "action_refused", "controller_reverted_platform_action", "recovery_failed", "closure_refused") else (
                "ERROR" if etype in ("incident_escalated", "action_failed", "telemetry_unavailable") else "INFO"
            )
            self.tracer.log(
                sev,
                f"[{entity_id}] {etype}: {ev.get('note') or ''}".strip(),
                attrs={"incident": entity_id, "event_type": etype, "actor": ev.get("actor", ""), "role": ev.get("role", "")},
            )

        def _audit_metric_subscriber(_entity_id: str, ev: dict) -> None:
            self.metrics.inc("chabagan_domain_events_dispatched_total", {"type": ev.get("type", "unknown")},
                             help="Domain events fanned out via Observer DomainEventBus")

        self.event_bus.subscribe("*", _otel_log_subscriber, name="otel-log-subscriber")
        self.event_bus.subscribe("*", _audit_metric_subscriber, name="domain-metrics-subscriber")

    def telemetry_down(self) -> set:
        env = {x.strip() for x in os.environ.get("CHABAGAN_TELEMETRY_DOWN", "").split(",") if x.strip()}
        try:
            return env | set(self.store.kv_get("telemetry_down", []) or [])
        except Exception:
            return env

    def telemetry(self, bundle):
        """Two telemetry paths (14B). In the demo both read the same observation document; in a live
        deployment they would be two Prometheus/Loki/Tempo stacks (backend/adapters/telemetry/live.py)."""
        down = self.telemetry_down()
        paths = [SwitchablePath(self._path(bundle, name), name, lambda n, d=down: n in d) for name in ("primary", "secondary")]
        return FailoverTelemetry(
            paths,
            bulkhead=self.bulkheads.get("telemetry"),
            retry_budget=self.retry_budgets.get("telemetry"),
        )

    @staticmethod
    def _path(bundle, name: str):
        """Adapter per path, chosen by configuration only (Section 19 "swap live"):
        CHABAGAN_TELEMETRY_<PATH>=fixture (default) | live."""
        base = FixtureTelemetry(bundle, name)
        if os.environ.get(f"CHABAGAN_TELEMETRY_{name.upper()}", "fixture").lower() != "live":
            return base
        env = os.environ.get
        return LiveStackTelemetry(base, env("PROMETHEUS_URL", "http://127.0.0.1:9090"), env("LOKI_URL", "http://127.0.0.1:3100"),
                                  env("TEMPO_URL", "http://127.0.0.1:3200"), name=name)
