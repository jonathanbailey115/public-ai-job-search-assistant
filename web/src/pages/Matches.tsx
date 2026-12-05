import { useMemo, useState } from "react";
import { JobCard, Loading } from "../components/ui";
import { FAMILY } from "../format";
import { useData } from "../hooks";
import type { Card } from "../types";

export default function Matches() {
  const { data, error } = useData<{ items: Card[] }>("/api/matches");
  const [minScore, setMinScore] = useState(3);
  const [family, setFamily] = useState("");
  const [coop, setCoop] = useState("");
  const [loc, setLoc] = useState("");
  const [status, setStatus] = useState("open");
  const [q, setQ] = useState("");

  const items = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data?.items ?? []).filter((c) => {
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
  }, [data, minScore, family, coop, loc, status, q]);

  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  return (
    <>
      <div className="page-head">
        <h1>Matches</h1>
        <span className="sub">{items.length} of {data.items.length} scored postings</span>
      </div>
      <div className="filters">
        <label className="field">Search
          <input type="search" placeholder="title, company, city…" value={q} onChange={(e) => setQ(e.target.value)} />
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
            <option value="">any</option><option value="remote">remote</option><option value="local">commutable (≤60 min)</option>
            <option value="hybrid">hybrid</option><option value="move">summer move</option><option value="housing">housing help offered</option>
          </select>
        </label>
        <label className="field">Status
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="open">not skipped/rejected</option><option value="">all</option>
            {["new", "prepared", "applied", "interviewing", "offer", "rejected", "skipped"].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
      </div>
      {items.length ? (
        <div className="grid cards">{items.map((c) => <JobCard key={c.key} c={c} />)}</div>
      ) : (
        <div className="empty">No matches with these filters.</div>
      )}
    </>
  );
}
