import { useMemo, useState } from "react";

// Service dependency graph for one incident. Layout is derived from the edge path the
// observation document declares (gateway -> api -> fan-out) plus off-path services; colour
// comes from the incident's blast radius, never from the scenario name.

const W = 760;
const NODE_W = 150;
const NODE_H = 54;

function layout(services, edgePath) {
  const cols = [];
  for (const step of edgePath || []) cols.push(Array.isArray(step) ? step : [step]);
  const onPath = new Set(cols.flat());
  const off = services.map((s) => s.id).filter((id) => !onPath.has(id));
  const nodes = {};
  const colX = (i, n) => 24 + i * ((W - 48 - NODE_W) / Math.max(1, n - 1));
  const rows = Math.max(...cols.map((c) => c.length), 1);
  const height = Math.max(rows * 76 + 40, 200) + (off.length ? 110 : 0);
  const mainH = Math.max(rows * 76 + 40, 200);
  cols.forEach((col, ci) => {
    col.forEach((id, ri) => {
      const total = col.length * 76;
      const y0 = (mainH - total) / 2 + 11;
      nodes[id] = { id, x: colX(ci, cols.length), y: y0 + ri * 76, col: ci, onPath: true };
    });
  });
  off.forEach((id, i) => {
    const step = (W - 48 - NODE_W) / Math.max(1, off.length - 1 || 1);
    nodes[id] = { id, x: off.length === 1 ? W / 2 - NODE_W / 2 : 24 + i * step, y: mainH + 30, col: -1, onPath: false };
  });
  const edges = [];
  for (let i = 0; i < cols.length - 1; i++) {
    for (const a of cols[i]) for (const b of cols[i + 1]) edges.push([a, b]);
  }
  return { nodes, edges, height };
}

export default function DependencyGraph({ services = [], edgePath, blast = {}, attribution = {}, onSelect }) {
  const [sel, setSel] = useState(null);
  const owners = Object.fromEntries(services.map((s) => [s.id, s.owner]));
  const { nodes, edges, height } = useMemo(() => layout(services, edgePath), [services, edgePath]);

  const affected = new Set(blast.affected_services || []);
  const path = blast.dependency_path || [];
  const pathEdges = new Set(path.slice(0, -1).map((a, i) => `${a}>${path[i + 1]}`));
  const target = blast.target || attribution.target_service;
  const notAffected = Object.fromEntries((blast.not_affected || []).map((n) => [n.service, n.reason]));
  const waypointCallers = new Set(blast.shared_waypoint_callers || []);

  const stateOf = (id) => {
    if (id === target) return "target";
    if (affected.has(id)) return "affected";
    if (waypointCallers.has(id)) return "affected";
    if (notAffected[id]) return "healthy";
    return "unknown";
  };

  const choose = (id) => {
    setSel(id);
    onSelect?.(id);
  };

  const selInfo = sel ? {
    id: sel,
    owner: owners[sel],
    state: stateOf(sel),
    reason: notAffected[sel],
    routes: sel === path[0] || sel === path[1] ? blast.affected_routes || [] : [],
  } : null;

  if (!Object.keys(nodes).length) {
    return <p className="muted">This observation document declares no service topology.</p>;
  }

  return (
    <div className="graph-wrap">
      <svg viewBox={`0 0 ${W} ${height}`} className="graph" role="group" aria-label="Service dependency graph">
        <defs>
          <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" className="arrowhead" />
          </marker>
          <marker id="arrow-hot" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
            <path d="M 0 0 L 10 5 L 0 10 z" className="arrowhead hot" />
          </marker>
        </defs>
        {edges.map(([a, b]) => {
          const A = nodes[a], B = nodes[b];
          if (!A || !B) return null;
          const hot = pathEdges.has(`${a}>${b}`);
          const x1 = A.x + NODE_W, y1 = A.y + NODE_H / 2, x2 = B.x - 4, y2 = B.y + NODE_H / 2;
          const mx = (x1 + x2) / 2;
          return (
            <path key={`${a}-${b}`} d={`M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`}
              className={`edge ${hot ? "hot" : ""}`} markerEnd={`url(#${hot ? "arrow-hot" : "arrow"})`} />
          );
        })}
        {Object.values(nodes).some((n) => !n.onPath) && (
          <text x={24} y={Object.values(nodes).find((n) => !n.onPath).y - 10} className="graph-caption">
            Not on the edge request path
          </text>
        )}
        {Object.values(nodes).map((n) => {
          const st = stateOf(n.id);
          return (
            <g key={n.id} transform={`translate(${n.x},${n.y})`} className={`node st-${st} ${sel === n.id ? "sel" : ""} ${n.onPath ? "" : "off"}`}
              tabIndex={0} role="button"
              aria-label={`${n.id}, owner ${owners[n.id] || "unknown"}, ${st === "target" ? "where the failure originates" : st}`}
              onClick={() => choose(n.id)} onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && (e.preventDefault(), choose(n.id))}>
              <rect width={NODE_W} height={NODE_H} rx={14} />
              <circle cx={16} cy={NODE_H / 2} r={5} className="node-dot" />
              <text x={28} y={23} className="node-t">{n.id.length > 17 ? `${n.id.slice(0, 16)}…` : n.id}</text>
              <text x={28} y={40} className="node-s">{owners[n.id] || ""}</text>
              {st === "target" && (
                <g transform={`translate(${NODE_W - 58},-10)`}>
                  <rect width={52} height={18} rx={9} className="node-flag-bg" />
                  <text x={26} y={13} textAnchor="middle" className="node-flag">CAUSE</text>
                </g>
              )}
            </g>
          );
        })}
      </svg>
      <div className="graph-legend" aria-hidden="true">
        <span><i className="lgd st-target" />Failure originates</span>
        <span><i className="lgd st-affected" />User-visible failures</span>
        <span><i className="lgd st-healthy" />Checked, not affected</span>
        <span><i className="lgd st-unknown" />No evidence either way</span>
      </div>
      {selInfo && (
        <div className="graph-detail" role="region" aria-live="polite" aria-label={`Details for ${selInfo.id}`}>
          <div className="row between">
            <strong>{selInfo.id}</strong>
            <button className="btn plain sm" onClick={() => setSel(null)}>Close</button>
          </div>
          <div className="kv"><span>Owner</span><span>{selInfo.owner || "unknown"}</span></div>
          <div className="kv"><span>State</span><span>{{ target: "the failure originates here", affected: "on the failing path",
            healthy: "checked; not affected", unknown: "no evidence either way" }[selInfo.state]}</span></div>
          {selInfo.reason && <div className="kv"><span>Why not affected</span><span>{selInfo.reason}</span></div>}
          {selInfo.routes.length > 0 && (
            <table className="mini">
              <thead><tr><th>Route</th><th>Requests</th><th>Errors</th><th>Rate</th></tr></thead>
              <tbody>
                {selInfo.routes.map((r) => (
                  <tr key={r.route}><td className="mono">{r.route}</td><td>{r.requests?.toLocaleString()}</td>
                    <td>{r.errors?.toLocaleString()}</td><td>{r.error_rate != null ? `${(r.error_rate * 100).toFixed(1)}%` : "—"}</td></tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}
    </div>
  );
}
