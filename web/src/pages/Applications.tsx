import { useMemo, useState } from "react";
import { api } from "../api";
import { Loading, StatusBadge } from "../components/ui";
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
      <div className="page-head">
        <h1>Applications</h1>
        <span className="sub">every job with a resume or a status</span>
      </div>
      <div className="actions" style={{ marginBottom: 14 }}>
        <button className={`btn small ${filter === "" ? "primary" : ""}`} onClick={() => setFilter("")}>All ({data.items.length})</button>
        {data.statuses.filter((s) => s !== "new").map((s) => (
          <button key={s} className={`btn small ${filter === s ? "primary" : ""}`} onClick={() => setFilter(s)}>{s} ({counts[s] ?? 0})</button>
        ))}
      </div>
      <div className="panel" style={{ overflowX: "auto" }}>
        {items.length ? (
          <table>
            <thead><tr><th>Job</th><th>Score</th><th>Status</th><th>Applied</th><th>Last change</th></tr></thead>
            <tbody>
              {items.map((a) => (
                <tr key={a.key} className="clickable" onClick={() => go(`job/${a.key}`)}>
                  <td><strong>{a.title}</strong><div className="muted small">{a.company} · {a.location}</div></td>
                  <td>{a.score ?? "–"}</td>
                  <td onClick={(e) => e.stopPropagation()}>
                    <select value={a.status} aria-label="Status" onChange={async (e) => {
                      try { await api.post(`/api/jobs/${a.key}/status`, { status: e.target.value }); reload(); }
                      catch (err) { toast((err as Error).message, true); }
                    }}>
                      {data.statuses.map((s) => <option key={s} value={s}>{s}</option>)}
                    </select>{" "}
                    <StatusBadge status={a.status} />
                  </td>
                  <td>{a.applied_at ? dateTime(a.applied_at) : <span className="faint">–</span>}</td>
                  <td className="muted small">{a.history.length ? `${a.history[a.history.length - 1].status} · ${dateTime(a.history[a.history.length - 1].ts)}` : dateTime(a.updated)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <div className="empty">Nothing here yet.</div>}
      </div>
    </>
  );
}
