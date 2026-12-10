import { useCallback, useEffect, useState, type ReactNode } from "react";
import {
  Check, CircleCheck, ClipboardList, Copy, Download, ExternalLink, Lock, MessageSquareText, Monitor,
  PenLine, RotateCw, TriangleAlert, Zap,
} from "lucide-react";
import { api } from "../api";
import { CopyButton, Loading, Modal, copyText } from "../components/ui";
import { dateTime } from "../format";
import { useData } from "../hooks";
import type { Task } from "../types";
import AskPanel, { type Ask } from "./AskPanel";

export interface KitField {
  id: string;
  label: string;
  description: string;
  type: string;
  required: boolean;
  options: string[];
  section: string;
  kind: "profile" | "settings" | "file" | "eeo" | "custom" | "manual";
  value: string | null;
  status: "ok" | "approved" | "needs_review" | "needs_you" | "blocked";
  note: string;
  flags: string[];
}

interface Attempt {
  id: number;
  mode: string;
  started: string;
  finished: string | null;
  outcome: string | null;
  abort_reason: string | null;
  filled: string[];
  unfilled: string[];
  screenshots: string[];
  approved_at: string | null;
  device: string | null;
}

interface KitView {
  key: string;
  company: string;
  title: string;
  posting_url: string;
  status: string;
  files: { resume: boolean; cover_letter: boolean };
  autosubmit_enabled: boolean;
  modes?: string[];
  attempts: Attempt[];
  kit: null | {
    ats: string;
    form_url: string;
    status: "ready" | "needs_review" | "blocked";
    blocked_reason: string | null;
    form_read: boolean;
    form_error: string | null;
    captcha: boolean | null;
    warnings: string[];
    fields: KitField[];
    updated: string;
  };
}

const KIT_STATUS: Record<string, [string, string]> = {
  ready: ["good", "Ready"],
  needs_review: ["warn", "Needs your review"],
  blocked: ["bad", "Blocked"],
};
const FIELD_STATUS: Record<string, [string, string]> = {
  ok: ["good", "ready"],
  approved: ["good", "approved"],
  needs_review: ["warn", "review"],
  needs_you: ["info", "your answer"],
  blocked: ["bad", "blocked"],
};
const ATS_NAME: Record<string, string> = {
  greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", workday: "Workday", icims: "iCIMS",
  linkedin: "LinkedIn", indeed: "Indeed", handshake: "Handshake", other: "company site",
  smartrecruiters: "SmartRecruiters",
};
const FILLABLE = ["greenhouse", "lever", "ashby"];
const isDone = (f: KitField) => f.status === "ok" || f.status === "approved";

type Toast = (m: string, bad?: boolean) => void;
type Filter = "all" | "todo" | "ready";

export default function ApplyTab({ jobKey, toast, startTask, active, onChange }: {
  jobKey: string; toast: Toast; startTask: (t: Task) => void; active: boolean; onChange?: () => void;
}) {
  const { data, error, reload } = useData<KitView>(`/api/apply/${jobKey}`, [jobKey]);
  const asks = useData<{ items: Ask[] }>(`/api/jobs/${jobKey}/asks`, [jobKey]);
  const [shots, setShots] = useState<Attempt | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  useEffect(() => { if (!active) reload(); }, [active, reload]);
  const saved = useCallback(() => { reload(); onChange?.(); }, [reload, onChange]);

  const start = useCallback(async (path: string, label: string, body?: unknown) => {
    try {
      const r = await api.post<{ task: Task }>(path, body);
      startTask({ ...r.task, running: true });
      toast(`${label} started.`);
    } catch (e) { toast((e as Error).message, true); }
  }, [startTask, toast]);

  const askItems = asks.data?.items ?? null;
  const askPanel = <AskPanel jobKey={jobKey} asks={askItems} toast={toast} onChange={asks.reload} />;
  // approved asks, newest first, one per question (a reused answer is stored as a new approved ask)
  const yours: Ask[] = [];
  const seen = new Set<string>();
  for (const a of askItems ?? []) {
    const k = a.question.trim().toLowerCase().replace(/\s+/g, " ");
    if (a.status !== "approved" || !a.answer || seen.has(k)) continue;
    seen.add(k);
    yours.push(a);
  }

  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  const kit = data.kit;

  if (!kit) {
    return (
      <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
        {askPanel}
        {yours.length > 0 && <YourAnswers items={yours} />}
        <div className="empty" style={{ display: "flex", flexDirection: "column", gap: 12, alignItems: "center", margin: 0 }}>
          <p>No apply kit yet. It reads the application form's questions and lines up every answer
            from your profile, ready to copy (or to fill in your browser).</p>
          <button className="btn primary" disabled={active} onClick={() => start(`/api/apply/${jobKey}/build`, "Apply kit")}>
            <ClipboardList size={16} />Build apply kit
          </button>
        </div>
      </div>
    );
  }

  const [tone, label] = KIT_STATUS[kit.status] ?? ["", kit.status];
  const modes = data.modes ?? ["kit"];
  const lastDry = data.attempts.find((a) => a.mode === "dry_run");
  const todo = kit.fields.filter((f) => !isDone(f));
  const ready = kit.fields.filter(isDone);
  const pct = kit.fields.length ? Math.round((ready.length / kit.fields.length) * 100) : 0;
  const cmd = `py -m jobassist_fill.cli ${jobKey}`;

  let autoReason = "";
  if (!modes.includes("autosubmit")) {
    if (!FILLABLE.includes(kit.ats)) autoReason = "this form can't be read";
    else if (kit.captcha === true) autoReason = "this form has a CAPTCHA";
    else if (!data.autosubmit_enabled) autoReason = "turned off on the server";
    else autoReason = "not available";
  }
  const copyAll = async () => {
    const lines = [
      ...ready.filter((f) => f.kind !== "file" && f.value).map((f) => `${f.label}: ${f.value}`),
      ...yours.map((a) => `${a.question}: ${a.answer}`),
    ];
    await copyText(lines.join("\n"));
    toast(`Copied ${lines.length} answers.`);
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      {askPanel}
      <div className="kit-head">
        <span className={`badge ${tone}`}>{kit.status === "ready" ? <Check size={12} /> : null}{label}</span>
        <span className="muted small">{ATS_NAME[kit.ats] ?? kit.ats} form · {kit.form_read ? "questions read from the form" : "usual fields (form not readable)"}
          {kit.captcha === true && " · has a CAPTCHA"}</span>
        <span className="grow" />
        <button className="btn small" disabled={active} onClick={() => start(`/api/apply/${jobKey}/build`, "Rebuild kit")}><RotateCw size={14} />Rebuild</button>
      </div>
      {kit.blocked_reason && <div className="callout bad"><TriangleAlert size={16} /><span>{kit.blocked_reason}</span></div>}
      {kit.warnings.map((w) => <div key={w} className="callout warn"><TriangleAlert size={16} /><span>{w}</span></div>)}

      <div className="modes">
        <div className={`mode ${modes.includes("autosubmit") ? "" : "off"}`}>
          <div className="mode-head">
            <div className="mode-icon"><Zap size={16} /></div>
            <div><h4>Auto-submit</h4><div className="sub">when the form can be read</div></div>
          </div>
          <p>The server fills the form and shows you screenshots. Nothing is sent until you press Approve & submit. It stops on any CAPTCHA.</p>
          <div className="foot">
            {modes.includes("autosubmit") ? (
              <>
                <button className="btn small" disabled={active || kit.status !== "ready"}
                  title={kit.status !== "ready" ? "Answer and approve every field first" : ""}
                  onClick={() => start(`/api/apply/${jobKey}/dry-run`, "Dry run")}>1. Dry run</button>
                {lastDry && lastDry.outcome === "filled" && (
                  <button className="btn small primary" onClick={() => setShots(lastDry)}>2. Review screenshots</button>
                )}
              </>
            ) : (
              <><span className="badge"><Lock size={12} />Not available</span><span className="faint small">{autoReason}</span></>
            )}
          </div>
        </div>
        <div className={`mode ${modes.includes("fill") ? "" : "off"}`}>
          <div className="mode-head">
            <div className="mode-icon"><Monitor size={16} /></div>
            <div><h4>Fill in my browser</h4><div className="sub">your Windows PC</div></div>
          </div>
          {modes.includes("fill") ? (
            <>
              <p>Opens the form on your PC and fills it. You check it and click Submit. Set it up once under Settings → Devices.</p>
              <div className="foot" style={{ width: "100%" }}>
                <div className="cmd" style={{ flex: 1 }}><code title={cmd}>{cmd}</code><CopyButton text={cmd} /></div>
              </div>
            </>
          ) : (
            <>
              <p>{kit.ats === "workday" || kit.ats === "icims"
                ? "This site needs an account per employer, so it's copy and paste only."
                : ["linkedin", "indeed", "handshake"].includes(kit.ats)
                  ? `${ATS_NAME[kit.ats]} doesn't allow automated applying.`
                  : "Not available for this form."}</p>
              <div className="foot"><span className="badge"><Lock size={12} />Not available</span></div>
            </>
          )}
        </div>
        <div className="mode">
          <div className="mode-head">
            <div className="mode-icon"><ClipboardList size={16} /></div>
            <div><h4>Copy and paste</h4><div className="sub">any site</div></div>
          </div>
          <p>Open the form and copy each answer below.</p>
          <div className="foot">
            <a className="btn small primary" href={kit.form_url} target="_blank" rel="noopener noreferrer">Open application<ExternalLink size={12} /></a>
            <button className="btn small success" disabled={data.status === "applied"} onClick={async () => {
              try { await api.post(`/api/apply/${jobKey}/submitted`); toast("Marked as applied. Good luck!"); saved(); }
              catch (e) { toast((e as Error).message, true); }
            }}><Check size={14} />{data.status === "applied" ? "Applied" : "I submitted it"}</button>
          </div>
        </div>
      </div>

      <div className="progress-row">
        <div className="chips" role="group" aria-label="Show fields">
          {([["all", "All", kit.fields.length], ["todo", "Needs you", todo.length], ["ready", "Ready", ready.length]] as [Filter, string, number][]).map(([k, l, n]) => (
            <button key={k} className="chip" aria-pressed={filter === k} onClick={() => setFilter(k)}>{l}<span className="c">{n}</span></button>
          ))}
        </div>
        <span className="grow" />
        <span className="muted small">{ready.length} of {kit.fields.length} ready</span>
        <div className="meter good" role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct} aria-label="Fields ready"><span style={{ width: `${pct}%` }} /></div>
      </div>

      {filter !== "ready" && todo.length > 0 && (
        <section className="panel attn kit-group">
          <div className="panel-head">
            <TriangleAlert size={16} color="var(--warn)" /><h2>Needs you</h2><span className="badge warn">{todo.length}</span>
            <span className="hint">review, answer or fix these before you submit</span>
          </div>
          {todo.map((f) => <FieldRow key={f.id} f={f} jobKey={jobKey} toast={toast} onSaved={saved} />)}
        </section>
      )}
      {filter !== "todo" && ready.length > 0 && (
        <section className="panel kit-group">
          <div className="panel-head">
            <CircleCheck size={16} color="var(--good)" /><h2>Ready</h2><span className="badge good">{ready.length}</span>
            <span className="hint">from your profile and standard answers</span>
            <div className="right"><button className="btn small ghost" onClick={copyAll}><Copy size={14} />Copy all</button></div>
          </div>
          {ready.map((f) => <FieldRow key={f.id} f={f} jobKey={jobKey} toast={toast} onSaved={saved} />)}
        </section>
      )}
      {filter !== "todo" && yours.length > 0 && (
        <YourAnswers items={yours} onCopyAll={ready.length === 0 ? copyAll : undefined} />
      )}
      {filter === "todo" && todo.length === 0 && <div className="empty">Nothing needs you. Every answer is ready.</div>}

      {data.attempts.length > 0 && (
        <section className="panel">
          <div className="panel-head"><h2>Attempts</h2></div>
          <div className="panel-body">
            <ul className="timeline">{data.attempts.map((a) => (
              <li key={a.id}>
                <span className="ts">{dateTime(a.started)}</span>
                <span className="badge">{a.mode.replace("_", " ")}</span>
                <span className="muted">{a.outcome ?? "running"}{a.abort_reason ? `: ${a.abort_reason}` : ""}{a.device ? ` · ${a.device}` : ""}
                  {a.screenshots.length > 0 && <button className="btn small ghost" style={{ marginLeft: 6 }} onClick={() => setShots(a)}>Screenshots</button>}</span>
              </li>
            ))}</ul>
          </div>
        </section>
      )}

      {shots && (
        <Modal title={shots.mode === "dry_run" ? "Dry run: review before submitting" : "Screenshots"} onClose={() => setShots(null)}>
          {shots.screenshots.map((s) => {
            const name = s.split("/").pop()!.replace(".png", "");
            return <img key={s} className="shot" alt={name} src={`/api/apply/${jobKey}/shot/${shots.id}/${name}.png`} />;
          })}
          {shots.mode === "dry_run" && shots.outcome === "filled" && (
            <div className="actions">
              <button className="btn primary" disabled={active} onClick={() => {
                setShots(null);
                start(`/api/apply/${jobKey}/approve-submit`, "Submit", { attempt: shots.id });
              }}><Check size={16} />Approve & submit</button>
              <button className="btn ghost" onClick={() => setShots(null)}>Not yet</button>
              <span className="muted small">Approval lasts 30 minutes. It submits once and never retries.</span>
            </div>
          )}
        </Modal>
      )}
    </div>
  );
}

/** Answers the user approved from "Ask about this job", as their own group (the kit is untouched). */
function YourAnswers({ items, onCopyAll }: { items: Ask[]; onCopyAll?: () => void }) {
  return (
    <section className="panel kit-group">
      <div className="panel-head">
        <MessageSquareText size={16} color="var(--good)" /><h2>Your answers</h2><span className="badge good">{items.length}</span>
        <span className="hint">questions you asked and approved for this job</span>
        {onCopyAll && <div className="right"><button className="btn small ghost" onClick={onCopyAll}><Copy size={14} />Copy all</button></div>}
      </div>
      {items.map((a) => (
        <div key={a.id} className="kit-field wide">
          <div className="q">
            <span className="badge good">approved</span>
            <div style={{ minWidth: 0 }}><span className="lbl">{a.question}</span></div>
          </div>
          <div>
            <div className="val ask-saved">{a.answer}</div>
            <div className="acts" style={{ marginTop: 8 }}>
              {a.char_limit != null && <span className="faint small" style={{ marginRight: "auto" }}>{a.chars} / {a.char_limit} characters</span>}
              <CopyButton text={a.answer} />
            </div>
          </div>
        </div>
      ))}
    </section>
  );
}

function FieldRow({ f, jobKey, toast, onSaved }: { f: KitField; jobKey: string; toast: Toast; onSaved: () => void }) {
  const needs = !isDone(f);
  const long = f.type === "textarea" || (f.value?.length ?? 0) > 80;
  const [editing, setEditing] = useState(needs && (f.kind === "custom" || f.kind === "manual") && !f.value);
  const [value, setValue] = useState(f.value ?? "");
  useEffect(() => setValue(f.value ?? ""), [f.value]);
  const [tone, label] = FIELD_STATUS[f.status] ?? ["", f.status];

  const save = async (approve: boolean) => {
    try {
      await api.post(`/api/apply/${jobKey}/field`, { id: f.id, value, approve });
      setEditing(false);
      onSaved();
    } catch (e) { toast((e as Error).message, true); }
  };

  let shown: ReactNode = f.value;
  if (f.kind === "file") {
    const kind = f.value === "cover_letter" ? "cover-letter" : "resume";
    shown = f.value
      ? <a className="btn small" href={`/api/jobs/${jobKey}/${kind}.pdf?download=1`}><Download size={14} />{f.value === "resume" ? "Resume PDF" : "Cover letter PDF"}</a>
      : <span className="muted">—</span>;
  }

  const question = (
    <div className="q">
      <span className={`badge ${tone}`}>{label}</span>
      <div style={{ minWidth: 0 }}>
        <span className="lbl">{f.label}</span>{f.required && <span className="req">*</span>}
        {needs && f.note && <div className="faint small">{f.note}</div>}
        {f.description && f.description !== f.label && needs && <div className="faint small">{f.description.slice(0, 220)}</div>}
      </div>
    </div>
  );

  const editor = (
    <>
      {f.options.length ? (
        <select value={value} onChange={(e) => setValue(e.target.value)} aria-label={f.label}>
          <option value="">— pick one —</option>
          {f.options.map((o) => <option key={o} value={o}>{o}</option>)}
        </select>
      ) : long ? (
        <textarea style={{ minHeight: 120 }} value={value} onChange={(e) => setValue(e.target.value)} aria-label={f.label} />
      ) : (
        <input value={value} onChange={(e) => setValue(e.target.value)} placeholder="Type your answer" aria-label={f.label} />
      )}
      <div className="acts" style={{ marginTop: 8 }}>
        <button className="btn small ghost" onClick={() => { setEditing(false); setValue(f.value ?? ""); }}>Cancel</button>
        <button className="btn small" onClick={() => save(false)}>Save</button>
        <button className="btn small primary" onClick={() => save(true)} disabled={f.required && !value}><Check size={14} />Save & approve</button>
      </div>
    </>
  );

  // fields that need the user get the whole width: question on top, answer and buttons below
  if (needs || long || editing) {
    return (
      <div className="kit-field wide">
        {question}
        {editing ? <div>{editor}</div> : (
          <div>
            {f.value ? (
              f.kind === "file" ? shown : <div className="val" style={{ background: "var(--bg)", border: "1px solid var(--border-strong)", borderRadius: 6, padding: "8px 10px" }}>{f.value}</div>
            ) : <span className="faint">no answer yet</span>}
            {f.flags.length > 0 && <ul className="notes small" style={{ marginTop: 6 }}>{f.flags.map((x) => <li key={x} className="warn-text">{x}</li>)}</ul>}
            <div className="acts" style={{ marginTop: 8 }}>
              {f.value && f.kind !== "file" && <CopyButton text={f.value} />}
              {f.kind !== "file" && <button className="btn small" onClick={() => setEditing(true)}><PenLine size={14} />{f.value ? "Edit" : "Answer"}</button>}
              {needs && f.value && f.status !== "blocked" && (
                <button className="btn small primary" onClick={() => save(true)}><Check size={14} />Approve</button>
              )}
            </div>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="kit-field">
      {question}
      <div className="val">{shown ?? <span className="faint">—</span>}</div>
      <div className="acts">
        {f.value && f.kind !== "file" && <CopyButton text={f.value} />}
        {f.kind !== "file" && <button className="btn small ghost" onClick={() => setEditing(true)}><PenLine size={14} />Edit</button>}
      </div>
    </div>
  );
}
