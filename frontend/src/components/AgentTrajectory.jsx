import { useState } from "react";
import { Pill } from "./ui.jsx";

// Real-time view of the agent loop: every step with its tool, arguments, the guardrail
// layers it passed or failed (output, tool, policy, budget), and its result.

const DECISION = {
  executed: { tone: "green", label: "Executed" },
  rejected: { tone: "red", label: "Rejected" },
  accepted: { tone: "green", label: "Accepted" },
  finished: { tone: "blue", label: "Finished" },
  escalated: { tone: "red", label: "Escalated" },
  asked: { tone: "purple", label: "Asked operator" },
};

function argsSummary(args) {
  if (!args) return "";
  if (Array.isArray(args.queries)) return `${args.queries.length} quer${args.queries.length === 1 ? "y" : "ies"}`;
  return Object.entries(args).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(" ").slice(0, 160);
}

export default function AgentTrajectory({ incident }) {
  const steps = incident.trajectory || [];
  const ai = incident.ai_status || {};
  const budget = ai.budget || {};
  const [open, setOpen] = useState(null);
  const running = incident.running || incident.status === "ATTRIBUTING";

  return (
    <div>
      <div className="agent-head">
        <div className="row wrap gap">
          <Pill tone="blue">Adapter: {ai.adapter || incident.source?.reasoning || "rules"}</Pill>
          <Pill tone={ai.status === "ok" ? "green" : ai.status ? "orange" : "gray"}>Model status: {ai.status || "—"}</Pill>
          {ai.agent_status && <Pill tone={ai.agent_status === "finished" ? "green" : "orange"}>Loop: {ai.agent_status}</Pill>}
          {running && <span className="live"><span className="pulse" aria-hidden="true" />Live</span>}
        </div>
        <dl className="budget">
          <div><dt>Steps</dt><dd>{budget.steps ?? steps.length} / {budget.max_agent_steps ?? "—"}</dd></div>
          <div><dt>Tool calls</dt><dd>{budget.tool_calls ?? "—"} / {budget.max_tool_calls ?? "—"}</dd></div>
          <div><dt>Tokens</dt><dd>{(budget.tokens ?? 0).toLocaleString()} / {(budget.max_tokens ?? 0).toLocaleString()}</dd></div>
          <div><dt>Identical plans</dt><dd>{budget.identical_plans ?? 0} / {budget.max_identical_plans ?? "—"}</dd></div>
        </dl>
        {ai.cross_check && <p className="small muted">Rules cross-check: {typeof ai.cross_check === "string" ? ai.cross_check : JSON.stringify(ai.cross_check)}</p>}
        {(ai.rejections || []).length > 0 && (
          <p className="small"><strong>{ai.rejections.length}</strong> step(s) rejected by guardrails; the loop kept the last valid state.</p>
        )}
      </div>
      <ol className="steps">
        {steps.map((s, i) => {
          const d = DECISION[s.decision] || { tone: "gray", label: s.decision || "—" };
          const failed = (s.guardrails || []).find((g) => g.decision === "rejected" || g.decision === "fatal");
          const key = `${s.step}-${i}`;
          return (
            <li key={key} className={`step ${s.decision === "rejected" ? "bad" : ""}`}>
              <div className="step-n" aria-hidden="true">{s.step}</div>
              <div className="step-b">
                <div className="row wrap gap-s">
                  <strong className="mono">{s.tool || s.action || "—"}</strong>
                  <Pill tone={d.tone}>{d.label}</Pill>
                  {failed && <Pill tone="red">{failed.layer} guardrail</Pill>}
                  <span className="muted small">{s.model}{s.model_latency_ms != null ? ` · ${s.model_latency_ms} ms` : ""}{s.tokens ? ` · ${s.tokens} tok` : ""}</span>
                </div>
                {s.thought && <div className="step-thought">{s.thought}</div>}
                {s.args && <div className="mono small muted">{argsSummary(s.args)}</div>}
                {failed && <div className="step-reject">{failed.reason}</div>}
                {!failed && s.reason && <div className="step-reject">{s.reason}</div>}
                {s.result && <div className="step-result">{String(s.result).slice(0, 260)}{String(s.result).length > 260 ? "…" : ""}</div>}
                <div className="guards" aria-label="Guardrail layers">
                  {(s.guardrails || []).map((g, j) => (
                    <span key={j} className={`guard g-${g.decision}`} title={g.reason}>{g.layer}: {g.decision}</span>
                  ))}
                </div>
                <button className="btn plain sm" aria-expanded={open === key} onClick={() => setOpen(open === key ? null : key)}>
                  {open === key ? "Hide step record" : "Step record"}
                </button>
                {open === key && <pre className="raw">{JSON.stringify(s, null, 2)}</pre>}
              </div>
            </li>
          );
        })}
      </ol>
      {!steps.length && <p className="muted">{running ? "The agent is starting…" : "No agent steps were recorded."}</p>}
    </div>
  );
}
