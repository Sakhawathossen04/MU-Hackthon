import { useCallback, useEffect, useState } from "react";
import { api, getIdentity } from "./api.js";
import IncidentDetail from "./components/IncidentDetail.jsx";
import IncidentList from "./components/IncidentList.jsx";
import Platform from "./components/Platform.jsx";
import Settings from "./components/Settings.jsx";
import { Toasts, tr, useLang, useToasts } from "./components/ui.jsx";

// Routes live in the hash so the app works behind any static server: #/incidents, #/incidents/INC-0001, #/platform, #/settings

function parse() {
  const h = window.location.hash.replace(/^#\/?/, "");
  const [page, id] = h.split("/");
  return { page: page || "incidents", id };
}

const NAV = [
  { id: "incidents", key: "navIncidents", icon: "M4 6h16M4 12h16M4 18h10" },
  { id: "platform", key: "navPlatform", icon: "M4 19V9m6 10V5m6 14v-7m4 7H2" },
  { id: "settings", key: "navSettings", icon: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zm7.4-3a7.4 7.4 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7 7 0 0 0-2-1.2L14.5 3h-5l-.4 2.6a7 7 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6a7.4 7.4 0 0 0 0 2.4l-2 1.6 2 3.4 2.4-1a7 7 0 0 0 2 1.2l.4 2.6h5l.4-2.6a7 7 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2z" },
];

export default function App() {
  const [route, setRoute] = useState(parse());
  const [who, setWho] = useState(getIdentity());
  const [lang, changeLang] = useLang();
  const [health, setHealth] = useState(null);
  const [services, setServices] = useState([]);
  const [attention, setAttention] = useState(0);
  const { items, push, dismiss } = useToasts();
  const toast = useCallback((t) => push(t), []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const on = () => setRoute(parse());
    const onWho = (e) => setWho(e.detail);
    window.addEventListener("hashchange", on);
    window.addEventListener("chabagan:identity", onWho);
    return () => { window.removeEventListener("hashchange", on); window.removeEventListener("chabagan:identity", onWho); };
  }, []);

  useEffect(() => {
    let alive = true;
    const tick = async () => {
      try {
        const r = await fetch("/readyz");
        const b = await r.json();
        if (alive) setHealth(b);
      } catch { if (alive) setHealth({ ready: false }); }
      try {
        const l = await api("/incidents");
        if (alive) setAttention(l.incidents.filter((x) => ["AWAITING_APPROVAL", "NEEDS_REVIEW", "ESCALATED"].includes(x.status)).length);
      } catch { /* shown elsewhere */ }
    };
    tick();
    api("/services").then((r) => alive && setServices(r.services)).catch(() => {});
    const t = setInterval(tick, 15000);
    return () => { alive = false; clearInterval(t); };
  }, [who]);

  const go = (page, id) => { window.location.hash = id ? `/${page}/${id}` : `/${page}`; };

  return (
    <div className="app">
      <a href="#main" className="skip">Skip to content</a>
      <aside className="sidebar" aria-label="Main navigation">
        <div className="brand">
          <img src="/favicon.svg" alt="" width="34" height="34" />
          <div><strong>CHA-BAGAN</strong><span>{tr(lang, "brandSub")}</span></div>
        </div>
        <nav>
          {NAV.map((n) => (
            <button key={n.id} className={`nav ${route.page === n.id ? "on" : ""}`} aria-current={route.page === n.id ? "page" : undefined} onClick={() => go(n.id)}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={n.icon} /></svg>
              <span>{tr(lang, n.key)}</span>
              {n.id === "incidents" && attention > 0 && <span className="nav-badge" aria-label={`${attention} need attention`}>{attention}</span>}
            </button>
          ))}
        </nav>
        <div className="side-foot">
          <div className={`health ${health?.ready ? "ok" : "bad"}`}>
            <span className="dot" aria-hidden="true" />
            {health?.ready ? (health.mode === "read_only" || health.dependencies?.telemetry?.mode === "read_only" ? tr(lang, "readyRo") : tr(lang, "readyOk")) : tr(lang, "readyBad")}
          </div>
          <div className="segmented" role="group" aria-label="Language" style={{ margin: 0, alignSelf: "flex-start" }}>
            <button type="button" className={lang === "en" ? "on" : ""} onClick={() => changeLang("en")}>EN</button>
            <button type="button" className={lang === "bn" ? "on" : ""} onClick={() => changeLang("bn")}>বাংলা</button>
          </div>
          <button className="who" onClick={() => go("settings")} aria-label="Change identity">
            <span className="avatar" aria-hidden="true">{who.actor.slice(0, 1).toUpperCase()}</span>
            <span><strong>{who.actor}</strong><br /><span className="small muted">{who.role}</span></span>
          </button>
          <div className="small muted team">BanglaShield AI · Team 08</div>
        </div>
      </aside>
      <main id="main" className="main" tabIndex={-1}>
        {route.page === "incidents" && !route.id && <IncidentList onOpen={(id) => go("incidents", id)} toast={toast} reloadKey={who.role} />}
        {route.page === "incidents" && route.id && <IncidentDetail id={route.id} services={services} onBack={() => go("incidents")} toast={toast} key={`${route.id}-${who.role}`} />}
        {route.page === "platform" && <Platform toast={toast} />}
        {route.page === "settings" && <Settings toast={toast} onIdentity={setWho} />}
      </main>
      <nav className="tabbar" aria-label="Main navigation">
        {NAV.map((n) => (
          <button key={n.id} className={route.page === n.id ? "on" : ""} aria-current={route.page === n.id ? "page" : undefined} onClick={() => go(n.id)}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d={n.icon} /></svg>
            <span>{tr(lang, n.key)}</span>
            {n.id === "incidents" && attention > 0 && <span className="nav-badge">{attention}</span>}
          </button>
        ))}
      </nav>
      <Toasts items={items} dismiss={dismiss} />
    </div>
  );
}
