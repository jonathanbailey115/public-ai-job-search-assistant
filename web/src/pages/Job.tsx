import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { CoopBadge, CopyButton, JobMeta, Loading, Modal, PdfPreview, RunStatus, ScoreBox, StatusBadge } from "../components/ui";
import { FAMILY, dateTime, pay, place } from "../format";
import { useData, useTask } from "../hooks";
import { go } from "../router";
import type { Answer, Job as JobT, Keyword, KeywordReport, Task } from "../types";

type Tab = "resume" | "keywords" | "cover" | "answers" | "posting" | "notes";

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
  return (
    <>
      <div className="page-head" style={{ marginBottom: 10 }}>
        <a href="#/matches" className="small">← Matches</a>
      </div>
      <div className="panel">
        <div className="review-head">
          <ScoreBox score={job.score} />
          <div className="titles">
            <h1>{job.title}</h1>
            <div className="company">{job.company} · {job.location || "location not listed"}</div>
            <div style={{ marginTop: 8 }}><JobMeta c={job} /></div>
          </div>
          <div style={{ display: "grid", gap: 8, justifyItems: "end" }}>
            <StatusBadge status={job.status} />
            <select value={job.status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
              {job.statuses.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </div>
        </div>
        <div className="actions" style={{ marginTop: 14 }}>
          <button className="btn success" onClick={() => setApprove(true)} disabled={!job.has_resume}
            title={job.has_resume ? "" : "Make a resume first (Regenerate)"}>✓ Approve & apply</button>
          <button className="btn" onClick={() => start(`/api/jobs/${job.key}/regenerate`, "Resume")} disabled={active}
            title={active ? "A run is in progress" : ""}>
            ↻ {job.has_resume ? "Regenerate resume" : "Make resume"}
          </button>
          <button className="btn" onClick={() => start(`/api/jobs/${job.key}/cover-letter`, "Cover letter")} disabled={active}
            title={active ? "A run is in progress" : ""}>
            ✎ {job.cover_letter_text ? "Rewrite cover letter" : "Generate cover letter"}
          </button>
          <a className="btn ghost" href={job.url} target="_blank" rel="noopener noreferrer">Open posting ↗</a>
          <button className="btn danger" onClick={() => setSkip(true)}>Skip</button>
          <span style={{ alignSelf: "center" }}><RunStatus task={task} active={active} /></span>
        </div>
      </div>

      <div className="two-col section-gap">
        <div>
          <div className="panel">
            <div className="panel-head"><h3>Why it matched</h3></div>
            <p className="summary">{job.reason || "No score yet."}</p>
            {job.strengths.length > 0 && (
              <>
                <h4 className="sub-head good">Why it fits</h4>
                <ul className="fit-list">{job.strengths.map((x) => <li key={x}>{x}</li>)}</ul>
              </>
            )}
            {job.gaps.length > 0 && (
              <>
                <h4 className="sub-head warn">Gaps to address</h4>
                <ul className="fit-list">{job.gaps.map((x) => <li key={x}>{x}</li>)}</ul>
              </>
            )}
            <dl className="kv" style={{ marginTop: 14 }}>
              <dt>Co-op</dt><dd><CoopBadge coop={job.co_op} /> <span className="muted small">{job.co_op_reason}</span></dd>
              <dt>Field</dt><dd>{FAMILY[job.role_family ?? ""] ?? job.role_family ?? "–"} · {job.job_type ?? "–"}</dd>
              <dt>Location</dt><dd>{place(job)}{job.work_mode && !["unknown", "remote"].includes(job.work_mode) && !place(job).toLowerCase().includes(job.work_mode) ? ` · ${job.work_mode}` : ""}</dd>
              {job.needs_housing && <><dt>Housing</dt><dd>{job.housing_support === "offered" ? "Posting mentions housing or relocation help" : "No housing help mentioned: ask before accepting"}</dd></>}
              <dt>Pay</dt><dd>{p ?? "not listed"}{job.pay_note === "below preferred" ? " · below $16: check benefits" : ""}</dd>
              <dt>Source</dt><dd>{job.source} · scored by {job.model ?? "–"}</dd>
            </dl>
            {job.filter_reasons.length > 0 && (
              <ul className="notes" style={{ marginTop: 12 }}>{job.filter_reasons.map((r) => <li key={r}>{r}</li>)}</ul>
            )}
          </div>
          <div className="panel">
            <div className="panel-head"><h3>Your notes</h3></div>
            <NotesEditor job={job} onSaved={reload} toast={toast} />
          </div>
          <div className="panel">
            <div className="panel-head"><h3>History</h3></div>
            {job.history.length ? (
              <ul className="timeline">{job.history.map((h, i) => (
                <li key={i}><span className="ts">{dateTime(h.ts)}</span><StatusBadge status={h.status} /><span className="muted">{h.note}</span></li>
              ))}</ul>
            ) : <p className="muted">Nothing yet.</p>}
          </div>
        </div>

        <div className="panel doc-panel">
          <div className="tabs" role="tablist">
            {([["resume", "Resume"], ["keywords", "Keywords"], ["cover", "Cover letter"], ["answers", "Form answers"], ["posting", "Posting"], ["notes", "Fact-check"]] as [Tab, string][]).map(([t, label]) => (
              <button key={t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>{label}</button>
            ))}
          </div>
          {tab === "resume" && <ResumeTab job={job} bust={bust} />}
          {tab === "keywords" && <KeywordsTab report={job.keywords} />}
          {tab === "cover" && <CoverTab job={job} bust={bust} onSaved={() => { reload(); setBust(Date.now()); }} toast={toast} />}
          {tab === "answers" && <AnswersTab job={job} onSaved={reload} toast={toast} />}
          {tab === "posting" && <div className="description">{job.description || "No description saved."}</div>}
          {tab === "notes" && (
            <>
              <p className="muted small">What the fact checker changed so nothing goes beyond your profile.</p>
              <h3 style={{ marginTop: 12 }}>Resume</h3>
              {job.factcheck_notes.length ? <ul className="notes">{job.factcheck_notes.map((n) => <li key={n}>{n}</li>)}</ul> : <p className="muted">No changes: every bullet passed.</p>}
              <h3 style={{ marginTop: 12 }}>Cover letter</h3>
              {job.cover_letter_notes.length ? <ul className="notes">{job.cover_letter_notes.map((n) => <li key={n}>{n}</li>)}</ul> : <p className="muted">{job.cover_letter_text ? "No changes." : "No cover letter yet."}</p>}
            </>
          )}
        </div>
      </div>

      {approve && <ApproveModal job={job} onClose={() => setApprove(false)} onDone={() => { setApprove(false); reload(); toast("Marked as applied. Good luck!"); }} toast={toast} />}
      {skip && <SkipModal job={job} onClose={() => setSkip(false)} onDone={() => { setSkip(false); toast("Skipped."); go("matches"); }} toast={toast} />}
    </>
  );
}

function ResumeTab({ job, bust }: { job: JobT; bust: number }) {
  if (!job.has_resume) {
    return <div className="empty">No resume yet. Press <strong>Make resume</strong> to tailor one for this posting.</div>;
  }
  const base = `/api/jobs/${job.key}/resume`;
  return (
    <>
      <div className="actions" style={{ marginBottom: 10 }}>
        <a className="btn primary small" href={`${base}.pdf?download=1`}>⬇ Download PDF</a>
        <a className="btn small" href={`${base}.pdf`} target="_blank" rel="noopener">Open PDF ↗</a>
        <span className="muted small" style={{ alignSelf: "center" }}>This is exactly the file you'll upload.</span>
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
      <div className="empty">
        {job.asks_cover_letter ? "This posting asks for a cover letter. " : "This posting doesn't ask for a cover letter. "}
        Press <strong>Generate cover letter</strong> above, or{" "}
        <button className="btn small" onClick={() => setEditing(true)}>write your own</button>
      </div>
    );
  }
  const base = `/api/jobs/${job.key}/cover-letter`;
  return editing ? (
    <>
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
        <button className="btn" onClick={() => { setEditing(false); setText(job.cover_letter_text ?? ""); }}>Cancel</button>
      </div>
    </>
  ) : (
    <>
      <div className="actions" style={{ marginBottom: 10 }}>
        {job.has_cover_letter_pdf && <a className="btn primary small" href={`${base}.pdf?download=1`}>⬇ Download PDF</a>}
        {job.has_cover_letter_pdf && <a className="btn small" href={`${base}.pdf`} target="_blank" rel="noopener">Open PDF ↗</a>}
        <button className="btn small" onClick={() => setEditing(true)}>✎ Edit</button>
        <CopyButton text={job.cover_letter_text ?? ""} />
      </div>
      {job.has_cover_letter_pdf
        ? <PdfPreview pdf={`${base}.pdf`} png={`${base}.png?v=${bust}`} label="Cover letter preview" />
        : <div className="letter">{job.cover_letter_text}</div>}
    </>
  );
}

function AnswersTab({ job, onSaved, toast }: { job: JobT; onSaved: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [editing, setEditing] = useState(false);
  const [rows, setRows] = useState<Answer[]>(job.answers);
  useEffect(() => setRows(job.answers), [job.answers]);
  const save = async () => {
    const answers: Record<string, string> = {};
    rows.forEach((r) => {
      const orig = job.answers.find((a) => a.question === r.question);
      if (!orig || orig.answer !== r.answer || orig.edited) answers[r.question] = r.answer;
    });
    try {
      await api.put(`/api/jobs/${job.key}/edits`, { answers });
      setEditing(false);
      onSaved();
      toast("Answers saved.");
    } catch (e) { toast((e as Error).message, true); }
  };
  return (
    <>
      <p className="muted small" style={{ marginBottom: 10 }}>
        Standard answers from your profile. Edits apply to this application only. Add the posting's own questions too.
      </p>
      <table>
        <tbody>
          {rows.map((a, i) => (
            <tr key={a.question + i}>
              <td style={{ width: "40%" }}>
                {editing && !job.answers.some((x) => x.question === a.question)
                  ? <input value={a.question} onChange={(e) => setRows(rows.map((r, j) => j === i ? { ...r, question: e.target.value } : r))} style={{ width: "100%" }} />
                  : <span className="muted">{a.question}</span>}
                {a.edited && <span className="badge info" style={{ marginLeft: 6 }}>edited</span>}
              </td>
              <td>
                {editing
                  ? <textarea style={{ minHeight: 40 }} value={a.answer} onChange={(e) => setRows(rows.map((r, j) => j === i ? { ...r, answer: e.target.value } : r))} />
                  : a.answer}
              </td>
              <td style={{ width: 70 }}>{!editing && <CopyButton text={a.answer} />}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="actions" style={{ marginTop: 10 }}>
        {editing ? (
          <>
            <button className="btn small" onClick={() => setRows([...rows, { question: "", answer: "", edited: true }])}>+ Add question</button>
            <button className="btn primary small" onClick={save}>Save</button>
            <button className="btn small" onClick={() => { setEditing(false); setRows(job.answers); }}>Cancel</button>
          </>
        ) : <button className="btn small" onClick={() => setEditing(true)}>✎ Edit answers</button>}
      </div>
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
          <a className="btn small" href={`/api/jobs/${job.key}/resume.pdf?download=1`}>⬇ PDF</a></li>
        <li><span className="grow"><strong>Cover letter</strong><div className="muted small">
          {job.has_cover_letter_pdf ? "Ready" : job.asks_cover_letter ? "The posting asks for one. Generate it first." : "Not needed for this posting"}</div></span>
          {job.has_cover_letter_pdf && <a className="btn small" href={`/api/jobs/${job.key}/cover-letter.pdf?download=1`}>⬇ PDF</a>}</li>
        <li><span className="grow"><strong>Form answers</strong><div className="muted small">{job.answers.length} ready to copy in the Form answers tab</div></span></li>
      </ul>
      <div className="actions">
        <button className="btn primary" onClick={() => {
          // open synchronously from the click so the browser doesn't block the new tab
          window.open(job.url, "_blank", "noopener,noreferrer");
          setOpened(true);
        }}>Open application ↗</button>
        <button className="btn success" disabled={!opened} title={opened ? "" : "Open the application first"} onClick={async () => {
          try { await api.post(`/api/jobs/${job.key}/approve`); onDone(); }
          catch (e) { toast((e as Error).message, true); }
        }}>✓ I submitted it: mark applied</button>
        <button className="btn ghost" onClick={onClose}>Cancel</button>
      </div>
    </Modal>
  );
}

function SkipModal({ job, onClose, onDone, toast }: { job: JobT; onClose: () => void; onDone: () => void; toast: (m: string, bad?: boolean) => void }) {
  const [reason, setReason] = useState("");
  const quick = ["Too far / no housing", "Pay too low", "Not my field", "Requires experience I don't have", "Already applied elsewhere"];
  return (
    <Modal title="Skip this job?" onClose={onClose}>
      <p className="muted">It leaves your queue and won't get a resume again. The reason helps you spot patterns later.</p>
      <div className="actions" style={{ margin: "12px 0" }}>
        {quick.map((q) => <button key={q} className={`btn small ${reason === q ? "primary" : ""}`} onClick={() => setReason(q)}>{q}</button>)}
      </div>
      <input style={{ width: "100%" }} placeholder="or type a reason (optional)" value={reason} onChange={(e) => setReason(e.target.value)} />
      <div className="actions" style={{ marginTop: 14 }}>
        <button className="btn danger" onClick={async () => {
          try { await api.post(`/api/jobs/${job.key}/skip`, { reason }); onDone(); }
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
      <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 10 }}>
        <div className="panel tile" style={{ marginTop: 0 }}>
          <div className="label">Keyword coverage</div>
          <div className="value">{report.coverage === null ? "–" : `${report.coverage}%`}</div>
          <div className={`bar ${tone}`}><span style={{ width: `${cov}%` }} /></div>
          <div className="hint">{report.coverage_with_suggestions !== null && `${report.coverage_with_suggestions}% with the suggestions below`}</div>
        </div>
        <div className="panel tile" style={{ marginTop: 0 }}>
          <div className="label">Exact job title</div>
          <div className="value" style={{ fontSize: 18 }}>{report.title.on_resume ? "✓ on resume" : "not named"}</div>
          <div className="hint">“{report.title.title}” · {report.title.note}</div>
        </div>
        <div className="panel tile" style={{ marginTop: 0 }}>
          <div className="label">Bullets with real numbers</div>
          <div className="value">{report.numbers.with_numbers} / {report.numbers.total}</div>
          <div className="hint">Only numbers from your verified facts.</div>
        </div>
      </div>
      <h3 className="sub-head good">On the resume ({report.have.length})</h3>
      {report.have.length ? <p>{report.have.map((k) => <span key={k.term} className="badge good" style={{ margin: "0 6px 6px 0", display: "inline-block" }}>{term(k)}</span>)}</p> : <p className="muted">None.</p>}
      <h3 className="sub-head warn">You have it, the resume says it differently ({report.say_differently.length})</h3>
      {report.say_differently.length ? (
        <ul className="fit-list">{report.say_differently.map((k) => (
          <li key={k.term}><strong>{term(k)}</strong> <span className="muted">{k.suggestion}</span></li>
        ))}</ul>
      ) : <p className="muted">None.</p>}
      <h3 className="sub-head" style={{ color: "var(--muted)" }}>Not in your profile ({report.missing.length})</h3>
      {report.missing.length ? <p>{report.missing.map((k) => <span key={k.term} className="badge" style={{ margin: "0 6px 6px 0", display: "inline-block" }}>{term(k)}</span>)}</p> : <p className="muted">None.</p>}
      <p className="muted small" style={{ marginTop: 12 }}>
        Missing keywords are never added to your resume. If you really have one, add it to your profile and it can be used next time.
        Keywords found by {report.method === "ai" ? "Claude Haiku (checked against the posting text)" : "a keyword scan (AI off)"}.
      </p>
    </>
  );
}
