"""SQLite storage via SQLAlchemy Core.

Tables:
  postings      every posting ever seen (dedupe by normalized URL)
  scores        filter + Claude score for a posting
  applications  prepared/submitted applications and their status
  boards        company board slugs to watch (seeded from boards.yaml, auto-learned)
  usage         Claude token usage and cost, for the monthly budget
  runs          one row per finished run (summary JSON for the dashboard)
  events        application status history (applied, interviewing, ...)
  app_settings  settings changed in the dashboard; they override .env
  application_kits, answer_library, apply_attempts, device_tokens   applying (Phase 4)
  asked_questions  questions the user asked about a job (ask.py) and their answers
  email_state, emails, follow_ups                                    email (Phase 3)

Older databases are upgraded in place: missing columns are added on startup (see _migrate).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine

from .models import Posting

metadata = MetaData()

postings = Table(
    "postings", metadata,
    Column("key", String, primary_key=True),
    Column("source", String, nullable=False),
    Column("board", String),
    Column("external_id", String),
    Column("company", String, nullable=False),
    Column("title", String, nullable=False),
    Column("location", String),
    Column("url", Text, nullable=False),
    Column("description", Text),
    Column("posted_at", DateTime),
    Column("first_seen", DateTime, nullable=False),
    Column("raw", Text),
    Column("enriched_at", DateTime),  # full description fetched for a thin listing
    Column("enrich_failed_at", DateTime),  # last failed fetch; retried after a week
)

scores = Table(
    "scores", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("posting_key", String, nullable=False, index=True),
    Column("kept", Integer, nullable=False),
    Column("filter_reasons", Text),
    Column("job_type", String),
    Column("role_family", String),
    Column("location_class", String),
    Column("needs_housing", Integer),
    Column("score", Integer),
    Column("reason", Text),  # one-sentence summary
    Column("strengths", Text),  # JSON list: why it fits
    Column("gaps", Text),  # JSON list: what to address
    Column("co_op", String),
    Column("co_op_reason", Text),
    Column("model", String),
    Column("rules_version", Integer),
    Column("details", Text),  # JSON: pay, work mode, commute, housing (for the dashboard)
    Column("created", DateTime, nullable=False),
)

applications = Table(
    "applications", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("posting_key", String, nullable=False, unique=True),
    Column("status", String, nullable=False),  # prepared | approved | submitted | ...
    Column("resume_path", Text),
    Column("resume_yaml", Text),
    Column("notes", Text),
    Column("created", DateTime, nullable=False),
    Column("updated", DateTime, nullable=False),
    Column("applied_at", DateTime),
    Column("skip_reason", Text),
    Column("user_notes", Text),
    Column("cover_letter_text", Text),
    Column("cover_letter_path", Text),
    Column("cover_letter_notes", Text),
    Column("answers_json", Text),  # edited form answers {question: answer}
    Column("keywords_json", Text),  # ATS keyword report (keywords.keyword_report)
    Column("score", Integer),
    Column("reason", Text),
)

runs = Table(
    "runs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started", DateTime, nullable=False),
    Column("finished", DateTime),
    Column("trigger", String),  # timer | dashboard | cli
    Column("ok", Integer),
    Column("summary", Text),  # JSON from notify.summary_to_dict
)

events = Table(
    "events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("posting_key", String, nullable=False, index=True),
    Column("ts", DateTime, nullable=False),
    Column("status", String, nullable=False),
    Column("note", Text),
)

app_settings = Table(
    "app_settings", metadata,
    Column("key", String, primary_key=True),
    Column("value", Text),
    Column("updated", DateTime, nullable=False),
)

boards = Table(
    "boards", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ats", String, nullable=False),
    Column("slug", String, nullable=False),
    Column("company", String),
    Column("origin", String),  # seed | learned
    Column("added", DateTime, nullable=False),
    Column("consecutive_404", Integer),  # learned boards pause after 3 in a row
    Column("last_404", DateTime),
    Column("last_polled", DateTime),  # rotates learned Workday/iCIMS sites across runs
    UniqueConstraint("ats", "slug"),
)

alerts = Table(
    "alerts", metadata,
    Column("key", String, primary_key=True),
    Column("sent", DateTime, nullable=False),
)

usage = Table(
    "usage", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", DateTime, nullable=False),
    Column("model", String, nullable=False),
    Column("purpose", String),
    Column("input_tokens", Integer),
    Column("output_tokens", Integer),
    Column("cache_read_tokens", Integer),
    Column("cache_write_tokens", Integer),
    Column("cost_usd", Float, nullable=False),
)


# ---- Phase 4: applying ------------------------------------------------------------------
application_kits = Table(
    "application_kits", metadata,
    Column("posting_key", String, primary_key=True),
    Column("ats", String),
    Column("form_url", Text),
    Column("fields_json", Text),  # ordered list of field dicts (applykit.build_fields)
    Column("status", String),  # ready | needs_review | blocked
    Column("blocked_reason", Text),
    Column("form_read", Integer),  # 1 = the form's own questions were read
    Column("form_error", Text),
    Column("captcha", Integer),  # 1 seen, 0 not seen, NULL unknown
    Column("warnings_json", Text),
    Column("created", DateTime, nullable=False),
    Column("updated", DateTime, nullable=False),
)

answer_library = Table(
    "answer_library", metadata,
    Column("question_norm", String, primary_key=True),
    Column("question", Text),
    Column("answer", Text),
    Column("approved_at", DateTime),
    Column("last_used", DateTime),
)

apply_attempts = Table(
    "apply_attempts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("posting_key", String, nullable=False, index=True),
    Column("mode", String, nullable=False),  # local_fill | dry_run | live
    Column("started", DateTime, nullable=False),
    Column("finished", DateTime),
    Column("outcome", String),  # filled | handed_over | submitted | submit_failed | aborted
    Column("abort_reason", Text),
    Column("filled_json", Text),  # field labels filled (no values)
    Column("unfilled_json", Text),
    Column("values_hash", String),  # dry run vs live drift check
    Column("screenshots_json", Text),
    Column("approved_at", DateTime),  # live only: when the user clicked Approve & submit
    Column("device", String),
)

device_tokens = Table(
    "device_tokens", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", String, nullable=False),
    Column("token_hash", String, nullable=False, unique=True),
    Column("created", DateTime, nullable=False),
    Column("last_used", DateTime),
    Column("revoked", DateTime),
)

asked_questions = Table(
    "asked_questions", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("posting_key", String, nullable=False, index=True),
    Column("question", Text, nullable=False),
    Column("char_limit", Integer),
    Column("answer", Text),
    Column("sources_json", Text),
    Column("flags_json", Text),
    Column("cannot_answer", Text),
    Column("reused", Integer),  # 1 = taken from the answer library, no Claude call
    Column("status", String, nullable=False),  # draft | approved
    Column("cost", Float),
    Column("device", String),  # device name when asked from the browser helper
    Column("created", DateTime, nullable=False),
    Column("updated", DateTime, nullable=False),
)

# ---- Phase 3: email -------------------------------------------------------------------
email_state = Table(
    "email_state", metadata,
    Column("folder", String, primary_key=True),
    Column("uidvalidity", Integer),
    Column("last_uid", Integer),
    Column("last_checked", DateTime),
    Column("last_error", Text),
)

emails = Table(
    "emails", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("message_id", String, nullable=False, unique=True),
    Column("received_at", DateTime),
    Column("from_name", String),
    Column("from_domain", String),
    Column("subject", Text),
    Column("snippet", Text),  # <= 500 characters, removed after 180 days
    Column("label", String),
    Column("confidence", Float),
    Column("evidence", Text),
    Column("deadline", String),
    Column("action_needed", Text),
    Column("posting_key", String, index=True),  # matched application, if any
    Column("match_score", Integer),
    Column("applied_status", String),  # status this email moved the application to
    Column("model", String),
    Column("processed_at", DateTime, nullable=False),
    Column("reviewed", Integer),  # 1 once handled (auto-applied or resolved by the user)
    Column("pinged", Integer),
)

follow_ups = Table(
    "follow_ups", metadata,
    Column("posting_key", String, primary_key=True),
    Column("draft_text", Text),
    Column("subject", Text),
    Column("created", DateTime, nullable=False),
    Column("status", String),  # suggested | copied | dismissed
)


def now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Store:
    def __init__(self, path: str | Path | None):
        if path is None or str(path) == ":memory:":
            url = "sqlite://"
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            url = f"sqlite:///{path}"
        self.engine: Engine = create_engine(url, future=True)
        metadata.create_all(self.engine)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created (SQLite ALTER TABLE)."""
        with self.engine.begin() as c:
            for table in metadata.sorted_tables:
                have = {row[1] for row in c.exec_driver_sql(f"PRAGMA table_info({table.name})")}
                for col in table.columns:
                    if col.name not in have:
                        ctype = col.type.compile(dialect=self.engine.dialect)
                        c.exec_driver_sql(
                            f"ALTER TABLE {table.name} ADD COLUMN {col.name} {ctype}")

    # postings ---------------------------------------------------------------
    def add_posting_if_new(self, p: Posting) -> bool:
        with self.engine.begin() as c:
            exists = c.execute(select(postings.c.key).where(postings.c.key == p.key)).first()
            if exists:
                return False
            c.execute(insert(postings).values(
                key=p.key, source=p.source, board=p.board, external_id=p.external_id,
                company=p.company, title=p.title, location=p.location, url=p.url,
                description=p.description[:50000], posted_at=p.posted_at, first_seen=now(),
                raw=json.dumps(p.model_dump(mode="json"))[:100000],
            ))
            return True

    def enriched_description(self, key: str) -> str | None:
        with self.engine.begin() as c:
            row = c.execute(select(postings.c.description, postings.c.enriched_at)
                            .where(postings.c.key == key)).first()
        return row[0] if row and row[1] else None

    def enrich_recently_failed(self, key: str, days: int = 7) -> bool:
        with self.engine.begin() as c:
            row = c.execute(select(postings.c.enrich_failed_at)
                            .where(postings.c.key == key)).first()
        return bool(row and row[0] and (now() - row[0]).days < days)

    def save_enrichment(self, key: str, description: str | None) -> None:
        """Store a fetched full description (or record a failed fetch when None)."""
        values = ({"description": description[:50000], "enriched_at": now(),
                   "enrich_failed_at": None} if description else {"enrich_failed_at": now()})
        with self.engine.begin() as c:
            c.execute(update(postings).where(postings.c.key == key).values(**values))

    def posting_count(self) -> int:
        with self.engine.begin() as c:
            return c.execute(select(func.count()).select_from(postings)).scalar_one()

    # scores -----------------------------------------------------------------
    def add_score(self, key: str, **values) -> None:
        values = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                  for k, v in values.items()}
        with self.engine.begin() as c:
            c.execute(insert(scores).values(posting_key=key, created=now(), **values))

    def set_verify(self, key: str, verdict: dict) -> None:
        """Store a Verify result in the posting's latest score details."""
        with self.engine.begin() as c:
            row = c.execute(select(scores.c.id, scores.c.details)
                            .where(scores.c.posting_key == key)
                            .order_by(scores.c.id.desc()).limit(1)).first()
            if row is None:
                return
            try:
                details = json.loads(row.details or "{}") or {}
            except ValueError:
                details = {}
            details["verify"] = verdict
            c.execute(update(scores).where(scores.c.id == row.id)
                      .values(details=json.dumps(details)))

    def unverified_open(self, limit: int = 30) -> list[str]:
        """Kept postings never verified that the user hasn't acted on, best score first."""
        latest = (select(scores.c.posting_key, func.max(scores.c.id).label("id"))
                  .group_by(scores.c.posting_key).subquery())
        with self.engine.begin() as c:
            rows = c.execute(
                select(scores.c.posting_key, scores.c.details, scores.c.score,
                       applications.c.status)
                .join(latest, latest.c.id == scores.c.id)
                .outerjoin(applications, applications.c.posting_key == scores.c.posting_key)
                .where(scores.c.kept == 1)).all()
        out = []
        for key, details, score, status in rows:
            if status not in (None, "new", "prepared"):
                continue
            try:
                if (json.loads(details or "{}") or {}).get("verify"):
                    continue
            except ValueError:
                pass
            out.append((-(score or 0), key))
        return [k for _s, k in sorted(out)[:limit]]

    def latest_score(self, key: str, rules_version: int) -> dict | None:
        """Most recent score row for a posting under the given rules version."""
        with self.engine.begin() as c:
            row = c.execute(select(scores.c.kept, scores.c.model, scores.c.score)
                            .where((scores.c.posting_key == key)
                                   & (scores.c.rules_version == rules_version))
                            .order_by(scores.c.id.desc()).limit(1)).first()
        return dict(row._mapping) if row else None

    # applications -----------------------------------------------------------
    def has_application(self, key: str) -> bool:
        """True once a resume was prepared or the user acted on the posting (applied,
        skipped, ...), so the daily run doesn't prepare it again."""
        with self.engine.begin() as c:
            row = c.execute(select(applications.c.resume_path, applications.c.status)
                            .where(applications.c.posting_key == key)).first()
        return bool(row and (row[0] or row[1] != "new"))

    def add_application(self, key: str, status: str, resume_path: str | None,
                        resume_yaml: str | None, notes: list[str], score: int | None = None,
                        reason: str | None = None) -> None:
        """Create or refresh the prepared application. A regenerated resume keeps the
        status the user already set (applied, skipped, ...)."""
        with self.engine.begin() as c:
            existing = c.execute(select(applications.c.id, applications.c.status)
                                 .where(applications.c.posting_key == key)).first()
            values = dict(resume_path=resume_path, resume_yaml=resume_yaml,
                          notes=json.dumps(notes), updated=now())
            if score is not None:
                values.update(score=score, reason=reason)
            if existing:
                c.execute(update(applications).where(applications.c.posting_key == key)
                          .values(**values))
            else:
                c.execute(insert(applications).values(posting_key=key, created=now(),
                                                      status=status, **values))
                c.execute(insert(events).values(posting_key=key, ts=now(), status=status,
                                                note="resume prepared"))

    def ensure_application(self, key: str) -> None:
        """An application row for a posting the user acts on before a resume exists."""
        with self.engine.begin() as c:
            if c.execute(select(applications.c.id)
                         .where(applications.c.posting_key == key)).first() is None:
                c.execute(insert(applications).values(posting_key=key, status="new",
                                                      notes="[]", created=now(),
                                                      updated=now()))

    def set_status(self, key: str, status: str, note: str | None = None) -> None:
        self.ensure_application(key)
        values: dict = {"status": status, "updated": now()}
        if status == "applied":
            values["applied_at"] = now()
        if status == "skipped":
            values["skip_reason"] = note
        with self.engine.begin() as c:
            c.execute(update(applications).where(applications.c.posting_key == key)
                      .values(**values))
            c.execute(insert(events).values(posting_key=key, ts=now(), status=status,
                                            note=note))

    def skip_postings_on_hosts(self, hosts) -> list[str]:
        """Mark open postings whose link is on a blocked site as skipped. Returns their keys.

        Jobs the user already applied to or moved past "prepared" are left alone."""
        from .filters import blocked_host

        hosts = tuple(h for h in hosts if h)
        with self.engine.connect() as c:
            rows = c.execute(select(postings.c.key, postings.c.url, applications.c.status)
                             .select_from(postings.outerjoin(
                                 applications, applications.c.posting_key == postings.c.key))
                             ).all()
        keys = []
        for key, url, status in rows:
            if status not in (None, "new", "prepared"):
                continue
            site = blocked_host(url, hosts)
            if site:
                self.set_status(key, "skipped", f"blocked site ({site}): pay-to-apply or scam")
                keys.append(key)
        return keys

    def update_application(self, key: str, **values) -> None:
        self.ensure_application(key)
        values = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                  for k, v in values.items()}
        with self.engine.begin() as c:
            c.execute(update(applications).where(applications.c.posting_key == key)
                      .values(updated=now(), **values))

    def get_application(self, key: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(applications)
                            .where(applications.c.posting_key == key)).first()
        return dict(row._mapping) if row else None

    def events_for(self, key: str) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(events).where(events.c.posting_key == key)
                             .order_by(events.c.id)).all()
        return [dict(r._mapping) for r in rows]

    def get_posting(self, key: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(postings).where(postings.c.key == key)).first()
        return dict(row._mapping) if row else None

    def latest_kept_score(self, key: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(scores).where(scores.c.posting_key == key)
                            .order_by(scores.c.id.desc()).limit(1)).first()
        return dict(row._mapping) if row else None

    # runs ---------------------------------------------------------------------
    def start_run(self, trigger: str) -> int:
        with self.engine.begin() as c:
            return c.execute(insert(runs).values(started=now(), trigger=trigger)
                             ).inserted_primary_key[0]

    def finish_run(self, run_id: int, ok: bool, summary: dict | None) -> None:
        with self.engine.begin() as c:
            c.execute(update(runs).where(runs.c.id == run_id).values(
                finished=now(), ok=int(ok), summary=json.dumps(summary or {})))

    def last_runs(self, n: int = 10) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(runs).order_by(runs.c.id.desc()).limit(n)).all()
        out = []
        for r in rows:
            d = dict(r._mapping)
            d["summary"] = json.loads(d["summary"]) if d.get("summary") else None
            out.append(d)
        return out

    # dashboard settings -------------------------------------------------------
    def get_settings(self) -> dict[str, str]:
        with self.engine.begin() as c:
            rows = c.execute(select(app_settings.c.key, app_settings.c.value)).all()
        return {k: v for k, v in rows}

    def put_setting(self, key: str, value: str | None) -> None:
        with self.engine.begin() as c:
            c.execute(app_settings.delete().where(app_settings.c.key == key))
            if value not in (None, ""):
                c.execute(insert(app_settings).values(key=key, value=str(value),
                                                      updated=now()))

    # boards -----------------------------------------------------------------
    def add_board(self, ats: str, slug: str, company: str | None, origin: str) -> bool:
        slug = slug.strip()
        if ats != "workday":  # Workday site names are case-sensitive ("tenant.wdN/Site")
            slug = slug.lower()
        with self.engine.begin() as c:
            hit = c.execute(select(boards.c.id).where(
                (boards.c.ats == ats) & (boards.c.slug == slug))).first()
            if hit:
                return False
            c.execute(insert(boards).values(ats=ats, slug=slug, company=company,
                                            origin=origin, added=now()))
            return True

    def list_boards(self) -> list[tuple[str, str, str | None]]:
        with self.engine.begin() as c:
            rows = c.execute(select(boards.c.ats, boards.c.slug, boards.c.company)
                             .order_by(boards.c.ats, boards.c.slug)).all()
        return [tuple(r) for r in rows]

    def boards_to_poll(self, pause_after: int = 3, retry_days: int = 7
                       ) -> tuple[list[tuple[str, str, str | None, str]], list[str]]:
        """Boards to fetch this run, and "ats/slug" of learned boards paused for 404s.

        A learned board that returned 404 `pause_after` times in a row is skipped until
        `retry_days` have passed since its last 404. Seed boards are always polled.
        """
        with self.engine.begin() as c:
            rows = c.execute(select(boards.c.ats, boards.c.slug, boards.c.company,
                                    boards.c.origin, boards.c.consecutive_404,
                                    boards.c.last_404)
                             .order_by(boards.c.origin.desc(), boards.c.ats,
                                       boards.c.slug)).all()
        poll, paused = [], []
        for ats, slug, company, origin, misses, last in rows:
            if (origin == "learned" and (misses or 0) >= pause_after and last
                    and (now() - last).days < retry_days):
                paused.append(f"{ats}/{slug}")
                continue
            poll.append((ats, slug, company, origin))
        return poll, paused

    def last_polled(self) -> dict[tuple[str, str], datetime | None]:
        with self.engine.begin() as c:
            rows = c.execute(select(boards.c.ats, boards.c.slug, boards.c.last_polled)).all()
        return {(a, s): t for a, s, t in rows}

    def record_board_result(self, ats: str, slug: str, not_found: bool) -> None:
        with self.engine.begin() as c:
            where = (boards.c.ats == ats) & (boards.c.slug == slug)
            c.execute(update(boards).where(where).values(last_polled=now()))
            if not_found:
                cur = c.execute(select(boards.c.consecutive_404).where(where)).scalar() or 0
                c.execute(update(boards).where(where)
                          .values(consecutive_404=cur + 1, last_404=now()))
            else:
                c.execute(update(boards).where(where).values(consecutive_404=0))

    # alerts -----------------------------------------------------------------
    def alert_sent(self, key: str) -> bool:
        with self.engine.begin() as c:
            return c.execute(select(alerts.c.key).where(alerts.c.key == key)).first() is not None

    def mark_alert(self, key: str) -> None:
        if not self.alert_sent(key):
            with self.engine.begin() as c:
                c.execute(insert(alerts).values(key=key, sent=now()))

    # usage ------------------------------------------------------------------
    def add_usage(self, model: str, purpose: str, input_tokens: int, output_tokens: int,
                  cache_read: int, cache_write: int, cost: float) -> None:
        with self.engine.begin() as c:
            c.execute(insert(usage).values(
                ts=now(), model=model, purpose=purpose, input_tokens=input_tokens,
                output_tokens=output_tokens, cache_read_tokens=cache_read,
                cache_write_tokens=cache_write, cost_usd=cost))

    def month_spend(self) -> float:
        start = now().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        with self.engine.begin() as c:
            return float(c.execute(select(func.coalesce(func.sum(usage.c.cost_usd), 0.0))
                                   .where(usage.c.ts >= start)).scalar_one())

    # apply kits (Phase 4) -------------------------------------------------------
    def save_kit(self, key: str, kit: dict, status: str, blocked: str | None) -> None:
        values = dict(ats=kit.get("ats"), form_url=kit.get("form_url"),
                      fields_json=json.dumps(kit.get("fields") or []), status=status,
                      blocked_reason=blocked, form_read=int(bool(kit.get("form_read"))),
                      form_error=kit.get("form_error"),
                      captcha=None if kit.get("captcha") is None else int(kit["captcha"]),
                      warnings_json=json.dumps(kit.get("warnings") or []), updated=now())
        with self.engine.begin() as c:
            if c.execute(select(application_kits.c.posting_key)
                         .where(application_kits.c.posting_key == key)).first():
                c.execute(update(application_kits)
                          .where(application_kits.c.posting_key == key).values(**values))
            else:
                c.execute(insert(application_kits).values(posting_key=key, created=now(),
                                                          **values))

    def get_kit(self, key: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(application_kits)
                            .where(application_kits.c.posting_key == key)).first()
        if not row:
            return None
        d = dict(row._mapping)
        d["fields"] = json.loads(d.pop("fields_json") or "[]")
        d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
        d["captcha"] = None if d.get("captcha") is None else bool(d["captcha"])
        return d

    def kit_statuses(self) -> dict[str, str]:
        with self.engine.begin() as c:
            return {r.posting_key: r.status for r in c.execute(
                select(application_kits.c.posting_key, application_kits.c.status)).all()}

    def set_kit_captcha(self, key: str, seen: bool) -> None:
        with self.engine.begin() as c:
            c.execute(update(application_kits).where(application_kits.c.posting_key == key)
                      .values(captcha=int(seen), updated=now()))

    def library(self) -> dict[str, str]:
        with self.engine.begin() as c:
            return {r.question_norm: r.answer for r in c.execute(
                select(answer_library.c.question_norm, answer_library.c.answer)).all()}

    def remember_answer(self, question_norm: str, question: str, answer: str) -> None:
        with self.engine.begin() as c:
            if c.execute(select(answer_library.c.question_norm)
                         .where(answer_library.c.question_norm == question_norm)).first():
                c.execute(update(answer_library)
                          .where(answer_library.c.question_norm == question_norm)
                          .values(answer=answer, question=question, approved_at=now()))
            else:
                c.execute(insert(answer_library).values(
                    question_norm=question_norm, question=question, answer=answer,
                    approved_at=now()))

    def library_items(self, limit: int = 10) -> list[dict]:
        """Approved library answers (question + answer), most recently approved first."""
        with self.engine.begin() as c:
            rows = c.execute(select(answer_library.c.question, answer_library.c.answer)
                             .order_by(answer_library.c.approved_at.desc())
                             .limit(limit)).all()
        return [dict(r._mapping) for r in rows]

    # asked questions (ask.py) ------------------------------------------------------
    def add_ask(self, **values) -> int:
        values = _ask_values(values)
        values.setdefault("status", "draft")
        with self.engine.begin() as c:
            return c.execute(insert(asked_questions).values(
                created=now(), updated=now(), **values)).inserted_primary_key[0]

    def get_ask(self, ask_id: int) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(asked_questions)
                            .where(asked_questions.c.id == ask_id)).first()
        return _ask(row) if row else None

    def asks_for(self, key: str) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(asked_questions)
                             .where(asked_questions.c.posting_key == key)
                             .order_by(asked_questions.c.id.desc())).all()
        return [_ask(r) for r in rows]

    def update_ask(self, ask_id: int, **values) -> None:
        with self.engine.begin() as c:
            c.execute(update(asked_questions).where(asked_questions.c.id == ask_id)
                      .values(updated=now(), **_ask_values(values)))

    def add_attempt(self, key: str, mode: str, device: str | None = None,
                    approved_at: datetime | None = None) -> int:
        with self.engine.begin() as c:
            return c.execute(insert(apply_attempts).values(
                posting_key=key, mode=mode, started=now(), device=device,
                approved_at=approved_at)).inserted_primary_key[0]

    def finish_attempt(self, attempt_id: int, **values) -> None:
        for k in ("filled", "unfilled", "screenshots"):
            if k in values:
                values[f"{k}_json"] = values.pop(k)
        values = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v)
                  for k, v in values.items()}
        with self.engine.begin() as c:
            c.execute(update(apply_attempts).where(apply_attempts.c.id == attempt_id)
                      .values(finished=now(), **values))

    def get_attempt(self, attempt_id: int) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(apply_attempts)
                            .where(apply_attempts.c.id == attempt_id)).first()
        return _attempt(row) if row else None

    def approve_attempt(self, attempt_id: int) -> None:
        with self.engine.begin() as c:
            c.execute(update(apply_attempts).where(apply_attempts.c.id == attempt_id)
                      .values(approved_at=now()))

    def attempts_for(self, key: str) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(apply_attempts).where(apply_attempts.c.posting_key == key)
                             .order_by(apply_attempts.c.id.desc())).all()
        return [_attempt(r) for r in rows]

    def live_attempts_since(self, since: datetime) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(apply_attempts).where(apply_attempts.c.mode == "live")
                             .where(apply_attempts.c.started >= since)).all()
        return [_attempt(r) for r in rows]

    # device tokens (the Windows filler) -----------------------------------------
    def add_device(self, name: str, token_hash: str) -> int:
        with self.engine.begin() as c:
            return c.execute(insert(device_tokens).values(
                name=name, token_hash=token_hash, created=now())).inserted_primary_key[0]

    def device_by_hash(self, token_hash: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(device_tokens)
                            .where(device_tokens.c.token_hash == token_hash)
                            .where(device_tokens.c.revoked.is_(None))).first()
            if row:
                c.execute(update(device_tokens).where(device_tokens.c.id == row.id)
                          .values(last_used=now()))
        return dict(row._mapping) if row else None

    def devices(self) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(device_tokens.c.id, device_tokens.c.name,
                                    device_tokens.c.created, device_tokens.c.last_used,
                                    device_tokens.c.revoked)
                             .order_by(device_tokens.c.id)).all()
        return [dict(r._mapping) for r in rows]

    def revoke_device(self, device_id: int) -> None:
        with self.engine.begin() as c:
            c.execute(update(device_tokens).where(device_tokens.c.id == device_id)
                      .values(revoked=now()))

    # email (Phase 3) ------------------------------------------------------------------
    def email_state(self, folder: str) -> dict:
        with self.engine.begin() as c:
            row = c.execute(select(email_state).where(email_state.c.folder == folder)).first()
        return dict(row._mapping) if row else {"folder": folder}

    def save_email_state(self, folder: str, **values) -> None:
        with self.engine.begin() as c:
            if c.execute(select(email_state.c.folder)
                         .where(email_state.c.folder == folder)).first():
                c.execute(update(email_state).where(email_state.c.folder == folder)
                          .values(**values))
            else:
                c.execute(insert(email_state).values(folder=folder, **values))

    def email_seen(self, message_id: str) -> bool:
        with self.engine.begin() as c:
            return c.execute(select(emails.c.id)
                             .where(emails.c.message_id == message_id)).first() is not None

    def add_email(self, **values) -> int:
        with self.engine.begin() as c:
            return c.execute(insert(emails).values(processed_at=now(), **values)
                             ).inserted_primary_key[0]

    def update_email(self, email_id: int, **values) -> None:
        with self.engine.begin() as c:
            c.execute(update(emails).where(emails.c.id == email_id).values(**values))

    def get_email(self, email_id: int) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(emails).where(emails.c.id == email_id)).first()
        return dict(row._mapping) if row else None

    def list_emails(self, *, unreviewed: bool | None = None, limit: int = 100) -> list[dict]:
        q = select(emails).order_by(emails.c.received_at.desc()).limit(limit)
        if unreviewed is True:
            q = q.where(func.coalesce(emails.c.reviewed, 0) == 0)
        with self.engine.begin() as c:
            return [dict(r._mapping) for r in c.execute(q).all()]

    def emails_for(self, key: str) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(emails).where(emails.c.posting_key == key)
                             .order_by(emails.c.received_at)).all()
        return [dict(r._mapping) for r in rows]

    def prune_snippets(self, days: int = 180) -> int:
        from datetime import timedelta

        cutoff = now() - timedelta(days=days)
        with self.engine.begin() as c:
            return c.execute(update(emails).where(emails.c.received_at < cutoff)
                             .where(emails.c.snippet.is_not(None))
                             .values(snippet=None)).rowcount

    def follow_up(self, key: str) -> dict | None:
        with self.engine.begin() as c:
            row = c.execute(select(follow_ups).where(follow_ups.c.posting_key == key)).first()
        return dict(row._mapping) if row else None

    def add_follow_up(self, key: str, subject: str, text: str) -> None:
        with self.engine.begin() as c:
            c.execute(insert(follow_ups).values(posting_key=key, subject=subject,
                                                draft_text=text, created=now(),
                                                status="suggested"))

    def set_follow_up(self, key: str, status: str) -> None:
        with self.engine.begin() as c:
            c.execute(update(follow_ups).where(follow_ups.c.posting_key == key)
                      .values(status=status))

    def open_follow_ups(self) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(follow_ups).where(follow_ups.c.status == "suggested")
                             .order_by(follow_ups.c.created.desc())).all()
        return [dict(r._mapping) for r in rows]

    def all_applications(self) -> list[dict]:
        with self.engine.begin() as c:
            rows = c.execute(select(applications, postings.c.company, postings.c.title,
                                    postings.c.url)
                             .join(postings, postings.c.key == applications.c.posting_key)
                             ).all()
        return [dict(r._mapping) for r in rows]


def _attempt(row) -> dict:
    d = dict(row._mapping)
    for k in ("filled_json", "unfilled_json", "screenshots_json"):
        d[k.removesuffix("_json")] = json.loads(d.pop(k) or "[]")
    return d


def _ask_values(values: dict) -> dict:
    out = dict(values)
    for k in ("sources", "flags"):
        if k in out:
            out[f"{k}_json"] = json.dumps(out.pop(k) or [])
    if "reused" in out:
        out["reused"] = int(bool(out["reused"]))
    return out


def _ask(row) -> dict:
    d = dict(row._mapping)
    for k in ("sources_json", "flags_json"):
        d[k.removesuffix("_json")] = json.loads(d.pop(k) or "[]")
    d["reused"] = bool(d.get("reused"))
    return d
