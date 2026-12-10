import { useEffect, useState } from "react";
import { Check, ChevronDown, ChevronRight, MessageSquareText, RotateCw, Sparkles, TriangleAlert, X } from "lucide-react";
import { api } from "../api";
import { CopyButton } from "../components/ui";
import { when } from "../format";

export interface Ask {
  id: number;
  posting_key: string;
  question: string;
  char_limit: number | null;
  answer: string;
  sources: string[];
  flags: string[];
  chars: number;
  reused: boolean;
  cannot_answer: string | null;
  status: "draft" | "approved";
  created: string;
  cost: number;
  device: string | null;
}

type Toast = (m: string, bad?: boolean) => void;

/** "N / limit characters", amber when over; plain "N characters" without a limit. */
export function CharCount({ n, limit }: { n: number; limit: number | null }) {
  const over = limit != null && n > limit;
  return (
    <span className={`ask-count ${over ? "over" : ""}`} aria-live="polite">
      {limit != null ? `${n.toLocaleString()} / ${limit.toLocaleString()} characters` : `${n.toLocaleString()} characters`}
    </span>
  );
}

/** "Ask about this job": paste a question from the form, get an answer from the posting,
 * the user's profile, this job's resume and cover letter and their approved answers. */
export default function AskPanel({ jobKey, asks, toast, onChange }: {
  jobKey: string; asks: Ask[] | null; toast: Toast; onChange: () => void;
}) {
  const [question, setQuestion] = useState("");
  const [limit, setLimit] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Ask | null>(null);
  const [answer, setAnswer] = useState("");
  const [saving, setSaving] = useState(false);
  const [showEarlier, setShowEarlier] = useState(false);

  useEffect(() => { setResult(null); setQuestion(""); setLimit(""); }, [jobKey]);

  const ask = async (fresh = false, q = question, lim = limit) => {
    if (!q.trim() || busy) return;
    setBusy(true);
    try {
      const body: Record<string, unknown> = { question: q.trim() };
      if (lim.trim()) body.char_limit = Number(lim);
      if (fresh) body.fresh = true;
      const r = await api.post<Ask>(`/api/jobs/${jobKey}/ask`, body);
      setResult(r);
      setAnswer(r.answer);
      onChange();
    } catch (e) { toast((e as Error).message, true); }
    finally { setBusy(false); }
  };

  const approve = async () => {
    if (!result) return;
    setSaving(true);
    try {
      const r = await api.post<Ask>(`/api/asks/${result.id}`, { answer, approve: true });
      setResult(r);
      setAnswer(r.answer);
      toast("Saved to your answers.");
      onChange();
    } catch (e) { toast((e as Error).message, true); }
    finally { setSaving(false); }
  };

  const discard = () => { setResult(null); setAnswer(""); };
  const lim = result?.char_limit ?? null;
  const edited = result != null && answer !== result.answer;
  const approved = result?.status === "approved" && !edited;
  // history, newest first; the same question and answer asked again (a reused answer) shows once
  const seen = new Set<string>();
  const earlier = (asks ?? []).filter((a) => {
    if (a.id === result?.id) return false;
    const k = `${a.question.trim().toLowerCase()}\n${a.answer}`;
    if (seen.has(k)) return false;
    seen.add(k);
    return true;
  });

  return (
    <section className="panel ask-panel">
      <div className="panel-head">
        <MessageSquareText size={16} color="var(--accent)" /><h2>Ask about this job</h2>
        <span className="hint">answers from the posting, your profile, this job's resume and cover letter</span>
      </div>
      <div className="panel-body ask-body">
        <form className="ask-form" onSubmit={(e) => { e.preventDefault(); ask(); }}
          onKeyDown={(e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); ask(); } }}>
          <label className="field ask-q">
            <span>Question</span>
            <textarea value={question} onChange={(e) => setQuestion(e.target.value)} disabled={busy}
              placeholder="Paste a question from the application form" />
          </label>
          <div className="ask-controls">
            <label className="field ask-limit">
              <span>Character limit (optional)</span>
              <input type="number" inputMode="numeric" min={50} max={10000} step={50} value={limit}
                onChange={(e) => setLimit(e.target.value)} placeholder="e.g. 1000" disabled={busy} />
            </label>
            <button type="submit" className="btn primary" disabled={busy || !question.trim()}>
              {busy ? <><RotateCw size={16} className="spin" />Writing…</> : <><Sparkles size={16} />Ask</>}
            </button>
            <span className="faint small hide-phone">Ctrl+Enter</span>
          </div>
        </form>

        {result && (
          <div className="ask-result">
            <div className="ask-result-head">
              <span className="muted small ask-result-q">{result.question}</span>
              {approved && <span className="badge good"><Check size={12} />approved</span>}
            </div>
            {result.reused && (
              <div className="callout info">
                <Check size={16} />
                <span className="grow">Your approved answer from before.</span>
                <button className="btn small" disabled={busy} onClick={() => ask(true, result.question, result.char_limit?.toString() ?? "")}>
                  <RotateCw size={14} />Write a new one
                </button>
              </div>
            )}
            {!result.answer && result.cannot_answer && (
              <div className="callout warn"><TriangleAlert size={16} /><span>{result.cannot_answer}</span></div>
            )}
            <textarea className="ask-answer" value={answer} onChange={(e) => setAnswer(e.target.value)}
              aria-label="Answer" placeholder={result.answer ? "" : "Write your own answer here"} />
            <div className="ask-meta">
              <CharCount n={answer.length} limit={lim} />
              {result.sources.length > 0 && <span className="faint small">{result.sources.length} source{result.sources.length === 1 ? "" : "s"} from your profile</span>}
            </div>
            {result.flags.length > 0 && (
              <div className="callout warn ask-flags">
                <TriangleAlert size={16} />
                <div><b>{edited ? "Checked before your edit (saving re-checks it):" : "Check before using:"}</b>
                  <ul>{result.flags.map((f) => <li key={f}>{f}</li>)}</ul>
                </div>
              </div>
            )}
            <div className="actions">
              <CopyButton text={answer} />
              <button className="btn small primary" disabled={!answer.trim() || saving || approved} onClick={approve}>
                <Check size={14} />{approved ? "Approved" : "Approve & save"}
              </button>
              {!result.reused && (
                <button className="btn small" disabled={busy} onClick={() => ask(true, result.question, result.char_limit?.toString() ?? "")}>
                  <RotateCw size={14} />{busy ? "Writing…" : "Write a new one"}
                </button>
              )}
              <button className="btn small ghost" onClick={discard}><X size={14} />Discard</button>
            </div>
          </div>
        )}

        {earlier.length > 0 && (
          <div className="ask-earlier">
            <button className="btn small ghost ask-toggle" aria-expanded={showEarlier} onClick={() => setShowEarlier((v) => !v)}>
              {showEarlier ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
              Earlier questions for this job<span className="badge">{earlier.length}</span>
            </button>
            {showEarlier && (
              <ul className="ask-list">
                {earlier.map((a) => <EarlierAsk key={a.id} a={a} toast={toast} onChange={onChange} />)}
              </ul>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function EarlierAsk({ a, toast, onChange }: { a: Ask; toast: Toast; onChange: () => void }) {
  const approve = async () => {
    try {
      await api.post(`/api/asks/${a.id}`, { approve: true });
      toast("Saved to your answers.");
      onChange();
    } catch (e) { toast((e as Error).message, true); }
  };
  return (
    <li className="ask-item">
      <div className="ask-item-head">
        <span className={`badge ${a.status === "approved" ? "good" : "warn"}`}>{a.status}</span>
        <span className="ask-item-q">{a.question}</span>
        <span className="faint small">{when(a.created)}</span>
      </div>
      {a.answer
        ? <div className="ask-item-a">{a.answer}</div>
        : <div className="faint small">{a.cannot_answer ?? "No answer."}</div>}
      {a.answer && (
        <div className="actions">
          <CopyButton text={a.answer} />
          {a.status === "draft" && <button className="btn small" onClick={approve}><Check size={14} />Approve</button>}
          <CharCount n={a.chars} limit={a.char_limit} />
        </div>
      )}
    </li>
  );
}
