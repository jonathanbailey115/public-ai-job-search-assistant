import { useCallback, useEffect, useState } from "react";
import {
  Briefcase, CircleUser, Inbox as InboxIcon, LayoutGrid, List, LogOut, Menu, Send, SlidersHorizontal,
  type LucideIcon,
} from "lucide-react";
import { api, setCsrf } from "./api";
import { Loading, Toast } from "./components/ui";
import Applications from "./pages/Applications";
import Inbox from "./pages/Inbox";
import Job from "./pages/Job";
import Login from "./pages/Login";
import Matches from "./pages/Matches";
import Profile from "./pages/Profile";
import Settings from "./pages/Settings";
import Today from "./pages/Today";
import { useRoute } from "./router";

const NAV: [string, string, LucideIcon, boolean][] = [
  // id, label, icon, shown in the phone bottom bar
  ["today", "Today", LayoutGrid, true],
  ["matches", "Matches", List, true],
  ["applications", "Applications", Send, true],
  ["inbox", "Inbox", InboxIcon, true],
  ["profile", "Profile", CircleUser, false],
  ["settings", "Settings", SlidersHorizontal, false],
];

interface Me { logged_in: boolean; configured: boolean; csrf: string | null }
interface Nav { new_matches: number; inbox: number; busy: boolean }

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [toast, setToast] = useState<{ msg: string; bad?: boolean } | null>(null);
  const [nav, setNav] = useState<Nav | null>(null);
  const [online, setOnline] = useState<boolean | null>(null);
  const [more, setMore] = useState(false);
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

  // sidebar counts and the "Server · online" line; refreshed on every page change
  const loggedIn = !!me?.logged_in;
  const refreshNav = useCallback(async () => {
    try { setNav(await api.get<Nav>("/api/nav")); setOnline(true); }
    catch { setOnline(false); }
  }, []);
  useEffect(() => {
    if (!loggedIn) return;
    refreshNav();
    const t = setInterval(refreshNav, 60000);
    return () => clearInterval(t);
  }, [loggedIn, refreshNav, route]);
  useEffect(() => setMore(false), [route]);

  if (!me) return <div className="login"><Loading /></div>;
  if (!me.logged_in) return <Login configured={me.configured} onLogin={check} />;

  const [page, arg] = route;
  let body;
  if (page === "job" && arg) body = <Job jobKey={arg} toast={show} />;
  else if (page === "matches") body = <Matches toast={show} />;
  else if (page === "applications") body = <Applications toast={show} />;
  else if (page === "inbox") body = <Inbox toast={show} onChange={refreshNav} />;
  else if (page === "profile") body = <Profile />;
  else if (page === "settings") body = <Settings toast={show} />;
  else body = <Today toast={show} />;
  const active = page === "job" ? "matches" : page || "today";

  const logout = async () => {
    try { await api.post("/api/logout"); } finally { setMe({ ...me, logged_in: false }); }
  };
  const count = (id: string) => {
    if (id === "matches" && nav?.new_matches) return <span className="count" aria-label={`${nav.new_matches} new`}>{nav.new_matches}</span>;
    if (id === "inbox" && nav?.inbox) return <span className="count warn" aria-label={`${nav.inbox} to check`}>{nav.inbox}</span>;
    return null;
  };

  return (
    <div className="app-frame">
      <aside className="side" aria-label="Main navigation">
        <div className="brand">
          <div className="brand-mark"><Briefcase size={18} /></div>
          <div><b>Job Search</b><span>Self-hosted</span></div>
        </div>
        <nav className="nav">
          {NAV.map(([id, label, Icon, phone]) => (
            <a key={id} href={`#/${id}`} className={phone ? "" : "hide-sm"}
              aria-current={active === id ? "page" : undefined}>
              <Icon size={18} /><span>{label}</span>{count(id)}
            </a>
          ))}
          <button className="more" onClick={() => setMore((v) => !v)} aria-expanded={more}>
            <Menu size={18} /><span>More</span>
          </button>
        </nav>
        <div className="side-foot">
          <div className="srv" title={online === false ? "The dashboard can't reach the server" : "Connected"}>
            <span className="dot" style={{ color: online === false ? "var(--bad)" : online ? "var(--good)" : "var(--faint)" }} />
            <span>Server · {online === false ? "offline" : online ? (nav?.busy ? "running" : "online") : "…"}</span>
          </div>
          <button className="btn ghost small" style={{ justifyContent: "flex-start" }} onClick={logout}>
            <LogOut size={14} />Log out
          </button>
        </div>
      </aside>
      {more && (
        <div className="more-menu" role="menu">
          <a href="#/profile" role="menuitem"><CircleUser size={18} />Profile</a>
          <a href="#/settings" role="menuitem"><SlidersHorizontal size={18} />Settings</a>
          <button role="menuitem" onClick={logout}><LogOut size={18} />Log out</button>
        </div>
      )}
      <main className="main">{body}</main>
      {toast && <Toast msg={toast.msg} bad={toast.bad} onDone={() => setToast(null)} />}
    </div>
  );
}
