"""Fill in thin postings (SimplifyJobs rows only have a title, company and location).

Order of preference for each candidate that passed the hard filters:
  1. the same job collected from its company board this run (no extra request),
  2. the description cached in the database by an earlier run,
  3. the single posting from the Greenhouse, Lever or Ashby public API,
  4. the application page itself, reduced to text.
Each posting is fetched at most once (failures are retried after a week), and a run fetches
at most `max_fetches` pages.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass, field

from .collectors.base import Fetcher, html_to_text
from .collectors.workday import parse_workday_detail, workday_detail_url
from .db import Store
from .models import Posting

log = logging.getLogger("jobassist.enrich")

# Sources whose list call has only a title/location (or a short snippet): enrichment fetches
# the full posting. Workday uses its CXS detail endpoint; iCIMS the bare in_iframe page.
THIN_SOURCES = {"simplify", "workday", "icims", "adzuna"}
_GH = re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/([A-Za-z0-9_-]+)/jobs/(\d+)",
                 re.I)
_GH_EMBED = re.compile(r"greenhouse\.io/embed/job_app\?(?=.*for=([A-Za-z0-9_-]+))"
                       r"(?=.*token=(\d+))", re.I)
_GH_JID = re.compile(r"[?&]gh_jid=(\d+)", re.I)
_LEVER = re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)/([0-9a-f-]{36})", re.I)
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)/([0-9a-f-]{36})", re.I)
MIN_USEFUL_CHARS = 200


def ats_job_ref(url: str) -> tuple[str, str, str] | None:
    """(ats, board slug, job id) when a URL points at one Greenhouse/Lever/Ashby posting."""
    url = url or ""
    for ats, pat in (("greenhouse", _GH), ("greenhouse", _GH_EMBED), ("lever", _LEVER),
                     ("ashby", _ASHBY)):
        m = pat.search(url)
        if m:
            return ats, m.group(1).lower(), m.group(2).lower()
    return None


def is_thin(p: Posting) -> bool:
    return p.source in THIN_SOURCES


def merge_board_duplicates(postings: list[Posting]) -> tuple[list[Posting], int]:
    """Drop SimplifyJobs rows whose job was also collected from its company board.

    The board copy has the full description; it inherits the Simplify term (e.g.
    "Internship (Summer 2027)") and age when it lacks them. Returns (postings, merged).
    """
    index: dict[tuple[str, str, str], Posting] = {}
    for p in postings:
        if p.source in {"greenhouse", "lever", "ashby"} and p.board and p.external_id:
            index[(p.source, p.board.lower(), p.external_id.lower())] = p
    out, merged = [], 0
    for p in postings:
        if is_thin(p):
            ref = ats_job_ref(p.url)
            board_copy = index.get(ref) if ref else None
            if board_copy is not None:
                if not board_copy.employment_type and p.employment_type:
                    board_copy.employment_type = p.employment_type
                if board_copy.posted_at is None and board_copy.age_days is None:
                    board_copy.age_days = p.age_days
                merged += 1
                continue
        out.append(p)
    return out, merged


@dataclass
class EnrichStats:
    from_cache: int = 0
    fetched: int = 0
    failed: int = 0
    deferred: int = 0  # rate-limited (HTTP 429): retried next run, not marked as failed
    skipped_cap: int = 0
    errors: list[str] = field(default_factory=list)


class Enricher:
    def __init__(self, store: Store, fetcher: Fetcher | None, max_fetches: int = 200,
                 time_budget_s: float | None = None):
        self.store = store
        self.fetcher = fetcher
        self.max_fetches = max_fetches
        # stop fetching pages after this many seconds, so a slow site can't stall the run
        self.deadline = (time.monotonic() + time_budget_s) if time_budget_s else None
        self.stats = EnrichStats()
        self._ashby_boards: dict[str, dict | None] = {}

    # one posting ---------------------------------------------------------------
    def fetch_text(self, url: str) -> str | None:
        if self.fetcher is None:
            return None
        ref = ats_job_ref(url)
        if ref:
            ats, slug, job_id = ref
            if ats == "greenhouse":
                gh_id = (_GH_JID.search(url) or None)
                data = self.fetcher.get_json(
                    f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/"
                    f"{gh_id.group(1) if gh_id else job_id}")
                if isinstance(data, dict) and data.get("content"):
                    return _with_location(html_to_text(data.get("content")),
                                          (data.get("location") or {}).get("name"))
            elif ats == "lever":
                data = self.fetcher.get_json(f"https://api.lever.co/v0/postings/{slug}/{job_id}")
                if isinstance(data, dict):
                    text = data.get("descriptionPlain") or html_to_text(data.get("description"))
                    for lst in data.get("lists") or []:
                        text += ("\n\n" + (lst.get("text") or "") + "\n"
                                 + html_to_text(lst.get("content")))
                    text += "\n\n" + (data.get("additionalPlain") or "")
                    loc = (data.get("categories") or {}).get("location")
                    work = data.get("workplaceType")
                    return _with_location(text.strip(), loc, work)
            elif ats == "ashby":
                if slug not in self._ashby_boards:
                    self._ashby_boards[slug] = self.fetcher.get_json(
                        f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
                        params={"includeCompensation": "true"})
                board = self._ashby_boards[slug] or {}
                for job in board.get("jobs") or []:
                    if str(job.get("id", "")).lower() == job_id:
                        text = job.get("descriptionPlain") or html_to_text(
                            job.get("descriptionHtml"))
                        comp = (job.get("compensation") or {}).get(
                            "compensationTierSummary") or ""
                        if comp:
                            text += f"\n\nCompensation: {comp}"
                        return _with_location(text, job.get("location"),
                                              job.get("workplaceType"))
        detail = workday_detail_url(url)
        if detail:
            data = self.fetcher.get_json(detail)
            if isinstance(data, dict):
                text, _loc = parse_workday_detail(data)
                return text if len(text) >= MIN_USEFUL_CHARS else None
            return None
        if ".icims.com/jobs/" in url and "in_iframe" not in url:
            url = url.split("?", 1)[0] + "?in_iframe=1"
        page = self.fetcher.get_text(url)
        if not page:
            return None
        text = html_to_text(page)
        return text[:20000] if len(text) >= MIN_USEFUL_CHARS else None

    def enrich(self, p: Posting) -> bool:
        """Replace a thin description with the full one. True when the posting changed."""
        if not is_thin(p):
            return False
        cached = self.store.enriched_description(p.key)
        if cached:
            p.description = cached
            self.stats.from_cache += 1
            return True
        if self.store.enrich_recently_failed(p.key):
            return False
        if self.fetcher is None:
            return False
        if (self.stats.fetched + self.stats.failed + self.stats.deferred >= self.max_fetches
                or (self.deadline is not None and time.monotonic() > self.deadline)):
            self.stats.skipped_cap += 1
            return False
        try:
            text = self.fetch_text(p.url)
        except Exception as e:  # a bad page must not stop the run
            log.warning("enrich failed for %s: %s", p.url, e)
            text = None
        if not text or len(text) < MIN_USEFUL_CHARS:
            if self.fetcher.last_status == 429:
                self.stats.deferred += 1  # not the page's fault: try again next run
                return False
            self.stats.failed += 1
            self.store.save_enrichment(p.key, None)
            return False
        if p.source == "simplify":
            term = p.employment_type or "Internship"
            p.description = f"{text}\n\n(Listed on SimplifyJobs as: {term}.)"
        else:
            p.description = text
        self.store.save_enrichment(p.key, p.description)
        self.stats.fetched += 1
        return True


def _with_location(text: str, location: str | None, workplace: str | None = None) -> str:
    extra = []
    if location:
        extra.append(f"Location: {location}")
    if workplace:
        extra.append(f"Workplace type: {workplace}")
    return (text + ("\n\n" + ". ".join(extra) if extra else "")).strip()
