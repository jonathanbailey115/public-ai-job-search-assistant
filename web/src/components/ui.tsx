import { useEffect, useState, type ReactNode } from "react";
import type { Card, Status, Task } from "../types";
import { FAMILY, pay, place, when } from "../format";
import { go } from "../router";

export function ScoreBox({ score }: { score: number | null }) {
  return (
    <div className={`score s${score ?? 0}`} title="Match score (1-5)">
      <span>{score ?? "–"}<small>/5</small></span>
    </div>
  );
}

export function StatusBadge({ status }: { status: Status | string }) {
  return <span className={`badge status-${status}`}>{status}</span>;
}

export function CoopBadge({ coop }: { coop: string | null }) {
  if (!coop) return null;
  const cls = coop === "likely" ? "good" : coop === "check" ? "warn" : "";
  const label = coop === "likely" ? "Co-op likely" : coop === "check" ? "Co-op: check" : "Not co-op";
  return <span className={`badge ${cls}`} title="Internship-for-credit check (rules in profile.yaml co_op block)">{label}</span>;
}

export function JobMeta({ c }: { c: Card }) {
  const p = pay(c);
  return (
    <div className="meta">
      <CoopBadge coop={c.co_op} />
      <span className={`badge ${c.location_class === "remote" ? "info" : ""}`}>{place(c)}</span>
      {c.needs_housing && (
        <span className={`badge ${c.housing_support === "offered" ? "good" : "warn"}`}>
          {c.housing_support === "offered" ? "Housing help" : "No housing mentioned"}
        </span>
      )}
      {p && <span className={`badge ${c.pay_note === "below preferred" ? "warn" : ""}`}>{p}</span>}
      {c.role_family && c.role_family !== "other" && (
        <span className="badge purple">{FAMILY[c.role_family] ?? c.role_family}</span>
      )}
    </div>
  );
}

export function JobCard({ c }: { c: Card }) {
  return (
    <button className="job-card" onClick={() => go(`job/${c.key}`)}>
      <div className="top">
        <ScoreBox score={c.score} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className="title">{c.title}</div>
          <div className="company">{c.company} · {c.location || "location not listed"}</div>
        </div>
        <StatusBadge status={c.status} />
      </div>
      {c.reason && <div className="reason">{c.reason}</div>}
      <JobMeta c={c} />
      <div className="meta">
        {c.has_resume && <span className="badge info">Resume ready</span>}
        {c.has_cover_letter && <span className="badge info">Cover letter</span>}
      </div>
    </button>
  );
}

export function Toast({ msg, bad, onDone }: { msg: string; bad?: boolean; onDone: () => void }) {
  useEffect(() => {
    const t = setTimeout(onDone, 4500);
    return () => clearTimeout(t);
  }, [msg, onDone]);
  return <div className={`toast ${bad ? "bad" : ""}`} role="status">{msg}</div>;
}

export function Modal({ title, children, onClose }: { title: string; children: ReactNode; onClose: () => void }) {
  useEffect(() => {
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose]);
  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal" role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <h2>{title}</h2>
        {children}
      </div>
    </div>
  );
}

export function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="btn small ghost copy"
      title="Copy"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
        } catch {
          // http (not https) pages may block the clipboard API; fall back to a prompt
          window.prompt("Copy:", text);
        }
        setDone(true);
        setTimeout(() => setDone(false), 1200);
      }}
    >
      {done ? "Copied" : "Copy"}
    </button>
  );
}

export function Loading() {
  return <div className="muted">Loading…</div>;
}

/** "Running · 12 min" while a run (or a resume / cover-letter job) is going, otherwise
 * "Idle · last run 3 h ago". Used on Today and on the job Review page. */
export function RunStatus({ task, active, lastRun, onClick }: {
  task: Task | null; active: boolean; lastRun?: string | null; onClick?: () => void;
}) {
  const [, tick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => tick((n) => n + 1), 30000);
    return () => clearInterval(t);
  }, [active]);
  const since = task?.busy_started ?? task?.started ?? null;
  const mins = since ? Math.max(0, Math.floor((Date.now() / 1000 - since) / 60)) : null;
  const what = task?.busy && task.busy !== "run" ? task.busy : null;
  const finished = lastRun ?? task?.last_run_finished ?? null;
  const text = active
    ? `Running${mins != null ? ` · ${mins < 1 ? "just started" : `${mins} min`}` : ""}`
    : `Idle${finished ? ` · last run ${when(finished)}` : ""}`;
  const title = active ? (what ? `${what} in progress` : "A run is in progress") : "No run in progress";
  const body = <><span className={`dot ${active ? "on" : ""}`} /> <span>{text}</span></>;
  return onClick
    ? <button className="btn run-status" onClick={onClick} title={title}>{body}</button>
    : <span className="run-status" title={title}>{body}</span>;
}

/** Page-1 image of a PDF; if the image can't be made, show the PDF itself or a clear note. */
export function PdfPreview({ pdf, png, label }: { pdf: string; png: string; label: string }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [png]);
  if (!failed) {
    return (
      <div className="preview">
        <img src={png} alt={label} onError={() => setFailed(true)} />
      </div>
    );
  }
  return (
    <div className="preview">
      <object data={pdf} type="application/pdf" className="pdf-embed" aria-label={label}>
        <div className="empty">
          Preview unavailable here. <a href={pdf} target="_blank" rel="noopener">Open the PDF ↗</a>
        </div>
      </object>
    </div>
  );
}
