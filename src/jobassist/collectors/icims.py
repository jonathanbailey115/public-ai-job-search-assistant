"""iCIMS career portals (public job search pages, read-only HTML).

    GET https://{portal}.icims.com/jobs/search?ss=1&searchKeyword=intern&in_iframe=1[&pr=N]

`in_iframe=1` returns the bare listing without the employer's site chrome. Each result links
to /jobs/{id}/{slug}/job; enrichment fetches that page (also with in_iframe=1) for the full
description. A board slug is the portal name before ".icims.com", e.g. "careers-globex".
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Posting
from .base import Fetcher

DEFAULT_SEARCHES = ("intern", "co-op", "IT", "help desk")
LEARNED_SEARCHES = ("intern",)
MAX_PAGES = 2

_JOB_HREF = re.compile(r"/jobs/(\d+)/[^/?#]+/job", re.I)
_US_LOC = re.compile(r"\bUS-([A-Z]{2})-([A-Za-z][A-Za-z .'-]*?)\s*(?:$|[|,;(])")
_REMOTE_LOC = re.compile(r"\bUS-Remote\b|\bremote\b", re.I)


def portal_url(slug: str) -> str:
    return f"https://{slug}.icims.com"


def _clean_location(parts) -> str:
    """"US-ST-Springfield" -> "Springfield, ST". `parts` is one string or the separate text
    pieces of a listing row (each location sits in its own element)."""
    if isinstance(parts, str):
        parts = [parts]
    found = []
    for part in parts:
        found += [f"{city.strip()}, {state}" for state, city in _US_LOC.findall(part.strip())]
    if not found and any(_REMOTE_LOC.search(p) for p in parts):
        return "Remote, US"
    return "; ".join(dict.fromkeys(found))


_LABEL_CLASS = re.compile(r"sr-only|screen-?reader|field-?label|visually-?hidden|label", re.I)


def _link_title(a) -> str:
    """The job title inside a listing link, without screen-reader labels like "Title"."""
    heading = a.find(re.compile(r"^h[1-4]$"))
    if heading is not None:
        return heading.get_text(" ", strip=True)
    from copy import copy

    a = copy(a)
    for el in a.find_all(class_=_LABEL_CLASS):
        el.decompose()
    text = a.get_text(" ", strip=True) or a.get("title") or ""
    # last resort: a bare "Title" label word in front of the real title
    return re.sub(r"^(?:job\s+)?title\s*:?\s+(?=\S)", "", text.strip(), flags=re.I)


def parse_icims_list(html: str, slug: str, company: str | None = None) -> list[Posting]:
    soup = BeautifulSoup(html or "", "html.parser")
    out: dict[str, Posting] = {}
    for a in soup.find_all("a", href=True):
        m = _JOB_HREF.search(a["href"])
        if not m:
            continue
        job_id = m.group(1)
        title = _link_title(a)
        title = re.sub(rf"^{job_id}\s*-\s*", "", title)  # titles may be "5317 - IT Intern"
        if not title or title.lower() in {"apply", "view", "more"}:
            continue
        row = a.find_parent(["li", "tr"]) or a.find_parent(
            "div", class_=re.compile(r"row|iCIMS_JobsTable", re.I)) or a.parent
        row_parts = list(row.stripped_strings) if row else []
        row_text = " ".join(row_parts)
        name = a["href"].split(f"/jobs/{job_id}/", 1)[-1].split("/")[0]
        url = f"{portal_url(slug)}/jobs/{job_id}/{name}/job"
        loc = _clean_location(row_parts)
        if job_id not in out:
            out[job_id] = Posting(
                source="icims", board=slug, external_id=job_id,
                company=company or slug, title=title, location=loc, url=url,
                description=f"{title} at {company or slug}. {row_text[:400]}",
                remote=(loc == "Remote, US") or None)
    return list(out.values())


def collect_icims(fetcher: Fetcher, slug: str, company: str | None = None,
                  searches: tuple[str, ...] = DEFAULT_SEARCHES,
                  max_pages: int = MAX_PAGES) -> list[Posting]:
    seen: dict[str, Posting] = {}
    first_status = None
    for text in searches:
        for page in range(max_pages):
            params = {"ss": "1", "searchKeyword": text, "in_iframe": "1"}
            if page:
                params["pr"] = str(page)
            r = fetcher.get(f"{portal_url(slug)}/jobs/search", params=params)
            if first_status is None:
                first_status = fetcher.last_status
            if r is None:
                break
            batch = parse_icims_list(r.text, slug, company)
            new = [p for p in batch if p.external_id not in seen]
            for p in new:
                seen[p.external_id] = p
            if not new:
                break
    fetcher.last_status = first_status
    return list(seen.values())
