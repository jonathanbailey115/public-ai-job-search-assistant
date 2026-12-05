"""Greenhouse public Job Board API (no key needed to read).

Docs: https://developers.greenhouse.io/job-board.html
GET https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true
"""

from __future__ import annotations

from ..models import Posting
from .base import Fetcher, html_to_text, parse_iso

API = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def parse_greenhouse(data: dict, token: str, company: str | None = None) -> list[Posting]:
    out: list[Posting] = []
    for job in (data or {}).get("jobs", []) or []:
        url = job.get("absolute_url")
        title = job.get("title")
        if not url or not title:
            continue
        loc = (job.get("location") or {}).get("name", "") or ""
        out.append(Posting(
            source="greenhouse",
            board=token,
            external_id=str(job.get("id", "")),
            company=company or job.get("company_name") or token,
            title=title.strip(),
            location=loc.strip(),
            url=url,
            description=html_to_text(job.get("content")),
            posted_at=parse_iso(job.get("first_published") or job.get("updated_at")),
            remote="remote" in loc.lower(),
        ))
    return out


def collect_greenhouse(fetcher: Fetcher, token: str, company: str | None = None) -> list[Posting]:
    data = fetcher.get_json(API.format(token=token), params={"content": "true"})
    return parse_greenhouse(data, token, company) if data else []
