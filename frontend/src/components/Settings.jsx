import { useEffect, useState } from "react";
import { ROLES, api, getIdentity, setIdentity } from "../api.js";
import { Card, Pill, fmtTime, tr, useLang } from "./ui.jsx";

export default function Settings({ toast, onIdentity }) {
  const [id, setId] = useState(getIdentity());
  const [lang] = useLang();
  const [auto, setAuto] = useState(null);
  const [slo, setSlo] = useState(null);
  const [objective, setObjective] = useState("");
  const [busy, setBusy] = useState(false);
  const [down, setDown] = useState([]);

  const load = async () => {
    try {
      const [a, s] = await Promise.all([api("/autonomy"), api("/slo")]);
      setAuto(a); setSlo(s);
      setObjective(String(s.services[0].objective));
      const r = await fetch("/readyz").then((x) => x.json()).catch(() => ({}));
      setDown(r.dependencies?.telemetry?.down || []);
    } catch (e) { toast({ tone: "red", title: e.code, body: e.message }); }
  };
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (fn, ok) => {
    setBusy(true);
    try { await fn(); if (ok) toast({ tone: "green", ...ok }); } catch (e) {
      toast({ tone: "red", title: `${e.status || ""} ${e.code}`, body: `${e.message}${e.detail ? ` — ${e.detail}` : ""}`, ms: 9000 });
    } finally { setBusy(false); load(); }
  };

  const saveIdentity = (next) => { setId(next); setIdentity(next); onIdentity(next); };
  const s = slo?.services?.[0];
  const ex = slo?.overrides?.slo?.exclusions || {};

  return (
    <div className="pad">
      <header className="page-h"><div><h1>Settings</h1><p className="muted">Who you are, how much the agent may do, and what the SLO means</p></div></header>
      <div className="grid-2">
        <Card title="Your identity (demo)" subtitle="Sent as X-Actor and X-Role; the server enforces every permission">
          <label className="field"><span>Name</span>
            <input value={id.actor} onChange={(e) => saveIdentity({ ...id, actor: e.target.value.slice(0, 60) || "anonymous" })} /></label>
          <div className="role-grid" role="radiogroup" aria-label="Role">
            {ROLES.map((r) => (
              <label key={r.id} className={`choice ${id.role === r.id ? "on" : ""}`}>
                <input type="radio" name="role" checked={id.role === r.id} onChange={() => saveIdentity({ ...id, role: r.id })} />
                <span><strong>{r.label}</strong><br /><span className="small muted">{r.can}</span></span>
              </label>
            ))}
          </div>
        </Card>

        <Card title="Agent autonomy" subtitle="Applies to every open incident; safety guards apply at every level"
          action={auto?.kill_switch ? <Pill tone="red">Kill switch ON</Pill> : <Pill tone="green">{auto?.level || "…"}</Pill>}>
          <div className="row wrap gap-s">
            {["L0", "L1", "L2", "L3"].map((l) => (
              <button key={l} className={`btn ${auto?.level === l ? "primary" : ""}`} disabled={busy}
                onClick={() => run(() => api("/autonomy", { method: "PUT", body: { level: l } }), { title: `Autonomy ${l}` })}>
                {l}<span className="btn-sub">{auto?.levels?.[l]}</span>
              </button>
            ))}
          </div>
          <div className="kill">
            <div>
              <strong>Kill switch</strong>
              <p className="small muted">Stops every automatic action at once; the agent can only observe and explain (L0). Admin only.</p>
            </div>
            <button className={`switch ${auto?.kill_switch ? "on" : ""}`} role="switch" aria-checked={!!auto?.kill_switch} aria-label="Kill switch" disabled={busy}
              onClick={() => run(() => api("/autonomy", { method: "PUT", body: { kill_switch: !auto?.kill_switch } }),
                { title: auto?.kill_switch ? "Kill switch off" : "Kill switch ON", body: auto?.kill_switch ? "autonomy restored" : "all automatic actions stopped" })}>
              <span />
            </button>
          </div>
          {(auto?.audit || []).length > 0 && <p className="small muted">Last change by {auto.audit[0].after?.changed_by} at {fmtTime(auto.audit[0].after?.changed_at, true)}</p>}
        </Card>

        <Card title="SLO objective" subtitle="Saving recomputes indicators, budgets and tiers for stored observations (no re-ingest). Admin only.">
          {s && (
            <>
              <label className="field"><span>Objective (e.g. 0.999 = 99.9%)</span>
                <input value={objective} onChange={(e) => setObjective(e.target.value)} inputMode="decimal" /></label>
              <label className="field"><span>Missing history assumption</span>
                <select value={s.missing_history} disabled={busy}
                  onChange={(e) => run(() => api("/slo", { method: "PUT", body: { missing_history: e.target.value } }), { title: "Assumption changed", body: "incidents recomputed" })}>
                  <option value="assume_clean">assume clean (unseen history was healthy)</option>
                  <option value="assume_sustained">assume sustained (unseen history burned the same)</option>
                </select></label>
              <h4>Exclusions</h4>
              {(s.exclusions || []).map((e) => {
                const on = ex[e.id] ?? e.enabled !== false;
                return (
                  <div key={e.id} className="kill">
                    <div><strong>{e.id}</strong><p className="small muted">{e.explain}</p></div>
                    <button className={`switch ${on ? "on" : ""}`} role="switch" aria-checked={on} aria-label={`Exclusion ${e.id}`} disabled={busy}
                      onClick={() => run(() => api("/slo", { method: "PUT", body: { exclusions: { [e.id]: !on } } }), { title: `${e.id} ${on ? "disabled" : "enabled"}`, body: "incidents recomputed" })}>
                      <span />
                    </button>
                  </div>
                );
              })}
              <div className="action-bar">
                <button className="btn primary" disabled={busy || objective === String(s.objective)}
                  onClick={() => run(() => api("/slo", { method: "PUT", body: { objective: Number(objective) } }), { title: "Objective saved", body: "incidents recomputed" })}>Save objective</button>
              </div>
            </>
          )}
        </Card>

        <Card title="Telemetry failover drill" subtitle="Two telemetry paths; analysis fails over, and goes read-only when both are down. Admin only.">
          {["primary", "secondary"].map((p) => {
            const isDown = down.includes(p);
            return (
              <div key={p} className="kill">
                <div><strong>{p} path</strong><p className="small muted">{isDown ? "marked down: calls fail and the breaker opens" : "serving"}</p></div>
                <button className={`switch ${!isDown ? "on" : ""}`} role="switch" aria-checked={!isDown} aria-label={`${p} telemetry path`} disabled={busy}
                  onClick={() => run(() => api("/admin/telemetry", { method: "PUT", body: { down: isDown ? down.filter((x) => x !== p) : [...down, p] } }),
                    { title: `${p} ${isDown ? "restored" : "down"}` })}>
                  <span />
                </button>
              </div>
            );
          })}
          <p className="small">{down.length >= 2 ? "Both paths down: new investigations escalate in read-only mode; nothing is executed." : down.length ? "Failover active: the other path serves every query." : "Normal."}</p>
        </Card>

        <Card title={tr(lang, "resetTitle")} subtitle={tr(lang, "resetSub")}>
          <p className="small muted">Clears incidents, outbox events, and audit logs so you can run a clean judge walkthrough from Scenario A/I/O.</p>
          <div className="action-bar">
            <button type="button" className="btn primary" disabled={busy || id.role !== "admin"}
              onClick={() => run(() => api("/admin/reset", { method: "POST" }), { title: "Demo reset complete", body: "incident queue restored to clean baseline" })}>
              {tr(lang, "resetBtn")}
            </button>
          </div>
          {id.role !== "admin" && <p className="small muted" style={{ marginTop: 8 }}>Switch role to <code>admin</code> in Identity to enable reset.</p>}
        </Card>
      </div>
    </div>
  );
}
