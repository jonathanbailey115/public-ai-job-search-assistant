"""Email tracking (Phase 3): read the job-search Gmail, match messages to applications and
update their status. See docs/APPLYING.md and docs/HOW_IT_WORKS.md.

Read-only by construction: the mailbox is opened with EXAMINE (imaplib readonly=True) and
messages are fetched with BODY.PEEK, so nothing is marked read, moved or deleted. There is no
code that sends mail. Only job-related messages are stored, as metadata plus a 500-character
snippet (removed after 180 days).

Pipeline per message: prefilter (no cost) -> match to an application -> classify (Claude
Haiku, or keyword rules without a key) -> status update when confident and matched, else
the Inbox "check these" list.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import imaplib
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import parseaddr, parsedate_to_datetime

from .collectors.base import html_to_text
from .config import Settings
from .db import Store, now
from .llm import AuthFailed, BudgetExceeded, Claude

log = logging.getLogger("jobassist.mail")

IMAP_HOST = "imap.gmail.com"
MAX_MESSAGES_PER_RUN = 300
MAX_BYTES = 200_000  # partial fetch per message; enough for any job email's text
AUTO_CONFIDENCE = 0.85

ATS_DOMAINS = ("greenhouse.io", "greenhouse-mail.io", "lever.co", "hire.lever.co",
               "ashbyhq.com", "myworkday.com", "myworkdayjobs.com", "workday.com",
               "icims.com", "smartrecruiters.com", "jobvite.com", "taleo.net",
               "successfactors.com", "joinhandshake.com", "handshake.com", "linkedin.com",
               "indeed.com", "indeedemail.com", "bamboohr.com", "breezy.hr", "recruitee.com",
               "workablemail.com", "workable.com", "paylocity.com", "ultipro.com",
               "dayforcehcm.com", "applytojob.com", "hirevue.com", "codesignal.com",
               "hackerrank.com", "codility.com")
_JOB_WORDS = re.compile(r"\b(application|applied|apply|applying|interview|assessment|offer|"
                        r"candidate|candidacy|position|role|recruit\w*|hiring|internship|intern|co-?op|"
                        r"job|career|resume|next steps|coding challenge|phone screen)\b", re.I)

LABELS = ("confirmation", "rejection", "interview", "assessment", "offer",
          "recruiter_outreach", "job_alert", "other")
# status each label moves a matched application to (when confident)
LABEL_STATUS = {"confirmation": "applied", "rejection": "rejected",
                "interview": "interviewing", "assessment": "assessment", "offer": "offer"}
# statuses only ever move forward automatically
RANK = {"new": 0, "prepared": 1, "applied": 2, "assessment": 3, "interviewing": 4,
        "offer": 5}
PING_LABELS = {"interview": "📅 Interview", "assessment": "📝 Assessment", "offer": "🎉 Offer"}


def mail_configured(settings: Settings) -> bool:
    return bool(settings.mail_enabled and settings.gmail_imap_user
                and settings.gmail_imap_app_password)


# ------------------------------------------------------------------ message parsing
@dataclass
class Message:
    uid: int
    message_id: str
    from_name: str
    from_addr: str
    subject: str
    date: datetime | None
    text: str

    @property
    def domain(self) -> str:
        return self.from_addr.rsplit("@", 1)[-1].lower() if "@" in self.from_addr else ""


_QUOTE_START = re.compile(r"^(On .{5,120} wrote:|-{2,} ?Original Message|From: .+@)", re.M)


def clean_text(text: str) -> str:
    """Plain text without quoted replies; whitespace collapsed."""
    m = _QUOTE_START.search(text or "")
    if m:
        text = text[: m.start()]
    lines = [ln for ln in (text or "").splitlines() if not ln.lstrip().startswith(">")]
    return re.sub(r"\s+", " ", "\n".join(lines)).strip()


def parse_message(uid: int, raw: bytes) -> Message:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    name, addr = parseaddr(str(msg.get("From") or ""))
    try:
        when = parsedate_to_datetime(str(msg.get("Date")))
        if when.tzinfo:
            when = when.astimezone(UTC).replace(tzinfo=None)
    except (TypeError, ValueError):
        when = None
    plain, html = "", ""
    try:
        for part in msg.walk():
            ctype = part.get_content_type()
            if part.get_content_maintype() == "multipart" or part.get_filename():
                continue
            if ctype == "text/plain" and not plain:
                plain = part.get_content()
            elif ctype == "text/html" and not html:
                html = part.get_content()
    except Exception:  # truncated or odd MIME: use what we have
        log.debug("MIME parse problem in uid %s", uid, exc_info=True)
    text = plain or html_to_text(html)
    mid = str(msg.get("Message-ID") or "").strip() or f"<uid-{uid}@local>"
    return Message(uid=uid, message_id=mid, from_name=name or "", from_addr=addr or "",
                   subject=" ".join(str(msg.get("Subject") or "").split()), date=when,
                   text=clean_text(text))


# ------------------------------------------------------------------ prefilter + match
def company_tokens(company: str) -> list[str]:
    """'Example Co, Inc.' -> ['example co', 'example'] (useful forms of a company name)."""
    c = re.sub(r"[^a-z0-9& ]+", " ", (company or "").lower())
    c = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|group|holdings|the|plc)\b", " ",
               c)
    c = " ".join(c.split())
    out = [c] if len(c) >= 3 else []
    first = c.split(" ")[0] if c else ""
    if len(first) >= 4 and first not in out:
        out.append(first)
    return out


def _has_phrase(phrase: str, text: str) -> bool:
    return bool(phrase) and re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])",
                                      text) is not None


def is_job_mail(m: Message, companies: Iterable[str]) -> bool:
    if any(m.domain == d or m.domain.endswith("." + d) for d in ATS_DOMAINS):
        return True
    hay = f"{m.from_name} {m.subject} {m.text[:500]}".lower()
    if any(_has_phrase(t, hay) for c in companies for t in company_tokens(c)):
        return bool(_JOB_WORDS.search(f"{m.subject} {m.text[:1500]}"))
    return bool(_JOB_WORDS.search(m.subject)) and bool(
        re.search(r"\b(application|interview|candidate|offer|assessment|position)\b",
                  f"{m.subject} {m.text[:800]}", re.I))


def _norm_title(t: str) -> str:
    t = re.sub(r"\(.*?\)|[-–—,/|].*$", "", (t or "").lower())
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", t).split())


def match_application(m: Message, apps: list[dict]) -> tuple[dict | None, int]:
    """Best application for this email and its score; None unless clearly ahead."""
    hay = f"{m.from_name} {m.subject} {m.text[:3000]}".lower()
    scored = []
    for a in apps:
        s = 0
        toks = company_tokens(a.get("company") or "")
        dom = m.domain.split(".")
        if toks and any(t.replace(" ", "") in dom for t in toks):
            s += 50
        if any(_has_phrase(t, hay) for t in toks):
            s += 30
        title = _norm_title(a.get("title") or "")
        if title and len(title) > 6 and title in hay:
            s += 20
        ext = str(a.get("external_id") or "")
        if len(ext) >= 5 and ext in hay:
            s += 40
        applied = a.get("applied_at")
        if applied and m.date and timedelta(0) <= m.date - applied <= timedelta(days=60):
            s += 10
        if s:
            scored.append((s, a))
    if not scored:
        return None, 0
    scored.sort(key=lambda x: -x[0])
    best, app = scored[0]
    runner = scored[1][0] if len(scored) > 1 else 0
    if best >= 60 and best - runner >= 20:
        return app, best
    return None, best


# ------------------------------------------------------------------ classification
@dataclass
class Classified:
    label: str
    confidence: float
    company: str | None = None
    job_title: str | None = None
    evidence: str = ""
    action_needed: str | None = None
    deadline: str | None = None
    model: str = "rules"


_RULES = [
    ("offer", re.compile(r"\b(pleased|happy|excited) to (extend|offer) (you )?(an? )?"
                         r"(offer|position)|offer letter|your offer\b", re.I)),
    ("rejection", re.compile(r"(decided|chosen|elected) (not )?to (move|proceed|pursue) "
                             r"(forward )?with other|not (be )?mov(e|ing) forward|"
                             r"unfortunately|regret to inform|will not be (moving|"
                             r"proceeding)|position has been filled|no longer under "
                             r"consideration", re.I)),
    ("assessment", re.compile(r"\b(assessment|coding challenge|online test|hackerrank|"
                              r"codesignal|codility|take-home|skills test)\b", re.I)),
    ("interview", re.compile(r"\b(schedule|invite you to|availability for) (an? |your )?"
                             r"(phone |video |virtual |on-?site )?(interview|screen|call)\b|"
                             r"\binterview (invitation|request)\b", re.I)),
    ("confirmation", re.compile(r"(thank you|thanks) for (applying|your application|your "
                                r"interest)|application (has been )?(received|submitted)|"
                                r"we (have )?received your application", re.I)),
    ("job_alert", re.compile(r"\b(job alert|jobs for you|new jobs|recommended jobs|jobs you "
                             r"may|matches your)\b", re.I)),
]


def classify_rules(m: Message) -> Classified:
    text = f"{m.subject}. {m.text[:2500]}"
    for label, pat in _RULES:
        hit = pat.search(text)
        if hit:
            conf = 0.6 if label in ("rejection", "offer", "interview") else 0.7
            return Classified(label, conf, evidence=hit.group(0)[:120])
    return Classified("other", 0.5)


CLASSIFY_SYSTEM = """You sort emails for a student's job search. Return one label:
confirmation (application received), rejection, interview (an invitation or scheduling
request for an interview or screen), assessment (a test, coding challenge or questionnaire to
complete), offer (an actual job offer), recruiter_outreach (a recruiter reaching out about a
role the user did not apply to), job_alert (automated list of jobs), other.

Rules: never infer an interview from vague "next steps" wording; a rejection needs clear
language; "offer" needs an actual offer of employment, not an offer to interview. Confidence
is 0-1. evidence is a short quote (20 words or fewer) from the email. deadline is an ISO date
only if the email states one."""

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "enum": list(LABELS)},
        "confidence": {"type": "number"},
        "company": {"type": ["string", "null"]},
        "job_title": {"type": ["string", "null"]},
        "evidence": {"type": "string"},
        "action_needed": {"type": ["string", "null"]},
        "deadline": {"type": ["string", "null"]},
    },
    "required": ["label", "confidence", "evidence"],
}


def classify_claude(m: Message, claude: Claude, model: str) -> Classified:
    user = (f"From: {m.from_name} <{m.domain}>\nSubject: {m.subject}\n"
            f"Date: {m.date:%Y-%m-%d}\n\n{m.text[:2000]}" if m.date else
            f"From: {m.from_name} <{m.domain}>\nSubject: {m.subject}\n\n{m.text[:2000]}")
    data, _ = claude.call_tool(
        model=model, purpose="email_classify", system_static=CLASSIFY_SYSTEM,
        system_dynamic="", user=user, tool_name="classify_email",
        tool_description="Classify one job-search email.", schema=CLASSIFY_SCHEMA,
        max_tokens=300)
    label = data.get("label") if data.get("label") in LABELS else "other"
    try:
        conf = max(0.0, min(1.0, float(data.get("confidence") or 0)))
    except (TypeError, ValueError):
        conf = 0.0
    dl = data.get("deadline")
    if dl and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(dl)):
        dl = None
    return Classified(label, conf, data.get("company"), data.get("job_title"),
                      " ".join(str(data.get("evidence") or "").split()[:20]),
                      data.get("action_needed"), dl, model)


# ------------------------------------------------------------------ status changes
def target_status(current: str, label: str) -> str | None:
    """The status this label moves an application to, or None (never backwards)."""
    new = LABEL_STATUS.get(label)
    if new is None or current in ("skipped", "rejected"):
        return None
    if new == "rejected":
        return None if current == "offer" else "rejected"
    if RANK.get(new, 0) <= RANK.get(current, 0):
        return None
    return new


def ping_text(c: Classified, app: dict | None, dashboard_url: str | None) -> str:
    what = PING_LABELS.get(c.label, c.label)
    who = (f"{app['company']}, {app['title']}" if app
           else (c.company or "unknown company") + (f", {c.job_title}" if c.job_title else ""))
    text = f"{what}: {who}."
    if c.deadline:
        text += f" Deadline: {c.deadline}."
    if not app or c.confidence < AUTO_CONFIDENCE:
        text += " (Please check this one.)"
    if dashboard_url:
        text += f" [Inbox]({dashboard_url}/#/inbox)"
    return text


# ------------------------------------------------------------------ follow-ups
def follow_up_draft(app: dict, name: str, days: int) -> tuple[str, str]:
    applied = app.get("applied_at")
    when = f"on {applied:%B} {applied.day}" if applied else f"about {days} days ago"
    subject = f"Following up on my application: {app['title']}"
    body = (f"Hello,\n\nI applied for the {app['title']} position at {app['company']} {when} "
            "and wanted to follow up. I'm still very interested in the role. Please let me "
            "know if there is anything else you need from me.\n\n"
            f"Thank you for your time,\n{name}")
    return subject, body


def suggest_follow_ups(store: Store, name: str, days: int,
                       today: datetime | None = None) -> int:
    today = today or now()
    made = 0
    for a in store.all_applications():
        if a.get("status") != "applied" or not a.get("applied_at"):
            continue
        if today - a["applied_at"] < timedelta(days=days) or store.follow_up(
                a["posting_key"]):
            continue
        if any(e.get("received_at") and e["received_at"] >= a["applied_at"]
               for e in store.emails_for(a["posting_key"])
               if e.get("label") != "confirmation"):
            continue
        subject, body = follow_up_draft(a, name, days)
        store.add_follow_up(a["posting_key"], subject, body)
        made += 1
    return made


# ------------------------------------------------------------------ IMAP
class Mailbox:
    """Read-only Gmail over IMAP."""

    def __init__(self, user: str, app_password: str, folder: str = "INBOX",
                 host: str = IMAP_HOST, factory=imaplib.IMAP4_SSL):
        self.user, self.pw, self.folder, self.host = user, app_password, folder, host
        self.factory = factory
        self.conn = None
        self.uidvalidity: int | None = None

    def __enter__(self):
        self.conn = self.factory(self.host, 993)
        self.conn.login(self.user, self.pw)
        typ, _ = self.conn.select(_quote(self.folder), readonly=True)  # EXAMINE
        if typ != "OK":
            raise RuntimeError(f"can't open folder {self.folder}")
        resp = self.conn.response("UIDVALIDITY")[1]
        try:
            self.uidvalidity = int(resp[0]) if resp and resp[0] else None
        except (TypeError, ValueError):
            self.uidvalidity = None
        return self

    def __exit__(self, *exc):
        with contextlib.suppress(Exception):
            self.conn.logout()

    def search_uids(self, last_uid: int | None, since: datetime) -> list[int]:
        if last_uid:
            typ, data = self.conn.uid("SEARCH", None, f"UID {last_uid + 1}:*")
        else:
            typ, data = self.conn.uid("SEARCH", None, f"SINCE {since:%d-%b-%Y}")
        if typ != "OK":
            return []
        uids = [int(x) for x in (data[0] or b"").split()]
        return [u for u in uids if not last_uid or u > last_uid]

    def fetch(self, uid: int) -> bytes | None:
        typ, data = self.conn.uid("FETCH", str(uid), f"(BODY.PEEK[]<0.{MAX_BYTES}>)")
        if typ != "OK" or not data:
            return None
        for part in data:
            if isinstance(part, tuple) and len(part) == 2:
                return part[1]
        return None


def _quote(folder: str) -> str:
    return folder if folder.isalnum() else '"' + folder.replace('"', '\\"') + '"'


# ------------------------------------------------------------------ the step
@dataclass
class MailStats:
    scanned: int = 0
    job_emails: int = 0
    status_changes: int = 0
    unsure: int = 0
    pinged: int = 0
    follow_ups: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


def process_messages(messages: Iterable[Message], store: Store, *, claude: Claude | None,
                     model: str, ping=None, dashboard_url: str | None = None,
                     stats: MailStats | None = None) -> MailStats:
    stats = stats or MailStats()
    apps = [dict(a, title=a.get("title"), company=a.get("company"))
            for a in store.all_applications()]
    for a in apps:  # external ids help matching ("Req 12345")
        row = store.get_posting(a["posting_key"]) or {}
        a["external_id"] = row.get("external_id")
    companies = [a["company"] for a in apps if a.get("company")]
    for m in messages:
        stats.scanned += 1
        if store.email_seen(m.message_id) or not is_job_mail(m, companies):
            continue
        app, score = match_application(m, apps)
        c = None
        if claude is not None:
            try:
                c = classify_claude(m, claude, model)
            except (AuthFailed, BudgetExceeded):
                raise
            except Exception as e:
                stats.errors.append(f"classify: {type(e).__name__}")
        c = c or classify_rules(m)
        if c.label == "other":
            continue  # not stored
        stats.job_emails += 1
        new_status = None
        auto = (app is not None and c.confidence >= AUTO_CONFIDENCE
                and c.label in LABEL_STATUS)
        if auto:
            new_status = target_status(app.get("status") or "new", c.label)
        reviewed = 1 if (auto or c.label == "job_alert") else 0
        eid = store.add_email(
            message_id=m.message_id, received_at=m.date, from_name=m.from_name[:200],
            from_domain=m.domain, subject=m.subject[:500], snippet=m.text[:500],
            label=c.label, confidence=c.confidence, evidence=c.evidence[:300],
            deadline=c.deadline, action_needed=(c.action_needed or None),
            posting_key=app["posting_key"] if app else None, match_score=score,
            applied_status=new_status, model=c.model, reviewed=reviewed, pinged=0)
        if new_status:
            store.set_status(app["posting_key"], new_status,
                             f"from email: {m.subject[:120]}")
            app["status"] = new_status
            stats.status_changes += 1
        if not reviewed:
            stats.unsure += 1
        if c.label in PING_LABELS and ping is not None and ping(
                ping_text(c, app, dashboard_url)):
            store.update_email(eid, pinged=1)
            stats.pinged += 1
    return stats


def run_mail_step(settings: Settings, store: Store, profile, claude: Claude | None,
                  ping=None, mailbox_factory=None) -> dict:
    from .notify import send_alert

    stats = MailStats()
    folder = settings.mail_folder
    state = store.email_state(folder)
    if ping is None and settings.discord_webhook_url:
        def ping(text: str) -> bool:
            return send_alert(settings.discord_webhook_url, text)
    factory = mailbox_factory or (lambda: Mailbox(settings.gmail_imap_user,
                                                  settings.gmail_imap_app_password, folder))
    try:
        with factory() as box:
            last = state.get("last_uid")
            if state.get("uidvalidity") and box.uidvalidity != state.get("uidvalidity"):
                last = None  # mailbox was reset: rescan the lookback window
            since = now() - timedelta(days=settings.mail_lookback_days)
            uids = box.search_uids(last, since)[-MAX_MESSAGES_PER_RUN:]

            def messages():
                for uid in uids:
                    raw = box.fetch(uid)
                    if raw:
                        yield parse_message(uid, raw)

            process_messages(messages(), store, claude=claude, model=settings.scoring_model,
                             ping=ping, dashboard_url=settings.dashboard_url, stats=stats)
            store.save_email_state(folder, uidvalidity=box.uidvalidity,
                                   last_uid=max(uids) if uids else last,
                                   last_checked=now(), last_error=None)
    except imaplib.IMAP4.error as e:
        msg = str(e)
        hint = (" Check GMAIL_IMAP_USER and the app password in .env."
                if "AUTHENTICATIONFAILED" in msg.upper() or "credentials" in msg.lower()
                else "")
        store.save_email_state(folder, last_checked=now(),
                               last_error=f"IMAP: {msg[:200]}{hint}")
        raise RuntimeError(f"IMAP login or read failed.{hint}") from None
    stats.follow_ups = suggest_follow_ups(store, str(profile.contact.get("name") or ""),
                                          settings.follow_up_days)
    store.prune_snippets(180)
    return stats.as_dict()


def cmd_mail_check(settings: Settings, use_ai: bool = True) -> int:
    from .llm import Budget
    from .profile import load_profile
    from .run import dashboard_overrides

    if not mail_configured(settings):
        print("Email is off: set GMAIL_IMAP_USER and GMAIL_IMAP_APP_PASSWORD in .env.")
        return 1
    store = Store(settings.db_path)
    settings = dashboard_overrides(settings, store)
    profile = load_profile(settings.profile_path)
    claude = None
    if use_ai and settings.has_api_key:
        budget = Budget(run_cap=settings.run_budget_usd, month_spent=store.month_spend(),
                        month_cap=settings.monthly_budget_usd,
                        on_usage=lambda **u: store.add_usage(
                            u["model"], u["purpose"], u["input_tokens"], u["output_tokens"],
                            u["cache_read"], u["cache_write"], u["cost"]))
        claude = Claude(settings.anthropic_api_key, budget)
    try:
        stats = run_mail_step(settings, store, profile, claude)
    except RuntimeError as e:
        print(str(e))
        return 1
    print("Email: " + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in stats.items()
                                if k != "errors"))
    for e in stats.get("errors") or []:
        print("error:", e)
    return 0
