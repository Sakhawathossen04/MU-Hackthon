"""Contract tests for the live telemetry adapters (Prometheus / Loki / Tempo HTTP APIs) against a
local fake server, and the "swap live by configuration" path. No real backend is contacted."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from backend.adapters.telemetry.live import LokiHTTP, PrometheusHTTP, TempoHTTP


class _Stack(BaseHTTPRequestHandler):
    seen: list = []

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        _Stack.seen.append((u.path, q))
        if u.path == "/api/v1/query":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"__name__": "envoy_cluster_upstream_rq_pending_overflow", "cluster_name": "ledger"}, "value": [1700000000, "42"]}]}}
        elif u.path == "/loki/api/v1/query_range":
            body = {"data": {"result": [{"stream": {"service_name": "payments-api", "level": "error"},
                                         "values": [["1700000000000000000", json.dumps({"msg": "upstream overflow", "trace_id": "t1"})]]}]}}
        elif u.path == "/api/search":
            body = {"traces": [{"traceID": "t1", "rootServiceName": "payments-api", "spanSets": [{"spans": [
                {"spanID": "s1", "name": "POST /pay", "startTimeUnixNano": "1700000000000000000", "durationNanos": "5000000",
                 "attributes": [{"key": "response_flags", "value": {"stringValue": "UO"}}]}]}]}]}
        else:
            self.send_response(404)
            self.end_headers()
            return
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


@pytest.fixture
def stack():
    srv = HTTPServer(("127.0.0.1", 0), _Stack)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _Stack.seen = []
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


def test_prometheus_contract(stack):
    out = PrometheusHTTP(stack).query('sum(increase(envoy_cluster_upstream_rq_pending_overflow{cluster_name="ledger"}[30m]))')
    assert out[0].name == "envoy_cluster_upstream_rq_pending_overflow" and out[0].value == 42.0
    assert out[0].labels == {"cluster_name": "ledger"} and out[0].query.startswith("sum(increase(")
    assert _Stack.seen[-1][1]["query"].startswith("sum(increase(")          # the query string is sent unchanged


def test_loki_contract(stack):
    out = LokiHTTP(stack).query_logs('{service="payments-api"} |= "overflow"')
    assert out[0].message == "upstream overflow" and out[0].trace_id == "t1" and out[0].service == "payments-api"


def test_tempo_contract(stack):
    out = TempoHTTP(stack).query_traces('{ status = error && span.response_flags = "UO" }')
    assert out[0].trace_id == "t1" and out[0].attributes["response_flags"] == "UO"


def test_live_path_selected_by_configuration(svc, stack, monkeypatch):
    monkeypatch.setenv("CHABAGAN_TELEMETRY_PRIMARY", "live")
    for k in ("PROMETHEUS_URL", "LOKI_URL", "TEMPO_URL"):
        monkeypatch.setenv(k, stack)
    inc = svc.replay("corrected/scenario-A.compact.json", "alice", "responder", reasoning="rules")
    paths = {p for p, _ in _Stack.seen}
    assert {"/api/v1/query", "/loki/api/v1/query_range", "/api/search"} <= paths     # all three live backends queried
    # the fake stack returns evidence unrelated to this incident: the agent declines and asks a human, never guesses
    assert inc["status"] == "NEEDS_REVIEW" and inc["attribution"]["status"] != "attributed"


def test_unreachable_live_primary_fails_over_to_secondary(svc, monkeypatch):
    monkeypatch.setenv("CHABAGAN_TELEMETRY_PRIMARY", "live")
    for k in ("PROMETHEUS_URL", "LOKI_URL", "TEMPO_URL"):
        monkeypatch.setenv(k, "http://127.0.0.1:9")                      # nothing listens
    inc = svc.replay("corrected/scenario-A.compact.json", "alice", "responder", reasoning="rules")
    assert inc["status"] == "AWAITING_APPROVAL"                            # the fixture secondary served it
    assert inc["attribution"]["status"] == "attributed"
