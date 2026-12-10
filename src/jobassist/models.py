"""Plain data objects shared across the pipeline."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

CoOpStatus = Literal["likely", "check", "no"]


class Posting(BaseModel):
    source: str  # greenhouse | lever | ashby | simplify
    board: str = ""  # company board slug, when known
    external_id: str = ""
    company: str
    title: str
    location: str = ""
    url: str
    description: str = ""
    posted_at: datetime | None = None
    remote: bool | None = None
    employment_type: str | None = None  # as given by the source, e.g. "Intern", "FullTime"
    age_days: int | None = None  # SimplifyJobs gives an age instead of a date

    @property
    def key(self) -> str:
        """Stable de-duplication key: the normalized posting URL."""
        return hashlib.sha1(normalize_url(self.url).encode()).hexdigest()[:20]


_WD_LOCALE = re.compile(r"(myworkdayjobs\.com)/[a-z]{2}-[A-Z]{2}/")


def normalize_url(url: str) -> str:
    url = url.strip()
    url = url.split("#", 1)[0]
    url = _WD_LOCALE.sub(r"\1/", url)  # Workday: /en-US/Site/job/... == /Site/job/...
    url = re.sub(r"(\.icims\.com/jobs/\d+/[^/?]+/job)(?:/apply)?", r"\1", url, flags=re.I)
    # drop tracking query strings but keep ?gh_jid= style ids
    if "?" in url:
        base, query = url.split("?", 1)
        keep = [p for p in query.split("&") if p.split("=", 1)[0] in {"gh_jid", "jobId", "id"}]
        url = base + ("?" + "&".join(keep) if keep else "")
    return url.rstrip("/").lower()


class FilterResult(BaseModel):
    keep: bool
    reasons: list[str] = Field(default_factory=list)
    job_type: str = "unknown"  # internship | co-op | part-time | entry-level | full-time | unknown
    location_class: str = "other"  # remote | commutable | long-commute | other
    commute_minutes: int | None = None  # estimated drive from Springfield, ST
    role_family: str = "other"  # it-support | networking-security | qa | ai | software | other
    needs_housing: bool = False
    work_mode: str = "unknown"  # remote | hybrid | onsite | unknown
    hybrid_option: bool = False  # remote, but a hybrid arrangement is offered too
    housing_support: str = "n/a"  # offered | not-mentioned | n/a (only set when needs_housing)
    nearby_state: bool = False  # a state bordering Example State (or ST itself)
    pay_min_hourly: float | None = None  # parsed from the posting, annual salaries / 2080
    pay_max_hourly: float | None = None
    pay_note: str = ""  # "unpaid" | "below preferred" | ""


class CoOpCheck(BaseModel):
    status: CoOpStatus
    reason: str


class ScoreResult(BaseModel):
    score: int = Field(ge=1, le=5)
    reason: str  # one-sentence summary, written to the user ("you")
    strengths: list[str] = Field(default_factory=list)  # why it fits (Claude scores)
    gaps: list[str] = Field(default_factory=list)  # what to address or check
    co_op: CoOpStatus = "check"
    co_op_reason: str = ""
    model: str = "heuristic"
    cost_usd: float = 0.0


class TailoredBullet(BaseModel):
    text: str
    sources: list[str]


class TailoredEntry(BaseModel):
    entry_id: str
    bullets: list[TailoredBullet]


class TailoredResume(BaseModel):
    experience: list[TailoredEntry] = Field(default_factory=list)
    projects: list[TailoredEntry] = Field(default_factory=list)
    # informal technical support (profile "support" entries), shown as its own section
    support: list[TailoredEntry] = Field(default_factory=list)
    skill_ids: list[str] = Field(default_factory=list)
    # in-progress or earned certifications to show (never shown as earned unless earned)
    certification_ids: list[str] = Field(default_factory=list)
    # optional 2-3 line objective at the top, only when it helps; must cite fact ids
    objective: str | None = None
    objective_sources: list[str] = Field(default_factory=list)
    # the posting's title and company, which the objective may name
    target_title: str = ""
    target_company: str = ""
    # education lines to show under the degree (GPA, one coursework line chosen for the role);
    # empty = GPA + the general coursework line
    education_fact_ids: list[str] = Field(default_factory=list)
    model: str = "heuristic"
    cost_usd: float = 0.0
    notes: list[str] = Field(default_factory=list)  # fact-check notes for the reviewer
