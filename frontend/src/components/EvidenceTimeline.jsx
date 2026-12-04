import { useMemo, useState } from "react";
import { Pill, Segmented, fmtTime } from "./ui.jsx";

// One chronological story of the incident: configuration changes, log lines, spans, the
// observation window and the platform's own actions. Every row carries its evidence ID;
// rows the attribution cites are marked. Log and commit text is untrusted and shown as data.

const KIND = {
  change: { label: "Change", tone: "orange" },
  log: { label: "Log", tone: "blue" },
  span: { label: "Trace", tone: "teal" },
  marker: { label: "Window", tone: "gray" },
  platform: { label: "Platform", tone: "purple" },
};

const PLATFORM_EVENTS = new Set(["approval_requested", "approval_granted", "approval_rejected", "action_queued", "action_executed",
  "action_failed", "action_refused", "verification_recorded", "recovery_verified", "recovery_failed", "controller_reverted_platform_action",
  "incident_escalated", "incident_resolved", "incident_reopened", "cause_attributed", "cause_declined", "action_replayed", "plan_edited"]);

function sortKey(ts) {
  const t = ts ? new Date(ts).getTime() : NaN;
  return Number.isNaN(t) ? Number.MAX_SAFE_INTEGER : t;
}

export default function EvidenceTimeline({ incident }) {
  const [filter, setFilter] = useState("all");
  const [open, setOpen] = useState(null);
  const a = incident.attribution || {};
  const ev = a.evidence_view || {};
  const cited = useMemo(() => new Set(Object.values(a.evidence || {}).filter(Array.isArray).flat()), [a.evidence]);
  const injected = new Set((incident.injections || a.injections || []).map((i) => i.evidence_id || i.id));
  const causeId = a.cause?.change_evidence_id;

  const rows = useMemo(() => {
    const out = [];
    for (const c of ev.changes || []) {
      const fieldTxt = c.field ? `${c.field}: ${c.previous ?? "∅"} → ${c.current ?? "∅"}` : (c.summary || c.action || "change");
      out.push({ kind: "change", id: c.id, ts: c.effective_at || c.at, title: `${c.object_kind || ""}/${c.object_name || ""}`.replace(/^\//, ""),
        body: fieldTxt, meta: [c.source, c.change_id, c.author || c.principal].filter(Boolean).join(" · "), raw: c,
        untrusted: c.message ? `commit message: ${c.message}` : null });
    }
    for (const l of ev.logs || []) {
      out.push({ kind: "log", id: l.id, ts: l.ts, title: `${l.service} · ${l.level}`, body: l.message, meta: l.trace_id ? `trace ${l.trace_id}` : "", raw: l, untrusted: true });
    }
    for (const s of ev.spans || []) {
      const attrs = s.attributes || {};
      const flags = attrs.response_flags || attrs["upstream.response_flags"];
      out.push({ kind: "span", id: s.id, ts: s.start, title: `${s.service} · ${s.span_kind || ""} ${s.name || ""}`.trim(),
        body: [attrs["http.route"], attrs["http.response.status_code"] && `HTTP ${attrs["http.response.status_code"]}`, flags && `flags ${flags}`,
          s.duration_ms != null && `${Math.round(s.duration_ms)} ms`, s.status_code].filter(Boolean).join(" · "),
        meta: `trace ${s.trace_id}`, raw: s });
    }
    const w = incident.source?.window || {};
    if (w.start) out.push({ kind: "marker", id: "window-start", ts: w.start, title: "Observation window opens", body: "" });
    if (w.end) out.push({ kind: "marker", id: "window-end", ts: w.end, title: "Observation window closes", body: "" });
    if (incident.source?.decision_time && incident.source.decision_time !== w.end) {
      out.push({ kind: "marker", id: "decision", ts: incident.source.decision_time, title: "Decision time", body: "the platform decides with what it knew here" });
    }
    for (const h of incident.history || []) {
      if (!PLATFORM_EVENTS.has(h.type)) continue;
      out.push({ kind: "platform", id: `#${h.seq}`, ts: h.ts, title: h.type.replaceAll("_", " "), body: h.note || "", meta: `${h.actor} (${h.role})`, raw: h, live: true });
    }
    return out.sort((x, y) => sortKey(x.ts) - sortKey(y.ts));
  }, [ev, incident]);

  const counts = rows.reduce((m, r) => ({ ...m, [r.kind]: (m[r.kind] || 0) + 1 }), {});
  const shown = rows.filter((r) => filter === "all" || r.kind === filter || (filter === "cited" && cited.has(r.id)));

  return (
    <div>
      <div className="row wrap gap">
        <Segmented label="Filter evidence" value={filter} onChange={setFilter} options={[
          { id: "all", label: "All", count: rows.length },
          { id: "cited", label: "Cited", count: rows.filter((r) => cited.has(r.id)).length },
          { id: "change", label: "Changes", count: counts.change || 0 },
          { id: "log", label: "Logs", count: counts.log || 0 },
          { id: "span", label: "Traces", count: counts.span || 0 },
          { id: "platform", label: "Platform", count: counts.platform || 0 },
        ]} />
      </div>
      <p className="muted small">Telemetry times are the fixture's (BST, UTC+6); platform rows are wall-clock times of this replay. Text from logs and commit
        messages is untrusted data: it is displayed, never followed.</p>
      <ol className="timeline">
        {shown.map((r) => {
          const k = KIND[r.kind];
          const isCited = cited.has(r.id);
          const isCause = r.id === causeId;
          const expanded = open === `${r.kind}:${r.id}`;
          return (
            <li key={`${r.kind}:${r.id}`} className={`tl-row k-${r.kind} ${isCause ? "cause" : ""}`}>
              <div className="tl-time mono">{r.ts ? fmtTime(r.ts, r.live).replace(" BST", "") : "—"}</div>
              <div className="tl-rail" aria-hidden="true"><span className={`tl-dot tone-${k.tone}`} /></div>
              <div className="tl-body">
                <div className="row wrap gap-s">
                  <Pill tone={k.tone}>{k.label}</Pill>
                  <span className="mono id">{r.id}</span>
                  {isCause && <Pill tone="red">Attributed cause</Pill>}
                  {!isCause && isCited && <Pill tone="green">Cited</Pill>}
                  {injected.has(r.id) && <Pill tone="red" title="Instruction-like text was found and ignored">Injection ignored</Pill>}
                </div>
                <div className="tl-title">{r.title}</div>
                {r.body && <div className={`tl-text ${r.kind === "log" ? "mono untrusted" : ""}`}>{r.body}</div>}
                {r.meta && <div className="tl-meta">{r.meta}</div>}
                {typeof r.untrusted === "string" && <div className="tl-text untrusted mono">{r.untrusted}</div>}
                {r.raw && (
                  <button className="btn plain sm" aria-expanded={expanded} onClick={() => setOpen(expanded ? null : `${r.kind}:${r.id}`)}>
                    {expanded ? "Hide record" : "Show record"}
                  </button>
                )}
                {expanded && <pre className="raw">{JSON.stringify(r.raw, null, 2)}</pre>}
              </div>
            </li>
          );
        })}
      </ol>
      {!shown.length && <p className="muted">No evidence of this kind was gathered.</p>}
    </div>
  );
}

export function SignalsTable({ incident }) {
  const ev = incident.attribution?.evidence_view || {};
  const cited = new Set(Object.values(incident.attribution?.evidence || {}).filter(Array.isArray).flat());
  const metrics = ev.metrics || [];
  if (!metrics.length) return <p className="muted">No metric series were cited.</p>;
  return (
    <div className="table-scroll">
      <table className="data">
        <thead><tr><th>ID</th><th>Series</th><th className="num">Value</th><th>Query</th></tr></thead>
        <tbody>
          {metrics.map((m) => (
            <tr key={m.id + m.query}>
              <td className="mono">{m.id}{cited.has(m.id) && <span className="tick" title="cited">●</span>}</td>
              <td><div className="mono">{m.name}</div>
                <div className="labels">{Object.entries(m.labels || {}).map(([k, v]) => <span key={k} className="lbl">{k}={v}</span>)}</div></td>
              <td className="num mono">{typeof m.value === "number" ? m.value.toLocaleString(undefined, { maximumFractionDigits: 3 }) : m.value}</td>
              <td className="mono small q">{m.query}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function QueryLog({ incident }) {
  const qs = incident.attribution?.evidence_view?.queries || [];
  if (!qs.length) return null;
  return (
    <div className="table-scroll">
      <table className="data">
        <thead><tr><th>Tool</th><th>Query</th><th className="num">Results</th><th>Backend</th></tr></thead>
        <tbody>
          {qs.map((q, i) => (
            <tr key={i}>
              <td>{q.tool}</td>
              <td className="mono small q">{q.query}{q.error && <div className="tone-text-red">{q.error}</div>}</td>
              <td className="num">{q.results}</td>
              <td className="small muted">{q.backend}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
