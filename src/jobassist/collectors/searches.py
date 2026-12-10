"""Keyword + location search APIs. All optional: a source without its key is skipped.

- Adzuna (free developer key): https://developer.adzuna.com/
  GET https://api.adzuna.com/v1/api/jobs/us/search/{page}?app_id&app_key&what&where&distance
- JSearch (Google for Jobs data; free tier 200 requests/month):
  OpenWeb Ninja: GET https://api.openwebninja.com/jsearch/search-v2  (header x-api-key;
                 location goes in the query text; each page of up to 10 results = 1 credit)
  RapidAPI:      GET https://jsearch.p.rapidapi.com/search (X-RapidAPI-Key / -Host)
- USAJOBS (free key): https://developer.usajobs.gov/
  GET https://data.usajobs.gov/api/search  (headers Host, User-Agent=<email>, Authorization-Key)

Queries live in data/searches.yaml.
"""

from __future__ import annotations

import contextlib
import re

from ..models import Posting
from .base import Fetcher, html_to_text, parse_iso

ADZUNA = "https://api.adzuna.com/v1/api/jobs/us/search/{page}"
JSEARCH = {"openwebninja": "https://api.openwebninja.com/jsearch/search-v2",
           "rapidapi": "https://jsearch.p.rapidapi.com/search"}
USAJOBS = "https://data.usajobs.gov/api/search"


def _pay_text(lo, hi, period: str | None) -> str:
    if not lo and not hi:
        return ""
    unit = {"HOUR": "hour", "YEAR": "year", "MONTH": "month", "WEEK": "week",
            "PH": "hour", "PA": "year"}.get((period or "").upper(), period or "")
    rng = f"${lo:,.2f}" + (f" - ${hi:,.2f}" if hi and hi != lo else "")
    return f"\n\nPay: {rng}" + (f" per {unit}" if unit else "")


# ---------------------------------------------------------------- Adzuna
def parse_adzuna(data: dict) -> list[Posting]:
    out = []
    for job in (data or {}).get("results") or []:
        url = job.get("redirect_url")
        title = (job.get("title") or "").strip()
        if not url or not title:
            continue
        title = " ".join(html_to_text(title).split())
        loc = (job.get("location") or {}).get("display_name") or ""
        company = (job.get("company") or {}).get("display_name") or "Unknown"
        lo, hi = job.get("salary_min"), job.get("salary_max")
        pay = ""
        if lo or hi:
            per = "year" if (hi or lo or 0) > 1000 else "hour"
            pay = _pay_text(lo, hi, "YEAR" if per == "year" else "HOUR")
        desc = html_to_text(job.get("description")) + pay
        ctype = " ".join(x for x in (job.get("contract_time"), job.get("contract_type")) if x)
        out.append(Posting(source="adzuna", external_id=str(job.get("id", "")), company=company,
                           title=title, location=loc, url=url, description=desc,
                           posted_at=parse_iso(job.get("created")),
                           employment_type=ctype.replace("_", " ") or None,
                           remote=bool(re.search(r"\bremote\b", f"{title} {loc}", re.I)) or None))
    return out


def collect_adzuna(fetcher: Fetcher, app_id: str, app_key: str, queries: list[dict]
                   ) -> tuple[list[Posting], int]:
    out, calls = [], 0
    for q in queries:
        params = {"app_id": app_id, "app_key": app_key, "what": q.get("what", "intern"),
                  "results_per_page": str(q.get("results", 50)),
                  "max_days_old": str(q.get("max_days_old", 30)), "content-type":
                  "application/json"}
        if q.get("where"):
            params["where"] = q["where"]
            params["distance"] = str(q.get("distance_km", 100))
        data = fetcher.get_json(ADZUNA.format(page=1), params=params)
        calls += 1
        if data:
            out += parse_adzuna(data)
        elif fetcher.last_status in (401, 403):
            break
    return out, calls


# ---------------------------------------------------------------- JSearch
def _jsearch_jobs(data) -> list[dict]:
    """Job objects from a JSearch response. v1 returns {"data": [...]}; search-v2 returns
    {"data": {..., "cursor": ...}} with the jobs in a list inside it."""
    body = (data or {}).get("data") if isinstance(data, dict) else data
    if isinstance(body, list):
        return [j for j in body if isinstance(j, dict)]
    if isinstance(body, dict):
        for key in ("jobs", "data", "results", "items"):
            if isinstance(body.get(key), list):
                return [j for j in body[key] if isinstance(j, dict)]
    return []


def parse_jsearch(data: dict) -> list[Posting]:
    out = []
    for job in _jsearch_jobs(data):
        url = job.get("job_apply_link") or job.get("job_google_link")
        title = (job.get("job_title") or "").strip()
        if not url or not title:
            continue
        city, state = job.get("job_city"), job.get("job_state")
        loc = ", ".join(x for x in (city, state) if x) or (job.get("job_country") or "")
        if job.get("job_is_remote"):
            loc = (loc + "; Remote").strip("; ")
        desc = (job.get("job_description") or "") + _pay_text(
            job.get("job_min_salary"), job.get("job_max_salary"), job.get("job_salary_period"))
        out.append(Posting(source="jsearch", external_id=str(job.get("job_id", "")),
                           company=job.get("employer_name") or "Unknown", title=title,
                           location=loc, url=url, description=desc,
                           posted_at=parse_iso(job.get("job_posted_at_datetime_utc")),
                           employment_type=job.get("job_employment_type"),
                           remote=bool(job.get("job_is_remote")) or None))
    return out


def collect_jsearch(fetcher: Fetcher, api_key: str, provider: str, queries: list[str],
                    max_calls: int) -> tuple[list[Posting], int]:
    url = JSEARCH.get(provider, JSEARCH["openwebninja"])
    headers = ({"X-RapidAPI-Key": api_key, "X-RapidAPI-Host": "jsearch.p.rapidapi.com"}
               if provider == "rapidapi" else {"x-api-key": api_key})
    out, calls = [], 0
    for q in queries[:max(0, max_calls)]:
        params = {"query": q, "num_pages": "1", "date_posted": "week", "country": "us",
                  "employment_types": "INTERN,PARTTIME"}
        if provider == "rapidapi":
            params["page"] = "1"
        data = fetcher.get_json(url, params=params, headers=headers)
        calls += 1
        if data:
            got = parse_jsearch(data)
            inner = data.get("data") if isinstance(data, dict) else None
            empty_ok = isinstance(inner, list) or (
                isinstance(inner, dict) and isinstance(inner.get("jobs"), list))
            if not got and isinstance(data, dict) and not empty_ok:
                keys = sorted(inner.keys()) if isinstance(inner, dict) else type(inner).__name__
                # (an empty "jobs" list just means no matches this week: not a problem)
                fetcher.errors.append(f"jsearch: 0 jobs parsed for {q!r} (status "
                                      f"{data.get('status')}, data: {keys})")
            out += got
        elif fetcher.last_status in (401, 403, 429):
            break
    return out, calls


# ---------------------------------------------------------------- USAJOBS
def parse_usajobs(data: dict) -> list[Posting]:
    out = []
    items = ((data or {}).get("SearchResult") or {}).get("SearchResultItems") or []
    for item in items:
        d = item.get("MatchedObjectDescriptor") or {}
        url = d.get("PositionURI") or (d.get("ApplyURI") or [None])[0]
        title = (d.get("PositionTitle") or "").strip()
        if not url or not title:
            continue
        details = ((d.get("UserArea") or {}).get("Details") or {})
        duties = details.get("MajorDuties") or []
        if isinstance(duties, str):
            duties = [duties]
        pay = ""
        for r in d.get("PositionRemuneration") or []:
            with contextlib.suppress(TypeError, ValueError):
                pay = _pay_text(float(r.get("MinimumRange") or 0),
                                float(r.get("MaximumRange") or 0),
                                {"PH": "HOUR", "PA": "YEAR"}.get(r.get("RateIntervalCode"),
                                                                 r.get("RateIntervalCode")))
            break
        schedule = ", ".join(s.get("Name", "") for s in d.get("PositionSchedule") or [])
        desc = "\n\n".join(x for x in (
            details.get("JobSummary") or "", "\n".join(duties),
            d.get("QualificationSummary") or "",
            f"Schedule: {schedule}" if schedule else "",
            f"Who may apply: {details.get('WhoMayApply', {}).get('Name', '')}"
            if isinstance(details.get("WhoMayApply"), dict) else "") if x) + pay
        org = d.get("OrganizationName") or d.get("DepartmentName") or "U.S. Government"
        loc = d.get("PositionLocationDisplay") or ""
        out.append(Posting(source="usajobs", external_id=str(d.get("PositionID", "")),
                           company=org, title=title, location=loc, url=url, description=desc,
                           posted_at=parse_iso(d.get("PublicationStartDate")),
                           employment_type=schedule or None,
                           remote=bool(re.search(r"remote|anywhere", loc, re.I)) or None))
    return out


def collect_usajobs(fetcher: Fetcher, api_key: str, email: str, queries: list[dict]
                    ) -> tuple[list[Posting], int]:
    headers = {"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": api_key}
    out, calls = [], 0
    for q in queries:
        params = {"ResultsPerPage": "100", **{k: str(v) for k, v in q.items()}}
        data = fetcher.get_json(USAJOBS, params=params, headers=headers)
        calls += 1
        if data:
            out += parse_usajobs(data)
        elif fetcher.last_status in (401, 403):
            break
    return out, calls
