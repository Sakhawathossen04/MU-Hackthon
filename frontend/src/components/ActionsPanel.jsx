import { useState } from "react";
import { api, getIdentity, setIdentity } from "../api.js";
import { Card, Label, Pill, Sheet, fmtPct, fmtTime } from "./ui.jsx";

// Plan, approval and execution controls. The server decides what is allowed; the UI shows the
// safety-chain verdict for each action and only offers buttons the caller's role could use.

const VERDICT = {
  allow: { tone: "green", label: "Allowed", icon: "✓" },
  require_approval: { tone: "orange", label: "Needs approval", icon: "!" },
  refuse: { tone: "red", label: "Refused", icon: "✕" },
};

const CAN = {
  approve: ["approver", "admin"],
  execute: ["responder", "approver", "admin"],
  plan: ["responder", "approver", "admin"],
  close: ["approver", "admin"],
};

const can = (perm) => CAN[perm].includes(getIdentity().role);

// What has happened to the action since planning; once set, it replaces the plan-time verdict.
const LIFECYCLE = {
  approval_granted: { tone: "green", label: "Approved" },
  action_queued: { tone: "blue", label: "Queued for the worker" },
  action_executed: { tone: "green", label: "Executed" },
  action_replayed: { tone: "green", label: "Executed" },
  action_failed: { tone: "red", label: "Failed" },
  action_refused: { tone: "red", label: "Refused at dispatch" },
  approval_rejected: { tone: "gray", label: "Rejected" },
};

function ActAsApprover() {
  return (
    <span className="row gap-s wrap">
      <span className="small muted">Approval needs the approver role.</span>
      <button className="btn sm" onClick={() => setIdentity({ ...getIdentity(), role: "approver" })}>Act as approver (demo identity)</button>
    </span>
  );
}

function GuardList({ guards }) {
  return (
    <ul className="guard-list" aria-label="Safety chain">
      {(guards || []).map((g) => {
        const v = VERDICT[g.verdict] || { tone: "gray", icon: "·" };
        return (
          <li key={g.guard} className={`gl tone-${v.tone}`}>
            <span className="gl-i" aria-hidden="true">{v.icon}</span>
            <span className="gl-n">{g.guard.replaceAll("_", " ")}</span>
            <span className="gl-r">{g.reason}</span>
          </li>
        );
      })}
    </ul>
  );
}

function ActionCard({ incident, action, act, busy }) {
  const v = VERDICT[action.safety?.verdict] || { tone: "gray", label: action.safety?.verdict };
  const rec = incident.actions?.[action.action_id] || {};
  const [showGuards, setShowGuards] = useState(false);
  const [editing, setEditing] = useState(false);
  const [val, setVal] = useState(action.to_value ?? "");
  const [why, setWhy] = useState("");
  const st = incident.status;
  const approvable = ["AWAITING_APPROVAL", "ESCALATED", "PLANNING"].includes(st) && action.safety?.verdict !== "refuse";
  const grant = (rec.events || []).filter((e) => e.type === "approval_granted").pop();
  const approved = !!grant && rec.last !== "approval_rejected";
  const life = LIFECYCLE[rec.last];
  const executable = ["AWAITING_APPROVAL", "PLANNING"].includes(st);

  return (
    <article className={`action tone-border-${v.tone}`} aria-label={`Action ${action.type} on ${action.target}`}>
      <header className="row between wrap gap-s">
        <div>
          <div className="row gap-s wrap">
            <span className="step-badge">Step {action.step ?? "—"}</span>
            <strong className="mono">{action.type}</strong>
            {life ? <Pill tone={life.tone}>{life.label}</Pill> : <Pill tone={v.tone}>{v.label}</Pill>}
            {approved && grant.actor && <Pill tone="green">Approved by {grant.actor}</Pill>}
            {!life && rec.last && <Pill tone="gray">{rec.last.replaceAll("_", " ")}</Pill>}
            {action.edited_by && <Pill tone="purple">Edited by {action.edited_by}</Pill>}
          </div>
          <div className="mono small target">{action.target}</div>
        </div>
        <div className="small muted right">{[action.mode?.replaceAll("_", " "), action.reversible && "reversible", action.scope && action.scope !== "none" && action.scope.replaceAll("_", " ")].filter(Boolean).join(" · ")}</div>
      </header>
      {action.rationale && <p className="small">{action.rationale}</p>}
      {(action.changes || []).length > 0 && (
        <table className="mini diff" aria-label="Field changes">
          <thead><tr><th>Field</th><th>Now</th><th></th><th>After</th></tr></thead>
          <tbody>
            {action.changes.map((c) => (
              <tr key={c.field}><td className="mono">{c.field}</td><td className="mono old">{c.from ?? "—"}</td><td aria-hidden="true">→</td><td className="mono new">{c.to}</td></tr>
            ))}
          </tbody>
        </table>
      )}
      {!action.changes?.length && action.field && (
        <p className="mono small">{action.field} → {action.to_value}</p>
      )}
      {(action.protected_changes || []).length > 0 && (
        <div className="protected">
          <strong className="small">Kept untouched</strong>
          {action.protected_changes.map((p) => <div key={p.change_id + (p.field || "")} className="small">{p.change_id}{p.field ? ` (${p.field})` : ""}: {p.reason}</div>)}
        </div>
      )}
      {action.safety?.summary && action.safety.verdict !== "allow" && <p className={`small tone-text-${v.tone}`}>{action.safety.summary}</p>}
      <button className="btn plain sm" aria-expanded={showGuards} onClick={() => setShowGuards(!showGuards)}>
        {showGuards ? "Hide safety chain" : `Safety chain (${(action.safety?.guards || []).length} guards)`}
      </button>
      {showGuards && <GuardList guards={action.safety?.guards} />}

      <div className="action-bar">
        {can("approve") && approvable && !approved && (
          <>
            <button className="btn primary" disabled={busy} onClick={() => act("approve", action)}>Approve</button>
            <button className="btn" disabled={busy} onClick={() => act("reject", action)}>Reject</button>
          </>
        )}
        {can("execute") && executable && action.type !== "escalate" && (
          <button className="btn" disabled={busy} onClick={() => act("execute", action)}
            title="Submits the action; the server refuses with a clear reason when approval is missing">Execute</button>
        )}
        {can("plan") && ["AWAITING_APPROVAL", "PLANNING", "ESCALATED"].includes(st) && action.to_value != null && (
          <button className="btn plain" disabled={busy} onClick={() => setEditing(true)}>Edit value</button>
        )}
        {!can("approve") && approvable && action.safety?.verdict === "require_approval" && !approved && <ActAsApprover />}
      </div>
      <Sheet open={editing} onClose={() => setEditing(false)} title={`Edit ${action.type}`}
        footer={<>
          <button className="btn" onClick={() => setEditing(false)}>Cancel</button>
          <button className="btn primary" disabled={busy || !String(val).trim()} onClick={async () => {
            await act("edit", action, { to_value: String(val).trim(), rationale: why });
            setEditing(false);
          }}>Save and re-check</button>
        </>}>
        <p className="small">Editing changes the arguments, so any earlier approval no longer covers this action. The safety chain runs again on the new value.</p>
        <label className="field">
          <span>{action.field || "Target value"}</span>
          <input value={val} onChange={(e) => setVal(e.target.value)} inputMode="decimal" />
        </label>
        {(action.known_broken_values || []).length > 0 && (
          <p className="small tone-text-red">Known broken values: {action.known_broken_values.join(", ")}</p>
        )}
        <label className="field">
          <span>Why (recorded in the history)</span>
          <textarea rows={3} value={why} onChange={(e) => setWhy(e.target.value)} />
        </label>
      </Sheet>
    </article>
  );
}

export default function ActionsPanel({ incident, refresh, toast }) {
  const [busy, setBusy] = useState(false);
  const plan = incident.plan || {};
  const actions = plan.actions || [];
  const id = incident.id;

  const act = async (kind, action, extra = {}) => {
    setBusy(true);
    try {
      if (kind === "approve" || kind === "reject") {
        await api(`/incidents/${id}/approvals`, { method: "POST", body: { action_id: action.action_id, decision: kind } });
        toast({ tone: "green", title: kind === "approve" ? "Approved" : "Rejected",
          body: kind === "approve" ? `${action.type} queued for the worker` : "the plan returns to planning" });
      } else if (kind === "execute") {
        const r = await api(`/incidents/${id}/actions`, { method: "POST", body: { action_id: action.action_id } });
        toast({ tone: "green", title: r.status === 200 ? "Already submitted" : "Queued",
          body: r.status === 200 ? "idempotent replay: original outcome returned, nothing re-applied" : "the worker will execute it" });
      } else if (kind === "edit") {
        await api(`/incidents/${id}/plans/actions/${action.action_id}`, { method: "PATCH", body: { edits: { to_value: extra.to_value }, rationale: extra.rationale } });
        toast({ tone: "blue", title: "Plan edited", body: "the safety chain re-ran on the new value" });
      }
    } catch (e) {
      toast({ tone: "red", title: `${e.status || ""} ${e.code}`, body: `${e.message}${e.detail ? ` — ${e.detail}` : ""}`, ms: 10000 });
    } finally {
      setBusy(false);
      refresh();
    }
  };

  if (!actions.length) {
    return (
      <Card title="Plan">
        <p className="muted">{incident.attribution?.status === "attributed" ? "No action is proposed."
          : "No plan: the platform does not act without an attributed cause. Review the attribution first."}</p>
      </Card>
    );
  }

  return (
    <div className="stack">
      {plan.summary && <p className="lead">{plan.summary}</p>}
      {actions.map((a) => <ActionCard key={a.action_id} incident={incident} action={a} act={act} busy={busy} />)}
    </div>
  );
}

export function VerificationPanel({ incident, refresh, toast }) {
  const v = incident.verification || {};
  const [busy, setBusy] = useState(false);
  const applied = incident.simulated_cluster?.applied || [];
  const pr = applied.map((a) => a.pr).filter(Boolean).pop();
  const others = applied.filter((a) => !a.pr);

  const close = async () => {
    setBusy(true);
    try {
      await api(`/incidents/${incident.id}/closure`, { method: "POST", body: { note: "verified recovery" } });
      toast({ tone: "green", title: "Resolved", body: "closure recorded with the verification evidence" });
    } catch (e) {
      toast({ tone: "red", title: `${e.status} ${e.code}`, body: `${e.message}${e.detail ? ` — ${e.detail}` : ""}`, ms: 10000 });
    } finally { setBusy(false); refresh(); }
  };

  return (
    <div className="stack">
      {pr && (
        <Card title={`Pull request ${pr.id}`} subtitle={`${pr.branch} → main`} action={<Label kind={pr.git === "simulated" ? "Simulated" : "Real"} />}>
          <p className="small">{pr.title}</p>
          <p className="small muted">{pr.git === "simulated"
            ? "This host has no git binary, so the branch and commit are simulated (content hash). The diff and the CI checks below are computed for real; main keeps the live value until a human merges."
            : "A real commit in the local GitOps repository (var/gitops-repo). Nothing is pushed to a remote; merging is a human decision."}</p>
          <div className="diffview" role="region" aria-label="Diff">{(pr.diff || "").split("\n").map((l, i) => (
            <div key={i} className={l.startsWith("+") && !l.startsWith("+++") ? "add" : l.startsWith("-") && !l.startsWith("---") ? "del" : ""}>{l || " "}</div>
          ))}</div>
          <div className="row wrap gap-s">{(pr.saga || []).map((s) => <Pill key={s.step} tone={s.status === "done" ? "green" : "red"}>{s.step}</Pill>)}</div>
          {pr.ci && (
            <div className="row wrap gap-s" style={{ marginTop: "0.5rem" }}>
              <Pill tone={pr.ci.passed ? "green" : "red"}>CI: {pr.ci.passed ? "passed" : "failed"}</Pill>
              {(pr.ci.checks || []).map((ck) => <Pill key={ck.check} tone={ck.ok ? "green" : "red"}>{ck.check}</Pill>)}
            </div>
          )}
        </Card>
      )}
      {others.length > 0 && (
        <Card title="Applied actions" action={<Label kind="Simulated" />}>
          <ul className="plain-list">{others.map((a) => (
            <li key={a.action_id + a.at}><strong className="mono">{a.type}</strong> on <span className="mono">{a.target}</span>
              <span className="muted small"> · {fmtTime(a.at, true)} · key {a.idempotency_key}</span>
              {(a.diff || []).map((d) => <div key={d.field} className="mono small">{d.field}: {d.from ?? "—"} → {d.to}</div>)}</li>
          ))}</ul>
        </Card>
      )}
      <Card title="Verification" subtitle="Recovery must hold over the hold period before closure" action={<Label kind="Simulated" />}>
        {!v.result && <p className="muted">No verification recorded yet. {incident.status === "EXECUTING" ? "The worker is executing the action." : ""}</p>}
        {v.result && (
          <>
            <div className="row wrap gap">
              <Pill tone={v.ok ? "green" : "red"}>{v.result.replaceAll("_", " ")}</Pill>
              {v.cause_removed != null && <Pill tone={v.cause_removed ? "green" : "orange"}>Cause removed: {v.cause_removed ? "yes" : "no"}</Pill>}
              {v.symptom_resolved != null && <Pill tone={v.symptom_resolved ? "green" : "red"}>Symptom resolved: {v.symptom_resolved ? "yes" : "no"}</Pill>}
              {v.action_type && <span className="small muted">after {v.action_type}</span>}
            </div>
            <p>{v.reason}</p>
            {(v.samples || []).length > 0 && (
              <div className="table-scroll">
                <table className="data">
                  <thead><tr><th>Sample</th><th className="num">Error rate</th><th>Live value</th><th>Note</th></tr></thead>
                  <tbody>{v.samples.map((s, i) => (
                    <tr key={i} className={s.reverted_by ? "bad" : ""}>
                      <td className="mono small">{fmtTime(s.ts).replace(" BST", "")}</td>
                      <td className="num mono">{fmtPct(s.error_rate, 3)}</td>
                      <td className="mono small">{s.live_value ?? "—"}</td>
                      <td className="small">{s.reverted_by ? `reverted by ${s.reverted_by}` : s.note}</td>
                    </tr>))}</tbody>
                </table>
              </div>
            )}
          </>
        )}
        {incident.status === "VERIFYING" && v.ok && can("close") && (
          <div className="action-bar"><button className="btn primary" disabled={busy} onClick={close}>Close incident</button></div>
        )}
        {incident.status === "VERIFYING" && v.ok && !can("close") && <ActAsApprover />}
      </Card>
    </div>
  );
}
