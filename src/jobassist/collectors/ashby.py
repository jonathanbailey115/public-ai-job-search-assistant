"""Ashby public Job Posting API (no key needed).

Docs: https://developers.ashbyhq.com/docs/public-job-posting-api
GET https://api.ashbyhq.com/posting-api/job-board/{name}?includeCompensation=true
"""

from __future__ import annotations

from ..models import Posting
from .base import Fetcher, html_to_text, parse_iso

API = "https://api.ashbyhq.com/posting-api/job-board/{name}"


def parse_ashby(data: dict, name: str, company: str | None = None) -> list[Posting]:
    out: list[Posting] = []
    for job in (data or {}).get("jobs", []) or []:
        if job.get("isListed") is False:
            continue  # unlisted postings must not be shown publicly
        url = job.get("jobUrl") or job.get("applyUrl")
        title = job.get("title")
        if not url or not title:
            continue
        loc = job.get("location") or ""
        extra = [a.get("location", "") for a in job.get("secondaryLocations") or []
                 if isinstance(a, dict)]
        if extra:
            loc = "; ".join([loc, *extra])
        comp = (job.get("compensation") or {}).get("compensationTierSummary") or ""
        desc = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml"))
        if comp:
            desc += f"\n\nCompensation: {comp}"
        out.append(Posting(
            source="ashby",
            board=name,
            external_id=str(job.get("id", "")),
            company=company or name,
            title=title.strip(),
            location=str(loc).strip(),
            url=url,
            description=desc.strip(),
            posted_at=parse_iso(job.get("publishedAt")),
            remote=bool(job.get("isRemote")) or (job.get("workplaceType") or "").lower()
            == "remote",
            employment_type=job.get("employmentType"),
        ))
    return out


def collect_ashby(fetcher: Fetcher, name: str, company: str | None = None) -> list[Posting]:
    data = fetcher.get_json(API.format(name=name), params={"includeCompensation": "true"})
    return parse_ashby(data, name, company) if data else []
