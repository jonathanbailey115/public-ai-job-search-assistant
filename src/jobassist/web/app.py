"""Dashboard API (FastAPI) and the built React app.

Every /api route except login needs the session cookie; every change (POST/PUT) also needs
the X-CSRF-Token header from /api/me. Regenerate, cover letter and "Run now" start the
normal CLI in the background (see tasks.py); the one direct Claude call is "Ask about this
job" (ask.py), which answers in the request so it works during a run.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import defaultdict, deque
from datetime import date, datetime
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from ..config import EDITABLE, Settings, apply_overrides, parse_setting
from ..coverletter import asks_for_cover_letter, render_letter
from ..db import Store, applications, events, postings, scores
from ..filters import RULES_VERSION, how_heard, remote_signals
from ..keyexpiry import key_status
from ..models import Posting
from ..profile import load_profile
from .auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    LoginLimiter,
    Sessions,
    csrf_ok,
    load_secret,
    verify_password,
)
from .tasks import Tasks

# Never block a whole job board because of one bad posting on it.
_SHARED_JOB_HOSTS = {"job-boards.greenhouse.io", "boards.greenhouse.io", "jobs.lever.co",
                     "jobs.ashbyhq.com", "linkedin.com", "indeed.com", "app.joinhandshake.com",
                     "myworkdayjobs.com", "icims.com", "smartrecruiters.com"}

STATUSES = ["new", "prepared", "applied", "assessment", "interviewing", "offer", "rejected",
            "skipped"]


def default_static_dir() -> Path:
    """The built React app: $DASHBOARD_STATIC, ./web/dist (the Docker image keeps it at
    /app/web/dist) or the repo's web/dist when running from a checkout."""
    import os

    for candidate in (os.environ.get("DASHBOARD_STATIC"), Path.cwd() / "web" / "dist",
                      Path(__file__).resolve().parents[3] / "web" / "dist"):
        if candidate and (Path(candidate) / "index.html").exists():
            return Path(candidate)
    return Path.cwd() / "web" / "dist"


def _json(value: str | None, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def _iso(value) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds") + "Z"
    if isinstance(value, date):
        return value.isoformat()
    return value


def _pretty_date(value) -> str:
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return f"{d:%B} {d.day}, {d.year}"


def form_answers(p: Posting, profile, edited: dict | None) -> list[dict]:
    """The standard answers an application form usually asks for, plus the user's edits."""
    a = profile.standard_answers
    c = profile.contact
    rows: list[tuple[str, Any]] = [
        ("Legally authorized to work in the United States?",
         a.get("work_authorization")),
        ("Will you now or in the future require visa sponsorship?",
         None if a.get("requires_sponsorship") is None
         else ("Yes" if a.get("requires_sponsorship") else "No")),
        ("Earliest start date", _pretty_date(a["earliest_start_date"])
         if a.get("earliest_start_date") else None),
        ("Do you have reliable transportation?",
         None if a.get("reliable_transportation") is None
         else ("Yes" if a.get("reliable_transportation") else "No")),
        ("Willing to relocate?", a.get("relocate_for_summer_if_housing")),
        ("Desired pay", a.get("desired_pay")),
        ("How did you hear about this position?", how_heard(p, a)),
        ("Email", c.get("email")),
        ("Phone", c.get("phone")),
        ("LinkedIn", f"https://www.linkedin.com/in/{c['linkedin']}" if c.get("linkedin")
         else None),
        ("GitHub / portfolio", f"https://github.com/{c['github']}" if c.get("github")
         else None),
    ]
    edited = edited or {}
    out = []
    for q, ans in rows:
        if ans in (None, ""):
            continue
        out.append({"question": q, "answer": edited.get(q, str(ans)),
                    "edited": q in edited})
    for q, ans in edited.items():  # answers the user added for the posting's own questions
        if q not in {r[0] for r in rows}:
            out.append({"question": q, "answer": ans, "edited": True})
    return out


log = logging.getLogger(__name__)


def explain(score: dict | None) -> tuple[str | None, list[str], list[str]]:
    """(summary, strengths, gaps) for a score row. Older rows only have one `reason` string
    with "Missing: a; b" glued on: split that into the summary and gap bullets."""
    if not score:
        return None, [], []
    reason = (score.get("reason") or "").strip()
    strengths = _json_list(score.get("strengths"))
    gaps = _json_list(score.get("gaps"))
    if not gaps and "Missing:" in reason:
        reason, _, missing = reason.partition("Missing:")
        reason = reason.strip()
        gaps = [g.strip().rstrip(".") for g in missing.split(";") if g.strip()]
    return reason or None, strengths, gaps


def _json_list(v) -> list[str]:
    if not v:
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    try:
        out = json.loads(v)
    except ValueError:
        return []
    return [str(x) for x in out] if isinstance(out, list) else []


def render_png(path: Path) -> bytes:
    """Page 1 of a PDF as PNG bytes (pypdfium2 + Pillow)."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(str(path))
    try:
        img = pdf[0].render(scale=2).to_pil()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        pdf.close()


def png_cache_put(cache: dict, key, value: bytes) -> None:
    if len(cache) > 50:
        cache.clear()
    cache[key] = value


class AskLimiter:
    """At most `limit` asks per `window` seconds per session or device (protects the
    Claude budget). In memory: a restart resets it."""

    def __init__(self, limit: int = 20, window: float = 600.0):
        self.limit, self.window = limit, window
        self.hits: dict[str, deque] = defaultdict(deque)
        self.lock = threading.Lock()

    def allow(self, who: str) -> bool:
        t = time.monotonic()
        with self.lock:
            q = self.hits[who]
            while q and t - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(t)
            return True


def create_app(settings: Settings, *, static_dir: Path | None = None,
               task_command: list[str] | None = None) -> FastAPI:
    store = Store(settings.db_path)
    state_dir = Path(settings.db_path).parent
    sessions = Sessions(load_secret(settings.dashboard_secret, state_dir))
    limiter = LoginLimiter()
    ask_limiter = AskLimiter()
    tasks = Tasks(settings.db_path, state_dir / "dashboard-task.log", task_command)
    output_root = Path(settings.output_dir).resolve()
    png_cache: dict[tuple[str, float], bytes] = {}

    app = FastAPI(title="Job Search Assistant", docs_url=None, redoc_url=None,
                  openapi_url=None)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("X-Frame-Options", "SAMEORIGIN")
        h.setdefault("Content-Security-Policy",
                     "default-src 'self'; img-src 'self' data: blob:; frame-src 'self'; "
                     "object-src 'self'; style-src 'self' 'unsafe-inline'; "
                     "frame-ancestors 'self'; base-uri 'none'; form-action 'self'")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response

    # ---------------------------------------------------------------- helpers
    def eff_settings() -> Settings:
        return apply_overrides(settings, store.get_settings())

    def profile():
        return load_profile(settings.profile_path)

    def session_of(request: Request) -> dict | None:
        return sessions.read(request.cookies.get(SESSION_COOKIE))

    def require_login(request: Request) -> dict:
        if not settings.dashboard_password_hash:
            raise HTTPException(503, "Set DASHBOARD_PASSWORD_HASH in .env (see README).")
        s = session_of(request)
        if s is None:
            raise HTTPException(401, "Please log in.")
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not csrf_ok(
                s, request.headers.get("X-CSRF-Token")):
            raise HTTPException(403, "Missing or wrong CSRF token. Reload the page.")
        return s

    auth = Depends(require_login)

    def posting_or_404(key: str) -> dict:
        row = store.get_posting(key)
        if row is None:
            raise HTTPException(404, "No such posting.")
        return row

    def as_posting(row: dict) -> Posting:
        try:
            p = Posting.model_validate(_json(row.get("raw"), {}))
        except Exception:
            p = Posting(source=row["source"], company=row["company"], title=row["title"],
                        url=row["url"])
        if row.get("description"):
            p = p.model_copy(update={"description": row["description"]})
        return p

    def safe_file(path: str | None) -> Path | None:
        """Only files inside the output folder are ever served."""
        if not path:
            return None
        p = Path(path)
        if not p.is_absolute():
            p = (Path.cwd() / p)
        p = p.resolve()
        if not p.is_file() or not p.is_relative_to(output_root):
            return None
        return p

    def card(posting: dict, score: dict | None, app_row: dict | None) -> dict:
        details = dict(_json(score.get("details"), {}) if score else {})
        app_row = app_row or {}
        # remote jobs whose location line was blank or vague: relabel from title/description
        remote, hybrid = remote_signals(Posting(
            source=posting["source"], company=posting["company"], title=posting["title"],
            url=posting["url"], location=posting.get("location") or "",
            description=posting.get("description") or ""))
        if remote and (details.get("location_class") or (score or {}).get(
                "location_class")) != "remote":
            details.update(location_class="remote", work_mode="remote", needs_housing=False,
                           commute_minutes=None)
        details["hybrid_option"] = bool(details.get("hybrid_option") or hybrid)
        return {
            "key": posting["key"], "company": posting["company"], "title": posting["title"],
            "location": posting.get("location") or "", "url": posting["url"],
            "source": posting["source"], "first_seen": _iso(posting.get("first_seen")),
            "score": (score or {}).get("score"), "reason": explain(score)[0],
            "co_op": (score or {}).get("co_op"), "model": (score or {}).get("model"),
            "role_family": (score or {}).get("role_family"),
            "job_type": (score or {}).get("job_type"),
            "location_class": details.get("location_class") or (score or {}).get(
                "location_class"),
            "work_mode": details.get("work_mode"),
            "hybrid_option": details["hybrid_option"],
            "commute_minutes": details.get("commute_minutes"),
            "needs_housing": bool(details.get("needs_housing")),
            "housing_support": details.get("housing_support"),
            "pay_min_hourly": details.get("pay_min_hourly"),
            "pay_max_hourly": details.get("pay_max_hourly"),
            "pay_note": details.get("pay_note"),
            "verify": details.get("verify"),
            "status": app_row.get("status") or "new",
            "has_resume": bool(safe_file(app_row.get("resume_path"))),
            "has_cover_letter": bool(app_row.get("cover_letter_text")),
            "applied_at": _iso(app_row.get("applied_at")),
            "updated": _iso(app_row.get("updated")),
        }

    def latest_scores_query():
        latest = (select(func.max(scores.c.id).label("id"))
                  .group_by(scores.c.posting_key).subquery())
        return select(scores).where(scores.c.id.in_(select(latest.c.id)))

    def cards(min_score: int = 1, limit: int = 600) -> list[dict]:
        with store.engine.begin() as c:
            srows = {r.posting_key: dict(r._mapping) for r in c.execute(
                latest_scores_query().where(scores.c.kept == 1)
                .where(func.coalesce(scores.c.score, 0) >= min_score)).all()}
            arows = {r.posting_key: dict(r._mapping)
                     for r in c.execute(select(applications)).all()}
            keys = set(srows) | set(arows)
            prows = {r.key: dict(r._mapping) for r in c.execute(
                select(postings.c.key, postings.c.company, postings.c.title,
                       postings.c.location, postings.c.url, postings.c.source,
                       postings.c.first_seen, func.substr(postings.c.description, 1, 3000)
                       .label("description")).where(postings.c.key.in_(keys))).all()} \
                if keys else {}
        out = [card(prows[k], srows.get(k), arows.get(k)) for k in keys if k in prows]
        out.sort(key=lambda x: x["first_seen"] or "", reverse=True)  # newest first...
        out.sort(key=lambda x: (-(x["score"] or 0), x["status"] != "prepared"))  # ...within
        return out[:limit]

    # ---------------------------------------------------------------- auth
    @app.post("/api/login")
    def login(request: Request, response: Response, body: dict = Body(...)):
        if not settings.dashboard_password_hash:
            raise HTTPException(503, "Set DASHBOARD_PASSWORD_HASH in .env (see README).")
        client = request.client.host if request.client else "?"
        if limiter.blocked(client):
            raise HTTPException(429, "Too many failed logins. Wait 15 minutes.")
        if not verify_password(settings.dashboard_password_hash, str(body.get("password", ""))):
            limiter.failed(client)
            time.sleep(0.5)
            raise HTTPException(401, "Wrong password.")
        limiter.reset(client)
        cookie, csrf = sessions.new()
        response.set_cookie(SESSION_COOKIE, cookie, max_age=SESSION_MAX_AGE, httponly=True,
                            samesite="strict", secure=request.url.scheme == "https",
                            path="/")
        return {"ok": True, "csrf": csrf}

    @app.post("/api/logout")
    def logout(response: Response, s: dict = auth):
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(request: Request):
        if not settings.dashboard_password_hash:
            return {"logged_in": False, "configured": False}
        s = session_of(request)
        return {"logged_in": s is not None, "configured": True,
                "csrf": s.get("csrf") if s else None}

    def task_status(lines: int = 60) -> dict:
        """Background-job status plus when the last run finished, for the status pill."""
        st = tasks.status(lines=lines)
        last = next((r for r in store.last_runs(5) if r.get("finished")), None)
        st["last_run_finished"] = _iso(last["finished"]) if last else None
        return st

    # ---------------------------------------------------------------- today
    @app.get("/api/today")
    def today(s: dict = auth):
        eff = eff_settings()
        runs = store.last_runs(5)
        last = next((r for r in runs if r.get("finished")), None)
        summary = (last or {}).get("summary") or {}
        all_cards = cards()
        ready = [c for c in all_cards if c["status"] == "prepared"]
        counts = {k: 0 for k in STATUSES}
        for c in all_cards:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        ks = key_status(settings.anthropic_key_expires)
        busy = tasks.busy()
        return {
            "last_run": None if last is None else {
                "started": _iso(last["started"]), "finished": _iso(last["finished"]),
                "ok": bool(last.get("ok")), "trigger": last.get("trigger"),
                "new": summary.get("new"), "collected": summary.get("collected"),
                "kept": summary.get("kept"), "prepared": summary.get("prepared"),
                "scored_by_ai": summary.get("scored_by_ai"),
                "cost_usd": summary.get("cost_usd"),
                "sources": summary.get("sources") or {},
                "failed_boards": (summary.get("failed_boards") or [])[:20],
                "errors": (summary.get("errors") or [])[:10],
                "worth_a_look": summary.get("worth_a_look") or [],
            },
            "recent_runs": [{"started": _iso(r["started"]), "finished": _iso(r["finished"]),
                             "ok": r.get("ok"), "trigger": r.get("trigger"),
                             # an unfinished row with no lock held was killed (reboot, ^C)
                             "state": ("ok" if r.get("ok") else "failed") if r.get("finished")
                             else ("running" if i == 0 and busy else "stopped"),
                             "prepared": (r.get("summary") or {}).get("prepared"),
                             "new": (r.get("summary") or {}).get("new")}
                            for i, r in enumerate(runs)],
            "ready": ready[:12],
            "counts": counts,
            "spend": {"month": round(store.month_spend(), 4),
                      "cap": eff.monthly_budget_usd},
            "key": {"level": ks.level, "days_left": ks.days_left,
                    "expires": ks.expires.isoformat() if ks.expires else None,
                    "has_key": settings.has_api_key},
            "task": task_status(lines=0),
            "dashboard_url": settings.dashboard_url,
        }

    # ---------------------------------------------------------------- matches
    @app.get("/api/nav")
    def nav(s: dict = auth):
        """Sidebar counts: new matches from the latest run, and emails waiting for you."""
        runs = store.last_runs(1)
        since = _iso(runs[0]["started"]) if runs else None
        new = sum(1 for c in cards(min_score=3) if c["status"] == "new"
                  and since and (c.get("first_seen") or "") >= since)
        return {"new_matches": new, "inbox": len(store.list_emails(unreviewed=True)),
                "busy": bool(tasks.busy())}

    @app.post("/api/jobs/add")
    def add_job(body: dict = Body(...), s: dict = auth):
        """A job you found yourself (Handshake, a careers page...): store it, then score it
        in the background. It's kept whatever the filters say."""
        from ..models import Posting

        url = str(body.get("url") or "").strip()
        company = " ".join(str(body.get("company") or "").split())[:200]
        title = " ".join(str(body.get("title") or "").split())[:300]
        if not re.match(r"^https?://[^\s/]+\.[^\s]+$", url):
            raise HTTPException(400, "Paste the job's link (starting with https://).")
        if not company or not title:
            raise HTTPException(400, "Company and job title are needed.")
        p = Posting(source="manual", company=company, title=title, url=url,
                    location=" ".join(str(body.get("location") or "").split())[:200],
                    description=str(body.get("description") or "").strip()[:50000])
        existed = not store.add_posting_if_new(p)
        if existed and p.description:
            store.save_enrichment(p.key, p.description)
        store.ensure_application(p.key)
        if body.get("applied"):
            store.set_status(p.key, "applied", "added by hand; you'd already applied")
        try:
            task = _start(f"Add job ({company[:20]})", ["add-job", p.key])
        except HTTPException:  # a run is going: save now, score from the job page later
            return {"key": p.key, "existed": existed, "ok": True, "scored": False}
        return {"key": p.key, "existed": existed, "scored": True, **task}

    @app.post("/api/jobs/{key}/score")
    def score_one(key: str, s: dict = auth):
        posting_or_404(key)
        return _start(f"Score ({key[:6]})", ["add-job", key])

    @app.get("/api/matches")
    def matches(min_score: int = 1, s: dict = auth):
        return {"items": cards(min_score=min_score)}

    @app.get("/api/applications")
    def applications_list(s: dict = auth):
        items = [c for c in cards() if c["status"] not in ("new",)]
        with store.engine.begin() as c:
            ev = c.execute(select(events).order_by(events.c.id)).all()
        history: dict[str, list] = {}
        for e in ev:
            history.setdefault(e.posting_key, []).append(
                {"ts": _iso(e.ts), "status": e.status, "note": e.note})
        for it in items:
            it["history"] = history.get(it["key"], [])
        items.sort(key=lambda x: x["updated"] or "", reverse=True)
        return {"items": items, "statuses": STATUSES}

    # ---------------------------------------------------------------- one job
    @app.get("/api/jobs/{key}")
    def job(key: str, s: dict = auth):
        row = posting_or_404(key)
        p = as_posting(row)
        score = store.latest_kept_score(key)
        app_row = store.get_application(key) or {}
        prof = profile()
        c = card(row, score, app_row)
        c.update({
            "description": row.get("description") or "",
            "co_op_reason": (score or {}).get("co_op_reason"),
            "strengths": explain(score)[1], "gaps": explain(score)[2],
            "filter_reasons": _json((score or {}).get("filter_reasons"), []),
            "rules_version": (score or {}).get("rules_version"),
            "current_rules": RULES_VERSION,
            "factcheck_notes": _json(app_row.get("notes"), []),
            "keywords": _json(app_row.get("keywords_json"), None),
            "cover_letter_text": app_row.get("cover_letter_text"),
            "cover_letter_notes": _json(app_row.get("cover_letter_notes"), []),
            "has_cover_letter_pdf": bool(safe_file(app_row.get("cover_letter_path"))),
            "asks_cover_letter": asks_for_cover_letter(row.get("description") or ""),
            "answers": form_answers(p, prof, _json(app_row.get("answers_json"), {})),
            "user_notes": app_row.get("user_notes") or "",
            "skip_reason": app_row.get("skip_reason"),
            "history": [{"ts": _iso(e["ts"]), "status": e["status"], "note": e["note"]}
                        for e in store.events_for(key)],
            "statuses": STATUSES,
            "kit_status": (store.get_kit(key) or {}).get("status"),
            "kit_todo": sum(1 for f in (store.get_kit(key) or {}).get("fields") or []
                            if f.get("status") not in ("ok", "approved")),
            "emails": [{"id": e["id"], "received_at": _iso(e.get("received_at")),
                        "subject": e.get("subject"), "label": e.get("label")}
                       for e in store.emails_for(key)],
            "task": task_status(lines=0),
        })
        return c

    def _file_for(key: str, kind: str) -> Path:
        posting_or_404(key)
        app_row = store.get_application(key) or {}
        path = safe_file(app_row.get("resume_path" if kind == "resume"
                                     else "cover_letter_path"))
        if path is None:
            raise HTTPException(404, "Not generated yet.")
        return path

    def _download_name(key: str, kind: str) -> str:
        row = store.get_posting(key) or {}
        try:
            name = profile().contact.get("name") or ""
        except (OSError, ValueError):
            name = ""
        who = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_") or "My"
        base = f"{who}_{'Resume' if kind == 'resume' else 'Cover_Letter'}"
        company = "".join(ch for ch in (row.get("company") or "") if ch.isalnum())
        return f"{base}_{company}.pdf" if company else f"{base}.pdf"

    @app.get("/api/jobs/{key}/{kind}.pdf")
    def job_pdf(key: str, kind: str, download: int = 0, s: dict = auth):
        if kind not in ("resume", "cover-letter"):
            raise HTTPException(404)
        kind = "resume" if kind == "resume" else "cover"
        path = _file_for(key, kind)
        disp = "attachment" if download else "inline"
        return FileResponse(path, media_type="application/pdf",
                            content_disposition_type=disp,
                            filename=_download_name(key, kind))

    @app.get("/api/jobs/{key}/{kind}.png")
    def job_png(key: str, kind: str, s: dict = auth):
        """Page 1 as an image: phones can't show PDFs inside a page."""
        if kind not in ("resume", "cover-letter"):
            raise HTTPException(404)
        path = _file_for(key, "resume" if kind == "resume" else "cover")
        cache_key = (str(path), path.stat().st_mtime)
        if cache_key not in png_cache:
            try:
                png_cache_put(png_cache, cache_key, render_png(path))
            except Exception as e:  # missing renderer, damaged PDF: the page falls back
                log.warning("PNG preview failed for %s: %s", path, e)
                raise HTTPException(503, "Preview unavailable - open the PDF instead") from e
        return Response(png_cache[cache_key], media_type="image/png")

    @app.post("/api/jobs/{key}/status")
    def set_status(key: str, body: dict = Body(...), s: dict = auth):
        posting_or_404(key)
        status = str(body.get("status", ""))
        if status not in STATUSES:
            raise HTTPException(400, f"Status must be one of {', '.join(STATUSES)}.")
        note = (str(body.get("note") or "").strip() or None)
        store.set_status(key, status, note)
        return {"ok": True, "status": status}

    @app.post("/api/jobs/{key}/approve")
    def approve(key: str, s: dict = auth):
        row = posting_or_404(key)
        store.set_status(key, "applied", "approved in dashboard")
        return {"ok": True, "status": "applied", "apply_url": row["url"]}

    @app.post("/api/jobs/{key}/skip")
    def skip(key: str, body: dict = Body(default={}), s: dict = auth):
        row = posting_or_404(key)
        reason = (str(body.get("reason") or "").strip() or None)
        store.set_status(key, "skipped", reason)
        blocked = None
        if body.get("block_site"):
            from ..filters import host_of

            blocked = host_of(row["url"])
            hosts = (store.get_settings().get("blocked_hosts") or "").split()
            if blocked and blocked not in hosts and blocked not in _SHARED_JOB_HOSTS:
                store.put_setting("blocked_hosts", " ".join([*hosts, blocked]))
            elif not blocked or blocked in _SHARED_JOB_HOSTS:
                blocked = None
            if blocked:
                store.skip_postings_on_hosts((blocked,))
        return {"ok": True, "status": "skipped", "blocked": blocked}

    @app.post("/api/jobs/{key}/verify")
    def verify_job(key: str, s: dict = auth):
        """Check again now, with the company-board and website-age lookups."""
        from ..collectors.base import Fetcher
        from ..run import dashboard_overrides
        from ..verify import Net, verify

        row = posting_or_404(key)
        eff = dashboard_overrides(settings, store)
        fetcher = Fetcher(eff.http_delay_seconds)
        try:
            v = verify(as_posting(row), Net(fetcher, store, 10), eff.blocked_hosts)
        finally:
            fetcher.close()
        store.set_verify(key, v.to_dict())
        return v.to_dict()

    @app.put("/api/jobs/{key}/edits")
    def edits(key: str, body: dict = Body(...), s: dict = auth):
        posting_or_404(key)
        values: dict = {}
        if "user_notes" in body:
            values["user_notes"] = str(body["user_notes"] or "")[:20000]
        if "answers" in body:
            answers = body["answers"] or {}
            if not isinstance(answers, dict):
                raise HTTPException(400, "answers must be an object")
            values["answers_json"] = {str(k)[:300]: str(v)[:5000]
                                      for k, v in answers.items()}
        if "cover_letter_text" in body:
            text = str(body["cover_letter_text"] or "").strip()[:20000]
            values["cover_letter_text"] = text or None
            if text:
                app_row = store.get_application(key) or {}
                old = safe_file(app_row.get("cover_letter_path"))
                row = store.get_posting(key) or {}
                name = old.stem if old else (
                    "".join(ch if ch.isalnum() else "-" for ch in
                            f"{row.get('company', '')}-{row.get('title', '')}")[:50]
                    + f"-{key[:6]}-cover-letter")
                target = output_root / date.today().isoformat() / f"{name}.pdf"
                try:
                    values["cover_letter_path"] = str(render_letter(text, profile(), target))
                except Exception as e:
                    raise HTTPException(500, f"Couldn't render the PDF: {e}") from e
        if not values:
            raise HTTPException(400, "Nothing to save.")
        store.update_application(key, **values)
        return {"ok": True}

    def _start(label: str, args: list[str]) -> dict:
        if not tasks.start(label, args):
            raise HTTPException(409, f"Busy: {tasks.busy()} is running. Try again when it "
                                     f"finishes.")
        return {"ok": True, "task": task_status(lines=0)}

    @app.post("/api/jobs/{key}/regenerate")
    def regenerate(key: str, s: dict = auth):
        posting_or_404(key)
        return _start(f"Regenerate resume ({key[:6]})", ["tailor-one", key])

    @app.post("/api/jobs/{key}/cover-letter")
    def cover_letter(key: str, s: dict = auth):
        posting_or_404(key)
        return _start(f"Cover letter ({key[:6]})", ["cover-letter", key])

    # ---------------------------------------------------------------- ask about this job
    from .. import ask as ask_mod

    def _ask(key: str, body: dict, who: str, device_name: str | None = None) -> dict:
        posting_or_404(key)
        try:
            ask_mod.validate(body.get("question"), body.get("char_limit"))
        except ask_mod.AskError as e:
            raise HTTPException(e.status, str(e)) from None
        if not ask_limiter.allow(who):
            raise HTTPException(429, "Too many questions in 10 minutes. Wait a few minutes.")
        try:
            return ask_mod.ask_question(store, eff_settings(), profile(), key,
                                        body.get("question"), body.get("char_limit"),
                                        fresh=bool(body.get("fresh")), device=device_name)
        except ask_mod.AskError as e:
            raise HTTPException(e.status, str(e)) from None

    def _edit_ask(ask_id: int, body: dict) -> dict:
        answer = body.get("answer")
        if answer is not None and not isinstance(answer, str):
            raise HTTPException(400, "answer must be text")
        try:
            return ask_mod.edit_ask(store, ask_id, answer=answer,
                                    approve=bool(body.get("approve")), profile=profile())
        except ask_mod.AskError as e:
            raise HTTPException(e.status, str(e)) from None

    @app.post("/api/jobs/{key}/ask")
    def job_ask(key: str, body: dict = Body(...), s: dict = auth):
        return _ask(key, body, "dashboard")  # one counter, however many logins

    @app.get("/api/jobs/{key}/asks")
    def job_asks(key: str, s: dict = auth):
        posting_or_404(key)
        return {"items": [ask_mod.ask_view(a) for a in store.asks_for(key)]}

    @app.post("/api/asks/{ask_id}")
    def ask_edit(ask_id: int, body: dict = Body(...), s: dict = auth):
        return _edit_ask(ask_id, body)

    # ---------------------------------------------------------------- runs
    @app.post("/api/run")
    def run_now(s: dict = auth):
        return _start("Run now", ["run"])

    @app.get("/api/run")
    def run_status(s: dict = auth):
        return task_status()

    # ---------------------------------------------------------------- profile
    @app.get("/api/profile")
    def profile_view(s: dict = auth):
        prof = profile()
        entries = []
        for kind in ("education", "experience", "project", "support"):
            for e in prof.entries_of(kind, usable_only=False):
                d = e.data
                entries.append({
                    "id": e.id, "kind": kind, "label": e.label, "usable": e.usable,
                    "position": d.get("position"), "location": d.get("location"),
                    "start": str(d.get("start_date") or ""),
                    "end": str(d.get("end_date") or d.get("end_note") or ""),
                    "technologies": [str(x) for x in d.get("technologies") or []],
                    "url": d.get("url"),
                    "facts": [{"id": f.id, "text": f.text, "tags": f.tags,
                               "usable": f.usable} for f in e.facts],
                })
        skills: dict[str, list] = {}
        for sk in prof.skills.values():
            skills.setdefault(sk.category, []).append({"name": sk.name, "usable": sk.usable})
        answers = {k: v for k, v in prof.standard_answers.items() if not isinstance(v, dict)}
        certs = [{"id": c.id, "display": c.display, "status": c.status}
                 for c in prof.certifications.values()]
        return {"contact": prof.contact, "entries": entries, "skills": skills,
                "answers": answers, "certifications": certs}

    # ---------------------------------------------------------------- applying
    from ..applykit import blocked_reason as kit_blocked
    from ..applykit import kit_status, modes_for, norm_question

    def kit_view(key: str) -> dict:
        row = posting_or_404(key)
        kit = store.get_kit(key)
        app_row = store.get_application(key) or {}
        files = {"resume": bool(safe_file(app_row.get("resume_path"))),
                 "cover_letter": bool(safe_file(app_row.get("cover_letter_path")))}
        out = {"key": key, "company": row["company"], "title": row["title"],
               "posting_url": row["url"], "files": files, "kit": None,
               "autosubmit_enabled": eff_settings().apply_autosubmit,
               "status": app_row.get("status") or "new", "attempts": []}
        if kit:
            out["kit"] = {k: _iso(v) if isinstance(v, datetime) else v
                          for k, v in kit.items()}
            out["modes"] = modes_for(kit["ats"], autosubmit_enabled=out["autosubmit_enabled"],
                                     captcha=kit.get("captcha"))
            out["attempts"] = [{**a, "started": _iso(a["started"]),
                                "finished": _iso(a.get("finished")),
                                "approved_at": _iso(a.get("approved_at"))}
                               for a in store.attempts_for(key)[:10]]
        return out

    @app.get("/api/apply/{key}")
    def apply_get(key: str, s: dict = auth):
        return kit_view(key)

    @app.post("/api/apply/{key}/build")
    def apply_build(key: str, s: dict = auth):
        posting_or_404(key)
        return _start(f"Apply kit ({key[:6]})", ["apply-kit", key])

    @app.post("/api/apply/{key}/field")
    def apply_field(key: str, body: dict = Body(...), s: dict = auth):
        posting_or_404(key)
        kit = store.get_kit(key)
        if kit is None:
            raise HTTPException(404, "Build the apply kit first.")
        fid = str(body.get("id") or "")
        f = next((x for x in kit["fields"] if x["id"] == fid), None)
        if f is None:
            raise HTTPException(404, "No such field.")
        if "value" in body:
            value = body["value"]
            value = None if value in (None, "") else str(value)[:8000]
            if f["options"] and value is not None and value not in f["options"]:
                raise HTTPException(400, "Pick one of the form's options.")
            if value != f.get("value"):
                f["flags"] = []  # the user rewrote it; their words
            f["value"] = value
        if body.get("approve"):
            if f.get("value") in (None, "") and f.get("required"):
                raise HTTPException(400, "Fill in an answer before approving.")
            f["status"] = "approved"
            f["note"] = "Approved by you"
            if f["kind"] in ("custom", "manual") and f.get("value"):
                store.remember_answer(norm_question(f["label"]), f["label"], f["value"])
        elif "value" in body and (f["status"] == "approved"
                                  or (f["status"] == "needs_you" and f.get("value"))):
            f["status"] = "needs_review"
        store.save_kit(key, kit, kit_status(kit["fields"]), kit_blocked(kit["fields"]))
        return kit_view(key)

    @app.post("/api/apply/{key}/submitted")
    def apply_submitted(key: str, s: dict = auth):
        posting_or_404(key)
        store.set_status(key, "applied", "you applied (dashboard)")
        return {"ok": True, "status": "applied"}

    @app.post("/api/apply/{key}/dry-run")
    def apply_dry_run(key: str, s: dict = auth):
        from ..autosubmit import Refused, preflight

        posting_or_404(key)
        try:
            preflight(store, eff_settings(), key)
        except Refused as e:
            raise HTTPException(400, str(e)) from None
        return _start(f"Dry run ({key[:6]})", ["apply-dry-run", key])

    @app.post("/api/apply/{key}/approve-submit")
    def apply_approve_submit(key: str, body: dict = Body(...), s: dict = auth):
        from ..autosubmit import Refused, check_live_allowed

        posting_or_404(key)
        try:
            attempt = int(body.get("attempt"))
        except (TypeError, ValueError):
            raise HTTPException(400, "Which dry run?") from None
        dry = store.get_attempt(attempt)
        if not dry or dry["posting_key"] != key:
            raise HTTPException(404, "No such dry run.")
        store.approve_attempt(attempt)
        try:
            check_live_allowed(store, eff_settings(), key, attempt)
        except Refused as e:
            raise HTTPException(400, str(e)) from None
        return _start(f"Submit ({key[:6]})", ["apply-submit", key, str(attempt)])

    @app.get("/api/apply/{key}/shot/{attempt}/{name}.png")
    def apply_shot(key: str, attempt: int, name: str, s: dict = auth):
        if name not in ("filled", "before-submit", "after-submit"):
            raise HTTPException(404)
        root = (state_dir / "apply").resolve()
        path = (root / key / str(attempt) / f"{name}.png").resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/png")

    # devices (the Windows filler) -------------------------------------------------
    import hashlib
    import secrets

    def _hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    @app.get("/api/devices")
    def devices_list(s: dict = auth):
        return {"items": [{**d, "created": _iso(d["created"]),
                           "last_used": _iso(d.get("last_used")),
                           "revoked": _iso(d.get("revoked"))} for d in store.devices()]}

    @app.post("/api/devices")
    def devices_add(body: dict = Body(default={}), s: dict = auth):
        name = (str(body.get("name") or "").strip() or "Windows PC")[:60]
        token = "jaf_" + secrets.token_urlsafe(32)
        store.add_device(name, _hash_token(token))
        return {"ok": True, "name": name, "token": token}  # shown once, never stored

    @app.delete("/api/devices/{device_id}")
    def devices_revoke(device_id: int, s: dict = auth):
        store.revoke_device(device_id)
        return {"ok": True}

    def require_device(request: Request) -> dict:
        h = request.headers.get("Authorization") or ""
        if not h.startswith("Bearer "):
            raise HTTPException(401, "Missing device token.")
        dev = store.device_by_hash(_hash_token(h[7:].strip()))
        if dev is None:
            raise HTTPException(401, "Unknown or revoked device token.")
        return dev

    device = Depends(require_device)

    @app.get("/api/device/kits")
    def device_kits(d: dict = device):
        items = []
        statuses = store.kit_statuses()
        for key, st in statuses.items():
            row = store.get_posting(key) or {}
            kit = store.get_kit(key) or {}
            app_status = (store.get_application(key) or {}).get("status")
            if app_status in ("applied", "skipped", "rejected"):
                continue
            items.append({"key": key, "status": st, "company": row.get("company"),
                          "title": row.get("title"),
                          "modes": modes_for(kit.get("ats", "other"), autosubmit_enabled=False,
                                             captcha=kit.get("captcha"))})
        return {"items": items}

    @app.get("/api/device/kit/{key}")
    def device_kit(key: str, d: dict = device):
        v = kit_view(key)
        if v["kit"] is None:
            raise HTTPException(404, "No apply kit for this job yet.")
        kit = v["kit"]
        return {"key": key, "company": v["company"], "title": v["title"],
                "ats": kit["ats"], "form_url": kit["form_url"], "status": kit["status"],
                "fields": kit["fields"],
                "modes": modes_for(kit["ats"], autosubmit_enabled=False,
                                   captcha=kit.get("captcha")),
                "files": {"resume": f"/api/device/file/{key}/resume.pdf"
                          if v["files"]["resume"] else None,
                          "cover_letter": f"/api/device/file/{key}/cover-letter.pdf"
                          if v["files"]["cover_letter"] else None},
                "file_names": {"resume": _download_name(key, "resume"),
                               "cover_letter": _download_name(key, "cover-letter")}}

    @app.get("/api/device/file/{key}/{kind}.pdf")
    def device_file(key: str, kind: str, d: dict = device):
        if kind not in ("resume", "cover-letter"):
            raise HTTPException(404)
        return FileResponse(_file_for(key, "resume" if kind == "resume" else "cover"),
                            media_type="application/pdf")

    @app.post("/api/device/attempt/{key}")
    def device_attempt(key: str, body: dict = Body(...), d: dict = device):
        posting_or_404(key)
        if body.get("submitted"):
            store.set_status(key, "applied", f"you submitted it after filling on {d['name']}")
            return {"ok": True}
        aid = store.add_attempt(key, "local_fill", device=d["name"])
        store.finish_attempt(
            aid, outcome="filled", filled=[str(x)[:200] for x in body.get("filled") or []],
            unfilled=[str(x)[:200] for x in (body.get("unfilled") or [])
                      + (body.get("skipped") or [])],
            values_hash=str(body.get("values_hash") or "")[:32])
        if body.get("captcha") is not None:
            store.set_kit_captcha(key, bool(body["captcha"]))
        return {"ok": True}

    @app.post("/api/device/ask")
    def device_ask(body: dict = Body(...), d: dict = device):
        return _ask(str(body.get("key") or ""), body, f"d:{d['id']}", d["name"])

    @app.post("/api/device/asks/{ask_id}")
    def device_ask_edit(ask_id: int, body: dict = Body(...), d: dict = device):
        return _edit_ask(ask_id, body)

    @app.get("/api/device/jobs")
    def device_jobs(url: str = "", d: dict = device):
        """Jobs matching the page the browser helper is on, best first."""
        return {"items": ask_mod.match_jobs(store, url[:4000])}

    @app.get("/api/device/version")
    def device_version(d: dict = device):
        return {"extension": ask_mod.EXTENSION_VERSION}

    @app.get("/api/device/recent-jobs")
    def device_recent_jobs(d: dict = device):
        return {"items": ask_mod.recent_jobs(store)}

    # ---------------------------------------------------------------- email inbox
    from ..mail import LABEL_STATUS, mail_configured, target_status

    def email_view(e: dict) -> dict:
        row = store.get_posting(e["posting_key"]) if e.get("posting_key") else None
        return {"id": e["id"], "received_at": _iso(e.get("received_at")),
                "from_name": e.get("from_name"), "from_domain": e.get("from_domain"),
                "subject": e.get("subject"), "snippet": e.get("snippet"),
                "label": e.get("label"), "confidence": e.get("confidence"),
                "evidence": e.get("evidence"), "deadline": e.get("deadline"),
                "action_needed": e.get("action_needed"), "posting_key": e.get("posting_key"),
                "company": (row or {}).get("company"), "title": (row or {}).get("title"),
                "applied_status": e.get("applied_status"),
                "reviewed": bool(e.get("reviewed"))}

    @app.get("/api/inbox")
    def inbox(s: dict = auth):
        eff = eff_settings()
        state = store.email_state(eff.mail_folder)
        fups = []
        for f in store.open_follow_ups():
            row = store.get_posting(f["posting_key"]) or {}
            fups.append({"key": f["posting_key"], "company": row.get("company"),
                         "title": row.get("title"), "subject": f["subject"],
                         "text": f["draft_text"], "created": _iso(f["created"])})
        all_apps = store.all_applications()
        apps = [{"key": a["posting_key"], "label": f"{a['company']} - {a['title']}"}
                for a in all_apps if a.get("status") not in ("new", "skipped")]
        from datetime import timedelta as _td
        due = sorted(((a["applied_at"] + _td(days=eff.follow_up_days), a) for a in all_apps
                      if a.get("status") == "applied" and a.get("applied_at")
                      and not store.follow_up(a["posting_key"])), key=lambda x: x[0])
        next_due = ({"key": due[0][1]["posting_key"], "company": due[0][1]["company"],
                     "title": due[0][1]["title"], "due": _iso(due[0][0])} if due else None)
        return {"configured": mail_configured(eff),
                "last_checked": _iso(state.get("last_checked")),
                "last_error": state.get("last_error"),
                "unsure": [email_view(e) for e in store.list_emails(unreviewed=True)],
                "recent": [email_view(e) for e in store.list_emails(limit=50)],
                "follow_ups": fups, "applications": apps, "next_follow_up": next_due}

    @app.post("/api/inbox/check")
    def inbox_check(s: dict = auth):
        if not mail_configured(eff_settings()):
            raise HTTPException(400, "Email isn't set up yet (GMAIL_IMAP_USER and "
                                     "GMAIL_IMAP_APP_PASSWORD in .env).")
        return _start("Check email", ["mail-check"])

    @app.post("/api/inbox/{email_id}/resolve")
    def inbox_resolve(email_id: int, body: dict = Body(...), s: dict = auth):
        e = store.get_email(email_id)
        if e is None:
            raise HTTPException(404)
        action = str(body.get("action") or "")
        if action == "not_job":
            store.update_email(email_id, reviewed=1, label="other", snippet=None)
            return {"ok": True}
        if action == "dismiss":
            store.update_email(email_id, reviewed=1)
            return {"ok": True}
        if action != "confirm":
            raise HTTPException(400, "action must be confirm, dismiss or not_job")
        label = str(body.get("label") or e["label"])
        key = str(body.get("posting_key") or e.get("posting_key") or "")
        changes: dict = {"reviewed": 1, "label": label}
        if key:
            posting_or_404(key)
            changes["posting_key"] = key
            if label in LABEL_STATUS:
                cur = (store.get_application(key) or {}).get("status") or "new"
                new = target_status(cur, label)
                if new:
                    store.set_status(key, new, f"from email: {(e.get('subject') or '')[:120]}")
                    changes["applied_status"] = new
        store.update_email(email_id, **changes)
        return {"ok": True}

    @app.post("/api/follow-ups/{key}/{action}")
    def follow_up_action(key: str, action: str, s: dict = auth):
        if action not in ("dismiss", "copied"):
            raise HTTPException(404)
        store.set_follow_up(key, "dismissed" if action == "dismiss" else "copied")
        return {"ok": True}

    # ---------------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings(s: dict = auth):
        overrides = store.get_settings()
        eff = eff_settings()
        items = []
        for name, (_typ, lo, hi, label) in EDITABLE.items():
            items.append({"name": name, "label": label, "min": lo, "max": hi,
                          "value": getattr(eff, name, None),
                          "default": getattr(settings, name, None),
                          "overridden": name in overrides})
        return {"items": items}

    @app.put("/api/settings")
    def put_settings(body: dict = Body(...), s: dict = auth):
        errors = {}
        clean = {}
        for name, raw in body.items():
            try:
                clean[name] = parse_setting(name, raw)
            except ValueError as e:
                errors[name] = str(e)
        if errors:
            return JSONResponse({"ok": False, "errors": errors}, status_code=400)
        for name, value in clean.items():
            store.put_setting(name, None if value is None else str(value))
        return {"ok": True}

    # ---------------------------------------------------------------- frontend
    static = static_dir or default_static_dir()
    if (static / "index.html").exists():
        if (static / "assets").exists():
            app.mount("/assets", StaticFiles(directory=static / "assets"), name="assets")

        @app.get("/", include_in_schema=False)
        def index():
            return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/favicon.svg", include_in_schema=False)
        def favicon():
            path = static / "favicon.svg"
            if not path.exists():
                raise HTTPException(404)
            return FileResponse(path)
    else:
        @app.get("/", include_in_schema=False)
        def index_missing():
            return HTMLResponse("<h1>Dashboard API is running</h1><p>The web app isn't built. "
                                "Run <code>docker compose build</code>.</p>")

    app.state.store = store
    app.state.tasks = tasks
    return app
