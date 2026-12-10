"""Discord webhook summary (or a printed summary in dry runs)."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field, is_dataclass
from pathlib import Path

import httpx

log = logging.getLogger("jobassist.notify")

MAX_EMBEDS = 10  # Discord limit per message
MAX_FILES = 10
MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # stay under Discord's per-message upload limit
COLORS = {5: 0x2E7D32, 4: 0x1565C0, 3: 0x9E9E9E}


@dataclass
class Match:
    company: str
    title: str
    url: str
    location: str
    score: int
    reason: str
    co_op: str
    co_op_reason: str
    needs_housing: bool
    pdf: str | None = None
    notes: list[str] = field(default_factory=list)
    key: str = ""  # posting key, for the dashboard review link
    cover_letter: str | None = None  # cover letter PDF, when the posting asks for one
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)


@dataclass
class SourceStats:
    boards: int = 0  # boards (or lists) requested
    failed: int = 0
    postings: int = 0


def _sources() -> dict[str, SourceStats]:
    return {k: SourceStats() for k in ("greenhouse", "lever", "ashby", "workday", "icims",
                                       "simplify", "adzuna", "jsearch", "usajobs")}


@dataclass
class RunSummary:
    collected: int = 0
    new: int = 0
    kept: int = 0
    scored_by_ai: int = 0
    prepared: int = 0
    learned_boards: int = 0
    cost_usd: float = 0.0
    month_cost_usd: float = 0.0
    errors: list[str] = field(default_factory=list)
    matches: list[Match] = field(default_factory=list)
    dry_run: bool = False
    key_status: str = ""
    auth_failed: bool = False
    alerts: list[str] = field(default_factory=list)
    sources: dict[str, SourceStats] = field(default_factory=_sources)
    failed_boards: list[str] = field(default_factory=list)
    boards_paused: list[str] = field(default_factory=list)
    merged: int = 0  # SimplifyJobs rows matched to the same job on its company board
    pending: int = 0  # postings without a decision under the current rules
    likely_fake: int = 0  # dropped by Verify as likely fake (new postings and older listings)
    left_for_later: int = 0  # passed filters but over MAX_SCORED_PER_RUN; scored next run
    enrich: object = None  # enrich.EnrichStats
    worth_a_look: list[Match] = field(default_factory=list)
    score_spread: dict[int, int] = field(default_factory=dict)  # Claude scores only
    role_mix: dict[str, int] = field(default_factory=dict)  # postings evaluated, by field
    kits: int = 0  # apply kits built this run
    mail: dict = field(default_factory=dict)  # email step stats (mail.run_mail_step)

    def role_mix_line(self) -> str:
        if not self.role_mix:
            return ""
        names = [("it-support", "IT support"), ("networking-security", "networking/security"),
                 ("qa", "QA"), ("ai", "AI"), ("software", "software")]
        parts = [f"{label} {self.role_mix.get(k, 0):,}" for k, label in names]
        return "By field: " + ", ".join(parts)

    def mail_line(self) -> str:
        m = self.mail or {}
        if not m:
            return ""
        parts = [f"{m.get('job_emails', 0)} job emails"]
        if m.get("status_changes"):
            parts.append(f"{m['status_changes']} status updates")
        if m.get("unsure"):
            parts.append(f"{m['unsure']} to check in the Inbox")
        if m.get("follow_ups"):
            parts.append(f"{m['follow_ups']} follow-up drafts")
        return "Email: " + ", ".join(parts)

    def spread_line(self) -> str:
        if not self.score_spread:
            return ""
        parts = [f"{s}/5: {self.score_spread.get(s, 0)}" for s in (5, 4, 3, 2, 1)]
        return "Claude scores: " + ", ".join(parts)
    dashboard_url: str | None = None

    def review_url(self, m: Match) -> str | None:
        return f"{self.dashboard_url}/#/job/{m.key}" if self.dashboard_url and m.key else None

    def source_line(self) -> str:
        parts = []
        for name, st in self.sources.items():
            if not (st.boards or st.postings or st.failed):
                continue
            unit = ("lists" if name == "simplify" else "queries"
                    if name in ("adzuna", "jsearch", "usajobs") else "sites"
                    if name in ("workday", "icims") else "boards")
            fail = f", {st.failed} failed" if st.failed else ""
            parts.append(f"{name} {st.postings:,} ({st.boards} {unit}{fail})")
        line = "Sources: " + "; ".join(parts) if parts else ""
        if self.boards_paused:
            line += ("\nPaused after repeated 404s (retried weekly): "
                     + ", ".join(self.boards_paused[:10]))
        return line

    def pipeline_line(self) -> str:
        e = self.enrich
        text = (f"Evaluated {self.pending:,} postings without a decision under the current "
                f"rules; {self.scored_by_ai} scored by Claude")
        if self.left_for_later:
            text += f", {self.left_for_later} left for the next run"
        if self.likely_fake:
            text += f", {self.likely_fake} hidden as likely fake"
        deferred = getattr(e, "deferred", 0) if e is not None else 0
        if e is not None and (e.fetched or e.from_cache or e.failed or deferred):
            text += (f". Full descriptions: {e.fetched} fetched, {e.from_cache} cached, "
                     f"{e.failed} unavailable")
            if deferred:
                text += f", {deferred} rate-limited (retry next run)"
            if e.skipped_cap:
                text += f", {e.skipped_cap} waiting (fetch cap)"
        return text + "."

    def headline(self) -> str:
        mode = " (dry run)" if self.dry_run else ""
        text = (f"**Job search run{mode}:** {self.new} new postings of {self.collected} seen, "
                f"{self.kept} passed filters, {self.prepared} resumes ready. "
                f"Claude cost ${self.cost_usd:.2f} this run, ${self.month_cost_usd:.2f} this "
                f"month.")
        if self.key_status:
            text += f"\n{self.key_status}."
        if self.source_line():
            text += "\n" + self.source_line()
        if self.role_mix_line():
            text += "\n" + self.role_mix_line()
        if self.pending:
            text += "\n" + self.pipeline_line()
        if self.spread_line():
            text += "\n" + self.spread_line()
        if self.mail_line():
            text += "\n" + self.mail_line()
        if self.auth_failed:
            text += "\n**Claude API key was rejected this run; scoring used keywords only.**"
        if self.dashboard_url:
            text += f"\n[Open dashboard]({self.dashboard_url})"
        return text


def _embed(m: Match, review: str | None = None) -> dict:
    co_op = {"likely": "likely", "check": "check", "no": "no"}.get(m.co_op, m.co_op)
    lines = [clip(m.reason, 300)]
    if m.strengths:
        lines.append("**Fits:** " + "; ".join(clip(x, 90) for x in m.strengths[:2]))
    if m.gaps:
        lines.append("**Gaps:** " + "; ".join(clip(x, 90) for x in m.gaps[:2]))
    lines += [f"**Co-op credit:** {co_op} - {clip(m.co_op_reason, 200)}",
             f"**Location:** {m.location or 'not stated'}"
             + (" (needs housing)" if m.needs_housing else "")]
    if m.pdf:
        lines.append(f"**Resume:** `{Path(m.pdf).name}`")
    if m.cover_letter:
        lines.append(f"**Cover letter:** `{Path(m.cover_letter).name}`")
    if m.notes:
        lines.append(f"**Fact-check:** {len(m.notes)} change(s) - see the resume notes")
    if review:
        lines.append(f"**[Review and apply in the dashboard]({review})**")
    return {
        "title": f"{m.score}/5  {m.title} - {m.company}"[:256],
        "url": m.url,
        "description": "\n".join(lines)[:4000],
        "color": COLORS.get(m.score, 0x9E9E9E),
    }


def clip(text: str, limit: int) -> str:
    """Shorten to a whole sentence (or at least a whole word) with an ellipsis."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    if end >= limit * 0.5:
        return cut[:end + 1].rstrip(";") + " ..."
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + " ..."


def build_payload(summary: RunSummary) -> dict:
    content = summary.headline()
    if summary.errors:
        n = len(summary.errors)
        content += (f"\n{n} fetch problem(s), first {min(n, 3)}: " if n > 3
                    else f"\n{n} fetch problem(s): ") + "; ".join(summary.errors[:3])
    if not summary.matches:
        content += "\nNo new strong matches this run."
    embeds = [_embed(m, summary.review_url(m)) for m in summary.matches[:MAX_EMBEDS]]
    if summary.worth_a_look and len(embeds) < MAX_EMBEDS:
        embeds.append(_worth_a_look_embed(summary.worth_a_look, summary))
    return {"content": content[:2000], "embeds": embeds,
            "allowed_mentions": {"parse": []}}


def _worth_a_look_embed(looks: list[Match], summary: RunSummary | None = None) -> dict:
    lines = []
    for m in looks[:5]:
        review = summary.review_url(m) if summary else None
        lines.append(f"**[{m.title} - {m.company}]({m.url})** ({m.location or 'location n/a'}"
                     f"{', needs housing' if m.needs_housing else ''}; co-op {m.co_op})\n"
                     f"{clip(m.reason, 260)}" + (f" [review]({review})" if review else ""))
    return {"title": "Worth a look (3/5, no resume yet)",
            "description": "\n\n".join(lines)[:4000], "color": COLORS[3]}


def format_text(summary: RunSummary) -> str:
    out = [summary.headline().replace("**", "")]  # headline already has the score spread
    for m in summary.matches:
        out.append(f"\n[{m.score}/5] {m.title} - {m.company} ({m.location})")
        out.append(f"  {m.url}")
        out.append(f"  why: {m.reason}")
        out.append(f"  co-op: {m.co_op} - {m.co_op_reason}"
                   + ("  [needs housing]" if m.needs_housing else ""))
        if m.pdf:
            out.append(f"  resume: {m.pdf}")
        for n in m.notes:
            out.append(f"  fact-check: {n}")
    if summary.worth_a_look:
        out.append("\nWorth a look (3/5, no resume yet):")
        for m in summary.worth_a_look:
            out.append(f"  - {m.title} - {m.company} ({m.location}) {m.url}")
            out.append(f"    why: {m.reason}  co-op: {m.co_op}")
    if summary.failed_boards:
        out.append("\nBoards that failed: " + ", ".join(summary.failed_boards[:20]))
    if summary.alerts:
        out.append(f"\nAlerts sent this run: {len(summary.alerts)}")
    if summary.errors:
        shown = summary.errors[:15]
        more = len(summary.errors) - len(shown)
        out.append("\nErrors: " + "; ".join(shown)
                   + (f"; and {more} more (see the log)" if more else ""))
    return "\n".join(out)


def summary_to_dict(summary: RunSummary) -> dict:
    """JSON-safe copy of a run summary (stored in the runs table for the dashboard)."""
    def conv(v):
        if is_dataclass(v):
            return asdict(v)
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, list):
            return [conv(x) for x in v]
        return v

    out = {k: conv(v) for k, v in summary.__dict__.items()}
    out["errors"] = out.get("errors", [])[:30]
    out["failed_boards"] = out.get("failed_boards", [])[:50]
    return json.loads(json.dumps(out, default=str))


def send_alert(webhook_url: str, text: str) -> bool:
    """A standalone alert message (key expiry, invalid key)."""
    try:
        r = httpx.post(webhook_url, json={"content": text[:2000],
                                          "allowed_mentions": {"parse": []}}, timeout=30)
    except httpx.HTTPError as e:
        log.error("Discord alert failed: %s", e)
        return False
    return r.status_code < 300


def send_discord(webhook_url: str, summary: RunSummary, attach_pdfs: bool = True) -> bool:
    payload = build_payload(summary)
    files = []
    total = 0
    if attach_pdfs:
        for m in summary.matches[:MAX_FILES]:
            if m.pdf and Path(m.pdf).exists():
                size = Path(m.pdf).stat().st_size
                if total + size > MAX_UPLOAD_BYTES:
                    break
                total += size
                files.append(m.pdf)
    try:
        if files:
            multipart = {f"files[{i}]": (Path(p).name, Path(p).read_bytes(), "application/pdf")
                         for i, p in enumerate(files)}
            r = httpx.post(webhook_url, data={"payload_json": json.dumps(payload)},
                           files=multipart, timeout=30)
        else:
            r = httpx.post(webhook_url, json=payload, timeout=30)
    except httpx.HTTPError as e:
        log.error("Discord post failed: %s", e)
        return False
    if r.status_code >= 300:
        log.error("Discord post failed: HTTP %s %s", r.status_code, r.text[:200])
        return False
    return True
