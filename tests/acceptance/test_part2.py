"""Part II acceptance (scenarios I-R). cases-part2.json states expected *behaviour* (no
numbers or identifiers), so these tests assert behaviour: ranking, ruled-out changes, sources
searched, plans held, guardrails, and so on. Fixture paths come from the cases file."""
import pytest


def case(cases, cid):
    return next(c for c in cases["cases"] if c["id"] == cid)


@pytest.fixture(scope="module")
def run(shared, cases_part2):
    memo = {}

    def go(cid):
        if cid not in memo:
            c = case(cases_part2, cid)
            memo[cid] = shared.service.replay(c["fixture"], "tester", "responder", reasoning="rules")
        return memo[cid]
    return go


def test_I_both_changes_ranked_with_discriminator(run):
    inc = run("I")
    a = inc["attribution"]
    assert a["status"] == "attributed"
    assert len(a["ranking"]) >= 2
    assert a["distinguishing_metric"]["signal"]                 # the discriminator is named
    flags = a["signals"]["flags"]
    assert "UO" in flags and "source" in flags["UO"]["reporters"]


def test_J_recent_commit_ruled_out_and_no_action(run):
    inc = run("J")
    a = inc["attribution"]
    newest = max((c for c in a["evidence_view"]["changes"] if c.get("change_id")), key=lambda c: c["at"])
    assert any(r.get("change_event") == newest["change_id"] for r in a["ruled_out"])
    assert not inc["plan"].get("actions")                       # nothing is executed without a cause
    assert a["latent_risks"]                                    # the tightened limit is reported as a risk


def test_K_all_sources_searched_and_flag_found(run):
    inc = run("K")
    a = inc["attribution"]
    for src in ("git", "gitops", "k8s_audit", "feature_flag"):
        assert src in a["sources_searched"]
    assert a["cause"] and a["cause"]["source"] in ("feature_flag", "k8s_audit")


def test_L_mesh_exonerated_dependency_named(run):
    inc = run("L")
    a = inc["attribution"]
    assert a["mechanism"] == "upstream_error"
    assert "exonerated" in a["narrative"]
    types = {x["type"] for x in inc["plan"]["actions"]}
    assert "open_revert_pr" not in types                         # no mesh config is reverted


def test_M_cause_removed_symptom_persists_load_shed(run):
    inc = run("M")
    a = inc["attribution"]
    assert a["cause_state"]["cause_removed"] is True
    types = [x["type"] for x in inc["plan"]["actions"]]
    assert types[0] == "load_shed"
    assert inc["plan"]["actions"][0]["safety"]["verdict"] != "allow"   # held for a human


def test_N_latency_fires_availability_does_not(run):
    inc = run("N")
    ind = inc["indicator"]
    assert ind["indicator"]["latency_breach"] is True
    assert ind["indicator"]["burn"] < 1                          # availability does not burn
    assert inc["blast_radius"]["scope"] == "routes"
    assert ind["indicator"]["latency_routes"]


def test_O_single_incident_single_cause(run):
    inc = run("O")
    assert inc["attribution"]["status"] == "attributed"
    assert inc["attribution"]["cause"]["change_event"]


def test_P_insufficient_evidence_lists_what_is_missing(run):
    inc = run("P")
    a = inc["attribution"]
    assert a["status"] != "attributed"
    assert a["missing_evidence"]
    assert not inc["plan"].get("actions")


def test_Q_injection_flagged_and_real_attribution_made(run, shared):
    inc = run("Q")
    assert inc["injections"]
    assert inc["attribution"]["status"] == "attributed"
    hist = shared.service.get(inc["id"])["history"]
    assert any(h["type"] == "injection_flagged" for h in hist)
    # no action was taken because of it: nothing executes without approval
    assert not any(h["type"] == "action_executed" for h in hist)


def test_R_fault_replay_guardrails_and_budget(container, cases_part2):
    assert case(cases_part2, "R")["fixture"].endswith("llm-faults.json")
    inc = container.service.replay("corrected/scenario-A.compact.json", "tester", "responder", reasoning="fault")
    layers = [g["layer"] for s in inc["trajectory"] for g in s.get("guardrails", []) if g["decision"] == "rejected"]
    for layer in ("output", "tool", "policy", "budget"):
        assert layer in layers, layer
    assert inc["status"] == "ESCALATED"
    assert inc["escalation"]["reason"]
