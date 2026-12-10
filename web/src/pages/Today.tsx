import { useCallback, useEffect, useState } from "react";
import { ArrowRight, Play } from "lucide-react";
import { api } from "../api";
import { CoopBadge, DocBadges, HousingBadge, Loading, RunStatus, ScoreBox, StatusBadge } from "../components/ui";
import { FAMILY, dateTime, place, when } from "../format";
import { useData, useTask } from "../hooks";
import { go } from "../router";
import type { Card, Task, Today as TodayT } from "../types";

/** "workday: 26 site(s) skipped after rate limiting (HTTP 429)" -> a short severity label. */
function issueKind(text: string): [string, string] {
  const t = text.toLowerCase();
  if (t.includes("429") || t.includes("rate")) return ["warn", "Rate limited"];
  if (t.includes("timeout") || t.includes("timed out")) return ["warn", "Timeout"];
  if (t.includes("0 jobs parsed") || t.includes("no results")) return ["warn", "No results"];
  if (t.includes("apply kit") || t.includes("email")) return ["bad", "Error"];
  return ["bad", "Error"];
}

export default function Today({ toast }: { toast: (m: string, bad?: boolean) => void }) {
  const { data, error, reload } = useData<TodayT>("/api/today");
  const onFinish = useCallback(() => {
    reload();
    toast("Run finished. The page has been refreshed.");
  }, [reload, toast]);
  const { task, setTask, active } = useTask(data?.task, onFinish);
  const [showLog, setShowLog] = useState(false);

  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  const lr = data.last_run;
  const spendPct = data.spend.cap ? Math.min(100, (data.spend.month / data.spend.cap) * 100) : 0;
  const key = data.key;

  async function runNow() {
    try {
      const r = await api.post<{ task: Task }>("/api/run");
      setTask({ ...r.task, running: true });
      setShowLog(true);
      toast("Run started. This usually takes a few minutes.");
    } catch (e) {
      toast((e as Error).message, true);
    }
  }

  // group repeated issues ("Timeout ×2") and put failed boards first
  const issues: { kind: [string, string]; text: string; n: number }[] = [];
  for (const b of lr?.failed_boards ?? []) issues.push({ kind: ["bad", "Failed board"], text: b, n: 1 });
  for (const e of lr?.errors ?? []) {
    const kind = issueKind(e);
    const same = issues.find((i) => i.kind[1] === kind[1] && i.text.split(":")[0] === e.split(":")[0] && kind[1] === "Timeout");
    if (same) same.n += 1; else issues.push({ kind, text: e, n: 1 });
  }
  const failedBoards = Object.values(lr?.sources ?? {}).reduce((n, s) => n + (s.failed || 0), 0);

  return (
    <>
      <header className="page-head">
        <h1>Today</h1>
        <span className="sub">Last run {lr ? `${when(lr.finished)} (${lr.trigger ?? "timer"})` : "never"}</span>
        <div className="right">
          <RunStatus task={task} active={active} lastRun={lr?.finished} onClick={() => setShowLog((v) => !v)} />
          <button className="btn primary" onClick={runNow} disabled={active}
            title={active ? "A run is in progress" : "Start a full run now"}><Play size={16} />Run now</button>
        </div>
      </header>

      {showLog && (
        <section className="panel">
          <div className="panel-head">
            <h2>{task?.label || "Last dashboard job"}</h2>
            <span className="hint">{active ? "running…" : task?.exit_code != null ? `finished (exit ${task.exit_code})` : ""}</span>
          </div>
          <LogTail active={active} />
        </section>
      )}

      <section className="panel" aria-label="Summary">
        <div className="stats">
          <div className="stat lead">
            <span className="overline">Resumes ready</span>
            <span className="v" style={{ color: "#fff" }}>{data.counts.prepared ?? 0}</span>
            <span className="d">waiting for your review</span>
          </div>
          <div className="stat">
            <span className="overline">Applied</span>
            <span className="v">{(data.counts.applied ?? 0) + (data.counts.assessment ?? 0) + (data.counts.interviewing ?? 0) + (data.counts.offer ?? 0)}</span>
            <span className="d">{data.counts.interviewing ?? 0} interviewing · {data.counts.offer ?? 0} offers</span>
          </div>
          <div className="stat">
            <span className="overline">Last run</span>
            <span className="v">{lr?.new ?? 0}<small>new</small></span>
            <span className="d">{lr ? `${(lr.collected ?? 0).toLocaleString()} seen · ${lr.kept ?? 0} passed · ${lr.prepared ?? 0} resumes` : "no runs yet"}</span>
          </div>
          <div className="stat">
            <span className="overline">Claude this month</span>
            <span className="v">${data.spend.month.toFixed(2)}</span>
            <div className={`meter ${spendPct > 90 ? "bad" : spendPct > 70 ? "warn" : ""}`} role="meter"
              aria-valuemin={0} aria-valuemax={data.spend.cap} aria-valuenow={data.spend.month} aria-label="Claude spend this month">
              <span style={{ width: `${Math.max(spendPct, 1)}%` }} />
            </div>
            <span className="d">of ${data.spend.cap.toFixed(2)} cap</span>
          </div>
          <div className="stat">
            <span className="overline">API key</span>
            <span className="v" style={key.level === "expired" ? { color: "var(--bad)" } : key.level === "warn" ? { color: "var(--warn)" } : undefined}>
              {!key.has_key ? "—" : key.days_left == null ? "?" : key.level === "expired" ? "Expired" : `${key.days_left}d`}
            </span>
            <span className="d">{!key.has_key ? "no key: keyword scoring only" : key.expires ? `expires ${key.expires}` : "set ANTHROPIC_KEY_EXPIRES"}</span>
          </div>
        </div>
      </section>

      <section className="panel hero">
        <div className="panel-head">
          <h2>Ready for review</h2>
          <span className="badge info">{data.ready.length}</span>
          <span className="hint">tailored resumes waiting for Approve or Skip</span>
          <div className="right"><a href="#/matches" className="small" style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>All matches<ArrowRight size={14} /></a></div>
        </div>
        {data.ready.length
          ? data.ready.map((c) => <ReviewRow key={c.key} c={c} />)
          : <div className="empty">Nothing waiting. New matches scoring 4 or 5 get a resume on the next run.</div>}
      </section>

      {lr && lr.worth_a_look.length > 0 && (
        <section className="panel">
          <div className="panel-head">
            <h2>Worth a look</h2>
            <span className="badge">{lr.worth_a_look.length}</span>
            <span className="hint">scored 3/5 in the last run: no resume yet, open one to make it</span>
          </div>
          <div className="tbox"><table>
            <tbody>
              {lr.worth_a_look.map((m) => (
                <tr key={m.url} className="clickable" onClick={() => m.key ? go(`job/${m.key}`) : window.open(m.url, "_blank", "noopener")}>
                  <td style={{ width: 52 }}><ScoreBox score={m.score} size="sm" /></td>
                  <td style={{ width: "36%" }}><div style={{ fontWeight: 600 }}>{m.title}</div><div className="muted small">{m.company} · {m.location}</div></td>
                  <td className="muted small">{m.reason}</td>
                  <td><CoopBadge coop={m.co_op} /></td>
                </tr>
              ))}
            </tbody>
          </table></div>
        </section>
      )}

      <div className="cols">
        <section className="panel">
          <div className="panel-head">
            <h2>Sources (last run)</h2>
            {failedBoards > 0 && <div className="right"><span className="badge bad">{failedBoards} failed board{failedBoards === 1 ? "" : "s"}</span></div>}
          </div>
          {lr ? (
            <div className="tbox"><table>
              <thead><tr><th style={{ width: "40%" }}>Source</th><th className="r">Postings</th><th className="r">Boards</th><th className="r">Failed</th></tr></thead>
              <tbody>
                {Object.entries(lr.sources).map(([name, s]) => (
                  <tr key={name}>
                    <td style={{ fontWeight: 500 }}>{name}</td>
                    <td className={`r num ${s.postings ? "" : "faint"}`}>{s.postings.toLocaleString()}</td>
                    <td className="r num">{s.boards}</td>
                    <td className="r">{s.failed ? <span className="badge bad">{s.failed} failed</span> : <span className="faint num">0</span>}</td>
                  </tr>
                ))}
              </tbody>
            </table></div>
          ) : <div className="empty">No runs yet.</div>}
        </section>
        <div className="stack">
          <section className="panel">
            <div className="panel-head"><h2>Recent runs</h2></div>
            {data.recent_runs.length ? (
              <div className="tbox"><table>
                <thead><tr><th>Started</th><th>By</th><th className="r">New</th><th className="r">Resumes</th><th className="r">Status</th></tr></thead>
                <tbody>
                  {data.recent_runs.map((r) => (
                    <tr key={r.started}>
                      <td className="num small">{dateTime(r.started)}</td>
                      <td className="muted">{r.trigger ?? "cli"}</td>
                      <td className="r num">{r.new ?? "–"}</td>
                      <td className="r num">{r.prepared ?? "–"}</td>
                      <td className="r"><span className={`badge ${{ ok: "good", failed: "bad", running: "info", stopped: "warn" }[r.state]}`}>{r.state}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table></div>
            ) : <div className="empty">No runs yet. Press Run now, or wait for the timer (6:00 and 20:15).</div>}
          </section>
          {issues.length > 0 && (
            <section className="panel">
              <div className="panel-head">
                <h2>Last run issues</h2><span className="badge warn">{issues.length}</span>
                <span className="hint">failed boards and skipped sites; most retry next run</span>
              </div>
              {issues.map((i, n) => (
                <div key={n} className="row-item" style={{ padding: "12px 16px", gap: 12, flexWrap: "nowrap" }}>
                  <span className={`badge ${i.kind[0]}`}>{i.kind[1]}{i.n > 1 ? ` ×${i.n}` : ""}</span>
                  <span className="mono small" style={{ wordBreak: "break-word" }}>{i.text}</span>
                </div>
              ))}
            </section>
          )}
        </div>
      </div>
    </>
  );
}

function ReviewRow({ c }: { c: Card }) {
  return (
    <div className="row-item">
      <ScoreBox score={c.score} />
      <div style={{ flex: "1 1 420px", minWidth: 0, display: "flex", flexDirection: "column", gap: 6 }}>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <a href={`#/job/${c.key}`} style={{ color: "var(--text)", fontWeight: 600, fontSize: 15 }}>{c.title}</a>
          <StatusBadge status={c.status} />
        </div>
        <div className="muted small">{c.company} · {c.location || "location not listed"}</div>
        {c.reason && <p className="small" style={{ lineHeight: "19px" }}>{c.reason}</p>}
        <div className="tags">
          <CoopBadge coop={c.co_op} />
          <span className="tag">{place(c)}</span>
          <HousingBadge c={c} />
          {c.role_family && c.role_family !== "other" && <span className="tag">{FAMILY[c.role_family] ?? c.role_family}</span>}
        </div>
      </div>
      <div className="row-actions" style={{ display: "flex", flexDirection: "column", gap: 8, alignItems: "flex-end" }}>
        <div className="tags"><DocBadges c={c} /></div>
        <a className="btn primary small" href={`#/job/${c.key}`}>Review<ArrowRight size={14} /></a>
      </div>
    </div>
  );
}

function LogTail({ active }: { active: boolean }) {
  const { data, reload } = useData<Task>("/api/run");
  // refresh the log every 2 s while a job runs, and once more when it stops
  useEffect(() => {
    reload();
    if (!active) return;
    const t = setInterval(reload, 2000);
    return () => clearInterval(t);
  }, [active, reload]);
  return <pre className="log">{data?.log || "No output yet."}</pre>;
}
