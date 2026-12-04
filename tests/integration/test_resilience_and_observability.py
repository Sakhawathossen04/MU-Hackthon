"""Integration tests for Section 19 resilience primitives (Bulkhead, RetryBudget,
DomainEventBus) and R13 self-observability (OTLP /v1/logs, API latency quantiles, metrics)."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

from backend.api import main
from backend.app.observability import Metrics, Tracer
from backend.app.resilience import Bulkhead, BulkheadRejected, RetryBudget
from tests.conftest import make_container

A = "corrected/scenario-A.compact.json"
R = {"X-Actor": "alice", "X-Role": "responder"}


@pytest.fixture
def client(tmp_path):
    main.container = make_container(tmp_path / "var")
    yield TestClient(main.app)
    main.container = None


def test_bulkhead_concurrency_bound_and_rejection():
    bh = Bulkhead("telemetry", max_workers=1, max_pending=1, timeout_s=5.0)
    entered = threading.Event()
    release = threading.Event()
    results = []

    def slow_call(tag: str) -> str:
        entered.set()
        release.wait(timeout=3.0)
        return tag

    t1 = threading.Thread(target=lambda: results.append(bh.run(slow_call, "first")))
    t2 = threading.Thread(target=lambda: results.append(bh.run(slow_call, "second")))
    t1.start()
    assert entered.wait(timeout=2.0)
    t2.start()

    deadline = time.monotonic() + 2.0
    while bh.stats()["active"] < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert bh.stats()["active"] == 2

    with pytest.raises(BulkheadRejected):
        bh.run(lambda: "third")

    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)

    assert sorted(results) == ["first", "second"]
    st = bh.stats()
    assert st["executed"] == 2
    assert st["rejected"] == 1
    assert st["active"] == 0


def test_retry_budget_window_and_exhaustion():
    rb = RetryBudget("telemetry", max_retries=2, window_seconds=5.0)
    assert rb.try_consume(now=100.0) is True
    assert rb.try_consume(now=101.0) is True
    assert rb.try_consume(now=102.0) is False

    st = rb.stats(now=102.0)
    assert st["used_in_window"] == 2
    assert st["remaining"] == 0
    assert st["total_consumed"] == 2
    assert st["total_denied"] == 1

    # Sliding window expires older tokens cleanly.
    assert rb.try_consume(now=106.5) is True


def test_domain_event_bus_publishes_on_commit(client):
    c = main.get_container()
    seen = []
    c.event_bus.subscribe("*", lambda entity_id, ev: seen.append((entity_id, ev.get("type"))), name="test-observer")

    r = client.post("/incidents/replay", json={"fixture": A}, headers=R)
    assert r.status_code == 201, r.text
    inc = r.json()

    assert [eid for eid, _ in seen if eid == inc["id"]], "expected committed events on DomainEventBus"
    bus = c.event_bus.stats()
    assert bus["subscriber_count"] >= 2
    assert bus["events_published"] > 0
    assert bus["deliveries"] >= bus["events_published"]
    assert len(c.tracer.recent_logs(limit=50)) > 0


def test_tracer_logs_and_otlp_log_export(client, monkeypatch):
    received_logs = []
    received_traces = []

    class OtlpHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            if self.path.endswith("/v1/logs"):
                received_logs.append(payload)
            elif self.path.endswith("/v1/traces"):
                received_traces.append(payload)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_args):
            return

    server = HTTPServer(("127.0.0.1", 0), OtlpHandler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", f"http://127.0.0.1:{port}")
        m = Metrics()
        tr = Tracer("chabagan-test", m)
        with tr.span("test.stage", {"scenario": "resilience"}) as sp:
            tr.log("INFO", "structured otel log check", {"step": "verify"})
            trace_id = sp["traceId"]

        deadline = time.monotonic() + 3.0
        while not received_logs and time.monotonic() < deadline:
            time.sleep(0.02)

        assert received_logs, "expected OTLP POST /v1/logs payload"
        log_rec = received_logs[0]["resourceLogs"][0]["scopeLogs"][0]["logRecords"][0]
        assert log_rec["body"]["stringValue"] == "structured otel log check"
        assert log_rec["severityText"] == "INFO"
        assert log_rec["traceId"] == trace_id
    finally:
        server.shutdown()
        server.server_close()

    # Also verify HTTP query endpoint against container tracer.
    rec = main.get_container().tracer.log("WARN", "api log probe", {"component": "api"})
    qs = f"&trace_id={rec['traceId']}" if rec.get("traceId") else ""
    res = client.get(f"/observability/logs?limit=10{qs}")
    assert res.status_code == 200
    assert any(item["body"] == "api log probe" for item in res.json()["logs"])


def test_dashboard_readyz_metrics_and_root_cache_headers(client):
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert root_res.headers.get("cache-control") == "no-store, must-revalidate"

    assert client.post("/incidents/replay", json={"fixture": A}, headers=R).status_code == 201
    assert client.get("/slo", headers=R).status_code == 200

    ready = client.get("/readyz")
    assert ready.status_code == 200
    res_block = ready.json()["dependencies"]["resilience"]
    assert set(res_block) >= {"bulkheads", "retry_budgets", "event_bus"}
    assert set(res_block["bulkheads"]) >= {"telemetry", "reasoning", "remediation"}

    dash = client.get("/dashboard", headers=R)
    assert dash.status_code == 200
    body = dash.json()
    lat = body["api"]["own_slo"]["latency_ms"]
    assert set(lat) == {"p50", "p95", "p99"}
    assert lat["p50"] is not None and lat["p95"] is not None and lat["p99"] is not None
    assert "resilience" in body and "observability" in body

    metrics_text = client.get("/metrics").text
    assert "chabagan_bulkhead_active" in metrics_text
    assert "chabagan_bulkhead_rejected_total" in metrics_text
    assert "chabagan_retry_budget_used" in metrics_text
