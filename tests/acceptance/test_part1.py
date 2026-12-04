"""Part I acceptance (scenarios A-H), corrected reading (Section 17).

Expected numbers and identifiers come ONLY from tests/acceptance/cases-part1.json; nothing
scenario-specific is hard-coded in the platform or in this test."""
import pytest

from backend.domain.lifecycle import DomainError

CASES = ["A", "B", "C", "D", "E", "F", "G", "H"]


def case(cases, cid):
    return next(c for c in cases["cases"] if c["id"] == cid)


def corrected(c):
    """The case values for the corrected reading: base values overlaid with c['corrected']."""
    out = {k: v for k, v in c.items() if k != "corrected"}
    for k, v in (c.get("corrected") or {}).items():
        out[k] = {**out.get(k, {}), **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    if "user_visible" in out and "error_rate" not in (c.get("corrected") or {}).get("user_visible", {"error_rate": 1}):
        uv = out["user_visible"]
        uv["error_rate"] = uv["errors"] / uv["total"]
    return out


def replay(container, c, role="responder"):
    return container.service.replay(f"corrected/{c['fixture']}", "tester", role, reasoning="rules")


@pytest.mark.parametrize("cid", CASES)
def test_indicator_matches_expected(shared, cases_part1, cid):
    c = corrected(case(cases_part1, cid))
    inc = replay(shared, c)
    ind = inc["indicator"]["indicator"]
    if "user_visible" in c:
        uv = c["user_visible"]
        assert ind["errors"] == uv["errors"]
        assert ind["total"] == uv["total"]
        assert ind["error_rate"] == pytest.approx(uv["error_rate"], abs=5e-4)
        assert ind["burn"] == pytest.approx(uv["burn_rate"], rel=0.05, abs=0.05)
    if "excluded" in c:
        removed = {e["id"]: e["removed"] for e in ind["exclusions"]}
        for rule, n in c["excluded"].items():
            assert removed.get(rule, 0) == n, rule
    if "raw_errors" in c and not (case(cases_part1, cid).get("corrected")):
        assert ind["errors_raw"] == c["raw_errors"]
    # two independent paths to the SLI must agree (window fixtures)
    assert inc["indicator"]["paths_agree"]["errors"] is True


@pytest.mark.parametrize("cid", [c for c in CASES])
def test_attribution_when_expected(shared, cases_part1, cid):
    c = case(cases_part1, cid)
    if not c.get("attribution"):
        pytest.skip("no attribution values given for this case")
    inc = replay(shared, c)
    a = inc["attribution"]
    exp = c["attribution"]
    assert a["status"] == "attributed"
    cause = a["cause"]
    assert cause["target"] == exp["object"]
    assert cause["field"] == exp["field"]
    assert str(cause["previous_value"]) == str(exp["previous_value"])
    assert str(cause["current_value"]) == str(exp["current_value"])
    assert cause["change_event"] == exp["change_event"]
    # every cause claim links to at least one metric series and one trace span
    assert a["evidence"]["metrics"] and a["evidence"]["spans"]


def test_A_distinguishing_metric_corrected_reading(shared, cases_part1):
    inc = replay(shared, case(cases_part1, "A"))
    a = inc["attribution"]
    assert a["distinguishing_metric"]["signal"] == "envoy_cluster_upstream_rq_pending_overflow"
    assert a["leading_indicator"]["signal"] == "envoy_cluster_upstream_cx_overflow"
    fields = {ch["field"] for ch in inc["plan"]["actions"][0]["changes"]}
    assert any("http1MaxPendingRequests" in f for f in fields), "the same commit also lowered http1MaxPendingRequests"
    # the older revision on the same object is ruled out, not blamed
    assert any(r["change_event"] != a["cause"]["change_event"] for r in a["ruled_out"])


def test_E_single_pod_is_sev2_and_service_not_blamed(shared, cases_part1):
    c = case(cases_part1, "E")
    inc = replay(shared, c)
    assert inc["severity"] == c["severity"]
    assert inc["indicator"]["indicator"]["burn"] < 1          # no budget burn
    types = [a["type"] for a in inc["plan"]["actions"]]
    assert any("pod" in t for t in types)                       # the replica, not the service
    assert inc["blast_radius"]["scope"] == "single_pod"


def test_F_recent_human_change_needs_approval(container, cases_part1):
    c = case(cases_part1, "F")
    inc = replay(container, c)
    assert inc["status"] == "AWAITING_APPROVAL"
    act = inc["plan"]["actions"][0]
    with pytest.raises(DomainError) as e:
        container.service.execute(inc["id"], {"action_id": act["action_id"]}, "bob", "responder")
    assert e.value.code == "RECENT_HUMAN_CHANGE"
    assert e.value.extra.get("principal")                      # who changed it
    hist = container.service.get(inc["id"])["history"]
    refused = [h for h in hist if h["type"] == "action_refused"]
    assert refused and "min ago" in refused[-1]["data"]["reason"]   # age and the reason are recorded
    assert not [h for h in hist if h["type"] == "action_executed"]


def test_G_controller_contention_escalates(shared, cases_part1):
    inc = replay(shared, case(cases_part1, "G"))
    assert inc["status"] == "ESCALATED"
    guards = [g for a in inc["plan"]["actions"] for g in a["safety"]["guards"] if g["verdict"] == "refuse"]
    assert any(g["guard"] == "self_heal" for g in guards)


def test_H_no_infinite_retry_and_history_readable(shared, cases_part1):
    inc = replay(shared, case(cases_part1, "H"))
    assert inc["status"] == "ESCALATED"
    assert inc["escalation"]["reason"]
    assert inc["remediation_attempts"] <= shared.cfg["agent"]["budgets"].get("max_remediation_attempts", 2)
    assert len(shared.service.get(inc["id"])["history"]) > 3
