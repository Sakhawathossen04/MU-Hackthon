import { useEffect, useRef, useState } from "react";

export const SEV = {
  "SEV-1": { tone: "red", label: "SEV-1", hint: "critical: user-visible, edge-wide" },
  "SEV-2": { tone: "orange", label: "SEV-2", hint: "major: user-visible, partial" },
  "SEV-3": { tone: "yellow", label: "SEV-3", hint: "minor: limited user impact" },
  "SEV-4": { tone: "gray", label: "SEV-4", hint: "no user impact" },
};

export const STATUS = {
  DETECTED: { tone: "blue", label: "Detected" },
  ATTRIBUTING: { tone: "blue", label: "Investigating" },
  ATTRIBUTED: { tone: "blue", label: "Attributed" },
  NEEDS_REVIEW: { tone: "purple", label: "Needs review" },
  PLANNING: { tone: "blue", label: "Planning" },
  AWAITING_APPROVAL: { tone: "orange", label: "Awaiting approval" },
  EXECUTING: { tone: "teal", label: "Executing" },
  VERIFYING: { tone: "teal", label: "Verifying" },
  RESOLVED: { tone: "green", label: "Resolved" },
  ESCALATED: { tone: "red", label: "Escalated" },
};

export const LIFECYCLE = ["DETECTED", "ATTRIBUTING", "PLANNING", "AWAITING_APPROVAL", "EXECUTING", "VERIFYING", "RESOLVED"];

export function SeverityBadge({ value, large }) {
  const s = SEV[value] || { tone: "gray", label: value || "—", hint: "not yet assessed" };
  return (
    <span className={`badge sev tone-${s.tone} ${large ? "lg" : ""}`} title={s.hint} aria-label={`Severity ${s.label}: ${s.hint}`}>
      <span className="dot" aria-hidden="true" />
      {s.label}
    </span>
  );
}

export function StatusBadge({ value }) {
  const s = STATUS[value] || { tone: "gray", label: value };
  return (
    <span className={`badge status tone-${s.tone}`} aria-label={`Status ${s.label}`}>
      {s.label}
    </span>
  );
}

export function Pill({ tone = "gray", children, title }) {
  return <span className={`pill tone-${tone}`} title={title}>{children}</span>;
}

export function Card({ title, subtitle, action, children, className = "", id }) {
  return (
    <section className={`card ${className}`} aria-labelledby={id ? `${id}-h` : undefined}>
      {(title || action) && (
        <header className="card-h">
          <div>
            {title && <h3 id={id ? `${id}-h` : undefined}>{title}</h3>}
            {subtitle && <p className="sub">{subtitle}</p>}
          </div>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

export function Stat({ label, value, tone, hint }) {
  return (
    <div className="stat" title={hint}>
      <div className="stat-l">{label}</div>
      <div className={`stat-v ${tone ? `tone-text-${tone}` : ""}`}>{value}</div>
      {hint && <div className="stat-h">{hint}</div>}
    </div>
  );
}

export function Segmented({ options, value, onChange, label }) {
  return (
    <div className="segmented" role="tablist" aria-label={label}>
      {options.map((o) => (
        <button
          key={o.id}
          role="tab"
          aria-selected={value === o.id}
          className={value === o.id ? "on" : ""}
          onClick={() => onChange(o.id)}
        >
          {o.label}
          {o.count != null && <span className="count">{o.count}</span>}
        </button>
      ))}
    </div>
  );
}

export function Sheet({ open, onClose, title, children, footer }) {
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement;
    ref.current?.focus();
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => { window.removeEventListener("keydown", onKey); prev?.focus?.(); };
  }, [open, onClose]);
  if (!open) return null;
  return (
    <div className="sheet-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="sheet" role="dialog" aria-modal="true" aria-label={title} tabIndex={-1} ref={ref}>
        <div className="grabber" aria-hidden="true" />
        <header className="sheet-h">
          <h2>{title}</h2>
          <button className="btn plain" onClick={onClose} aria-label="Close">Close</button>
        </header>
        <div className="sheet-b">{children}</div>
        {footer && <footer className="sheet-f">{footer}</footer>}
      </div>
    </div>
  );
}

export function Toasts({ items, dismiss }) {
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className={`toast tone-${t.tone || "gray"}`}>
          <div>
            <strong>{t.title}</strong>
            {t.body && <div className="toast-b">{t.body}</div>}
          </div>
          <button className="btn plain sm" onClick={() => dismiss(t.id)} aria-label="Dismiss">✕</button>
        </div>
      ))}
    </div>
  );
}

export function useToasts() {
  const [items, setItems] = useState([]);
  const push = (t) => {
    const id = Math.random().toString(36).slice(2);
    setItems((xs) => [...xs, { ...t, id }]);
    setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== id)), t.ms || 6000);
  };
  const dismiss = (id) => setItems((xs) => xs.filter((x) => x.id !== id));
  return { items, push, dismiss };
}

export function Empty({ title, body, action }) {
  return (
    <div className="empty">
      <h3>{title}</h3>
      {body && <p>{body}</p>}
      {action}
    </div>
  );
}

export function Label({ kind }) {
  // Honest provenance labels (Real / Simulated / Fixture)
  const tone = { Simulated: "purple", Fixture: "blue", Real: "green" }[kind] || "gray";
  return <Pill tone={tone} title={`Data provenance: ${kind}`}>{kind}</Pill>;
}

export function fmtPct(x, digits = 2) {
  if (x == null || Number.isNaN(x)) return "—";
  return `${(x * 100).toFixed(digits)}%`;
}

export function fmtNum(x) {
  if (x == null) return "—";
  return Number(x).toLocaleString();
}

export function fmtBurn(x) {
  if (x == null) return "—";
  return `${Number(x).toFixed(x >= 10 ? 0 : 1)}×`;
}

export function fmtTime(ts, withDate = false) {
  if (!ts) return "—";
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  const opts = { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false, timeZone: "Asia/Dhaka" };
  if (withDate) Object.assign(opts, { month: "short", day: "numeric" });
  return `${d.toLocaleString("en-GB", opts)} BST`;
}

export function ago(ts) {
  if (!ts) return "";
  const s = Math.max(0, (Date.now() - new Date(ts).getTime()) / 1000);
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

const LANG_KEY = "banglashield_lang";
const LANG_EVENT = "banglashield-lang";

export function getLang() {
  try {
    const v = localStorage.getItem(LANG_KEY);
    return v === "bn" ? "bn" : "en";
  } catch { return "en"; }
}

export function setLang(next) {
  const v = next === "bn" ? "bn" : "en";
  try { localStorage.setItem(LANG_KEY, v); } catch { /* ignore */ }
  window.dispatchEvent(new CustomEvent(LANG_EVENT, { detail: v }));
  return v;
}

export function useLang() {
  const [lang, setState] = useState(getLang);
  useEffect(() => {
    const on = (e) => setState(e.detail || getLang());
    window.addEventListener(LANG_EVENT, on);
    return () => window.removeEventListener(LANG_EVENT, on);
  }, []);
  return [lang, setLang];
}

export const T = {
  en: {
    brandSub: "Kolapata Pay · FinTech Ops AI",
    navIncidents: "Incidents",
    navPlatform: "Platform",
    navSettings: "Settings",
    readyOk: "All systems ready",
    readyRo: "Read-only mode",
    readyBad: "API not ready",
    incidentsTitle: "Incidents",
    incidentsSub: "Kolapata Pay (BDT) payment rails · bKash / Nagad / card checkout SLO in BST (UTC+6)",
    newInvestigation: "New investigation",
    filterNeedsYou: "Needs you",
    filterOpen: "Open",
    filterResolved: "Resolved",
    filterAll: "All",
    classifierTitle: "AI Log Classifier (Gemini + Guardrail)",
    classifierSub: "Paste an Envoy/mesh log line or pick a preset; <untrusted> input is scanned before classification",
    classifyBtn: "Classify log",
    resetTitle: "Demo data reset",
    resetSub: "Restore the clean baseline incident queue before a live judge run. Admin only.",
    resetBtn: "Reset demo database",
  },
  bn: {
    brandSub: "কলাপাতা পে · ফিনটেক অপস এআই",
    navIncidents: "ঘটনাসমূহ (Incidents)",
    navPlatform: "প্ল্যাটফর্ম (Platform)",
    navSettings: "সেটিংস (Settings)",
    readyOk: "সব সিস্টেম সচল",
    readyRo: "শুধুমাত্র দেখার মোড (Read-only)",
    readyBad: "এপিআই প্রস্তুত নয়",
    incidentsTitle: "ঘটনাসমূহ (Incidents)",
    incidentsSub: "কলাপাতা পে (BDT) পেমেন্ট নেটওয়ার্ক · বিকাশ / নগদ / কার্ড চেকআউট SLO · সময় BST (UTC+6)",
    newInvestigation: "নতুন তদন্ত শুরু করুন",
    filterNeedsYou: "সিদ্ধান্ত প্রয়োজন",
    filterOpen: "চলমান",
    filterResolved: "সমাধান হয়েছে",
    filterAll: "সবগুলো",
    classifierTitle: "এআই লগ ক্লাসিফায়ার (Gemini + গার্ডরেইল)",
    classifierSub: "যেকোনো প্রক্সি লগ দিন বা প্রিসেট বেছে নিন; প্রম্পট ইনজেকশন আগে থেকেই স্ক্যান করা হয়",
    classifyBtn: "লগ বিশ্লেষণ করুন",
    resetTitle: "ডেমো ডেটা রিসেট",
    resetSub: "জাজিং ডেমোর আগে ইনসিডেন্ট তালিকা পরিষ্কার অবস্থায় ফিরিয়ে আনুন (শুধু অ্যাডমিন)।",
    resetBtn: "ডেমো ডেটা রিসেট করুন",
  },
};

export function tr(lang, key) {
  return (T[lang] || T.en)[key] || T.en[key] || key;
}
