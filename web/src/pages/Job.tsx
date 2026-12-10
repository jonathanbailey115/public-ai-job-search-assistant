import { useCallback, useEffect, useState } from "react";
import {
  Check, ChevronLeft, Sparkles, CircleCheck, Download, ExternalLink, FilePlus, Info, Mail, PenLine, RotateCw,
  TriangleAlert, X,
} from "lucide-react";
import { api } from "../api";
import { CoopBadge, CopyButton, JobMeta, Loading, Modal, PdfPreview, RunStatus, ScoreBox, StatusBadge, VerifyBadge } from "../components/ui";
import { FAMILY, dateTime, pay, place } from "../format";
import { useData, useTask } from "../hooks";
import { go } from "../router";
import ApplyTab from "./ApplyTab";
import type { Job as JobT, Keyword, KeywordReport, Task } from "../types";

type Tab = "resume" | "keywords" | "cover" | "apply" | "notes";

export default function Job({ jobKey, toast }: { jobKey: string; toast: (m: string, bad?: boolean) => void }) {
  const { data: job, error, reload } = useData<JobT>(`/api/jobs/${jobKey}`, [jobKey]);
  const [tab, setTab] = useState<Tab>("resume");
  const [approve, setApprove] = useState(false);
  const [skip, setSkip] = useState(false);
  const [bust, setBust] = useState(Date.now()); // cache-buster for regenerated previews
  const onFinish = useCallback(() => {
    reload();
    setBust(Date.now());
    toast("Done. The preview has been updated.");
  }, [reload, toast]);
  const { setTask, active, task } = useTask(job?.task, onFinish);

  if (error) return <p className="error">{error}</p>;
  if (!job) return <Loading />;

  async function start(path: string, label: string) {
    try {
      const r = await api.post<{ task: Task }>(path);
      setTask({ ...r.task, running: true });
      toast(`${label} started. This takes about a minute.`);
    } catch (e) {
      toast((e as Error).message, true);
    }
  }

  async function setStatus(status: string) {
    try {
      await api.post(`/api/jobs/${job!.key}/status`, { status });
      reload();
    } catch (e) {
      toast((e as Error).message, true);
    }
  }

  const p = pay(job);
  const tabs: [Tab, string, number?][] = [
    ["resume", "Resume"], ["keywords", "Keywords"], ["cover", "Cover letter"], ["apply", "Apply", job.kit_todo],
    ["notes", "Fact-check"],
  ];
  return (
    <>
      <a href="#/matches" className="back"><ChevronLeft size={14} />Matches</a>
      <section className="panel">
        <div className="job-head">
          <ScoreBox score={job.score} size="lg" />
          <div className="titles">
            <h1>{job.title}</h1>
            <div className="company">{job.company} · {job.location || "location not listed"}</div>
            <JobMeta c={job} />
          </div>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <StatusBadge status={job.status} />
            <select value={job.status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
              {job.statuses.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>
        </div>
        <div className="action-bar">
          {job.score == null && (
            <button className="btn" onClick={() => start(`/api/jobs/${job.key}/score`, "Scoring")} disabled={active}>
              <Sparkles size={16} />Score it
            </button>
          )}
          <button className="btn primary" onClick={() => setApprove(true)} disabled={!job.has_resume}
            title={job.has_resume ? "" : "Make a resume first"}><Check size={16} />Approve & apply</button>
          <button className="btn" onClick={() => start(`/api/jobs/${job.key}/regenerate`, "Resume")} disabled={active}
            title={active ? "A run is in progress" : ""}>
            {job.has_resume ? <><RotateCw size={16} />Regenerate resume</> : <><FilePlus size={16} />Make resume</>}
          </button>
          <button className="btn" onClick={() => start(`/api/jobs/${job.key}/cover-letter`, "Cover letter")} disabled={active}
            title={active ? "A run is in progress" : ""}>
            <PenLine size={16} />{job.cover_letter_text ? "Rewrite cover letter" : "Generate cover letter"}
          </button>
          <a className="btn" href={job.url} target="_blank" rel="noopener noreferrer">Open posting<ExternalLink size={14} /></a>
          <div className="right">
            <RunStatus task={task} active={active} small />
            <button className="btn danger" onClick={() => setSkip(true)}><X size={16} />Skip</button>
          </div>
        </div>
      </section>

      <div className="job-grid">
        <section className="panel">
          <div className="tabs" role="tablist">
            {tabs.map(([t, label, n]) => (
              <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}>
                {label}{n ? <span className="n" aria-label={`${n} need you`}>{n}</span> : null}
              </button>
            ))}
          </div>
          {tab === "resume" && <ResumeTab job={job} bust={bust} onFactcheck={() => setTab("notes")} />}
          {tab === "keywords" && <div className="tab-body"><KeywordsTab report={job.keywords} /></div>}
          {tab === "cover" && <CoverTab job={job} bust={bust} onSaved={() => { reload(); setBust(Date.now()); }} toast={toast} />}
          {tab === "apply" && <div className="tab-body"><ApplyTab jobKey={job.key} toast={toast} startTask={setTask} active={active} onChange={reload} /></div>}
          {tab === "notes" && <div className="tab-body"><FactCheckTab job={job} /></div>}
        </section>

        <div className="side-col">
          <VerifyPanel job={job} onDone={reload} toast={toast} />
          <section className="panel">
            <div className="panel-head"><h2>Why it matched</h2></div>
            <div className="panel-body">
              <p className="summary">{job.reason || "No score yet."}</p>
              {job.strengths.length > 0 && (
                <>
                  <h4 className="sub-head good">Why it fits</h4>
                  <ul className="fit-list">{job.strengths.map((x) => <li key={x}><Check size={14} color="var(--good)" /><span>{x}</span></li>)}</ul>
                </>
              )}
              {job.gaps.length > 0 && (
                <>
                  <h4 className="sub-head warn">Gaps to address</h4>
                  <ul className="fit-list">{job.gaps.map((x) => <li key={x}><TriangleAlert size={14} color="var(--warn)" /><span>{x}</span></li>)}</ul>
                </>
              )}
              <dl className="kv" style={{ marginTop: 16, paddingTop: 16, borderTop: "1px solid var(--border)" }}>
                <dt>Co-op</dt><dd><CoopBadge coop={job.co_op} />{job.co_op_reason && <div className="muted small" style={{ marginTop: 4 }}>{job.co_op_reason}</div>}</dd>
                <dt>Field</dt><dd>{FAMILY[job.role_family ?? ""] ?? job.role_family ?? "–"} · {job.job_type ?? "–"}</dd>
                <dt>Location</dt><dd>{place(job)}{job.work_mode && !["unknown", "remote"].includes(job.work_mode) && !place(job).toLowerCase().includes(job.work_mode) ? ` · ${job.work_mode}` : ""}</dd>
                {job.needs_housing && <><dt>Housing</dt><dd>{job.housing_support === "offered" ? "Posting mentions housing or relocation help" : "No housing help mentioned: ask before accepting"}</dd></>}
                <dt>Pay</dt><dd className="num">{p ?? "not listed"}{job.pay_note === "below preferred" ? " · below $16: check benefits" : ""}</dd>
                <dt>Source</dt><dd className="muted">{job.source} · scored by {job.model ?? "–"}</dd>
              </dl>
              {job.filter_reasons.length > 0 && (
                <ul className="notes" style={{ marginTop: 12 }}>{job.filter_reasons.map((r) => <li key={r}>{r}</li>)}</ul>
              )}
            </div>
          </section>
          <section className="panel">
            <div className="panel-head"><h2>History</h2></div>
            <div className="panel-body">
              {job.history.length ? (
                <ul className="timeline">{job.history.map((h, i) => (
                  <li key={i}><span className="ts">{dateTime(h.ts)}</span><StatusBadge status={h.status} /><span className="muted">{h.note}</span></li>
                ))}</ul>
              ) : <p className="muted">Nothing yet.</p>}
              {job.emails.length > 0 && (
                <>
                  <h4 className="sub-head">Emails</h4>
                  <ul className="timeline">{job.emails.map((e) => (
                    <li key={e.id}><span className="ts">{dateTime(e.received_at)}</span><span className="badge info"><Mail size={12} />{e.label}</span><span>{e.subject}</span></li>
                  ))}</ul>
                </>
              )}
            </div>
          </section>
          <section className="panel">
            <div className="panel-head"><h2>Your notes</h2></div>
            <div className="panel-body"><NotesEditor job={job} onSaved={reload} toast={toast} /></div>
          </section>
        </div>
      </div>

      {approve && <ApproveModal job={job} onClose={() => setApprove(false)} onDone={() => { setApprove(false); reload(); toast("Marked as applied. Good luck!"); }} toast={toast} />}
      {skip && <SkipModal job={job} onClose={() => setSkip(false)} onDone={() => { setSkip(false); toast("Skipped."); go("matches"); }} toast={toast} />}
    </>
  );
}

function ResumeTab({ job, bust, onFactcheck }: { job: JobT; bust: number; onFactcheck: () => void }) {
  if (!job.has_resume) {
    return <div className="empty">No resume yet. Press <strong>Make resume</strong> to tailor one for this posting.</div>;
  }
  const base = `/api/jobs/${job.key}/resume`;
  const changes = job.factcheck_notes.length;
  return (
    <>
      <div className="toolbar">
        <a className="btn small" href={`${base}.pdf?download=1`}><Download size={14} />Download PDF</a>
        <a className="btn small" href={`${base}.pdf`} target="_blank" rel="noopener">Open PDF<ExternalLink size={12} /></a>
        <span className="muted small" style={{ display: "inline-flex", gap: 6, alignItems: "center" }}><Info size={14} />This is exactly the file you'll upload.</span>
        <button className="badge good" style={{ marginLeft: "auto", cursor: "pointer" }} onClick={onFactcheck}
          title="Every bullet is traced to a fact in your profile. Click for details.">
          <CircleCheck size={12} />Fact-checked{changes ? ` · ${changes} change${changes === 1 ? "" : "s"}` : ""}
        </button>
      </div>
      <PdfPreview pdf={`${base}.pdf`} png={`${base}.png?v=${bust}`} label="Resume preview, page 1" />
    </>
  );
}

function CoverTab({ job, bust, onSaved, toast }: { job: JobT; bust: number; onSaved: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(job.cover_letter_text ?? "");
  useEffect(() => setText(job.cover_letter_text ?? ""), [job.cover_letter_text]);
  if (!job.cover_letter_text && !editing) {
    return (
      <div className="empty" style={{ margin: 16 }}>
        {job.asks_cover_letter ? "This posting asks for a cover letter. " : "This posting doesn't ask for a cover letter. "}
        Press <strong>Generate cover letter</strong> above, or{" "}
        <button className="btn small" onClick={() => setEditing(true)}>write your own</button>
      </div>
    );
  }
  const base = `/api/jobs/${job.key}/cover-letter`;
  return editing ? (
    <div className="tab-body">
      <textarea style={{ minHeight: 380 }} value={text} onChange={(e) => setText(e.target.value)} />
      <div className="actions" style={{ marginTop: 10 }}>
        <button className="btn primary" onClick={async () => {
          try {
            await api.put(`/api/jobs/${job.key}/edits`, { cover_letter_text: text });
            setEditing(false);
            onSaved();
            toast("Cover letter saved and PDF updated.");
          } catch (e) { toast((e as Error).message, true); }
        }}>Save</button>
        <button className="btn ghost" onClick={() => { setEditing(false); setText(job.cover_letter_text ?? ""); }}>Cancel</button>
      </div>
    </div>
  ) : (
    <>
      <div className="toolbar">
        {job.has_cover_letter_pdf && <a className="btn small" href={`${base}.pdf?download=1`}><Download size={14} />Download PDF</a>}
        {job.has_cover_letter_pdf && <a className="btn small" href={`${base}.pdf`} target="_blank" rel="noopener">Open PDF<ExternalLink size={12} /></a>}
        <button className="btn small" onClick={() => setEditing(true)}><PenLine size={14} />Edit</button>
        <CopyButton text={job.cover_letter_text ?? ""} />
      </div>
      {job.has_cover_letter_pdf
        ? <PdfPreview pdf={`${base}.pdf`} png={`${base}.png?v=${bust}`} label="Cover letter preview" />
        : <div className="tab-body"><div className="letter">{job.cover_letter_text}</div></div>}
    </>
  );
}

function NotesEditor({ job, onSaved, toast }: { job: JobT; onSaved: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [text, setText] = useState(job.user_notes);
  useEffect(() => setText(job.user_notes), [job.user_notes]);
  const dirty = text !== job.user_notes;
  return (
    <>
      <textarea style={{ minHeight: 80 }} placeholder="Recruiter name, interview times, questions to ask…" value={text} onChange={(e) => setText(e.target.value)} />
      {dirty && (
        <button className="btn primary small" style={{ marginTop: 8 }} onClick={async () => {
          try { await api.put(`/api/jobs/${job.key}/edits`, { user_notes: text }); onSaved(); toast("Notes saved."); }
          catch (e) { toast((e as Error).message, true); }
        }}>Save notes</button>
      )}
    </>
  );
}

function ApproveModal({ job, onClose, onDone, toast }: { job: JobT; onClose: () => void; onDone: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [opened, setOpened] = useState(false);
  return (
    <Modal title={`Apply: ${job.title}`} onClose={onClose}>
      <p className="muted">Everything you'll send. Download the files, open the application, upload them and paste the answers.</p>
      <ul className="checklist">
        <li><span className="grow"><strong>Resume</strong><div className="muted small">Tailored for {job.company}</div></span>
          <a className="btn small" href={`/api/jobs/${job.key}/resume.pdf?download=1`}><Download size={14} />PDF</a></li>
        <li><span className="grow"><strong>Cover letter</strong><div className="muted small">
          {job.has_cover_letter_pdf ? "Ready" : job.asks_cover_letter ? "The posting asks for one. Generate it first." : "Not needed for this posting"}</div></span>
          {job.has_cover_letter_pdf && <a className="btn small" href={`/api/jobs/${job.key}/cover-letter.pdf?download=1`}><Download size={14} />PDF</a>}</li>
        <li><span className="grow"><strong>Form answers</strong><div className="muted small">Ready to copy in the Apply tab{job.kit_status === "needs_review" ? " (some need your review)" : ""}</div></span></li>
      </ul>
      <div className="actions">
        <button className="btn primary" onClick={() => {
          // open synchronously from the click so the browser doesn't block the new tab
          window.open(job.url, "_blank", "noopener,noreferrer");
          setOpened(true);
        }}>Open application<ExternalLink size={14} /></button>
        <button className="btn success" disabled={!opened} title={opened ? "" : "Open the application first"} onClick={async () => {
          try { await api.post(`/api/jobs/${job.key}/approve`); onDone(); }
          catch (e) { toast((e as Error).message, true); }
        }}><Check size={16} />I submitted it: mark applied</button>
        <button className="btn ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  );
}

function SkipModal({ job, onClose, onDone, toast }: { job: JobT; onClose: () => void; onDone: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [reason, setReason] = useState("");
  const SCAM = "Scam or pay-to-apply";
  const quick = ["Too far / no housing", "Pay too low", "Not my field", "Requires experience I don't have", "Already applied elsewhere", SCAM];
  let site = "";
  try { site = new URL(job.url).hostname.replace(/^www\./, ""); } catch { /* bad URL */ }
  return (
    <Modal title="Skip this job?" onClose={onClose}>
      <p className="muted">It leaves your queue and won't get a resume again. The reason helps you spot patterns later.</p>
      <div className="actions">
        {quick.map((q) => <button key={q} className={`btn small ${reason === q ? "primary" : ""}`} onClick={() => setReason(q)}>{q}</button>)}
      </div>
      <input style={{ width: "100%" }} placeholder="or type a reason (optional)" value={reason} onChange={(e) => setReason(e.target.value)} />
      {reason === SCAM && site && (
        <div className="callout warn"><span>Jobs from <strong>{site}</strong> will be filtered out of future runs. Never pay to apply for a job.</span></div>
      )}
      <div className="actions">
        <button className="btn danger-solid" onClick={async () => {
          try { await api.post(`/api/jobs/${job.key}/skip`, { reason, block_site: reason === SCAM }); onDone(); }
          catch (e) { toast((e as Error).message, true); }
        }}>Skip job</button>
        <button className="btn ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  );
}

function KeywordsTab({ report }: { report: KeywordReport | null }) {
  if (!report) {
    return <div className="empty">No keyword check yet. It runs when the resume is made; press <strong>Regenerate</strong> to add one.</div>;
  }
  const cov = report.coverage ?? 0;
  const tone = cov >= 70 ? "" : cov >= 45 ? "warn" : "bad";
  const term = (k: Keyword) => <>{k.term}{k.required && <span className="faint small"> · required</span>}</>;
  return (
    <>
      <div className="tile-grid">
        <div className="tile">
          <div className="label">Keyword coverage</div>
          <div className="value">{report.coverage === null ? "–" : `${report.coverage}%`}</div>
          <div className={`meter ${tone || "good"}`}><span style={{ width: `${cov}%` }} /></div>
          <div className="hint">{report.coverage_with_suggestions !== null && `${report.coverage_with_suggestions}% with the suggestions below`}</div>
        </div>
        <div className="tile">
          <div className="label">Exact job title</div>
          <div className="value" style={{ fontSize: 18, fontFamily: "var(--font)" }}>{report.title.on_resume ? "✓ on resume" : "not named"}</div>
          <div className="hint">“{report.title.title}” · {report.title.note}</div>
        </div>
        <div className="tile">
          <div className="label">Bullets with real numbers</div>
          <div className="value">{report.numbers.with_numbers} / {report.numbers.total}</div>
          <div className="hint">Only numbers from your verified facts.</div>
        </div>
      </div>
      <h4 className="sub-head good">On the resume ({report.have.length})</h4>
      {report.have.length ? <p>{report.have.map((k) => <span key={k.term} className="badge good" style={{ margin: "0 6px 6px 0", display: "inline-block" }}>{term(k)}</span>)}</p> : <p className="muted">None.</p>}
      <h4 className="sub-head warn">You have it, the resume says it differently ({report.say_differently.length})</h4>
      {report.say_differently.length ? (
        <ul className="notes">{report.say_differently.map((k) => (
          <li key={k.term}><strong style={{ color: "var(--text)" }}>{term(k)}</strong> <span className="muted">{k.suggestion}</span></li>
        ))}</ul>
      ) : <p className="muted">None.</p>}
      <h4 className="sub-head">Not in your profile ({report.missing.length})</h4>
      {report.missing.length ? <p>{report.missing.map((k) => <span key={k.term} className="badge" style={{ margin: "0 6px 6px 0", display: "inline-block" }}>{term(k)}</span>)}</p> : <p className="muted">None.</p>}
      <p className="muted small" style={{ marginTop: 12 }}>
        Missing keywords are never added to your resume. If you really have one, add it to your profile and it can be used next time.
        Keywords found by {report.method === "ai" ? "Claude Haiku (checked against the posting text)" : "a keyword scan (AI off)"}.
      </p>
    </>
  );
}

const ENTRY_NAMES: Record<string, string> = { exp: "Work", proj: "Project", edu: "Education", support: "Support" };

/** Fact-check notes as readable cards: what changed, where, and why. */
function VerifyPanel({ job, onDone, toast }: { job: JobT; onDone: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [busy, setBusy] = useState(false);
  const v = job.verify;
  async function check() {
    setBusy(true);
    try { await api.post(`/api/jobs/${job.key}/verify`); onDone(); }
    catch (e) { toast(e instanceof Error ? e.message : String(e), true); }
    finally { setBusy(false); }
  }
  return (
    <section className="panel">
      <div className="panel-head"><h2>Is it real?</h2><VerifyBadge v={v} /></div>
      <div className="panel-body verify">
        {!v && <p className="muted small">Not checked yet.</p>}
        {v?.level === "fake" && (
          <div className="callout bad"><TriangleAlert size={16} /><span>Strong scam signs. Don't send personal details or money. Skip it as "Scam or pay-to-apply".</span></div>
        )}
        {v && v.reasons.length > 0 && (
          <ul className="verify-list">{v.reasons.map((r) => <li key={r} className={v.level === "fake" ? "bad" : "warn"}><TriangleAlert size={14} />{r}</li>)}</ul>
        )}
        {v && v.good.length > 0 && (
          <ul className="verify-list">{v.good.map((g) => <li key={g} className="good"><CircleCheck size={14} />{g}</li>)}</ul>
        )}
        <p className="faint small">No check can prove a job is real. Before sending your details, make sure the job is on the company's own careers page.</p>
        <button className="btn small" onClick={check} disabled={busy}><RotateCw size={14} />{busy ? "Checking…" : v ? "Check again" : "Check now"}</button>
      </div>
    </section>
  );
}

function FactCheckTab({ job }: { job: JobT }) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <FactSection title="Resume" notes={job.factcheck_notes} present={job.has_resume}
        clean="Every bullet traces to a fact in your profile. Nothing was changed." none="No resume yet." />
      <FactSection title="Cover letter" notes={job.cover_letter_notes} present={!!job.cover_letter_text}
        clean="Every sentence passed. Nothing was changed." none="No cover letter yet." />
    </div>
  );
}

function FactSection({ title, notes, present, clean, none }: { title: string; notes: string[]; present: boolean; clean: string; none: string }) {
  return (
    <section>
      <h4 className="sub-head" style={{ marginTop: 0 }}>{title}</h4>
      {!present ? <p className="muted">{none}</p> : (
        <>
          <div className="fc-summary">
            {notes.length
              ? <><TriangleAlert size={16} color="var(--warn)" /><span><strong>{notes.length}</strong> {notes.length === 1 ? "change" : "changes"} made so nothing goes beyond your profile.</span></>
              : <><CircleCheck size={16} color="var(--good)" /><span>{clean}</span></>}
          </div>
          {notes.length > 0 && <div className="fc-list" style={{ marginTop: 8 }}>{notes.map((n) => <FactNote key={n} note={n} />)}</div>}
        </>
      )}
    </section>
  );
}

function FactNote({ note }: { note: string }) {
  const [open, setOpen] = useState(false);
  const low = note.toLowerCase();
  const [tone, kind] = /revert/.test(low) ? ["warn", "Reverted"]
    : /remov|dropp/.test(low) ? ["bad", "Removed"]
    : /rewr|chang|replac/.test(low) ? ["info", "Rewritten"] : ["", "Note"];
  const id = note.match(/\b(exp|proj|edu|support)\.([a-z0-9]+)/i);
  const where = id ? `${ENTRY_NAMES[id[1].toLowerCase()] ?? id[1]}: ${id[2]}` : null;
  const long = note.length > 200;
  return (
    <div className="fc-item">
      <div className="head"><span className={`badge ${tone}`}>{kind}</span>{where && <span className="tag">{where}</span>}</div>
      <div className="body">{long && !open ? `${note.slice(0, 200)}…` : note}
        {long && <button className="btn ghost small" style={{ marginLeft: 6 }} onClick={() => setOpen(!open)}>{open ? "Less" : "More"}</button>}
      </div>
    </div>
  );
}
