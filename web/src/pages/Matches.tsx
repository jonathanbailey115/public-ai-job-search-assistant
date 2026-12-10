import { useMemo, useState } from "react";
import { FileText, Mail, Plus, Search, X } from "lucide-react";
import { api } from "../api";
import { CoopBadge, HousingBadge, Loading, Modal, ScoreBox, StatusBadge, VerifyBadge } from "../components/ui";
import { FAMILY, pay, when } from "../format";
import { useData } from "../hooks";
import { go } from "../router";
import type { Card } from "../types";

const LOC: Record<string, string> = {
  remote: "remote", local: "commutable (≤60 min)", hybrid: "hybrid", move: "summer move", housing: "housing help offered",
};
const SORTS: Record<string, string> = {
  score: "Score, high to low", newest: "Newest first", pay: "Pay, high to low", company: "Company A–Z",
};
const PAGE = 50;

export default function Matches({ toast }: { toast: (m: string, bad?: boolean) => void }) {
  const [adding, setAdding] = useState(false);
  const { data, error } = useData<{ items: Card[] }>("/api/matches");
  const [minScore, setMinScore] = useState(3);
  const [family, setFamily] = useState("");
  const [coop, setCoop] = useState("");
  const [loc, setLoc] = useState("");
  const [status, setStatus] = useState("open");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("score");
  const [shown, setShown] = useState(PAGE);

  const items = useMemo(() => {
    const needle = q.trim().toLowerCase();
    const list = (data?.items ?? []).filter((c) => {
      if ((c.score ?? 0) < minScore) return false;
      if (family && c.role_family !== family) return false;
      if (coop && c.co_op !== coop) return false;
      if (loc === "remote" && c.location_class !== "remote") return false;
      if (loc === "local" && c.location_class !== "commutable") return false;
      if (loc === "hybrid" && c.work_mode !== "hybrid") return false;
      if (loc === "move" && !c.needs_housing) return false;
      if (loc === "housing" && c.housing_support !== "offered") return false;
      if (status === "open" && ["skipped", "rejected"].includes(c.status)) return false;
      if (status && status !== "open" && c.status !== status) return false;
      if (needle && !`${c.title} ${c.company} ${c.location} ${c.reason ?? ""}`.toLowerCase().includes(needle)) return false;
      return true;
    });
    const by: Record<string, (a: Card, b: Card) => number> = {
      score: (a, b) => (b.score ?? 0) - (a.score ?? 0) || (b.first_seen ?? "").localeCompare(a.first_seen ?? ""),
      newest: (a, b) => (b.first_seen ?? "").localeCompare(a.first_seen ?? ""),
      pay: (a, b) => (b.pay_max_hourly ?? -1) - (a.pay_max_hourly ?? -1),
      company: (a, b) => a.company.localeCompare(b.company),
    };
    return [...list].sort(by[sort]);
  }, [data, minScore, family, coop, loc, status, q, sort]);

  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;

  const reset = () => { setMinScore(1); setFamily(""); setCoop(""); setLoc(""); setStatus(""); setQ(""); setShown(PAGE); };
  const active: [string, () => void][] = [];
  if (q) active.push([`“${q}”`, () => setQ("")]);
  if (minScore > 1) active.push([`Score ${minScore}+`, () => setMinScore(1)]);
  if (family) active.push([FAMILY[family], () => setFamily("")]);
  if (coop) active.push([`Co-op ${coop}`, () => setCoop("")]);
  if (loc) active.push([LOC[loc], () => setLoc("")]);
  if (status) active.push([status === "open" ? "not skipped/rejected" : status, () => setStatus("")]);

  return (
    <>
      <header className="page-head">
        <h1>Matches</h1>
        <span className="sub">{items.length} of {data.items.length} scored postings</span>
        <div className="right"><button className="btn primary" onClick={() => setAdding(true)}><Plus size={16} />Add a job</button></div>
      </header>
      {adding && <AddJobModal toast={toast} onClose={() => setAdding(false)} />}

      <section className="panel">
        <div className="filters">
          <label className="field search-field">Search
            <div className="search">
              <Search size={16} />
              <input type="search" placeholder="title, company, city…" value={q} onChange={(e) => { setQ(e.target.value); setShown(PAGE); }} />
            </div>
          </label>
          <label className="field">Score
            <select value={minScore} onChange={(e) => setMinScore(Number(e.target.value))}>
              {[5, 4, 3, 2, 1].map((n) => <option key={n} value={n}>{n === 1 ? "any" : `${n}+`}</option>)}
            </select>
          </label>
          <label className="field">Field
            <select value={family} onChange={(e) => setFamily(e.target.value)}>
              <option value="">all</option>
              {Object.entries(FAMILY).filter(([k]) => k !== "other").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="field">Co-op
            <select value={coop} onChange={(e) => setCoop(e.target.value)}>
              <option value="">any</option><option value="likely">likely</option><option value="check">check</option><option value="no">no</option>
            </select>
          </label>
          <label className="field">Location
            <select value={loc} onChange={(e) => setLoc(e.target.value)}>
              <option value="">any</option>
              {Object.entries(LOC).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          <label className="field">Status
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="open">not skipped/rejected</option><option value="">all</option>
              {["new", "prepared", "applied", "assessment", "interviewing", "offer", "rejected", "skipped"].map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </label>
        </div>
        <div className="filters-foot">
          <label className="field" style={{ flexDirection: "row", alignItems: "center", gap: 8 }}>Sort by
            <select value={sort} onChange={(e) => setSort(e.target.value)}>
              {Object.entries(SORTS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
          </label>
          {active.length > 0 && (
            <div className="chips">
              <span className="muted small">Active:</span>
              {active.map(([label, clear]) => (
                <span key={label} className="chip removable">{label}<button onClick={clear} aria-label={`Remove ${label}`}><X size={12} /></button></span>
              ))}
            </div>
          )}
          {active.length > 0 && <button className="btn ghost small" style={{ marginLeft: "auto" }} onClick={reset}>Clear filters</button>}
        </div>
      </section>

      <section className="panel">
        {items.length ? (
          <div className="tbox"><table>
            <thead><tr>
              <th style={{ width: 64 }}>Score</th><th>Job</th><th className="hide-phone">Field</th><th className="hide-phone">Location</th>
              <th className="hide-phone">Pay</th><th>Co-op · Housing</th><th className="hide-phone">Status</th><th className="hide-phone" style={{ width: 52 }}>Docs</th>
            </tr></thead>
            <tbody>
              {items.slice(0, shown).map((c) => (
                <tr key={c.key} className="clickable job-row" onClick={() => go(`job/${c.key}`)}>
                  <td><ScoreBox score={c.score} size="sm" /></td>
                  <td style={{ minWidth: 260 }}>
                    <a className="t" href={`#/job/${c.key}`} onClick={(e) => e.stopPropagation()}>{c.title}</a>
                    <div className="c">{c.company}{c.first_seen ? <span className="faint"> · found {when(c.first_seen)}</span> : null}</div>
                    {c.reason && <div className="r">{c.reason}</div>}
                  </td>
                  <td className="hide-phone">{c.role_family && c.role_family !== "other" ? <span className="tag">{FAMILY[c.role_family]}</span> : <span className="faint">—</span>}</td>
                  <td className="hide-phone small" style={{ minWidth: 120 }}>{c.location || <span className="muted">location not listed</span>}</td>
                  <td className="hide-phone num small" style={{ whiteSpace: "nowrap" }}>{pay(c) ?? <span className="muted">not listed</span>}</td>
                  <td><div className="stack-tags">
                    <VerifyBadge v={c.verify} />
                    <CoopBadge coop={c.co_op} />
                    {c.location_class === "remote" ? <span className="tag info">Remote</span> : <HousingBadge c={c} />}
                    {c.needs_housing && <span className="tag">Summer move</span>}
                  </div></td>
                  <td className="hide-phone"><StatusBadge status={c.status} /></td>
                  <td className="hide-phone"><div className="docs">
                    {c.has_resume ? <FileText size={16} aria-label="Resume ready" /> : <span className="faint">—</span>}
                    {c.has_cover_letter && <Mail size={16} aria-label="Cover letter" />}
                  </div></td>
                </tr>
              ))}
            </tbody>
          </table></div>
        ) : <div className="empty">No matches with these filters.</div>}
        {items.length > PAGE && (
          <div className="panel-head" style={{ borderTop: "1px solid var(--border)", borderBottom: 0 }}>
            <span className="muted small">Showing {Math.min(shown, items.length)} of {items.length}</span>
            {shown < items.length && <div className="right"><button className="btn small" onClick={() => setShown(shown + PAGE)}>Show more</button></div>}
          </div>
        )}
      </section>
    </>
  );
}

/** A job found outside the search (Handshake, a careers page, a friend's tip). */
function AddJobModal({ toast, onClose }: { toast: (m: string, bad?: boolean) => void; onClose: () => void }) {
  const [f, setF] = useState({ url: "", company: "", title: "", location: "", description: "", applied: false });
  const [busy, setBusy] = useState(false);
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  return (
    <Modal title="Add a job" onClose={onClose}>
      <p className="muted small">For a job you found yourself. It gets scored like the others (about a minute) and then works
        like any match: resume, cover letter, apply kit and email tracking.</p>
      <label className="field">Link to the job *<input placeholder="https://..." value={f.url} onChange={set("url")} /></label>
      <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
        <label className="field">Company *<input value={f.company} onChange={set("company")} /></label>
        <label className="field">Job title *<input value={f.title} onChange={set("title")} /></label>
      </div>
      <label className="field">Location<input placeholder="Remote, or City, ST" value={f.location} onChange={set("location")} /></label>
      <label className="field">Job description
        <textarea style={{ minHeight: 160 }} placeholder="Paste the full description. Needed for Handshake and other sign-in sites, which the server can't open."
          value={f.description} onChange={set("description")} />
      </label>
      <label style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <input type="checkbox" checked={f.applied} onChange={(e) => setF({ ...f, applied: e.target.checked })} />
        I've already applied (mark it applied so emails get matched to it)
      </label>
      <div className="actions">
        <button className="btn primary" disabled={busy || !f.url || !f.company || !f.title} onClick={async () => {
          setBusy(true);
          try {
            const r = await api.post<{ key: string; existed: boolean; scored: boolean }>("/api/jobs/add", f);
            toast(r.scored ? "Added. Scoring it now…" : "Added. A run is going, so press Score it on the job page afterwards.");
            go(`job/${r.key}`);
          } catch (e) { toast((e as Error).message, true); setBusy(false); }
        }}><Plus size={16} />Add job</button>
        <button className="btn ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  );
}
