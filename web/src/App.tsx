import { useCallback, useEffect, useState } from "react";
import { api, setCsrf } from "./api";
import { Loading, Toast } from "./components/ui";
import Applications from "./pages/Applications";
import Job from "./pages/Job";
import Login from "./pages/Login";
import Matches from "./pages/Matches";
import Profile from "./pages/Profile";
import Settings from "./pages/Settings";
import Today from "./pages/Today";
import { useRoute } from "./router";

const NAV: [string, string, string][] = [
  ["today", "Today", "◉"],
  ["matches", "Matches", "☰"],
  ["applications", "Applications", "✓"],
  ["profile", "Profile", "☺"],
  ["settings", "Settings", "⚙"],
];

interface Me { logged_in: boolean; configured: boolean; csrf: string | null }

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [toast, setToast] = useState<{ msg: string; bad?: boolean } | null>(null);
  const route = useRoute();
  const show = useCallback((msg: string, bad?: boolean) => setToast({ msg, bad }), []);

  const check = useCallback(async () => {
    try {
      const m = await api.get<Me>("/api/me");
      setCsrf(m.csrf);
      setMe(m);
    } catch {
      setMe({ logged_in: false, configured: true, csrf: null });
    }
  }, []);
  useEffect(() => {
    check();
    const out = () => setMe((m) => (m ? { ...m, logged_in: false } : m));
    window.addEventListener("jobassist:logout", out);
    return () => window.removeEventListener("jobassist:logout", out);
  }, [check]);

  if (!me) return <div className="login"><Loading /></div>;
  if (!me.logged_in) return <Login configured={me.configured} onLogin={check} />;

  const [page, arg] = route;
  let body;
  if (page === "job" && arg) body = <Job jobKey={arg} toast={show} />;
  else if (page === "matches") body = <Matches />;
  else if (page === "applications") body = <Applications toast={show} />;
  else if (page === "profile") body = <Profile />;
  else if (page === "settings") body = <Settings toast={show} />;
  else body = <Today toast={show} />;
  const active = page === "job" ? "matches" : page;

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <img src="/favicon.svg" alt="" />
          <div>Job Search<small>Self-hosted</small></div>
        </div>
        <nav className="nav">
          {NAV.map(([id, label, icon]) => (
            <a key={id} href={`#/${id}`} className={active === id ? "active" : ""}>
              <span aria-hidden>{icon}</span> {label}
            </a>
          ))}
        </nav>
        <div className="spacer" />
        <button className="btn ghost small" onClick={async () => {
          try { await api.post("/api/logout"); } finally { setMe({ ...me, logged_in: false }); }
        }}>Log out</button>
      </aside>
      <nav className="mobile-nav">
        {NAV.map(([id, label]) => (
          <a key={id} href={`#/${id}`} className={active === id ? "active" : ""}>{label}</a>
        ))}
      </nav>
      <main className="main">{body}</main>
      {toast && <Toast msg={toast.msg} bad={toast.bad} onDone={() => setToast(null)} />}
    </div>
  );
}
