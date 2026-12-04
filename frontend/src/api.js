// Thin client for the CHA-BAGAN OPS AI API. The demo identity (actor + role) is sent as
// X-Actor / X-Role headers; the server enforces permissions.

let identity = loadIdentity();

function loadIdentity() {
  try {
    const raw = localStorage.getItem("chabagan.identity");
    if (raw) return JSON.parse(raw);
  } catch { /* storage unavailable */ }
  return { actor: "alice", role: "responder" };
}

export function getIdentity() {
  return identity;
}

export function setIdentity(next) {
  identity = next;
  try { localStorage.setItem("chabagan.identity", JSON.stringify(next)); } catch { /* ignore */ }
  window.dispatchEvent(new CustomEvent("chabagan:identity", { detail: next }));
}

export class ApiError extends Error {
  constructor(status, body) {
    super(body?.message || `HTTP ${status}`);
    this.status = status;
    this.code = body?.error || "HTTP_ERROR";
    this.detail = body?.detail || "";
    this.body = body;
  }
}

export async function api(path, { method = "GET", body, headers = {}, text = false, timeoutMs = 15000 } = {}) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  let res;
  try {
    res = await fetch(path, {
      method,
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        "X-Actor": identity.actor,
        "X-Role": identity.role,
        ...headers,
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    if (e?.name === "AbortError") {
      throw new ApiError(408, { error: "TIMEOUT", message: "Request timed out" });
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
  if (text) {
    if (!res.ok) throw new ApiError(res.status, await safeJson(res));
    return res.text();
  }
  const data = await safeJson(res);
  if (!res.ok) throw new ApiError(res.status, data);
  return { status: res.status, ...data };
}

async function safeJson(res) {
  try { return await res.json(); } catch { return {}; }
}

export const ROLES = [
  { id: "viewer", label: "Viewer", can: "read only" },
  { id: "responder", label: "Responder", can: "replay, plan, execute approved actions" },
  { id: "approver", label: "Approver", can: "approve, reject, close" },
  { id: "admin", label: "Admin", can: "everything, incl. autonomy and kill switch" },
];
