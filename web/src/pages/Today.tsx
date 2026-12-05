import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { JobCard, Loading, CoopBadge, RunStatus } from "../components/ui";
import { dateTime, when } from "../format";
import { useData, useTask } from "../hooks";
import { go } from "../router";
import type { Task, Today as TodayT } from "../types";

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

  return (
    <>
      <div className="page-head">
        <h1>Today</h1>
        <span className="sub">
          Last run {lr ? `${when(lr.finished)} (${lr.trigger ?? "timer"})` : "never"}
        </span>
        <div className="right">
          <RunStatus task={task} active={active} lastRun={lr?.finished} onClick={() => setShowLog((v) => !v)} />
          <button className="btn primary" onClick={runNow} disabled={active}
            title={active ? "A run is in progress" : "Start a full run now"}>▶ Run now</button>
        </div>
      </div>

      {showLog && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <div className="panel-head">
            <h3>{task?.label || "Last dashboard job"}</h3>
            <span className="right muted small">
              {active ? "running…" : task?.exit_code != null ? `finished (exit ${task.exit_code})` : ""}
            </span>
          </div>
          <LogTail active={active} />
        </div>
      )}

      <div className="grid tiles">
        <div className="panel tile">
          <div className="label">Resumes ready</div>
          <div className="value">{data.counts.prepared ?? 0}</div>
          <div className="hint">waiting for your review</div>
        </div>
        <div className="panel tile">
          <div className="label">Applied</div>
          <div className="value">{data.counts.applied ?? 0}</div>
          <div className="hint">{data.counts.interviewing ?? 0} interviewing · {data.counts.offer ?? 0} offers</div>
        </div>
        <div className="panel tile">
          <div className="label">Last run</div>
          <div className="value">{lr?.new ?? 0}<span className="muted small"> new</span></div>
          <div className="hint">
            {lr ? `${(lr.collected ?? 0).toLocaleString()} seen · ${lr.kept ?? 0} passed · ${lr.prepared ?? 0} resumes` : "no runs yet"}
          </div>
        </div>
        <div className="panel tile">
          <div className="label">Claude this month</div>
          <div className="value">${data.spend.month.toFixed(2)}</div>
          <div className={`bar ${spendPct > 90 ? "bad" : spendPct > 70 ? "warn" : ""}`}><span style={{ width: `${spendPct}%` }} /></div>
          <div className="hint">of ${data.spend.cap.toFixed(2)} cap</div>
        </div>
        <div className="panel tile">
          <div className="label">API key</div>
          <div className={`value ${key.level === "expired" ? "error" : ""}`}>
            {!key.has_key ? "—" : key.days_left == null ? "?" : key.level === "expired" ? "Expired" : `${key.days_left}d`}
          </div>
          <div className="hint">
            {!key.has_key ? "no key: keyword scoring only" : key.expires ? `expires ${key.expires}` : "set ANTHROPIC_KEY_EXPIRES"}
          </div>
        </div>
      </div>

      <div className="section-gap panel-head">
        <h2>Ready for review</h2>
        <span className="muted small">tailored resumes waiting for Approve or Skip</span>
        <a className="right small" href="#/matches">All matches →</a>
      </div>
      {data.ready.length ? (
        <div className="grid cards">{data.ready.map((c) => <JobCard key={c.key} c={c} />)}</div>
      ) : (
        <div className="empty">Nothing waiting. New matches scoring 4 or 5 get a resume on the next run.</div>
      )}

      {lr && lr.worth_a_look.length > 0 && (
        <>
          <div className="section-gap panel-head">
            <h2>Worth a look</h2>
            <span className="muted small">scored 3/5 in the last run: no resume yet, open one to make it</span>
          </div>
          <div className="panel">
            <table>
              <tbody>
                {lr.worth_a_look.map((m) => (
                  <tr key={m.url} className="clickable" onClick={() => m.key ? go(`job/${m.key}`) : window.open(m.url, "_blank", "noopener")}>
                    <td style={{ width: "40%" }}><strong>{m.title}</strong><div className="muted small">{m.company} · {m.location}</div></td>
                    <td className="muted small">{m.reason}</td>
                    <td><CoopBadge coop={m.co_op} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      <div className="section-gap two-col">
        <div className="panel">
          <div className="panel-head"><h3>Sources (last run)</h3></div>
          {lr ? (
            <table>
              <thead><tr><th>Source</th><th>Postings</th><th>Boards</th><th>Failed</th></tr></thead>
              <tbody>
                {Object.entries(lr.sources).map(([name, s]) => (
                  <tr key={name}>
                    <td>{name}</td>
                    <td>{s.postings.toLocaleString()}</td>
                    <td>{s.boards}</td>
                    <td className={s.failed ? "error" : "muted"}>{s.failed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p className="muted">No runs yet.</p>}
          {lr && lr.failed_boards.length > 0 && (
            <p className="muted small" style={{ marginTop: 10 }}>Failed boards: {lr.failed_boards.join(", ")}</p>
          )}
          {lr && lr.errors.length > 0 && (
            <ul className="notes" style={{ marginTop: 10 }}>{lr.errors.map((e) => <li key={e} className="error">{e}</li>)}</ul>
          )}
        </div>
        <div className="panel">
          <div className="panel-head"><h3>Recent runs</h3></div>
          {data.recent_runs.length ? (
            <table>
              <thead><tr><th>Started</th><th>By</th><th>New</th><th>Resumes</th><th></th></tr></thead>
              <tbody>
                {data.recent_runs.map((r) => (
                  <tr key={r.started}>
                    <td>{dateTime(r.started)}</td>
                    <td className="muted">{r.trigger ?? "cli"}</td>
                    <td>{r.new ?? "–"}</td>
                    <td>{r.prepared ?? "–"}</td>
                    <td><span className={`badge ${{ ok: "good", failed: "bad", running: "info", stopped: "warn" }[r.state]}`}>{r.state}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <p className="muted">No runs yet. Press Run now, or wait for the timer (8:15 and 20:15).</p>}
        </div>
      </div>
    </>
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
