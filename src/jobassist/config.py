"""Settings loaded from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from dotenv import load_dotenv

from .keyexpiry import parse_expiry


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


@dataclass
class Settings:
    anthropic_api_key: str | None
    discord_webhook_url: str | None
    scoring_model: str
    tailor_model: str
    run_budget_usd: float
    monthly_budget_usd: float
    score_cutoff: int
    max_tailored_per_run: int
    max_scored_per_run: int
    max_posting_age_days: int
    llm_factcheck: bool
    db_path: Path
    output_dir: Path
    profile_path: Path
    boards_path: Path
    http_delay_seconds: float
    anthropic_key_expires: date | None = None
    locations_path: Path = Path("data/locations.yaml")
    max_commute_minutes: int | None = None  # overrides locations.yaml when set
    enrich_max_per_run: int = 200  # pages fetched to fill in thin listings
    pay_floor_hourly: float | None = None  # None: use profile.yaml standard_answers
    pay_preferred_hourly: float | None = None
    dashboard_url: str | None = None  # e.g. http://YOUR_TAILSCALE_IP:8800 (Tailscale)
    dashboard_password_hash: str | None = None
    dashboard_secret: str | None = None
    # Optional search APIs (each source is skipped when its key is not set)
    searches_path: Path = Path("data/searches.yaml")
    adzuna_app_id: str | None = None
    adzuna_app_key: str | None = None
    jsearch_api_key: str | None = None
    jsearch_provider: str = "openwebninja"  # or "rapidapi"
    jsearch_monthly_requests: int = 200  # free tier
    usajobs_api_key: str | None = None
    usajobs_email: str | None = None
    enrich_time_budget_minutes: float = 12.0  # stop fetching descriptions after this
    max_learned_ats_boards: int = 12  # learned Workday/iCIMS sites polled per run (rotating)
    # Email (Phase 3): read-only IMAP with a Gmail app password; off until both are set
    gmail_imap_user: str | None = None
    gmail_imap_app_password: str | None = None
    mail_enabled: bool = True
    mail_folder: str = "INBOX"
    mail_lookback_days: int = 14  # first scan, and after the mailbox is reset
    follow_up_days: int = 14
    # Applying (Phase 4): server auto-submit stays off unless APPLY_AUTOSUBMIT=1
    apply_autosubmit: bool = False
    apply_max_per_day: int = 10
    blocked_hosts: tuple[str, ...] = ()  # set from the dashboard (skip as scam)
    verify_max_lookups: int = 60  # Verify: company-board and domain-age lookups per run
    verify_backfill_per_run: int = 30  # Verify: older listings checked per run

    @property
    def has_api_key(self) -> bool:
        return bool(self.anthropic_api_key)


def load_settings(env_file: str | os.PathLike | None = ".env") -> Settings:
    if env_file and Path(env_file).exists():
        load_dotenv(env_file, override=False)
    env = os.environ.get
    return Settings(
        anthropic_api_key=env("ANTHROPIC_API_KEY") or None,
        discord_webhook_url=env("DISCORD_WEBHOOK_URL") or None,
        scoring_model=env("SCORING_MODEL") or "claude-haiku-5-5",
        tailor_model=env("TAILOR_MODEL") or "claude-sonnet-5-5",
        run_budget_usd=_float(env("RUN_BUDGET_USD"), 1.00),
        monthly_budget_usd=_float(env("MONTHLY_BUDGET_USD"), 15.00),
        score_cutoff=_int(env("SCORE_CUTOFF"), 4),
        max_tailored_per_run=_int(env("MAX_TAILORED_PER_RUN"), 5),
        max_scored_per_run=_int(env("MAX_SCORED_PER_RUN"), 120),
        max_posting_age_days=_int(env("MAX_POSTING_AGE_DAYS"), 30),
        llm_factcheck=_bool(env("LLM_FACTCHECK"), True),
        db_path=Path(env("DB_PATH") or "state/jobassist.db"),
        output_dir=Path(env("OUTPUT_DIR") or "output"),
        profile_path=Path(env("PROFILE_PATH") or "data/profile.yaml"),
        boards_path=Path(env("BOARDS_PATH") or "data/boards.yaml"),
        http_delay_seconds=_float(env("HTTP_DELAY_SECONDS"), 1.0),
        anthropic_key_expires=parse_expiry(env("ANTHROPIC_KEY_EXPIRES")),
        locations_path=Path(env("LOCATIONS_PATH") or "data/locations.yaml"),
        max_commute_minutes=_int(env("MAX_COMMUTE_MINUTES"), 0) or None,
        enrich_max_per_run=_int(env("ENRICH_MAX_PER_RUN"), 200),
        dashboard_url=(env("DASHBOARD_URL") or "").rstrip("/") or None,
        dashboard_password_hash=env("DASHBOARD_PASSWORD_HASH") or None,
        dashboard_secret=env("DASHBOARD_SECRET") or None,
        searches_path=Path(env("SEARCHES_PATH") or "data/searches.yaml"),
        adzuna_app_id=env("ADZUNA_APP_ID") or None,
        adzuna_app_key=env("ADZUNA_APP_KEY") or None,
        jsearch_api_key=env("JSEARCH_API_KEY") or None,
        jsearch_provider=(env("JSEARCH_PROVIDER") or "openwebninja").lower(),
        jsearch_monthly_requests=_int(env("JSEARCH_MONTHLY_REQUESTS"), 200),
        usajobs_api_key=env("USAJOBS_API_KEY") or None,
        usajobs_email=env("USAJOBS_EMAIL") or None,
        max_learned_ats_boards=_int(env("MAX_LEARNED_ATS_BOARDS"), 12),
        enrich_time_budget_minutes=float(env("ENRICH_TIME_BUDGET_MINUTES") or 12),
        gmail_imap_user=env("GMAIL_IMAP_USER") or None,
        gmail_imap_app_password=(env("GMAIL_IMAP_APP_PASSWORD") or "").replace(" ", "")
        or None,
        mail_enabled=_bool(env("MAIL_ENABLED"), True),
        mail_folder=env("MAIL_FOLDER") or "INBOX",
        mail_lookback_days=_int(env("MAIL_LOOKBACK_DAYS"), 14),
        follow_up_days=_int(env("FOLLOW_UP_DAYS"), 14),
        apply_autosubmit=_bool(env("APPLY_AUTOSUBMIT"), False),
        apply_max_per_day=_int(env("APPLY_MAX_PER_DAY"), 10),
    )


# Settings the dashboard may change. Values are stored as text in the app_settings table
# and override .env on every run. name -> (type, min, max, label)
EDITABLE: dict[str, tuple[type, float, float, str]] = {
    "score_cutoff": (int, 1, 5, "Score needed for a tailored resume (1-5)"),
    "max_tailored_per_run": (int, 0, 20, "Resumes per run, at most"),
    "max_scored_per_run": (int, 0, 500, "Postings scored by Claude per run, at most"),
    "max_commute_minutes": (int, 10, 180, "Longest daily drive for on-site jobs (minutes)"),
    "pay_floor_hourly": (float, 0, 200, "Lowest hourly pay to consider ($)"),
    "pay_preferred_hourly": (float, 0, 200, "Preferred hourly pay ($)"),
    "run_budget_usd": (float, 0, 20, "Claude budget per run ($)"),
    "monthly_budget_usd": (float, 0, 200, "Claude budget per month ($)"),
    "max_posting_age_days": (int, 1, 365, "Ignore postings older than (days)"),
    "follow_up_days": (int, 3, 60, "Suggest a follow-up email after (days without a reply)"),
}


def parse_setting(name: str, raw: str | float | int | None):
    """Validate one dashboard setting. Raises ValueError with a readable message."""
    if name not in EDITABLE:
        raise ValueError(f"unknown setting {name}")
    if raw in (None, ""):
        return None
    typ, lo, hi, label = EDITABLE[name]
    try:
        value = typ(float(raw)) if typ is int else typ(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: not a number") from None
    if not lo <= value <= hi:
        raise ValueError(f"{label}: must be between {lo:g} and {hi:g}")
    return value


def apply_overrides(settings: Settings, overrides: dict[str, str]) -> Settings:
    """Settings with dashboard overrides applied (bad stored values are ignored)."""
    from dataclasses import replace

    changes = {}
    for name, raw in overrides.items():
        try:
            value = parse_setting(name, raw)
        except ValueError:
            continue
        if value is not None:
            changes[name] = value
    return replace(settings, **changes) if changes else settings
