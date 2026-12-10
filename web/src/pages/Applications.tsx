import { useMemo, useState } from "react";
import { api } from "../api";
import { Loading, ScoreBox, StatusBadge } from "../components/ui";
import { dateTime } from "../format";
import { useData } from "../hooks";
import { go } from "../router";
import type { Card, HistoryItem, Status } from "../types";

type AppItem = Card & { history: HistoryItem[] };

export default function Applications({ toast }: { toast: (m: string, bad?: boolean) => void }) {
  const { data, error, reload } = useData<{ items: AppItem[]; statuses: Status[] }>("/api/applications");
  const [filter, setFilter] = useState<string>("");
  const items = useMemo(() => (data?.items ?? []).filter((a) => !filter || a.status === filter), [data, filter]);
  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  const counts: Record<string, number> = {};
  data.items.forEach((a) => (counts[a.status] = (counts[a.status] ?? 0) + 1));
  return (
    <>
      <header className="page-head">
        <h1>Applications</h1>
        <span className="sub">every job with a resume or a status</span>
      </header>
      <div className="chips" role="group" aria-label="Status">
        <button className="chip" aria-pressed={filter === ""} onClick={() => setFilter("")}>All<span className="c">{data.items.length}</span></button>
        {data.statuses.filter((s) => s !== "new").map((s) => (
          <button key={s} className="chip" aria-pressed={filter === s} onClick={() => setFilter(s)}>{s}<span className="c">{counts[s] ?? 0}</span></button>
        ))}
      </div>
      <section className="panel">
        {items.length ? (
          <div className="tbox"><table>
            <thead><tr><th style={{ width: 64 }}>Score</th><th>Job</th><th>Status</th><th className="hide-phone">Applied</th><th className="hide-phone">Last change</th></tr></thead>
            <tbody>
              {items.map((a) => (
                <tr key={a.key} className="clickable" onClick={() => go(`job/${a.key}`)}>
                  <td><ScoreBox score={a.score} size="sm" /></td>
                  <td><div style={{ fontWeight: 600 }}>{a.title}</div><div className="muted small">{a.company} · {a.location}</div></td>
                  <td onClick={(e) => e.stopPropagation()} style={{ whiteSpace: "nowrap" }}>
                    <select value={a.status} aria-label="Status" onChange={async (e) => {
                      try { await api.post(`/api/jobs/${a.key}/status`, { status: e.target.value }); reload(); }
                      catch (err) { toast((err as Error).message, true); }
                    }}>
                      {data.statuses.map((s) => <option key={s} value={s}>{s}</option>)}
                    </select>{" "}
                    <StatusBadge status={a.status} />
                  </td>
                  <td className="hide-phone num small">{a.applied_at ? dateTime(a.applied_at) : <span className="faint">–</span>}</td>
                  <td className="hide-phone muted small">{a.history.length ? `${a.history[a.history.length - 1].status} · ${dateTime(a.history[a.history.length - 1].ts)}` : dateTime(a.updated)}</td>
                </tr>
              ))}
            </tbody>
          </table></div>
        ) : <div className="empty">Nothing here yet.</div>}
      </section>
    </>
  );
}
