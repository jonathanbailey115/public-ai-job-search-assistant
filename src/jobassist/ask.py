"""Ask about this job: answer one pasted application question in a few seconds.

Claude gets the posting, the user's profile facts, the resume bullets and cover letter made for
this job, and up to 10 of their approved answers (their voice). The answer is fact-checked with
the same rules as apply-kit drafts (applykit.check_answer). Every ask is stored in
`asked_questions`; approving one saves it to the answer library. Asks never touch the kit.

Used by the dashboard (session) and the browser helper (device token); see web/app.py.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import yaml
from sqlalchemy import select

from .applykit import answer_system, check_answer, norm_question
from .config import Settings
from .db import Store, application_kits, applications, postings
from .llm import AuthFailed, Budget, BudgetExceeded, Claude
from .profile import Profile

log = logging.getLogger("jobassist.ask")

MAX_QUESTION = 2000
MIN_LIMIT, MAX_LIMIT = 50, 10000
MAX_ANSWER = 10000
LIBRARY_EXAMPLES = 10


class AskError(Exception):
    """A refused ask. `status` is the HTTP status the API returns: 400 bad input, 404 no
    such job/ask, 429 budget or rate limit, 502 Claude failed, 503 no or bad API key."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


_HOW_HEARD = re.compile(r"how (?:did )?you (?:hear|find|learn|come across)|where did you "
                        r"(?:hear|find|learn|see)|referral source|^source\??$", re.I)

ASK_RULES = """
ASKING RULES (one pasted question about one job)
- Answer only the question asked, ready to paste into the application form.
- RESUME and COVER LETTER below are what the user is sending for this job; stay consistent with
  them, but cite profile fact ids in "sources", never the resume or letter.
- EARLIER APPROVED ANSWERS show the user's voice. Reuse their wording when it fits; their claims
  still need profile facts.
- If a character limit is given, count characters (spaces included) and stay about 10% under
  it. The limit overrides the usual length guidance.
"""

ASK_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "sources": {"type": "array", "items": {"type": "string"}},
        "cannot_answer": {"type": "string"},
    },
    "required": ["answer", "sources"],
}


def make_claude(store: Store, settings: Settings) -> Claude:
    """A Claude client under the usual caps (built like mail.cmd_mail_check)."""
    if not settings.has_api_key:
        raise AskError("No Claude API key is set, so questions can't be answered.", 503)
    budget = Budget(run_cap=settings.run_budget_usd, month_spent=store.month_spend(),
                    month_cap=settings.monthly_budget_usd,
                    on_usage=lambda **u: store.add_usage(
                        u["model"], u["purpose"], u["input_tokens"], u["output_tokens"],
                        u["cache_read"], u["cache_write"], u["cost"]))
    return Claude(settings.anthropic_api_key, budget)


def ask_view(row: dict) -> dict:
    """The API shape of a stored ask."""
    created = row.get("created")
    answer = row.get("answer") or ""
    return {"id": row["id"], "posting_key": row["posting_key"], "question": row["question"],
            "char_limit": row.get("char_limit"), "answer": answer,
            "sources": row.get("sources") or [], "flags": row.get("flags") or [],
            "chars": len(answer), "reused": bool(row.get("reused")),
            "cannot_answer": row.get("cannot_answer") or None,
            "status": row.get("status") or "draft", "cost": row.get("cost") or 0.0,
            "device": row.get("device"),
            "created": created.isoformat(timespec="seconds") + "Z"
            if hasattr(created, "isoformat") else created}


def validate(question, char_limit) -> tuple[str, int | None]:
    q = str(question or "").strip()
    if not q:
        raise AskError("Paste a question first.")
    if len(q) > MAX_QUESTION:
        raise AskError(f"The question is too long (over {MAX_QUESTION:,} characters).")
    if char_limit in (None, ""):
        return q, None
    if isinstance(char_limit, bool):
        raise AskError("The character limit must be a number.")
    try:
        lim = int(char_limit)
    except (TypeError, ValueError):
        raise AskError("The character limit must be a number.") from None
    if not MIN_LIMIT <= lim <= MAX_LIMIT:
        raise AskError(f"The character limit must be {MIN_LIMIT}-{MAX_LIMIT:,}.")
    return q, lim


def resume_bullets(app_row: dict) -> list[str]:
    """Bullet text of the resume made for this job (its rendered YAML), if any."""
    path = app_row.get("resume_yaml")
    if not path:
        return []
    try:
        p = Path(path)
        if not p.is_file() or p.stat().st_size > 200_000:
            return []
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return []
    out: list[str] = []
    sections = ((data.get("cv") or {}).get("sections") or {}) if isinstance(data, dict) else {}
    for name, entries in sections.items():
        if name == "education" or not isinstance(entries, list):
            continue
        for e in entries:
            if not isinstance(e, dict):
                continue
            head = e.get("name") or " ".join(
                str(x) for x in (e.get("position"), e.get("company")) if x)
            for h in e.get("highlights") or []:
                out.append(f"{head}: {h}" if head else str(h))
    return out


def build_context(store: Store, posting: dict, app_row: dict) -> str:
    parts = [f"POSTING\nCompany: {posting.get('company')}\nTitle: {posting.get('title')}\n"
             f"Location: {posting.get('location') or ''}\n\nDescription:\n"
             f"{(posting.get('description') or '')[:6000]}"]
    bullets = resume_bullets(app_row)
    if bullets:
        parts.append("RESUME (bullets sent for this job)\n"
                     + "\n".join(f"- {b}" for b in bullets)[:5000])
    cover = (app_row.get("cover_letter_text") or "").strip()
    if cover:
        parts.append("COVER LETTER (sent for this job)\n" + cover[:5000])
    lib = store.library_items(LIBRARY_EXAMPLES)
    if lib:
        parts.append("EARLIER APPROVED ANSWERS\n" + "\n\n".join(
            f"Q: {x['question']}\nA: {(x['answer'] or '')[:1500]}" for x in lib))
    return "\n\n".join(parts)


def _call(claude: Claude, settings: Settings, profile: Profile, user: str) -> tuple[dict,
                                                                                    float]:
    return claude.call_tool(
        model=settings.tailor_model, purpose="ask",
        system_static=answer_system(profile) + profile.summary_for_prompt(),
        system_dynamic=ASK_RULES, user=user, tool_name="answer_question",
        tool_description="Return the answer to the question, the profile fact ids it "
                         "relies on, and why when the facts can't answer it.",
        schema=ASK_SCHEMA, max_tokens=2500, reserve=0.02)


def _budget_message(claude: Claude) -> str:
    b = claude.budget
    if b.month_cap - b.month_spent <= b.run_cap:
        return "Monthly Claude budget reached"
    return "Claude budget reached"


def ask_question(store: Store, settings: Settings, profile: Profile, key: str,
                 question: str, char_limit: int | None = None, claude: Claude | None = None,
                 *, fresh: bool = False, device: str | None = None) -> dict:
    """Answer one question about one job, store it as a draft ask and return its view.

    An approved library answer to the same (normalized) question that fits the limit is
    returned without calling Claude (`reused: true`) unless `fresh` is set.
    """
    q, limit = validate(question, char_limit)
    posting = store.get_posting(key)
    if posting is None:
        raise AskError("No such job.", 404)

    if len(q) <= 120 and _HOW_HEARD.search(q):
        # Where the posting came from is known (its source), so no Claude call is needed.
        from types import SimpleNamespace

        from .filters import how_heard

        text = how_heard(SimpleNamespace(source=posting.get("source") or ""),
                         profile.standard_answers)
        aid = store.add_ask(posting_key=key, question=q, char_limit=limit, answer=text,
                            sources=["posting source"], flags=[], reused=False,
                            status="draft", cost=0.0, device=device)
        return ask_view(store.get_ask(aid))

    if not fresh:
        prior = store.library().get(norm_question(q))
        if prior and (limit is None or len(prior) <= limit):
            # an answer approved for another job: check it fits this one, approve again here
            aid = store.add_ask(posting_key=key, question=q, char_limit=limit, answer=prior,
                                sources=[], flags=quick_check(store, profile, key, prior),
                                reused=True, status="draft", cost=0.0, device=device)
            return ask_view(store.get_ask(aid))

    if claude is None:
        claude = make_claude(store, settings)
    app_row = store.get_application(key) or {}
    user = (build_context(store, posting, app_row) + f"\n\nQUESTION\n{q}\n\n"
            + (f"Character limit: {limit} (aim for about {int(limit * 0.9)} or fewer).\n"
               if limit else "")
            + "Answer this question for this job.")

    cost = 0.0
    try:
        data, c = _call(claude, settings, profile, user)
        cost += c
    except BudgetExceeded:
        raise AskError(_budget_message(claude), 429) from None
    except AuthFailed:
        raise AskError("Claude rejected the API key. Check it in Settings.", 503) from None
    except Exception as e:
        log.exception("ask failed")
        raise AskError(f"Claude couldn't answer right now ({type(e).__name__}). "
                       "Try again.", 502) from None

    text = str(data.get("answer") or "").strip()[:MAX_ANSWER]
    sources = [str(s) for s in data.get("sources") or []]
    cannot = str(data.get("cannot_answer") or "").strip()[:500] or None

    if text and limit and len(text) > limit:
        retry = (user + f"\n\nYour previous answer was {len(text)} characters:\n{text}\n\n"
                 f"It must be at most {limit} characters. Rewrite it shorter, about "
                 f"{int(limit * 0.9)} characters, keeping the most relevant facts.")
        try:
            data2, c = _call(claude, settings, profile, retry)
            cost += c
            text2 = str(data2.get("answer") or "").strip()[:MAX_ANSWER]
            if text2:
                text = text2
                sources = [str(s) for s in data2.get("sources") or []]
        except AuthFailed:
            raise AskError("Claude rejected the API key. Check it in Settings.",
                           503) from None
        except Exception as e:  # budget or API trouble: keep the first (paid) answer
            log.warning("ask shorten retry failed: %s", type(e).__name__)

    flags: list[str] = []
    if text:
        posting_text = (f"{posting.get('company')} {posting.get('title')} "
                        f"{posting.get('description') or ''}")
        flags = check_answer(text, sources, profile, posting_text)
        if limit and len(text) > limit:
            flags.append(f"over the {limit}-character limit")
        cannot = None
    elif not cannot:
        cannot = "Your profile facts don't cover this question."

    aid = store.add_ask(posting_key=key, question=q, char_limit=limit, answer=text,
                        sources=sources, flags=flags, cannot_answer=cannot, reused=False,
                        status="draft", cost=round(cost, 5), device=device)
    return ask_view(store.get_ask(aid))


def quick_check(store: Store, profile: Profile, key: str, text: str) -> list[str]:
    """No-Claude fact check for text the user typed or an answer reused from another job: numbers
    and technologies must be in the user's profile or this posting, and no other company's name."""
    if not text.strip():
        return []
    posting = store.get_posting(key) or {}
    posting_text = f"{posting.get('company', '')} {posting.get('title', '')} " \
                   f"{posting.get('description') or ''}"
    ids = [f.id for f in profile.facts.values() if f.usable]
    flags = [x for x in check_answer(text, ids, profile, posting_text)
             if not x.startswith("much longer")]
    here = (posting.get("company") or "").lower()
    for a in store.all_applications():
        other = (a.get("company") or "").strip()
        if other and other.lower() != here and len(other) > 2 and re.search(
                rf"(?<!\w){re.escape(other)}(?!\w)", text, re.I):
            flags.append(f"mentions {other}, a different company")
    return list(dict.fromkeys(flags))


def edit_ask(store: Store, ask_id: int, *, answer: str | None = None,
             approve: bool = False, profile: Profile | None = None) -> dict:
    """Edit an ask's answer and/or approve it (approve = save to the answer library)."""
    row = store.get_ask(ask_id)
    if row is None:
        raise AskError("No such question.", 404)
    values: dict = {}
    text = row.get("answer") or ""
    if answer is not None:
        new = str(answer).strip()[:MAX_ANSWER]
        if new != text:
            text = new
            flags = quick_check(store, profile, row["posting_key"], text) if profile else []
            if row.get("char_limit") and len(text) > row["char_limit"]:
                flags.append(f"over the {row['char_limit']}-character limit")
            values.update(answer=text, flags=flags)
            if row.get("status") == "approved" and not approve:
                values["status"] = "draft"
    if approve:
        if not text:
            raise AskError("Write an answer before approving.")
        values["status"] = "approved"
        store.remember_answer(norm_question(row["question"]), row["question"], text)
    if values:
        store.update_ask(ask_id, **values)
    return ask_view(store.get_ask(ask_id))


# ------------------------------------------------------------------ browser helper: which job?
# The helper extension sends the URL of the application form the user is on; these find the job.

RECENT_STATUSES = ("prepared", "applied", "assessment", "interviewing")
# Latest browser helper version; keep equal to tools/browser_helper/manifest.json "version"
# (a test checks). The helper compares itself with this and shows "Update available".
EXTENSION_VERSION = "1.1.0"
# Hosts shared by many companies: the first path segment (the company's board) is part of
# the "site", so a Greenhouse page doesn't match every Greenhouse job.
SHARED_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "smartrecruiters.com",
                "workable.com", "bamboohr.com", "jobvite.com")
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_PATH_IDS = (
    re.compile(r"/jobs?/(\d{3,})(?=[/?#]|$)", re.I),  # greenhouse jobs/<id>, icims jobs/<n>
    re.compile(r"/jobs/details/(\d{3,})(?=[/?#]|$)", re.I),  # paylocity
    re.compile(r"_((?:[A-Z]{1,4}-?)?\d{3,}(?:-\d+)?)(?=[/?#]|$)"),  # workday _R123, _JR-0042
)


def _parse(url: str):
    try:
        u = urlsplit(str(url or "").strip())
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname:
        return None
    return u


def _host(u) -> str:
    h = (u.hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _site(u) -> str:
    """Host, plus the company segment on shared ATS hosts (boards.greenhouse.io/acme)."""
    h = _host(u)
    for shared in SHARED_HOSTS:
        if h == shared or h.endswith("." + shared):
            seg = next((s for s in u.path.split("/") if s), "")
            # job-boards.greenhouse.io and boards.greenhouse.io are the same board
            return f"{shared}/{seg.lower()}"
    return h


def job_ids(url: str) -> set[str]:
    """Job ids that are obvious in a posting/form URL (Greenhouse gh_jid and jobs/<id>,
    Lever/Ashby uuids, Workday _R123 reqs, iCIMS jobs/<n>, Paylocity Jobs/Details/<n>)."""
    u = _parse(url)
    if u is None:
        return set()
    ids = {m.lower() for m in _UUID.findall(u.path)}
    for rx in _PATH_IDS:
        ids.update(rx.findall(u.path))
    for k, v in parse_qsl(u.query):
        if k.lower() in ("gh_jid", "jobid", "job_id", "jid") and len(v) >= 3:
            ids.add(v)
    return ids


def _app_rows(store: Store) -> list[dict]:
    """Jobs with an application row (any status but skipped), newest update first."""
    with store.engine.begin() as c:
        rows = c.execute(
            select(postings.c.key, postings.c.company, postings.c.title, postings.c.url,
                   applications.c.status, applications.c.updated,
                   application_kits.c.form_url)
            .select_from(applications
                         .join(postings, postings.c.key == applications.c.posting_key)
                         .outerjoin(application_kits,
                                    application_kits.c.posting_key == postings.c.key))
            .where(applications.c.status != "skipped")
            .order_by(applications.c.updated.desc(), applications.c.id.desc())).all()
    return [dict(r._mapping) for r in rows]


def _job_view(r: dict) -> dict:
    return {"key": r["key"], "company": r["company"], "title": r["title"],
            "status": r["status"]}


def _strong_ids(url: str) -> set[str]:
    """Ids specific enough to match across hosts: uuids and Greenhouse gh_jid (a company
    site embedding its Greenhouse form)."""
    u = _parse(url)
    if u is None:
        return set()
    ids = {m.lower() for m in _UUID.findall(u.path)}
    ids.update(v for k, v in parse_qsl(u.query) if k.lower() == "gh_jid" and v.isdigit())
    return ids


def _rank(page, page_ids: set[str], strong: set[str], job_url: str | None) -> int:
    """3 = same site and the job's id or path is in the page URL, 2 = the job's uuid or
    Greenhouse id on another host (embedded form), 1 = same site only, 0 = unrelated."""
    u = _parse(job_url or "")
    if u is None:
        return 0
    ids = job_ids(job_url or "")
    if _site(u) == _site(page):
        path = u.path.rstrip("/").lower()
        hit = bool(ids & page_ids) or (len(path) > 1 and path in page.path.lower())
        return 3 if hit else 1
    return 2 if ids & strong else 0


def match_jobs(store: Store, page_url: str, limit: int = 5) -> list[dict]:
    """The jobs the user is most likely applying to on `page_url`, best first (at most `limit`).

    Compared against each job's posting URL and its kit's form URL. Same site with the
    job's id or path in the page URL ranks first, then the same id on another host
    (an embedded Greenhouse form), then same site only, newest update first. Only jobs
    with an application row (not skipped) are considered; an unrelated site gives [].
    """
    page = _parse(page_url)
    if page is None:
        return []
    page_ids, strong = job_ids(page_url), _strong_ids(page_url)
    scored = []
    for i, r in enumerate(_app_rows(store)):
        rank = max(_rank(page, page_ids, strong, r["url"]),
                   _rank(page, page_ids, strong, r["form_url"]))
        if rank:
            scored.append((-rank, i, r))  # i keeps newest-updated first within a rank
    scored.sort(key=lambda t: (t[0], t[1]))
    return [_job_view(r) for _, _, r in scored[:max(0, int(limit))]]


def recent_jobs(store: Store, limit: int = 15) -> list[dict]:
    """Up to `limit` jobs the user has prepared or applied to (or is further along with), newest
    update first: the helper's job dropdown."""
    return [_job_view(r) for r in _app_rows(store)
            if r["status"] in RECENT_STATUSES][:limit]
