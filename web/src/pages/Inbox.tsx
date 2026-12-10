import { useMemo, useState } from "react";
import { Check, ExternalLink, Mail, RotateCw, TriangleAlert, X } from "lucide-react";
import { api } from "../api";
import { CopyButton, Loading } from "../components/ui";
import { dateTime, when } from "../format";
import { useData } from "../hooks";

interface Email {
  id: number;
  received_at: string | null;
  from_name: string | null;
  from_domain: string | null;
  subject: string | null;
  snippet: string | null;
  label: string;
  confidence: number | null;
  evidence: string | null;
  deadline: string | null;
  action_needed: string | null;
  posting_key: string | null;
  company: string | null;
  title: string | null;
  applied_status: string | null;
  reviewed: boolean;
}

interface FollowUp { key: string; company: string; title: string; subject: string; text: string; created: string }

interface InboxData {
  configured: boolean;
  last_checked: string | null;
  last_error: string | null;
  unsure: Email[];
  recent: Email[];
  follow_ups: FollowUp[];
  applications: { key: string; label: string }[];
  next_follow_up: { key: string; company: string; title: string; due: string } | null;
}

const LABEL: Record<string, [string, string]> = {
  confirmation: ["info", "Received"],
  rejection: ["bad", "Rejection"],
  interview: ["good", "Interview"],
  assessment: ["purple", "Assessment"],
  offer: ["good", "Offer"],
  recruiter_outreach: ["purple", "Recruiter"],
  job_alert: ["", "Job alert"],
  other: ["", "Other"],
};

type Toast = (m: string, bad?: boolean) => void;

export default function Inbox({ toast, onChange }: { toast: Toast; onChange?: () => void }) {
  const { data, error, reload } = useData<InboxData>("/api/inbox");
  const [type, setType] = useState("");
  const done = () => { reload(); onChange?.(); };
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    (data?.recent ?? []).forEach((e) => (c[e.label] = (c[e.label] ?? 0) + 1));
    return c;
  }, [data]);
  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  const rows = data.recent.filter((e) => !type || e.label === type);
  const unsureIds = new Set(data.unsure.map((e) => e.id));

  return (
    <>
      <header className="page-head">
        <h1>Inbox</h1>
        <span className="sub">
          {data.configured
            ? `job emails from your Gmail · checked ${data.last_checked ? when(data.last_checked) : "not yet"}`
            : "email reading is off"}
        </span>
        {data.configured && (
          <div className="right">
            <button className="btn" onClick={async () => {
              try { await api.post("/api/inbox/check"); toast("Checking email…"); setTimeout(done, 8000); }
              catch (e) { toast((e as Error).message, true); }
            }}><RotateCw size={16} />Check now</button>
          </div>
        )}
      </header>

      {!data.configured && (
        <section className="panel">
          <div className="panel-head"><h2>Turn on email tracking</h2></div>
          <div className="panel-body muted">
            The server reads your job-search Gmail (read-only) to spot confirmations, interviews,
            assessments, offers and rejections, and updates your applications. To turn it on, make a Gmail
            <strong> app password</strong> and add it to <code>.env</code> on the server as
            <code> GMAIL_IMAP_USER</code> and <code>GMAIL_IMAP_APP_PASSWORD</code>. See docs/APPLYING.md.
          </div>
        </section>
      )}
      {data.last_error && <div className="callout bad"><TriangleAlert size={16} /><span>Last check failed: {data.last_error}</span></div>}

      <div className="inbox-grid">
        <section className={`panel ${data.unsure.length ? "attn" : ""}`}>
          <div className="panel-head">
            {data.unsure.length > 0 && <TriangleAlert size={16} color="var(--warn)" />}
            <h2>Check these ({data.unsure.length})</h2>
            <span className="hint">Emails it wasn't sure about. Nothing changes until you confirm.</span>
          </div>
          {data.unsure.length === 0 ? <div className="empty">All caught up.</div> : data.unsure.map((e) => (
            <UnsureRow key={e.id} e={e} apps={data.applications} toast={toast} onDone={done} />
          ))}
        </section>

        <section className="panel">
          <div className="panel-head"><h2>Follow-ups to send ({data.follow_ups.length})</h2></div>
          <div className="panel-body muted small" style={{ paddingBottom: 0 }}>
            No reply after a while. These are drafts: copy one into Gmail and send it yourself if you want.
          </div>
          {data.follow_ups.length === 0 ? (
            <div className="empty" style={{ display: "flex", flexDirection: "column", gap: 6, alignItems: "center" }}>
              <Mail size={18} />
              <span style={{ color: "var(--text)" }}>None right now.</span>
              {data.next_follow_up && (
                <span className="faint small">Next due: {data.next_follow_up.title} · {data.next_follow_up.company} on{" "}
                  {new Date(data.next_follow_up.due).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</span>
              )}
            </div>
          ) : data.follow_ups.map((f) => (
            <div key={f.key} className="followup">
              <div><strong>{f.company}</strong> · {f.title}</div>
              <div className="muted small">Subject: {f.subject}</div>
              <div className="letter small">{f.text}</div>
              <div className="actions">
                <CopyButton text={f.text} />
                <a className="btn small" href={`mailto:?subject=${encodeURIComponent(f.subject)}&body=${encodeURIComponent(f.text)}`}
                  onClick={() => api.post(`/api/follow-ups/${f.key}/copied`).catch(() => {})}><ExternalLink size={14} />Open in email</a>
                <button className="btn small ghost" onClick={async () => {
                  await api.post(`/api/follow-ups/${f.key}/dismiss`); reload();
                }}>Dismiss</button>
                <a className="btn small ghost" href={`#/job/${f.key}`}>Job</a>
              </div>
            </div>
          ))}
        </section>
      </div>

      <section className="panel">
        <div className="panel-head">
          <h2>Recent job emails</h2>
          <div className="right chips" role="group" aria-label="Email type">
            <button className="chip" aria-pressed={type === ""} onClick={() => setType("")}>All<span className="c">{data.recent.length}</span></button>
            {Object.entries(LABEL).filter(([k]) => counts[k]).map(([k, [, l]]) => (
              <button key={k} className="chip" aria-pressed={type === k} onClick={() => setType(k)}>{l}<span className="c">{counts[k]}</span></button>
            ))}
          </div>
        </div>
        {rows.length === 0 ? <div className="empty">None yet.</div> : (
          <div className="tbox"><table>
            <thead><tr><th>Date</th><th>Type</th><th>Subject</th><th className="hide-phone">From</th><th className="hide-phone">Job</th></tr></thead>
            <tbody>
              {rows.map((e) => {
                const [tone, lbl] = LABEL[e.label] ?? ["", e.label];
                return (
                  <tr key={e.id} className={e.label === "job_alert" ? "row-dim" : ""}>
                    <td className="num small faint" style={{ whiteSpace: "nowrap" }}>{dateTime(e.received_at)}</td>
                    <td><span className={`badge ${tone}`}>{lbl}</span></td>
                    <td><span className="subj">{e.subject}</span>{e.applied_status && <span className="muted small"> → {e.applied_status}</span>}</td>
                    <td className="hide-phone small muted">{e.from_name || "—"}</td>
                    <td className="hide-phone small">
                      {e.posting_key ? <a href={`#/job/${e.posting_key}`}>{e.company} · {e.title}</a>
                        : unsureIds.has(e.id) ? <span className="badge warn">Check above</span> : <span className="faint">—</span>}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table></div>
        )}
      </section>
    </>
  );
}

function UnsureRow({ e, apps, toast, onDone }: { e: Email; apps: { key: string; label: string }[]; toast: Toast; onDone: () => void }) {
  const [label, setLabel] = useState(e.label);
  const [key, setKey] = useState(e.posting_key ?? "");
  const [tone, lbl] = LABEL[e.label] ?? ["", e.label];
  const act = async (action: string) => {
    try {
      await api.post(`/api/inbox/${e.id}/resolve`, { action, label, posting_key: key || null });
      onDone();
    } catch (err) { toast((err as Error).message, true); }
  };
  return (
    <div className="unsure">
      <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 4 }}>
        <div className="subj">{e.subject}</div>
        <div className="muted small">{e.from_name || "no sender name"} · <span className="num">{dateTime(e.received_at)}</span></div>
        <div className="small" style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
          <span className="muted">Best guess:</span>
          <span className={`badge ${tone}`}>{lbl}{e.confidence != null ? ` ${Math.round(e.confidence * 100)}%` : ""}</span>
          {e.posting_key ? <a href={`#/job/${e.posting_key}`}>{e.company} · {e.title}</a> : <span className="muted">not linked to an application</span>}
        </div>
        {e.evidence && <div className="small faint">“{e.evidence}”</div>}
        {e.deadline && <div className="small warn-text">Deadline: {e.deadline}</div>}
      </div>
      <div className="actions" style={{ alignSelf: "start" }}>
        <button className="btn small primary" onClick={() => act("confirm")}><Check size={14} />Confirm</button>
        <button className="btn small" onClick={() => act("dismiss")}><X size={14} />Dismiss</button>
      </div>
      <div className="controls">
        <select value={label} onChange={(x) => setLabel(x.target.value)} aria-label="Kind of email">
          {Object.entries(LABEL).filter(([k]) => k !== "other").map(([k, [, l]]) => <option key={k} value={k}>{l}</option>)}
        </select>
        <select value={key} onChange={(x) => setKey(x.target.value)} aria-label="Application" style={{ maxWidth: 280 }}>
          <option value="">— not linked —</option>
          {apps.map((a) => <option key={a.key} value={a.key}>{a.label}</option>)}
        </select>
        <button className="btn small ghost" onClick={() => act("not_job")}>Not job-related</button>
      </div>
    </div>
  );
}
