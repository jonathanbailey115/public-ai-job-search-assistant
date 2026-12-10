import { useEffect, useState, type ReactNode } from "react";
import { Check, CircleAlert, CircleCheck, Copy, FileText, Mail, X } from "lucide-react";
import type { Card, Status, Task, Verify } from "../types";
import { FAMILY, pay, place, when } from "../format";

export function ScoreBox({ score, size }: { score: number | null; size?: "sm" | "lg" }) {
  const tone = (score ?? 0) >= 5 ? "top" : (score ?? 0) >= 4 ? "hi" : "";
  return (
    <div className={`score ${tone} ${size ?? ""}`} title="Match score (1-5)">
      {score ?? "–"}{size !== "sm" && <small>/5</small>}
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

const VERIFY = {
  real: ["good", "Looks real"],
  check: ["warn", "Check it"],
  fake: ["bad", "Likely fake"],
} as const;

export function VerifyBadge({ v }: { v?: Verify | null }) {
  if (!v) return null;
  const [cls, label] = VERIFY[v.level];
  const tip = v.reasons.length ? v.reasons.join("; ") : v.good.join("; ");
  return <span className={`badge ${cls}`} title={tip}>{label}</span>;
}

export function HousingBadge({ c }: { c: Card }) {
  if (!c.needs_housing) return null;
  return c.housing_support === "offered"
    ? <span className="badge good">Housing help</span>
    : <span className="badge warn">No housing mentioned</span>;
}

/** Co-op, place, housing, pay and field tags for a job. */
export function JobMeta({ c, field = true, payTag = true }: { c: Card; field?: boolean; payTag?: boolean }) {
  const p = pay(c);
  return (
    <div className="tags">
      <CoopBadge coop={c.co_op} />
      <span className={`tag ${c.location_class === "remote" ? "info" : ""}`}>{place(c)}</span>
      <HousingBadge c={c} />
      {payTag && p && <span className={`tag mono ${c.pay_note === "below preferred" ? "warn" : ""}`}>{p}</span>}
      {field && c.role_family && c.role_family !== "other" && <span className="tag">{FAMILY[c.role_family] ?? c.role_family}</span>}
    </div>
  );
}

export function DocBadges({ c }: { c: Pick<Card, "has_resume" | "has_cover_letter"> }) {
  return (
    <>
      {c.has_resume && <span className="badge info"><FileText size={12} />Resume ready</span>}
      {c.has_cover_letter && <span className="badge info"><Mail size={12} />Cover letter</span>}
    </>
  );
}

export function Toast({ msg, bad, onDone }: { msg: string; bad?: boolean; onDone: () => void }) {
  useEffect(() => {
    const t = setTimeout(onDone, 4500);
    return () => clearTimeout(t);
  }, [msg, onDone]);
  return (
    <div className={`toast ${bad ? "bad" : ""}`} role="status">
      {bad ? <CircleAlert size={16} color="var(--bad)" /> : <CircleCheck size={16} color="var(--accent)" />}
      <span>{msg}</span>
    </div>
  );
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
        <div className="modal-head">
          <h2>{title}</h2>
          <button className="btn ghost small icon" style={{ marginLeft: "auto" }} onClick={onClose} aria-label="Close"><X size={16} /></button>
        </div>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}

/** Copy to the clipboard. The dashboard is plain http, where browsers block the modern
 * clipboard API, so use the older selection-based copy there. */
export async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return true; } catch { /* fall through */ }
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.top = "-1000px";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  document.body.removeChild(ta);
  if (!ok) window.prompt("Copy:", text);
  return ok;
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button className={`btn small ghost ${done ? "copy-done" : ""}`} title="Copy to clipboard"
      onClick={async () => {
        if (!(await copyText(text))) return;  // fell back to the prompt: nothing to confirm
        setDone(true);
        setTimeout(() => setDone(false), 1200);
      }}>
      {done ? <Check size={14} /> : <Copy size={14} />}{done ? "Copied" : label}
    </button>
  );
}

export function Loading() {
  return <div className="muted">Loading…</div>;
}

/** "Running · 12 min" while a run (or a resume / cover-letter job) is going, otherwise
 * "Idle · last run 3 h ago". Used on Today and on the job page. */
export function RunStatus({ task, active, lastRun, onClick, small }: {
  task: Task | null; active: boolean; lastRun?: string | null; onClick?: () => void; small?: boolean;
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
  const cls = `runpill ${active ? "running" : ""} ${small ? "sm" : ""}`;
  const body = <><span className="dot" /><span>{text}</span></>;
  return onClick
    ? <button className={cls} onClick={onClick} title={`${title}. Click to show the log.`}>{body}</button>
    : <span className={cls} role="status" title={title}>{body}</span>;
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
