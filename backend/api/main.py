"""HTTP API (driving adapter). Thin: validates shape, resolves the caller, delegates to the
IncidentService, and maps domain errors to the Section 12 error body
{"error": CODE, "message": ..., "detail": ...}. Roles come from X-Actor / X-Role headers
(demo roles: viewer, responder, approver, admin - see README).

    uvicorn backend.api.main:app --port 8001
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import Body, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from backend.adapters.store.sql import StoreUnavailable
from backend.adapters.telemetry.live import TelemetryUnavailable
from backend.app.config import FIXTURES_DIR, ROOT
from backend.app.container import Container
from backend.domain.lifecycle import DomainError, Status

VERSION = os.environ.get("CHABAGAN_VERSION", "1.0.0")
container: Optional[Container] = None


def get_container() -> Container:
    global container
    if container is None:
        container = Container()
    return container


app = FastAPI(title="CHA-BAGAN OPS AI", version=VERSION,
              description="Agentic incident commander for the Kolapata Pay service mesh (BanglaShield AI, Team 08)")

_cors_origins = [o.strip() for o in os.environ.get("CHABAGAN_CORS_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials="*" not in _cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


def err(status: int, code: str, message: str, detail: str = "", **extra) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": code, "message": message, "detail": detail, **extra})


@app.exception_handler(DomainError)
async def domain_error(_: Request, e: DomainError):
    return err(e.http, e.code, e.message, e.detail, **{k: v for k, v in e.extra.items() if isinstance(v, (str, int, float, bool, list, dict))
                                                        or v is None})


@app.exception_handler(StoreUnavailable)
async def store_down(_: Request, e: StoreUnavailable):
    return err(503, "STATE_STORE_UNAVAILABLE", "the platform's state store is unreachable",
               "read-only degraded mode: no remediation is executed until the store and audit trail are reachable (fail-closed)")


@app.exception_handler(TelemetryUnavailable)
async def telemetry_down_err(_: Request, e: TelemetryUnavailable):
    return err(503, "READ_ONLY_MODE", "all telemetry paths are unavailable", str(e))


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, e: RequestValidationError):
    first = e.errors()[0] if e.errors() else {}
    loc = ".".join(str(x) for x in first.get("loc", []) if x != "body")
    return err(422, "INVALID_INPUT", f"invalid request: {first.get('msg', 'malformed input')}", f"field: {loc or 'body'}")


@app.middleware("http")
async def observe(request: Request, call_next):
    req_path = request.url.path
    if req_path in ("/", "/favicon.svg") or req_path.startswith("/assets/"):
        response = await call_next(request)
        if req_path.startswith("/assets/"):
            response.headers.setdefault("Cache-Control", "public, max-age=31536000, immutable")
        else:
            response.headers["Cache-Control"] = "no-store, must-revalidate"
        return response
    t0 = time.monotonic()
    c = get_container()
    try:
        response = await call_next(request)
    except StoreUnavailable as e:
        response = await store_down(request, e)
    route = request.scope.get("route")
    path = getattr(route, "path", "unmatched")
    c.metrics.inc("chabagan_http_requests_total", {"method": request.method, "route": path, "status": str(response.status_code)},
                  help="Requests served by this API instance")
    c.metrics.observe("chabagan_http_request_seconds", time.monotonic() - t0, {"route": path},
                      help="API request latency by route (this instance)")
    response.headers["X-Instance"] = c.instance
    response.headers["X-Version"] = VERSION
    return response


def caller(actor: Optional[str], role: Optional[str]) -> tuple:
    return (actor or "anonymous").strip()[:80], (role or "viewer").strip().lower()


def svc():
    return get_container().service


def _serverless_inline_worker() -> bool:
    return bool(os.environ.get("VERCEL") or os.environ.get("CHABAGAN_INLINE_WORKER") == "1")


def _drain_outbox_if_serverless(max_ticks: int = 8) -> None:
    """On serverless hosts (e.g. Vercel) no separate worker daemon runs; drain the transactional
    outbox through the exact same Worker.tick() path so Approve -> Execute -> Verify works live."""
    if not _serverless_inline_worker():
        return
    from backend.app.worker import Worker
    w = Worker(get_container(), name=f"serverless-{get_container().instance}")
    for _ in range(max_ticks):
        if not w.tick():
            break


def _read(actor, role):
    a, r = caller(actor, role)
    svc().require(r, "read", a)
    return a, r


# ============================================================== health
@app.get("/healthz")
def healthz():
    return {"status": "ok", "instance": get_container().instance, "version": VERSION}


def _touch_serverless_heartbeat(c: Container) -> None:
    if _serverless_inline_worker():
        prev = c.store.kv_get("worker_heartbeat") or {}
        c.store.kv_set("worker_heartbeat", {"worker": f"serverless-{c.instance}", "at": datetime.now(timezone.utc).isoformat(),
                                            "processed": prev.get("processed", 0), "mode": "serverless-inline"})


@app.get("/readyz")
def readyz():
    c = get_container()
    store = c.store.health()
    if store.get("ok"):
        _touch_serverless_heartbeat(c)
    hb = c.store.kv_get("worker_heartbeat") if store.get("ok") else None
    hb_age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb["at"])).total_seconds() if hb else None
    breaker = None
    try:
        from backend.app.service import _BREAKER
        breaker = _BREAKER.b.state() if _BREAKER.b else "closed"
    except Exception:
        pass
    body = {"ready": bool(store.get("ok")), "instance": c.instance, "version": VERSION,
            "dependencies": {"state_store": store, "worker": {"heartbeat_age_s": hb_age, "ok": hb_age is not None and hb_age < 60},
                             "telemetry": {"paths": ["primary", "secondary"], "down": sorted(c.telemetry_down()) if store.get("ok") else [],
                                           "ok": len(c.telemetry_down() if store.get("ok") else set()) < 2,
                                           "mode": "read_only" if store.get("ok") and len(c.telemetry_down()) >= 2 else "normal"},
                             "reasoning": {"gemini_key_present": bool(os.environ.get("GEMINI_API_KEY")), "breaker": breaker},
                             "resilience": {"bulkheads": c.bulkheads.snapshot(), "retry_budgets": c.retry_budgets.snapshot(),
                                            "event_bus": c.event_bus.stats()}},
            "mode": "normal" if store.get("ok") else "read_only"}
    return JSONResponse(status_code=200 if store.get("ok") else 503, content=body)


# ============================================================== directory / SLO
@app.get("/services")
def services(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    out, seen = [], set()
    for row in get_container().store.list_incidents():
        for s in ((row.get("source") or {}).get("context") or {}).get("services", []):
            if s["id"] not in seen:
                seen.add(s["id"])
                out.append(s)
    if not out:
        doc = json.loads((FIXTURES_DIR / "corrected" / "scenario-A.compact.json").read_text())
        out = doc["context"]["services"]
    return {"services": out, "edge_path": ["gateway-edge", "payments-api", ["ledger-service", "kyc-service", "fx-rates-service"]]}


@app.get("/slo")
def slo(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    cfg = svc().cfg()["slo"]
    name, s = next(iter(cfg["services"].items()))
    return {"services": [{"id": f"SLO-{name}", "service": name, "objective": s["objective"], "window_days": s["window_days"],
                          "budgeting_method": s.get("budgeting_method"), "exclusions": cfg.get("exclusions", []),
                          "page_burn_rate": cfg["burn_rate_ladder"][0]["factor"], "page_windows": cfg["burn_rate_ladder"],
                          "missing_history": cfg.get("missing_history"), "latency_sli": cfg.get("latency_sli"),
                          "metric_path": cfg.get("metric_path")}],
            "overrides": get_container().store.kv_get("config_overrides", {}), "budget": svc().budget(),
            "audit": get_container().store.kv_get("config_audit", [])[:20]}


@app.get("/slo/export")
def slo_export(format: str = Query("openslo", pattern="^(openslo|prometheus)$"), x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    from backend.app.slo_service import exports
    ex = exports(svc().cfg()["slo"])
    return PlainTextResponse(ex["openslo"] if format == "openslo" else ex["prometheus_rules"], media_type="application/yaml")


@app.put("/slo")
def update_slo(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().update_slo(body, a, r)


@app.post("/slo/recompute")
def recompute(x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    svc().require(r, "configure", a)
    return {"recomputed": svc().recompute_all(a, r)}


@app.get("/fixtures")
def fixtures(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    out = []
    for p in sorted(FIXTURES_DIR.rglob("*.json")):
        rel = p.relative_to(FIXTURES_DIR).as_posix()
        if rel.endswith("index.json") or rel.startswith("agentic/"):
            continue
        try:
            head = json.loads(p.read_text())
            title = head.get("title") or head.get("scenario", "")
        except Exception:
            title = ""
        group = "Part I (as written)" if "/" not in rel else ("Part I corrected" if rel.startswith("corrected/") else
                                                             ("Part II variants" if "variants" in rel else "Part II advanced"))
        out.append({"fixture": rel, "title": title, "group": group, "size_kb": round(p.stat().st_size / 1024)})
    return {"fixtures": out}


# ============================================================== incidents
@app.post("/incidents/replay", status_code=201)
def replay(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    wait = True if _serverless_inline_worker() else (not body.get("async", False))
    res = svc().replay(body.get("fixture"), a, r, reasoning=body.get("reasoning"), wait=wait)
    _drain_outbox_if_serverless()
    return svc().get(res["id"]) if _serverless_inline_worker() and isinstance(res, dict) and res.get("id") else res


@app.post("/incidents/upload", status_code=201)
def upload(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    doc = body.get("document")
    if not isinstance(doc, dict):
        return err(422, "INVALID_INPUT", "field 'document' must be an observation document (JSON object)", "see docs/FIXTURE_FORMAT.md")
    wait = True if _serverless_inline_worker() else (not body.get("async", False))
    res = svc().replay(None, a, r, reasoning=body.get("reasoning"), wait=wait, document=doc,
                       label=str(body.get("label") or "upload")[:80])
    _drain_outbox_if_serverless()
    return svc().get(res["id"]) if _serverless_inline_worker() and isinstance(res, dict) and res.get("id") else res


@app.get("/incidents")
def list_incidents(status: Optional[str] = None, severity: Optional[str] = None, service: Optional[str] = None,
                   x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {"incidents": svc().list(status, severity, service)}


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return svc().get(incident_id)


@app.patch("/incidents/{incident_id}")
def patch_incident(incident_id: str, body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().patch(incident_id, body, a, r)


@app.get("/incidents/{incident_id}/observations")
def observations(incident_id: str, kind: Optional[str] = None, limit: int = Query(200, ge=1, le=5000), offset: int = Query(0, ge=0),
                 x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return svc().observations(incident_id, kind, limit, offset)


@app.get("/observations")
def observations_root(incident: str = Query(...), kind: Optional[str] = None, limit: int = Query(200, ge=1, le=5000),
                      x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return svc().observations(incident, kind, limit, 0)


@app.post("/incidents/{incident_id}/attribution")
def attribution(incident_id: str, body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(body.get("actor") or x_actor, x_role)
    return svc().attribution_decision(incident_id, body, a, r)


@app.post("/incidents/{incident_id}/plans", status_code=201)
def plans(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().create_plan(incident_id, a, r)


@app.patch("/incidents/{incident_id}/plans/actions/{action_id}")
def edit_action(incident_id: str, action_id: str, body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().edit_plan(incident_id, action_id, body.get("edits"), a, r, body.get("rationale", ""))


@app.post("/incidents/{incident_id}/approvals")
def approvals(incident_id: str, body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    res = svc().approve(incident_id, body, a, r)
    _drain_outbox_if_serverless()
    return svc().get(incident_id) if _serverless_inline_worker() else res


@app.post("/incidents/{incident_id}/actions")
def actions(incident_id: str, body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None),
            idempotency_key: Optional[str] = Header(None)):
    a, r = caller(body.get("actor") or x_actor, x_role)
    status, out = svc().execute(incident_id, body, a, r, idempotency_key)
    if status == 202 and _serverless_inline_worker():
        _drain_outbox_if_serverless()
        out["incident"] = svc().get(incident_id)
    return JSONResponse(status_code=status, content=json.loads(json.dumps(out, default=str)))


@app.post("/incidents/{incident_id}/actions/auto")
def actions_auto(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    res = svc().rerun_action_auto(incident_id, a, r)
    _drain_outbox_if_serverless()
    return svc().get(incident_id) if _serverless_inline_worker() else res


@app.post("/incidents/{incident_id}/verification")
def verification(incident_id: str, body: dict = Body(default={}), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().verify(incident_id, a, r, body=body)


@app.post("/incidents/{incident_id}/closure")
def closure(incident_id: str, body: dict = Body(default={}), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().close(incident_id, body, a, r)


@app.post("/incidents/{incident_id}/reopen")
def reopen(incident_id: str, body: dict = Body(default={}), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().reopen(incident_id, body, a, r)


@app.post("/incidents/{incident_id}/escalate")
def escalate(incident_id: str, body: dict = Body(default={}), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().escalate(incident_id, body, a, r)


@app.post("/incidents/{incident_id}/takeover")
def takeover(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().takeover(incident_id, a, r)


@app.get("/incidents/{incident_id}/review", response_class=PlainTextResponse)
def review(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return svc().review(incident_id)


@app.get("/incidents/{incident_id}/trajectory")
def trajectory(incident_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    inc = svc().load(incident_id)
    return {"incident": incident_id, "steps": inc.trajectory, "ai_status": (inc.attribution or {}).get("ai_status")}


@app.get("/incidents/{incident_id}/stream")
async def stream(incident_id: str, request: Request):
    """Server-sent events: one message whenever the incident's version changes (polling also works)."""
    svc().load(incident_id)

    async def gen():
        last = -1
        max_ticks = 20 if os.environ.get("VERCEL") else 600
        for _ in range(max_ticks):
            if await request.is_disconnected():
                break
            evs = get_container().store.load(incident_id)
            v = evs[-1]["seq"] if evs else 0
            if v != last:
                last = v
                yield f"data: {json.dumps({'version': v, 'type': evs[-1]['type'] if evs else None})}\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/revisions")
def revisions(path: Optional[str] = None, repository: Optional[str] = None, x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {"revisions": svc().revisions(path, repository)}


@app.get("/history/{entity_id}")
def history(entity_id: str, x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {"entity_id": entity_id, "history": svc().history(entity_id)}


@app.get("/history")
def history_feed(after: int = 0, limit: int = Query(100, ge=1, le=500), x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {"events": [{k: v for k, v in e.items() if k != "data"} | {"note": e.get("note")}
                       for e in get_container().store.events_since(after, limit)]}


# ============================================================== autonomy / learning / platform
@app.get("/autonomy")
def get_autonomy(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {**svc().autonomy_state(), "levels": {"L0": "observe and explain", "L1": "suggest", "L2": "act with approval",
                                                 "L3": "act within guardrails, then report"},
            "audit": get_container().store.kv_get("autonomy_audit", [])[:20]}


@app.put("/autonomy")
def put_autonomy(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    return svc().set_autonomy(body.get("level"), a, r, incident_id=body.get("incident"), kill_switch=body.get("kill_switch"))


@app.get("/calibration")
def calibration(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {**svc().calibration(), "corrections": get_container().store.kv_get("corrections", [])}


@app.get("/budget")
def budget(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return svc().budget()


@app.get("/notifications")
def notifications(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    return {"notifications": get_container().store.kv_get("notifications", [])[:50]}


@app.get("/prs")
def prs(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    git = get_container().git
    label = ("Real Git operations on a local repository (no remote is pushed)" if git.mode == "real" else
             "Simulated Git: this host has no git binary, so branch and commit are content hashes; the diff and CI checks are real")
    return {"pull_requests": git.list_prs(), "repo": str(git.root), "git": git.mode, "label": label}


@app.get("/observability/spans")
def spans(trace_id: Optional[str] = None, limit: int = Query(200, ge=1, le=2000)):
    return {"spans": get_container().tracer.recent(limit, trace_id), "instance": get_container().instance}


@app.get("/observability/logs")
def obs_logs(trace_id: Optional[str] = None, limit: int = Query(200, ge=1, le=2000)):
    return {"logs": get_container().tracer.recent_logs(limit, trace_id), "instance": get_container().instance}


def platform_state() -> dict:
    c = get_container()
    st = c.store.outbox_stats()
    hb = c.store.kv_get("worker_heartbeat")
    hb_age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb["at"])).total_seconds() if hb else None
    rows = c.store.list_incidents()
    by_status: dict = {}
    for r in rows:
        by_status[r.get("status")] = by_status.get(r.get("status"), 0) + 1
    from datetime import timedelta
    reverts = c.store.count_events("controller_reverted_platform_action", datetime.now(timezone.utc) - timedelta(hours=1))
    executed = c.store.count_events("action_executed", datetime.now(timezone.utc) - timedelta(hours=24))
    failed = c.store.count_events("action_failed", datetime.now(timezone.utc) - timedelta(hours=24))
    open_rows = [r for r in rows if r.get("status") != Status.RESOLVED]
    burns = [b for b in (((r.get("indicator") or {}).get("indicator") or {}).get("burn") for r in open_rows) if b is not None]
    # SEV-1 page condition (judge finding P0-2): the domain ladder is a two-window check (short AND
    # long burn both over the tier factor, Google SRE multiwindow alerting); a single open 5-minute
    # window can show a very high short-window burn while the long window stays under the tier-1
    # factor, which must NOT page on its own. "any_tier_firing" uses each incident's own stored ladder
    # (already evaluated under the configured missing_history policy), not a raw burn re-threshold.
    any_tier_firing = any(t.get("fires") for r in open_rows for t in ((r.get("indicator") or {}).get("ladder") or []))
    return {"outbox": st, "worker": {"heartbeat": hb, "heartbeat_age_s": hb_age}, "incidents_by_status": by_status,
            "controller_reverts_1h": reverts, "actions_24h": {"executed": executed, "failed": failed},
            "max_open_burn": max(burns) if burns else 0.0,            # projected/single-window risk signal, shown separately
            "any_tier_firing": any_tier_firing,                       # the real two-window page condition
            "budget": svc().budget(), "autonomy": svc().autonomy_state()}


ALERTS = [
    {"id": "SLOBurnPage", "condition": "an open incident's stored burn-rate ladder has a tier where BOTH the long "
                                       "AND short window exceed the tier's factor (Google SRE two-window alerting; "
                                       "the raw single-window burn alone, shown separately as a projected-risk "
                                       "signal, never pages on its own)",
     "window": "per tier: 1h/5m, 6h/30m, 1d/2h, 3d/6h", "recovery": "no open incident has a firing tier, or all are resolved"},
    {"id": "WorkerStalled", "condition": "worker heartbeat older than 60 s OR oldest pending action older than 120 s",
     "window": "evaluated every scrape (15 s)", "recovery": "heartbeat fresh (< 60 s) and queue age < 120 s"},
    {"id": "ControllerRevertedPlatformAction", "condition": "a self-healing GitOps controller reverted a platform action in the last hour",
     "window": "1h", "recovery": "no controller revert for 1 h"},
    {"id": "DeadMansSwitch", "condition": "always firing while the alert pipeline works", "window": "continuous",
     "recovery": "never (its absence is the alert)"},
]


@app.get("/alerts")
def alerts():
    c = get_container()
    _touch_serverless_heartbeat(c)
    p = platform_state()
    hb_age = p["worker"]["heartbeat_age_s"]
    firing = {"SLOBurnPage": p["any_tier_firing"],
              "WorkerStalled": (hb_age is None or hb_age > 60) or p["outbox"]["oldest_pending_age_s"] > 120,
              "ControllerRevertedPlatformAction": p["controller_reverts_1h"] > 0, "DeadMansSwitch": True}
    log = c.store.kv_get("alert_log", [])
    state = c.store.kv_get("alert_state", {})
    now = datetime.now(timezone.utc).isoformat()
    for k, v in firing.items():
        if state.get(k) != v:
            log = ([{"alert": k, "state": "firing" if v else "resolved", "at": now,
                     "evidence": {"max_open_burn": p["max_open_burn"], "any_tier_firing": p["any_tier_firing"],
                                  "heartbeat_age_s": hb_age, "queue_age_s": p["outbox"]["oldest_pending_age_s"],
                                  "controller_reverts_1h": p["controller_reverts_1h"]}}]
                   + log)[:200]
            state[k] = v
    c.store.kv_set("alert_state", state)
    c.store.kv_set("alert_log", log)
    return {"alerts": [dict(a, firing=firing[a["id"]]) for a in ALERTS], "log": log[:50], "platform": p}


@app.post("/alerts/ingest", status_code=201)
def ingest_alerts(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    """Scenario O: coalesce multiple independently submitted service alerts sharing an upstream cause into one incident."""
    a, r = caller(x_actor, x_role)
    items = body.get("alerts") if isinstance(body.get("alerts"), list) else ([body] if body.get("service") else [])
    window_s = int(body.get("window_seconds", 120))
    return svc().ingest_alerts(items, a, r, window_seconds=window_s)


@app.post("/ai/classify-log")
def classify_log(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    """Section 7 #1: classify an unstructured proxy log line with input-guardrail injection scanning."""
    a, r = caller(x_actor, x_role)
    return svc().classify_log(body.get("log") or body.get("message") or "", a, r)


def own_slo() -> dict:
    """R13: the platform's own availability & latency SLO over the requests this instance served
    (non-5xx / all; health, metrics and static assets excluded). Per instance and since process start."""
    c = get_container()
    objective = float(((c.service.cfg().get("slo") or {}).get("platform") or {}).get("objective", 0.99))
    total = bad = 0.0
    excl = ("/healthz", "/readyz", "/metrics", "/assets", "/favicon")
    for (name, labels), v in list(c.metrics.counters.items()):
        if name != "chabagan_http_requests_total":
            continue
        lab = dict(labels)
        if lab.get("route", "").startswith(excl):
            continue
        total += v
        bad += v if str(lab.get("status", "")).startswith("5") else 0
    avail = (1 - bad / total) if total else None
    p50 = c.metrics.quantile("chabagan_http_request_seconds", 0.50, exclude_route_prefixes=excl)
    p95 = c.metrics.quantile("chabagan_http_request_seconds", 0.95, exclude_route_prefixes=excl)
    p99 = c.metrics.quantile("chabagan_http_request_seconds", 0.99, exclude_route_prefixes=excl)
    return {
        "objective": objective,
        "requests": total,
        "errors": bad,
        "availability": avail,
        "burn": (bad / total) / (1 - objective) if total else None,
        "latency_ms": {
            "p50": round(p50 * 1000, 2) if p50 is not None else None,
            "p95": round(p95 * 1000, 2) if p95 is not None else None,
            "p99": round(p99 * 1000, 2) if p99 is not None else None,
        },
        "scope": f"instance {c.instance}, since start",
    }


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    c = get_container()
    bh = c.bulkheads.snapshot()
    rb = c.retry_budgets.snapshot()
    try:
        p = platform_state()
        g = {"chabagan_outbox_depth": [({}, p["outbox"]["depth"])],
             "chabagan_outbox_oldest_pending_age_seconds": [({}, p["outbox"]["oldest_pending_age_s"])],
             "chabagan_worker_heartbeat_age_seconds": [({}, p["worker"]["heartbeat_age_s"] if p["worker"]["heartbeat_age_s"] is not None else -1)],
             "chabagan_incidents": [({"status": k or "none"}, v) for k, v in p["incidents_by_status"].items()],
             "chabagan_controller_reverts_last_hour": [({}, p["controller_reverts_1h"])],
             "chabagan_open_incident_max_burn_rate": [({}, p["max_open_burn"])],           # projected risk only
             "chabagan_open_incident_tier_firing": [({}, 1 if p["any_tier_firing"] else 0)],  # the real page condition
             "chabagan_error_budget_remaining_ratio": [({"service": "payments-api"}, p["budget"]["remaining"])],
             "chabagan_kill_switch": [({}, 1 if p["autonomy"].get("kill_switch") else 0)],
             "chabagan_platform_slo_objective": [({}, own_slo()["objective"])],
             "chabagan_platform_availability_ratio": [({"instance": c.instance}, own_slo()["availability"] if own_slo()["availability"] is not None else 1)],
             "chabagan_bulkhead_active": [({"pool": name}, st["active"]) for name, st in bh.items()],
             "chabagan_bulkhead_rejected_total": [({"pool": name}, st["rejected"]) for name, st in bh.items()],
             "chabagan_retry_budget_used": [({"adapter": name}, st["used_in_window"]) for name, st in rb.items()],
             "chabagan_state_store_up": [({"kind": c.store.kind}, 1)]}
    except StoreUnavailable:
        g = {"chabagan_state_store_up": [({"kind": c.store.kind}, 0)]}
    return c.metrics.render(g)


@app.get("/dashboard")
def dashboard(x_actor: str = Header(None), x_role: str = Header(None)):
    _read(x_actor, x_role)
    c = get_container()
    p = platform_state()
    rows = c.store.list_incidents()
    per_service = {}
    for r in rows:
        ind = ((r.get("indicator") or {}).get("indicator")) or {}
        s = r.get("service") or "payments-api"
        row = per_service.setdefault(s, {"service": s, "incidents": 0, "latest": None})
        row["incidents"] += 1
        if not row["latest"]:
            row["latest"] = {"incident": r["id"], "requests": ind.get("total"), "error_rate": ind.get("error_rate"), "burn": ind.get("burn"),
                             "ladder": [{"tier": t["tier"], "windows": t["windows"], "fires": t["fires"]}
                                        for t in (r.get("indicator") or {}).get("ladder", [])],
                             "excluded": {e["id"]: e.get("removed") for e in ind.get("exclusions", [])}}
    http = {k[1]: v for k, v in c.metrics.counters.items() if k[0] == "chabagan_http_requests_total"}
    total = sum(http.values())
    return {
        "platform": p,
        "services": list(per_service.values()),
        "api": {"instance": c.instance, "requests_served": total, "own_slo": own_slo()},
        "alerts": alerts()["alerts"],
        "resilience": {"bulkheads": c.bulkheads.snapshot(), "retry_budgets": c.retry_budgets.snapshot(), "event_bus": c.event_bus.stats()},
        "observability": {"spans": len(c.tracer.spans), "logs": len(c.tracer.logs), "otlp_configured": bool(c.tracer.endpoint)},
    }


@app.put("/admin/telemetry")
def telemetry_paths(body: dict = Body(...), x_actor: str = Header(None), x_role: str = Header(None)):
    """Chaos control for the 14B failover demo: mark telemetry paths down (admin only, audited)."""
    a, r = caller(x_actor, x_role)
    svc().require(r, "configure", a)
    down = body.get("down", [])
    if not isinstance(down, list) or any(d not in ("primary", "secondary") for d in down):
        return err(422, "INVALID_INPUT", "field 'down' must be a list drawn from ['primary', 'secondary']", "e.g. {\"down\": [\"primary\"]}")
    c = get_container()
    c.store.kv_set("telemetry_down", down)
    audit = [{"actor": a, "role": r, "down": down, "at": datetime.now(timezone.utc).isoformat()}] + c.store.kv_get("config_audit", [])
    c.store.kv_set("config_audit", audit[:200])
    return {"down": down, "mode": "read_only" if len(down) >= 2 else ("failover" if down else "normal")}


@app.post("/admin/reset")
def reset(x_actor: str = Header(None), x_role: str = Header(None)):
    a, r = caller(x_actor, x_role)
    svc().require(r, "reset", a)
    get_container().store.reset_all()
    return {"reset": True, "by": a}


# ============================================================== UI
def _resolve_ui_dist() -> Path:
    env_dir = os.environ.get("CHABAGAN_UI_DIR")
    if env_dir:
        return Path(env_dir)
    for cand in (ROOT / "frontend" / "dist", Path(__file__).resolve().parents[2] / "frontend" / "dist", Path.cwd() / "frontend" / "dist"):
        if (cand / "index.html").exists():
            return cand
    return ROOT / "frontend" / "dist"


DIST = _resolve_ui_dist()
if (DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")


@app.get("/", include_in_schema=False)
def index():
    if (DIST / "index.html").exists():
        return FileResponse(DIST / "index.html")
    return JSONResponse({"name": "CHA-BAGAN OPS AI", "ui": "build the UI with: cd frontend && npm install && npm run build", "docs": "/docs"})


@app.get("/app/{rest:path}", include_in_schema=False)
def spa(rest: str):
    return index()


@app.get("/favicon.svg", include_in_schema=False)
def favicon():
    f = DIST / "favicon.svg"
    return FileResponse(f) if f.exists() else Response(status_code=404)


@app.get("/assets/{asset_path:path}", include_in_schema=False)
def fallback_asset(asset_path: str):
    assets_root = (DIST / "assets").resolve()
    target = (assets_root / asset_path).resolve()
    if target.is_file() and target.is_relative_to(assets_root):
        return FileResponse(target)
    return Response(status_code=404)
