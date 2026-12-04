"""Part II variants (Sections 18-19): each variant is processed end to end and shows the
behaviour the statement asks judges to see. Assertions are behavioural, not numeric."""
import pytest

V = "advanced/variants/{}.json"


@pytest.fixture(scope="module")
def run(shared):
    memo = {}

    def go(name):
        if name not in memo:
            memo[name] = shared.service.replay(V.format(name), "tester", "responder", reasoning="rules")
        return memo[name]
    return go


def guards(inc):
    return {g["guard"]: g for g in inc["plan"]["actions"][0]["safety"]["guards"]}


def test_http2_uses_active_request_mechanism(run):
    a = run("http2")["attribution"]
    assert a["status"] == "attributed" and a["mechanism"] == "active_request_overflow"


def test_outlier_partial_vs_full_ejection(run):
    full, partial = run("outlier-full"), run("outlier-partial")
    assert full["attribution"]["mechanism"] == partial["attribution"]["mechanism"] == "outlier_ejection"
    assert full["severity"] < partial["severity"]                 # "SEV-1" sorts before "SEV-2"


def test_stats_missing_still_attributed_by_mechanism(run):
    a = run("stats-missing")["attribution"]
    assert a["status"] == "attributed" and "consistent with" in a["narrative"]


def test_sync_window_recognised(run):
    g = guards(run("gitops-sync-window"))
    assert g["sync_window"]["verdict"] != "allow"


def test_flux_silent_regression_predicted(run):
    inc = run("gitops-flux-slow")
    assert inc["status"] == "ESCALATED" and "flux" in inc["escalation"]["reason"]
    assert "regress" in inc["escalation"]["reason"]


def test_revert_conflict_is_a_field_level_change(run):
    inc = run("gitops-revert-conflict")
    pr = next(a for a in inc["plan"]["actions"] if a["type"] == "open_revert_pr")
    assert pr["changes"] and all(c.get("field") for c in pr["changes"])


def test_authorship_kept_separate(run):
    cause = run("authorship-ambiguity")["attribution"]["cause"]
    auth = cause["authorship"]
    assert auth["source"] == "k8s_audit" and auth["user_agent"]
    assert {"author", "merged_by", "author_kind"} <= set(auth)


@pytest.mark.parametrize("name", ["ambient-waypoint", "latency-queueing"])
def test_other_variants_processed(run, name):
    assert run(name)["attribution"]["status"] == "attributed"
