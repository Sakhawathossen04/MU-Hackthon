"""R8 (72 h counter SLO evaluation) and R14 (operator corrections reused by a later decision)."""
import pytest


@pytest.fixture(scope="module")
def adv(shared):
    return shared.service.replay("advanced/scenario-I.json", "tester", "responder", reasoning="rules")


def test_r8_72h_window_four_tiers_and_budgeting_methods(adv):
    ind = adv["indicator"]
    assert ind["mode"] == "counters" and ind["observed_window"]["seconds"] == 72 * 3600
    assert len(ind["ladder"]) == 4 and all({"long", "short", "fires"} <= set(t) for t in ind["ladder"])
    b = ind["budgeting"]["last_72h"]
    assert "occurrences" in b and "timeslices" in b                # both budgeting methods reported


def test_r8_counter_reset_is_detected_not_read_as_a_drop(adv):
    ind = adv["indicator"]
    assert ind["reset_count"] >= 1
    r = ind["resets"][0]
    assert r["after"] < r["before"]


def test_r8_scrape_gap_raises_no_data(adv):
    assert adv["indicator"]["no_data_alerts"]
    assert all(g["minutes"] >= 1 for g in adv["indicator"]["gaps"])


def test_r8_merchant_failing_inside_healthy_aggregate_and_low_traffic_guard(shared):
    inc = shared.service.replay("advanced/scenario-J.json", "tester", "responder", reasoning="rules")
    ind = inc["indicator"]
    assert ind["indicator"]["burn"] < 1                             # the aggregate is healthy
    assert any(m["breach"] and m["error_rate"] == 1.0 for m in ind["merchants"])
    assert any(r["guarded"] for r in ind["low_traffic"])


def test_r8_latency_sli_reported(adv):
    lat = adv["indicator"]["latency"]
    assert lat["route"] and lat["threshold_ms"] and "fires" in lat


def test_r8_queueing_on_latency_before_first_503(shared):
    inc = shared.service.replay("advanced/variants/latency-queueing.json", "tester", "responder", reasoning="rules")
    lat = inc["indicator"]["latency"]
    q = lat.get("queueing_before_503")
    assert q and q["detected"] is True
    assert q["lead_minutes"] is not None and q["lead_minutes"] > 0


def test_r8_exports_openslo_and_prometheus_rules(shared):
    from backend.app.slo_service import exports
    ex = exports(shared.service.cfg()["slo"])
    assert "openslo/v1" in ex["openslo"]
    assert "SLOBurnTier1" in ex["prometheus_rules"] and "slo:error_ratio:rate" in ex["prometheus_rules"]


def test_r14_correction_changes_a_later_decision(container):
    """An operator corrects which field of the causing commit is the cause; the next incident with the
    same mechanism is attributed to the corrected field and says which correction it applied."""
    svc = container.service
    fixture = "corrected/scenario-A.compact.json"
    first = svc.replay(fixture, "alice", "responder", reasoning="rules")
    cause = first["attribution"]["cause"]
    bundle = svc._bundle(svc.load(first["id"]))
    other = next(c for c in bundle.changes if c.change_id == cause["change_event"] and c.field and c.field != cause["field"])
    svc.attribution_decision(first["id"], {"decision": "correct", "change_event": other.change_id, "field": other.field,
                                            "rationale": "operator knows this field"}, "carol", "approver")
    assert container.store.kv_get("corrections", [])
    later = svc.replay(fixture, "alice", "responder", reasoning="rules")["attribution"]
    assert later["applied_corrections"], "the earlier correction was applied to the later decision"
    assert later["cause"]["field"] == other.field != cause["field"]
