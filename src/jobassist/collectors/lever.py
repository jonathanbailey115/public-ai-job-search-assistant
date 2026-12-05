"""Lever public Postings API (no key needed).

Docs: https://github.com/lever/postings-api
GET https://api.lever.co/v0/postings/{slug}?mode=json
"""

from __future__ import annotations

from ..models import Posting
from .base import Fetcher, html_to_text, parse_iso

API = "https://api.lever.co/v0/postings/{slug}"


def parse_lever(data: list, slug: str, company: str | None = None) -> list[Posting]:
    out: list[Posting] = []
    for job in data or []:
        url = job.get("hostedUrl")
        title = job.get("text")
        if not url or not title:
            continue
        cats = job.get("categories") or {}
        loc = cats.get("location") or ", ".join(cats.get("allLocations") or []) or ""
        desc = job.get("descriptionPlain") or html_to_text(job.get("description"))
        for lst in job.get("lists") or []:
            desc += "\n\n" + (lst.get("text") or "") + "\n" + html_to_text(lst.get("content"))
        desc += "\n\n" + (job.get("additionalPlain") or "")
        workplace = (job.get("workplaceType") or "").lower()
        out.append(Posting(
            source="lever",
            board=slug,
            external_id=str(job.get("id", "")),
            company=company or slug,
            title=title.strip(),
            location=loc.strip(),
            url=url,
            description=desc.strip(),
            posted_at=parse_iso(job.get("createdAt")),
            remote=workplace == "remote" or "remote" in loc.lower(),
            employment_type=cats.get("commitment"),
        ))
    return out


def collect_lever(fetcher: Fetcher, slug: str, company: str | None = None) -> list[Posting]:
    data = fetcher.get_json(API.format(slug=slug), params={"mode": "json"})
    return parse_lever(data, slug, company) if isinstance(data, list) else []
