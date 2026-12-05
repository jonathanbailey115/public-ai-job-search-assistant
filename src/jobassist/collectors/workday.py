"""Workday career sites (public, read-only "CXS" JSON endpoints the career pages call).

    POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
         {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "intern"}
    GET  https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/job/{externalPath}

A board slug is "tenant.wdN/site" (site is case-sensitive),
e.g. "acme.wd5/Acme_External_Careers".
Workday rate-limits quickly, so the Fetcher spaces requests to myworkdayjobs.com and skips the
host for the rest of the run after a second HTTP 429. Listing calls search a few keywords only
(not the whole site), so big employers don't flood the run with unrelated jobs.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

from ..models import Posting
from .base import Fetcher, html_to_text

PAGE = 20
DEFAULT_SEARCHES = ("intern", "co-op", "help desk")
LEARNED_SEARCHES = ("intern",)  # boards learned from SimplifyJobs links: one search
MAX_PAGES = 2

_POSTED = re.compile(r"posted\s+(today|yesterday|(\d+)\+?\s+days?\s+ago)", re.I)
_DETAIL_PATH = re.compile(r"myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[A-Za-z0-9_-]+(/job/.+)$")


def split_slug(slug: str) -> tuple[str, str, str]:
    """"tenant.wdN/site" -> (tenant, wdN, site)."""
    host, site = slug.split("/", 1)
    tenant, wd = host.split(".", 1)
    return tenant, wd, site


def base_url(slug: str) -> str:
    tenant, wd, _site = split_slug(slug)
    return f"https://{tenant}.{wd}.myworkdayjobs.com"


def api_url(slug: str) -> str:
    tenant, _wd, site = split_slug(slug)
    return f"{base_url(slug)}/wday/cxs/{tenant}/{site}"


def posted_age_days(text: str | None) -> int | None:
    """"Posted Today" / "Posted Yesterday" / "Posted 3 Days Ago" / "Posted 30+ Days Ago"."""
    m = _POSTED.search(text or "")
    if not m:
        return None
    word = m.group(1).lower()
    if word == "today":
        return 0
    if word == "yesterday":
        return 1
    return int(m.group(2))


def parse_workday_list(data: dict, slug: str, company: str | None = None) -> list[Posting]:
    out: list[Posting] = []
    _tenant, _wd, site = split_slug(slug)
    for job in (data or {}).get("jobPostings") or []:
        title = (job.get("title") or "").strip()
        path = job.get("externalPath") or ""
        if not title or not path:
            continue
        loc = job.get("locationsText") or ""
        bullets = " ".join(job.get("bulletFields") or [])
        out.append(Posting(
            source="workday",
            board=slug,
            external_id=(job.get("bulletFields") or [path])[0],
            company=company or split_slug(slug)[0],
            title=title,
            location=loc,
            url=f"{base_url(slug)}/{site}{path}",
            # the list call has no description; enrichment fetches it from the detail endpoint
            description=f"{title} at {company or split_slug(slug)[0]}. Location: {loc}. {bullets}",
            age_days=posted_age_days(job.get("postedOn")),
            remote=bool(re.search(r"\bremote\b", loc, re.I)) or None,
        ))
    return out


def collect_workday(fetcher: Fetcher, slug: str, company: str | None = None,
                    searches: tuple[str, ...] = DEFAULT_SEARCHES,
                    max_pages: int = MAX_PAGES) -> list[Posting]:
    """Search one Workday career site for each keyword. Sets fetcher.last_status to the
    status of the first listing call, so the caller can record 404s per board."""
    try:
        url = api_url(slug) + "/jobs"
    except ValueError:
        fetcher.last_status = 404
        return []
    seen: dict[str, Posting] = {}
    first_status = None
    for text in searches:
        for page in range(max_pages):
            data = fetcher.post_json(url, {"appliedFacets": {}, "limit": PAGE,
                                           "offset": page * PAGE, "searchText": text})
            if first_status is None:
                first_status = fetcher.last_status
            if not isinstance(data, dict):
                break
            batch = parse_workday_list(data, slug, company)
            for p in batch:
                seen.setdefault(p.url, p)
            total = data.get("total") or 0
            if len(batch) < PAGE or (page + 1) * PAGE >= total:
                break
        if fetcher.last_status == 429:
            break  # host is throttled for the rest of the run
    fetcher.last_status = first_status
    return list(seen.values())


def workday_detail_url(posting_url: str) -> str | None:
    """CXS detail endpoint for a public Workday job URL, or None."""
    from .base import detect_board

    hit = detect_board(posting_url)
    m = _DETAIL_PATH.search((posting_url or "").split("?", 1)[0])
    if not hit or hit[0] != "workday" or not m:
        return None
    path = m.group(1).removesuffix("/apply")
    return api_url(hit[1]) + path


def parse_workday_detail(data: dict) -> tuple[str, str]:
    """(description text, location) from a CXS job detail response."""
    info = (data or {}).get("jobPostingInfo") or {}
    text = html_to_text(info.get("jobDescription"))
    extra = []
    for key, label in (("location", "Location"), ("timeType", "Time type"),
                       ("remoteType", "Workplace type"), ("startDate", "Posted")):
        if info.get(key):
            extra.append(f"{label}: {info[key]}")
    for loc in info.get("additionalLocations") or []:
        extra.append(f"Also: {loc}")
    return (text + ("\n\n" + ". ".join(extra) if extra else "")).strip(), info.get("location") or ""


def posted_on_date(age_days: int | None) -> datetime | None:
    if age_days is None:
        return None
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(days=age_days)
