import { useEffect, useState } from "react";
import { api } from "../api.js";
import { Card, Label, Pill, Stat, ago, fmtBurn, fmtNum, fmtPct, fmtTime } from "./ui.jsx";

// Operational view of the platform itself: SLO definition and budget, the worker and its
// queue, readiness of each dependency, the alert rules with their state, and Git PRs.

export default function Platform({ toast }) {
  const [d, setD] = useState(null);
  const [ready, setReady] = useState(null);
  const [slo, setSlo] = useState(null);
  const [prs, setPrs] = useState([]);
  const [cal, setCal] = useState(null);
  const [own, setOwn] = useState(null);
  const [svcRows, setSvcRows] = useState([]);
  const [apiInfo, setApiInfo] = useState(null);

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const [a, s, p, c, dash] = await Promise.all([api("/alerts"), api("/slo"), api("/prs"), api("/calibration"), api("/dashboard")]);
        if (!alive) return;
        setD(a); setSlo(s); setPrs(p.pull_requests || []); setCal(c); setOwn(dash.api?.own_slo || null);
        setSvcRows(dash.services || []); setApiInfo(dash.api || null);
      } catch (e) { toast({ tone: "red", title: e.code, body: e.message }); }
      try {
        const r = await fetch("/readyz");
        const body = await r.json();
        if (alive) setReady({ ...body, http: r.status });
      } catch { if (alive) setReady({ ready: false, http: 0 }); }
    };
    load();
    const t = setInterval(load, 4000);
    return () => { alive = false; clearInterval(t); };
  }, [toast]);

  if (!d || !slo) return <div className="pad muted">Loading platform state…</div>;
  const p = d.platform;
  const s = slo.services[0];
  const hb = p.worker.heartbeat_age_s;
  const deps = ready?.dependencies || {};

  return (
    <div className="pad">
      <header className="page-h">
        <div>
          <h1>Platform</h1>
          <p className="muted">How CHA-BAGAN OPS itself is doing · served by {ready?.instance || "?"} ({ready?.version})</p>
        </div>
        <span className={`pill tone-${ready?.ready ? "green" : "red"}`}>{ready?.ready ? "Ready" : "Not ready"} · mode {ready?.mode || "?"}</span>
      </header>

      <div className="grid-3">
        <Card title="Error budget" subtitle={`${s.service} · ${fmtPct(s.objective, 2)} over ${s.window_days} days (${s.budgeting_method})`}>
          <div className="stats">
            <Stat label="Remaining" value={fmtPct(p.budget.remaining, 1)} tone={p.budget.remaining < 0.25 ? "red" : p.budget.remaining < 0.5 ? "orange" : "green"} />
            <Stat label="Consumed" value={fmtPct(p.budget.consumed, 2)} />
          </div>
          <div className="meter" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(p.budget.remaining * 100)} aria-label="Error budget remaining">
            <span style={{ width: `${Math.max(0, Math.min(100, p.budget.remaining * 100))}%` }} />
          </div>
          <p className="small muted">Paging: {s.page_windows.map((w) => `${w.long}/${w.short} ≥ ${w.factor}×`).join(" · ")}</p>
        </Card>
        <Card title="Worker & queue" subtitle="Executes approved actions from the outbox">
          <div className="stats">
            <Stat label="Heartbeat" value={hb == null ? "none" : `${Math.round(hb)} s`} tone={hb == null || hb > 60 ? "red" : "green"} hint="age of the last tick" />
            <Stat label="Queue depth" value={p.outbox.depth} tone={p.outbox.depth > 0 ? "orange" : undefined} />
            <Stat label="Oldest pending" value={`${Math.round(p.outbox.oldest_pending_age_s)} s`} tone={p.outbox.oldest_pending_age_s > 120 ? "red" : undefined} />
          </div>
          <p className="small muted">{p.worker.heartbeat ? `Last tick by ${p.worker.heartbeat.worker} ${ago(p.worker.heartbeat.at)}` : "No worker has reported yet. Start it with: python -m backend.app.worker"}</p>
          <p className="small">Actions 24 h: {p.actions_24h.executed} executed · {p.actions_24h.failed} failed</p>
        </Card>
        <Card title="Dependencies" subtitle="What /readyz checks">
          <ul className="dep-list">
            <li><span>State store</span><Pill tone={deps.state_store?.ok ? "green" : "red"}>{deps.state_store?.kind || "?"} {deps.state_store?.ok ? "up" : "down"}</Pill></li>
            <li><span>Worker</span><Pill tone={deps.worker?.ok ? "green" : "orange"}>{deps.worker?.ok ? "fresh" : "stale"}</Pill></li>
            <li><span>Telemetry</span><Pill tone={deps.telemetry?.ok ? (deps.telemetry?.down?.length ? "orange" : "green") : "red"}>
              {deps.telemetry?.down?.length ? `${deps.telemetry.down.join(", ")} down` : "both paths up"}</Pill></li>
            <li><span>Reasoning model</span><Pill tone={deps.reasoning?.gemini_key_present ? "green" : "gray"}>
              {deps.reasoning?.gemini_key_present ? `Gemini key set · breaker ${deps.reasoning?.breaker}` : "no key: rules adapter"}</Pill></li>
            {own && (
              <li title={`Non-5xx share of API requests · ${own.scope}`}>
                <span>API availability (own SLO {fmtPct(own.objective, 0)})</span>
                <Pill tone={own.availability == null ? "gray" : own.availability >= own.objective ? "green" : "red"}>
                  {own.availability == null ? "no traffic yet" : `${fmtPct(own.availability, 2)} of ${Math.round(own.requests)}`}</Pill>
              </li>
            )}
          </ul>
        </Card>
      </div>

      <Card title="Alert rules" subtitle="Evaluated on every scrape; state changes are logged with their evidence">
        <div className="table-scroll">
          <table className="data">
            <thead><tr><th>Alert</th><th>State</th><th>Condition</th><th>Window</th><th>Recovers when</th></tr></thead>
            <tbody>{d.alerts.map((a) => (
              <tr key={a.id} className={a.firing && a.id !== "DeadMansSwitch" ? "hot" : ""}>
                <td><strong>{a.id}</strong></td>
                <td>{a.firing ? <Pill tone={a.id === "DeadMansSwitch" ? "blue" : "red"}>{a.id === "DeadMansSwitch" ? "Firing (healthy)" : "Firing"}</Pill> : <Pill tone="green">OK</Pill>}</td>
                <td className="small">{a.condition}</td><td className="small mono">{a.window}</td><td className="small">{a.recovery}</td>
              </tr>))}</tbody>
          </table>
        </div>
        {d.log.length > 0 && (
          <details className="disclosure"><summary>Alert log ({d.log.length})</summary>
            <ol className="plain-list">{d.log.slice(0, 20).map((l, i) => (
              <li key={i} className="small"><span className="mono">{fmtTime(l.at, true)}</span> <strong>{l.alert}</strong> {l.state} <span className="muted mono">{JSON.stringify(l.evidence)}</span></li>
            ))}</ol>
          </details>
        )}
      </Card>

      <div className="grid-2">
        <Card title="SLO definition" subtitle="Changing it is audited and recomputes open incidents (Settings)">
          <div className="kv"><span>Objective</span><span className="mono">{s.objective}</span></div>
          <div className="kv"><span>Window</span><span>{s.window_days} days</span></div>
          <div className="kv"><span>Missing history</span><span className="mono">{s.missing_history}</span></div>
          {s.latency_sli && <div className="kv"><span>Latency SLI</span><span className="mono">{s.latency_sli.objective} under {s.latency_sli.threshold_ms} ms</span></div>}
          <h4>Exclusions</h4>
          <ul className="plain-list">{(s.exclusions || []).map((e) => (
            <li key={e.id} className="small"><strong>{e.id}</strong>{e.enabled === false && <Pill tone="gray">disabled</Pill>} — {e.explain || e.description || ""}</li>
          ))}</ul>
          <div className="action-bar">
            <a className="btn sm" href="/slo/export?format=openslo" target="_blank" rel="noreferrer">Export OpenSLO YAML</a>
            <a className="btn sm" href="/slo/export?format=prometheus" target="_blank" rel="noreferrer">Export Prometheus rules</a>
          </div>
        </Card>
        <Card title="Calibration" subtitle={cal?.method} action={<Label kind="Real" />}>
          {cal && (
            <div className="stats">
              <Stat label="Attribution precision" value={cal.attribution_precision == null ? "n/a" : fmtPct(cal.attribution_precision, 0)} hint={`${cal.attributions_reviewed} reviewed`} />
              <Stat label="Correct abstentions" value={cal.correct_abstention_rate == null ? "n/a" : fmtPct(cal.correct_abstention_rate, 0)} hint={`${cal.abstentions_reviewed} reviewed`} />
              <Stat label="Evidence links valid" value={fmtPct(cal.evidence_path_validity, 0)} hint={`${cal.evidence_cited} citations`} />
            </div>
          )}
          <p className="small muted">n/a until operators confirm or correct attributions; no self-reported model confidence is shown.</p>
          {(cal?.corrections || []).length > 0 && <p className="small">{cal.corrections.length} learned correction(s) are applied to future incidents.</p>}
        </Card>
      </div>

      <Card title="Remediation pull requests" subtitle="Real commits in the local GitOps repository; never pushed" action={<Label kind="Real" />}>
        {!prs.length && <p className="muted">No PRs yet.</p>}
        <ul className="plain-list">{prs.slice().reverse().map((pr) => (
          <li key={pr.id}><strong className="mono">{pr.id}</strong> {pr.title} <span className="small muted mono">{pr.branch}</span></li>
        ))}</ul>
      </Card>

      <Card title="Per-service SLO summary (14B)" subtitle={apiInfo ? `API ${apiInfo.instance} served ${fmtNum(apiInfo.requests_served)} requests` : undefined}>
        {!svcRows.length && <p className="muted">No service observations recorded yet.</p>}
        {svcRows.length > 0 && (
          <div className="table-scroll">
            <table className="data">
              <thead><tr><th>Service</th><th className="num">Incidents</th><th>Latest</th><th className="num">Requests</th><th className="num">Error rate</th><th className="num">Burn</th></tr></thead>
              <tbody>{svcRows.map((row) => (
                <tr key={row.service}>
                  <td className="mono">{row.service}</td>
                  <td className="num mono">{row.incidents}</td>
                  <td className="mono small">{row.latest?.incident || "—"}</td>
                  <td className="num mono">{fmtNum(row.latest?.requests)}</td>
                  <td className="num mono">{fmtPct(row.latest?.error_rate)}</td>
                  <td className="num mono">{fmtBurn(row.latest?.burn)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
