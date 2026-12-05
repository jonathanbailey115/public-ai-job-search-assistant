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
