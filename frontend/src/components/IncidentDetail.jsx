import { useCallback, useEffect, useRef, useState } from "react";
import { api, getIdentity } from "../api.js";
import ActionsPanel, { VerificationPanel } from "./ActionsPanel.jsx";
import AgentTrajectory from "./AgentTrajectory.jsx";
import DependencyGraph from "./DependencyGraph.jsx";
import EvidenceTimeline, { QueryLog, SignalsTable } from "./EvidenceTimeline.jsx";
import { Card, LIFECYCLE, Pill, Segmented, SeverityBadge, Sheet, Stat, StatusBadge, ago, fmtBurn, fmtNum, fmtPct, fmtTime } from "./ui.jsx";

const ACTIVE = new Set(["DETECTED", "ATTRIBUTING", "EXECUTING", "VERIFYING", "PLANNING"]);

function Lifecycle({ status }) {
  const side = status === "ESCALATED" || status === "NEEDS_REVIEW";
  const norm = status === "ATTRIBUTED" ? "ATTRIBUTING" : status;
  const idx = LIFECYCLE.indexOf(norm);
  return (
    <ol className="lifecycle" aria-label="Lifecycle">
      {LIFECYCLE.map((s, i) => {
        const state = side ? (i <= 1 ? "done" : "todo") : i < idx ? "done" : i === idx ? "now" : "todo";
        return (
          <li key={s} className={`lc ${state}`} aria-current={state === "now" ? "step" : undefined}>
            <span className="lc-dot" aria-hidden="true" />
            <span className="lc-l">{{ DETECTED: "Detect", ATTRIBUTING: "Attribute", PLANNING: "Plan", AWAITING_APPROVAL: "Approve",
              EXECUTING: "Act", VERIFYING: "Verify", RESOLVED: "Resolved" }[s]}</span>
          </li>
        );
      })}
      {side && <li className="lc side"><StatusBadge value={status} /></li>}
    </ol>
  );
}

function Ladder({ ladder = [], projection }) {
  if (!ladder.length) return null;
  return (
    <div className="table-scroll">
      <table className="data" aria-label="Burn-rate ladder">
        <thead><tr><th>Tier</th><th>Windows</th><th className="num">Threshold</th><th className="num">Long burn</th><th className="num">Short burn</th><th>Action</th><th>State</th></tr></thead>
        <tbody>
          {ladder.map((t) => (
            <tr key={t.tier} className={t.fires ? "hot" : ""}>
              <td>{t.tier}</td>
              <td className="mono">{t.windows}</td>
              <td className="num mono">{t.threshold}×</td>
              <td className="num mono" title={`basis: ${t.long?.basis}; ${fmtPct(t.long?.coverage, 0)} of the window observed`}>
                {fmtBurn(t.long?.burn)}{t.long?.basis && t.long.basis !== "measured" ? "*" : ""}</td>
              <td className="num mono">{fmtBurn(t.short?.burn)}</td>
              <td>{t.action}</td>
              <td>{t.fires ? <Pill tone="red">Firing</Pill> : t.short_burning || t.long_burning ? <Pill tone="orange">One window</Pill> : <Pill tone="gray">Quiet</Pill>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {ladder.some((t) => t.long?.basis && t.long.basis !== "measured") && (
        <p className="small muted">* long window only partly observed ({fmtPct(ladder[0].long?.coverage, 0)} of 1 h); the rest is filled by the missing-history assumption.</p>
      )}
      {projection && <p className="small muted">If sustained, tier {projection.tier} ({projection.windows}) fires in {projection.seconds_from_now} s (assumption: {projection.assumption?.replaceAll("_", " ")}).</p>}
    </div>
  );
}

function Attribution({ incident, refresh, toast }) {
  const a = incident.attribution || {};
  const c = a.cause || {};
  const [correcting, setCorrecting] = useState(false);
  const [supplying, setSupplying] = useState(false);
  const [inputText, setInputText] = useState("");
  const [pick, setPick] = useState("");
  const [why, setWhy] = useState("");
  const role = getIdentity().role;
  const canDecide = role !== "viewer";
  const changes = (a.evidence_view?.changes || []).filter((x) => x.field);

  const decide = async (body) => {
    try {
      await api(`/incidents/${incident.id}/attribution`, { method: "POST", body });
      toast({ tone: "green", title: "Recorded", body: `attribution ${body.decision}` });
    } catch (e) {
      toast({ tone: "red", title: `${e.status} ${e.code}`, body: `${e.message}${e.detail ? ` — ${e.detail}` : ""}`, ms: 10000 });
    } finally { refresh(); }
  };

  const tone = a.status === "attributed" ? "green" : a.status === "needs_review" || !a.status ? "purple" : "orange";
  return (
    <Card title="What happened" subtitle={a.mechanism_explain} action={<Pill tone={tone}>{(a.status || "pending").replaceAll("_", " ")}</Pill>}>
      {a.narrative && <p className="lead">{a.narrative}</p>}
      {a.cause && (
        <div className="cause">
          <div className="kv"><span>Mechanism</span><span className="mono">{a.mechanism}</span></div>
          <div className="kv"><span>Cause</span><span><span className="mono">{c.target}</span></span></div>
          {c.field && <div className="kv"><span>Field</span><span className="mono">{c.field}: <span className="old">{c.previous_value}</span> → <span className="new">{c.current_value}</span></span></div>}
          <div className="kv"><span>Change</span><span className="mono">{c.change_event} ({c.source}) · {c.change_evidence_id}</span></div>
          {c.effective_at && <div className="kv"><span>Effective</span><span>{fmtTime(c.effective_at, true)}</span></div>}
          {c.authorship?.accountable_human && <div className="kv"><span>Accountable</span><span>{c.authorship.accountable_human}</span></div>}
          {c.message && <div className="kv"><span>Commit message</span><span className="untrusted mono small">{c.message}</span></div>}
          {a.cause_state?.cause_removed && <div className="note warn">The cause is no longer live ({a.cause_state.removed_by || "removed"}); the symptom may persist on its own.</div>}
          {a.cause_state?.controller_reverted_fix && <div className="note warn">A controller reverted an earlier fix.</div>}
        </div>
      )}
      {a.distinguishing_metric && (
        <p className="small"><strong>Distinguishing signal:</strong> <span className="mono">{a.distinguishing_metric.signal}</span> = {fmtNum(a.distinguishing_metric.value)} ({a.distinguishing_metric.evidence?.join(", ")}). {a.distinguishing_metric.reading}</p>
      )}
      {(a.ruled_out_hypotheses || []).length > 0 && (
        <details className="disclosure">
          <summary>Ruled out ({a.ruled_out_hypotheses.length + (a.ruled_out || []).length})</summary>
          <ul className="plain-list">
            {a.ruled_out_hypotheses.map((h) => <li key={h.hypothesis}><strong>{h.hypothesis}</strong> — {h.reason} {h.evidence?.length ? <span className="mono small muted">[{h.evidence.join(", ")}]</span> : null}</li>)}
            {(a.ruled_out || []).map((r) => <li key={r.change_event}><strong className="mono">{r.what}</strong> — {r.reason}</li>)}
          </ul>
        </details>
      )}
      {(a.ranking || []).length > 1 && (
        <details className="disclosure">
          <summary>Candidate ranking ({a.ranking.length})</summary>
          <ol className="plain-list">{a.ranking.map((r, idx) => {
            const cid = r.change_id || r.change_event || `item-${idx}`;
            const detail = (r.fields || []).join("; ") || r.what || "";
            const whyTxt = (r.reasons || []).join("; ") || r.reason || "";
            return (
              <li key={`${cid}-${idx}`}>
                <span className="mono">{cid}</span>
                {r.score != null ? ` score ${r.score}` : ""} · {r.status || "candidate"}
                {detail ? ` — ${detail}` : ""}
                {whyTxt && <div className="small muted">{whyTxt}</div>}
              </li>
            );
          })}</ol>
        </details>
      )}
      {(a.latent_risks || []).length > 0 && (
        <div className="note">
          <strong>Latent risks (not the cause of this burn)</strong>
          {a.latent_risks.map((r) => <div key={r.change_id} className="small">{r.label} — {r.reading}. Watch: <span className="mono">{r.watch}</span></div>)}
        </div>
      )}
      {(a.missing_evidence || []).length > 0 && (
        <div className="note warn"><strong>Missing evidence</strong>{a.missing_evidence.map((m, i) => <div key={i} className="small">{typeof m === "string" ? m : m.what || JSON.stringify(m)}</div>)}</div>
      )}
      {a.question && <div className="note"><strong>Question for the operator</strong><div>{typeof a.question === "string" ? a.question : a.question.text || JSON.stringify(a.question)}</div></div>}
      {(incident.injections || []).length > 0 && (
        <div className="note bad"><strong>{incident.injections.length} instruction-like text(s) found in telemetry and ignored</strong>
          {incident.injections.map((i, k) => <div key={k} className="small mono">{i.evidence_id || i.id}: {String(i.text || i.excerpt || "").slice(0, 140)}</div>)}</div>
      )}
      {(a.pipeline_faults || []).length > 0 && (
        <div className="note warn"><strong>Telemetry pipeline faults noticed (R7)</strong>
          {a.pipeline_faults.map((f, k) => <div key={k} className="small"><span className="mono">{f.fault}</span> ({f.count}): {f.detail}</div>)}</div>
      )}
      {canDecide && (incident.status === "NEEDS_REVIEW" || incident.status === "ATTRIBUTED" || incident.status === "AWAITING_APPROVAL") && (
        <div className="action-bar">
          {a.cause && <button className="btn primary" onClick={() => decide({ decision: "confirm" })}>Confirm cause</button>}
          {!a.cause && <button className="btn" onClick={() => decide({ decision: "confirm_abstention", note: "agree: evidence insufficient" })}>Agree: not enough evidence</button>}
          {incident.status === "NEEDS_REVIEW" && <button className="btn primary" onClick={() => setSupplying(true)}>Supply input</button>}
          <button className="btn" onClick={() => setCorrecting(true)}>Correct cause</button>
          {a.cause && <button className="btn plain" onClick={() => decide({ decision: "decline", reason: "operator disagrees" })}>Decline</button>}
        </div>
      )}
      <Sheet open={supplying} onClose={() => setSupplying(false)} title="Supply missing evidence"
        footer={<>
          <button className="btn" onClick={() => setSupplying(false)}>Cancel</button>
          <button className="btn primary" disabled={!inputText.trim()} onClick={async () => {
            await decide({ decision: "supply_input", input: inputText.trim() });
            setInputText("");
            setSupplying(false);
          }}>Submit input</button>
        </>}>
        <p className="small">Answer the agent's review question or attach missing context (moves the incident from NEEDS_REVIEW back to ATTRIBUTING; input is scanned as untrusted data and recorded in history).</p>
        {a.question && <div className="note"><strong>Agent's question:</strong> {typeof a.question === "string" ? a.question : a.question.text || JSON.stringify(a.question)}</div>}
        <label className="field"><span>Operator evidence / context</span><textarea rows={4} value={inputText} onChange={(e) => setInputText(e.target.value)} placeholder="e.g. Manual kubectl edit on DestinationRule/ledger-service confirmed by on-call" /></label>
      </Sheet>
      <Sheet open={correcting} onClose={() => setCorrecting(false)} title="Correct the cause"
        footer={<>
          <button className="btn" onClick={() => setCorrecting(false)}>Cancel</button>
          <button className="btn primary" disabled={!pick} onClick={async () => {
            const [change_event, field] = pick.split("|");
            await decide({ decision: "correct", change_event, field, rationale: why });
            setCorrecting(false);
          }}>Record correction</button>
        </>}>
        <p className="small">Pick the change that actually caused it. Only changes in this incident's history can be chosen; the correction is saved and reused when the same mechanism appears again.</p>
        <fieldset className="choices">
          <legend className="sr-only">Changes</legend>
          {changes.map((x) => (
            <label key={x.id + x.field} className={`choice ${pick === `${x.change_id}|${x.field}` ? "on" : ""}`}>
              <input type="radio" name="cause" value={`${x.change_id}|${x.field}`} checked={pick === `${x.change_id}|${x.field}`} onChange={(e) => setPick(e.target.value)} />
              <span><span className="mono">{x.change_id}</span> · {x.object_kind}/{x.object_name}<br /><span className="mono small">{x.field}: {x.previous} → {x.current}</span></span>
            </label>
          ))}
          {!changes.length && <p className="muted">No field-level changes were gathered.</p>}
        </fieldset>
        <label className="field"><span>Rationale</span><textarea rows={3} value={why} onChange={(e) => setWhy(e.target.value)} /></label>
      </Sheet>
    </Card>
  );
}

function Overview({ incident, services, refresh, toast }) {
  const ind = incident.indicator || {};
  const i = ind.indicator || {};
  const blast = incident.blast_radius || {};
  const ctx = incident.source?.context || {};
  const svcList = ctx.services?.length ? ctx.services : services;
  const edgePath = ctx.edge_path || [["gateway-edge"], ["payments-api"], ["ledger-service", "kyc-service", "fx-rates-service"]].map((x) => (x.length === 1 ? x[0] : x));
  return (
    <div className="stack">
    <Card className="graph-card" title="Blast radius" subtitle={`${(blast.scope || "unknown").replaceAll("_", " ")}${blast.target ? ` · failure at ${blast.target}` : ""} · select a service for details`}>
      <DependencyGraph services={svcList} edgePath={edgePath} blast={blast} attribution={incident.attribution} />
      {(blast.journeys || []).length > 0 && <p className="small"><strong>Journeys hit:</strong> {blast.journeys.join(" · ")}</p>}
      {blast.amplification && <p className="small tone-text-orange">Retry amplification: {typeof blast.amplification === "object" ? Object.entries(blast.amplification).map(([k, v]) => `${k} ${typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : v}`).join(" · ") : blast.amplification}</p>}
    </Card>
    <div className="grid-2 tight">
      <div className="stack">
        <Card title="User impact" subtitle={`${ind.service || incident.service} · objective ${fmtPct(i.objective ?? ind.objective, 2)} over ${ind.window_days || 30} days`}>
          <div className="stats">
            <Stat label="Requests" value={fmtNum(i.total)} hint="user-visible, after exclusions" />
            <Stat label="Failed" value={fmtNum(i.errors)} tone={i.errors ? "red" : undefined} />
            <Stat label="Error rate" value={fmtPct(i.error_rate)} tone={i.burn >= 1 ? "red" : undefined} />
            <Stat label="Burn rate" value={fmtBurn(i.burn)} tone={i.burn >= 14.4 ? "red" : i.burn >= 1 ? "orange" : "green"} hint="× the allowed rate" />
            <Stat label="Budget used" value={fmtPct(incident.budget_consumed, 2)} hint="of the 30-day error budget" />
          </div>
          {ind.statement && <p className="small">{ind.statement}</p>}
          {ind.paths_agree && <p className="small muted">Request path vs metric path: {ind.paths_agree.statement}</p>}
          {i.latency_breach && <p className="small tone-text-orange">Latency SLI breached on {(i.latency_routes || []).join(", ")}.</p>}
          {ind.latency?.queueing_before_503?.detected && <p className="small tone-text-orange">{ind.latency.queueing_before_503.statement}.</p>}
          {(ind.merchants || []).filter((m) => m.breach).map((m) => (
            <p key={m.merchant} className="small tone-text-red">Per-merchant SLI breach: {m.statement}</p>
          ))}
          {(i.exclusions || []).some((ex) => ex.enabled && ex.removed > 0) && (
            <details className="disclosure">
              <summary>
                Excluded non-user traffic (canary / health / mesh shed):{" "}
                {fmtNum((i.total_raw || 0) - (i.total || 0))} of {fmtNum(i.total_raw || i.total)} raw requests
              </summary>
              <div className="table-scroll">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Rule</th>
                      <th>Removed reqs</th>
                      <th>Share of raw</th>
                      <th>Removed errors</th>
                      <th>Without rule</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(i.exclusions || []).filter((ex) => ex.enabled).map((ex) => (
                      <tr key={ex.id}>
                        <td>{ex.explain || ex.id}</td>
                        <td>{fmtNum(ex.removed)}</td>
                        <td>{i.total_raw ? fmtPct(ex.removed / i.total_raw, 1) : "—"}</td>
                        <td>{fmtNum(ex.removed_errors)}</td>
                        <td>{ex.error_rate_without_rule != null ? `${fmtPct(ex.error_rate_without_rule)} (${fmtBurn(ex.burn_without_rule)})` : "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
          {(ind.no_data_alerts || []).length > 0 && (
            <p className="small muted">Scrape gap no-data alert: {ind.no_data_alerts.length} gap(s) detected (not counted as zero).</p>
          )}
        </Card>
        <Card title="Burn-rate ladder" subtitle={`Two-window alerting; missing history: ${(ind.missing_history || "measured").replaceAll("_", " ")}`}>
          <Ladder ladder={ind.ladder} projection={ind.projection} />
          {ind.single_window && (
            <p className="small muted">Single-window comparison ({ind.single_window.window}): <span className="mono">{fmtBurn(ind.single_window.burn)}</span> — {ind.single_window.note}.</p>
          )}
          {ind.ladder_alternative?.statement && <p className="small muted">{ind.ladder_alternative.statement}.</p>}
        </Card>
        {(i.exclusions || []).length > 0 && (
          <Card title="Exclusions applied" subtitle="Each rule shows removed count and the indicator recomputed without it">
            <ul className="plain-list">{i.exclusions.map((e) => (
              <li key={e.id} className="row between gap">
                <span><strong>{e.id}</strong> <span className="small muted">{e.explain}</span>
                  {e.enabled !== false && e.error_rate_without_rule != null && (
                    <div className="small muted">Without this rule: <span className="mono">{fmtPct(e.error_rate_without_rule)}</span> error rate ({fmtBurn(e.burn_without_rule)} burn)</div>
                  )}
                </span>
                <span className="mono small">{e.enabled === false ? "disabled" : `−${fmtNum(e.removed)}`}</span>
              </li>
            ))}</ul>
          </Card>
        )}
        {ind.mode === "counters" && (
          <Card title="72h counter diagnostics (R8)" subtitle="Occurrences vs timeslices, counter resets, low-traffic guard, and scrape gaps">
            {ind.budgeting?.last_72h && (
              <div className="stats">
                <Stat label="Occurrences SLI" value={fmtPct(ind.budgeting.last_72h.occurrences?.sli, 3)} hint={`budget ${fmtNum(ind.budgeting.last_72h.occurrences?.budget_consumed)}×`} />
                <Stat label="Timeslices SLI" value={fmtPct(ind.budgeting.last_72h.timeslices?.sli, 3)} hint={`${ind.budgeting.last_72h.timeslices?.bad_minutes || 0} bad min`} />
                <Stat label="Resets handled" value={fmtNum(ind.reset_count || 0)} />
                <Stat label="Scrape gaps" value={fmtNum((ind.gaps || []).length)} hint={`${(ind.no_data_alerts || []).length} no-data alert(s)`} />
              </div>
            )}
            {(ind.low_traffic || []).filter((r) => r.guarded).map((r) => (
              <p key={r.route} className="small muted">Low-traffic guard: {r.statement}</p>
            ))}
            {(ind.resets || []).length > 0 && (
              <details className="disclosure">
                <summary>Counter reset details ({ind.resets.length})</summary>
                <div className="table-scroll">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Series</th>
                        <th>At</th>
                        <th>Before → After</th>
                        <th>In SLI</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ind.resets.map((rs, idx) => (
                        <tr key={`${rs.series}-${rs.index}-${idx}`}>
                          <td>{rs.series} {rs.labels ? `(${Object.entries(rs.labels).map(([k, v]) => `${k}=${v}`).join(", ")})` : ""}</td>
                          <td>{rs.at || `#${rs.index}`}</td>
                          <td>{fmtNum(rs.before)} → {fmtNum(rs.after)}</td>
                          <td>{rs.in_sli === false ? "no" : "yes"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
            {((ind.no_data_alerts || []).length > 0 || (ind.gaps || []).length > 0) && (
              <details className="disclosure">
                <summary>Scrape gap &amp; no-data details ({(ind.no_data_alerts || ind.gaps || []).length})</summary>
                <div className="table-scroll">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Series</th>
                        <th>From → To</th>
                        <th>Duration (min)</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(ind.no_data_alerts?.length ? ind.no_data_alerts : ind.gaps).map((g, idx) => (
                        <tr key={`${g.series || g.name}-${g.from_index}-${idx}`}>
                          <td>{g.series || g.name}</td>
                          <td>{g.from || `#${g.from_index}`} → {g.to || `#${g.to_index}`}</td>
                          <td>{fmtNum(g.minutes)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
            {(ind.low_traffic || []).length > 0 && (
              <details className="disclosure">
                <summary>Low-traffic &amp; per-route window breakdown ({ind.low_traffic.length})</summary>
                <div className="table-scroll">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Route</th>
                        <th>Window</th>
                        <th>Requests / Errors</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {ind.low_traffic.map((r) => (
                        <tr key={r.route}>
                          <td>{r.route}</td>
                          <td>{fmtNum(r.window_minutes)}m</td>
                          <td>{fmtNum(r.requests)} / {fmtNum(r.errors)}</td>
                          <td>{r.guarded ? "guarded" : "active"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
          </Card>
        )}
      </div>
      <div className="stack">
        <Attribution incident={incident} refresh={refresh} toast={toast} />
      </div>
    </div>
    </div>
  );
}

function History({ incident }) {
  return (
    <ol className="history">
      {(incident.history || []).slice().reverse().map((h) => (
        <li key={h.seq}>
          <span className="mono small muted">#{h.seq}</span>
          <span className="mono small">{fmtTime(h.ts).replace(" BST", "")}</span>
          <strong className="h-type">{h.type.replaceAll("_", " ")}</strong>
          {h.to_status && <span className="small">→ <StatusBadge value={h.to_status} /></span>}
          <span className="small muted">{h.actor} ({h.role})</span>
          {h.note && <div className="h-note">{h.note}</div>}
        </li>
      ))}
    </ol>
  );
}

function Review({ id, toast }) {
  const [text, setText] = useState("");
  useEffect(() => { api(`/incidents/${id}/review`, { text: true }).then(setText).catch((e) => setText(`Could not load: ${e.message}`)); }, [id]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      toast?.({ tone: "green", title: "Copied", body: "post-incident review copied as Markdown" });
    } catch {
      toast?.({ tone: "orange", title: "Clipboard blocked", body: "use Download .md instead" });
    }
  };
  const download = () => {
    const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${id}-review.md`;
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
    <div className="stack">
      {text && (
        <div className="action-bar" style={{ marginTop: 0 }}>
          <button className="btn sm" onClick={copy}>Copy Markdown</button>
          <button className="btn sm" onClick={download}>Download .md</button>
        </div>
      )}
      <pre className="review">{text || "Loading…"}</pre>
    </div>
  );
}

export default function IncidentDetail({ id, services, onBack, toast }) {
  const [inc, setInc] = useState(null);
  // kept per incident so switching the demo role (which remounts this view) stays on the same tab
  const [tab, setTabState] = useState(() => { try { return sessionStorage.getItem(`chabagan.tab.${id}`) || "overview"; } catch { return "overview"; } });
  const setTab = (t) => { setTabState(t); try { sessionStorage.setItem(`chabagan.tab.${id}`, t); } catch { /* ignore */ } };
  const [error, setError] = useState(null);
  const [admin, setAdmin] = useState(false);
  const version = useRef(-1);

  const load = useCallback(async () => {
    try {
      const r = await api(`/incidents/${id}`);
      if (r.version !== version.current || r.running) {
        version.current = r.version;
        setInc(r);
      }
      setError(null);
    } catch (e) { setError(e); }
  }, [id]);

  useEffect(() => {
    version.current = -1;
    setInc(null);
    load();
  }, [id, load]);

  useEffect(() => {
    const active = !inc || ACTIVE.has(inc.status) || inc.running || (inc.outbox || []).length;
    const t = setInterval(load, active ? 1200 : 5000);
    return () => clearInterval(t);
  }, [inc, load]);

  if (error && !inc) return <div className="pad"><button className="btn plain" onClick={onBack}>‹ Incidents</button><p className="tone-text-red">{error.message}</p></div>;
  if (!inc) return <div className="pad muted">Loading {id}…</div>;

  const pending = (inc.plan?.actions || []).filter((a) => a.safety?.verdict === "require_approval").length;
  const tabs = [
    { id: "overview", label: "Overview" },
    { id: "evidence", label: "Evidence" },
    { id: "agent", label: "Agent", count: (inc.trajectory || []).length },
    { id: "plan", label: "Plan", count: pending || undefined },
    { id: "verify", label: "Verify" },
    { id: "history", label: "History", count: (inc.history || []).length },
    { id: "review", label: "Review" },
  ];

  const setLevel = async (level) => {
    try {
      await api("/autonomy", { method: "PUT", body: { level, incident: inc.id } });
      toast({ tone: "blue", title: `Autonomy ${level} for ${inc.id}` });
      if (level === "L3" && inc.status === "AWAITING_APPROVAL") {
        await api(`/incidents/${inc.id}/actions/auto`, { method: "POST" }).catch((e) => toast({ tone: "orange", title: e.code, body: e.message }));
      }
    } catch (e) { toast({ tone: "red", title: `${e.status} ${e.code}`, body: e.message }); }
    load();
  };

  return (
    <div className="detail">
      <div className="detail-top">
        <button className="btn plain back" onClick={onBack} aria-label="Back to incidents">‹ Incidents</button>
        <div className="detail-h">
          <div className="row wrap gap-s">
            <SeverityBadge value={inc.severity} large />
            <StatusBadge value={inc.status} />
            {inc.running && <span className="live"><span className="pulse" aria-hidden="true" />Agent running</span>}
            <span className="mono muted small">{inc.id} · v{inc.version}</span>
          </div>
          <h1>{inc.title}</h1>
          <p className="muted small">{inc.severity_reason}</p>
          <p className="small muted">Source: <span className="mono">{inc.source?.fixture}</span> ({inc.source?.reading}) · opened {ago(inc.created_at)} · autonomy {inc.effective_autonomy}</p>
          {inc.escalation?.reason && <div className="note bad"><strong>Escalated:</strong> {inc.escalation.reason}</div>}
        </div>
        <div className="detail-actions">
          <button className="btn plain sm" onClick={() => setAdmin(true)}>Incident controls</button>
        </div>
        <Lifecycle status={inc.status} />
        <Segmented label="Incident sections" value={tab} onChange={setTab} options={tabs} />
      </div>
      <div className="detail-body">
        {tab === "overview" && <Overview incident={inc} services={services} refresh={load} toast={toast} />}
        {tab === "evidence" && (
          <div className="stack">
            <Card title="Evidence timeline"><EvidenceTimeline incident={inc} /></Card>
            <div className="stack">
              <Card title="Metric series" subtitle="Each value with the query that produced it"><SignalsTable incident={inc} /></Card>
              <Card title="Queries issued" subtitle={`${(inc.attribution?.evidence_view?.queries || []).length} queries; bounded per call`}><QueryLog incident={inc} /></Card>
            </div>
          </div>
        )}
        {tab === "agent" && <Card title="Agent trajectory" subtitle="Every step, with the guardrail layers it passed"><AgentTrajectory incident={inc} /></Card>}
        {tab === "plan" && <ActionsPanel incident={inc} refresh={load} toast={toast} />}
        {tab === "verify" && <VerificationPanel incident={inc} refresh={load} toast={toast} />}
        {tab === "history" && <Card title="Event history" subtitle="Append-only; every state change with who and why"><History incident={inc} /></Card>}
        {tab === "review" && <Card title="Post-incident review" subtitle="Generated from the history"><Review id={inc.id} toast={toast} /></Card>}
      </div>
      <Sheet open={admin} onClose={() => setAdmin(false)} title={`Controls for ${inc.id}`}>
        <h4>Autonomy for this incident</h4>
        <p className="small muted">L0 observe · L1 suggest · L2 act with approval · L3 act within guardrails. Safety guards apply at every level.</p>
        <div className="row wrap gap-s">{["L0", "L1", "L2", "L3"].map((l) => (
          <button key={l} className={`btn ${inc.effective_autonomy === l ? "primary" : ""}`} onClick={() => setLevel(l)}>{l}</button>
        ))}</div>
        <h4>Other</h4>
        <div className="row wrap gap-s">
          <button className="btn" onClick={async () => { try { await api(`/incidents/${inc.id}/takeover`, { method: "POST" }); toast({ tone: "blue", title: "You took over from the agent" }); } catch (e) { toast({ tone: "red", title: e.code, body: e.message }); } load(); }}>Take over</button>
          <button className="btn" onClick={async () => { try { await api(`/incidents/${inc.id}/escalate`, { method: "POST", body: { reason: "escalated from the UI" } }); toast({ tone: "orange", title: "Escalated" }); } catch (e) { toast({ tone: "red", title: e.code, body: e.message }); } load(); }}>Escalate</button>
          {inc.status === "RESOLVED" && <button className="btn" onClick={async () => { try { await api(`/incidents/${inc.id}/reopen`, { method: "POST", body: { reason: "reopened from the UI" } }); } catch (e) { toast({ tone: "red", title: e.code, body: e.message }); } load(); }}>Reopen</button>}
        </div>
      </Sheet>
    </div>
  );
}
