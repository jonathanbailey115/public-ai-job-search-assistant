"""Dashboard API (FastAPI) and the built React app.

Every /api route except login needs the session cookie; every change (POST/PUT) also needs
the X-CSRF-Token header from /api/me. Nothing here talks to Claude directly: regenerate,
cover letter and "Run now" start the normal CLI in the background (see tasks.py).
"""

from __future__ import annotations

import json
import logging
import re
import time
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
from ..filters import RULES_VERSION, how_heard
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

STATUSES = ["new", "prepared", "applied", "interviewing", "offer", "rejected", "skipped"]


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


def create_app(settings: Settings, *, static_dir: Path | None = None,
               task_command: list[str] | None = None) -> FastAPI:
    store = Store(settings.db_path)
    state_dir = Path(settings.db_path).parent
    sessions = Sessions(load_secret(settings.dashboard_secret, state_dir))
    limiter = LoginLimiter()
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
        details = _json(score.get("details"), {}) if score else {}
        app_row = app_row or {}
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
            "commute_minutes": details.get("commute_minutes"),
            "needs_housing": bool(details.get("needs_housing")),
            "housing_support": details.get("housing_support"),
            "pay_min_hourly": details.get("pay_min_hourly"),
            "pay_max_hourly": details.get("pay_max_hourly"),
            "pay_note": details.get("pay_note"),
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
                       postings.c.first_seen).where(postings.c.key.in_(keys))).all()} \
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
        posting_or_404(key)
        reason = (str(body.get("reason") or "").strip() or None)
        store.set_status(key, "skipped", reason)
        return {"ok": True, "status": "skipped"}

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
