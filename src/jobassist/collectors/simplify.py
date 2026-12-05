"""SimplifyJobs internship lists (public GitHub READMEs).

https://github.com/SimplifyJobs/Summer2027-Internships  (main list = Summer 2027,
README-Off-Season.md = fall/winter/spring terms). The tables are HTML inside Markdown;
an older pipe-table format is handled too. Closed roles (no apply link / lock icon) are skipped.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..models import Posting
from .base import Fetcher

RAW = "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/{name}"
SIMPLIFY_READMES = {
    "README.md": "Summer 2027",
    "README-Off-Season.md": None,  # term comes from the table's Terms column
}

_AGE = re.compile(r"(\d+)\s*(d|mo|w|h)", re.I)


def _age_days(text: str) -> int | None:
    m = _AGE.search(text or "")
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2).lower()
    return {"d": n, "w": n * 7, "mo": n * 30, "h": 0}[unit]


def _clean(text: str) -> str:
    text = text.replace("🔥", "").replace("🛂", "").replace("🇺🇸", "").replace("🎓", "")
    return " ".join(text.split()).strip()


def _location(cell) -> str:
    details = cell.find("details")
    if details:
        summary = details.find("summary")
        if summary:
            summary.extract()
        for br in details.find_all("br"):
            br.replace_with("; ")
        return _clean(details.get_text())
    for br in cell.find_all("br"):
        br.replace_with("; ")
    return _clean(cell.get_text())


def _links(cell) -> tuple[str | None, str | None]:
    apply_url = simplify_url = None
    for a in cell.find_all("a"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        if "simplify.jobs" in href:
            simplify_url = simplify_url or href
        elif apply_url is None:
            apply_url = href
    return apply_url, simplify_url


def _strip_tracking(url: str) -> str:
    url = re.sub(r"([?&])(utm_[a-z]+|ref)=[^&]*", r"\1", url)
    url = re.sub(r"[?&]+$", "", url).replace("?&", "?")
    return re.sub(r"&&+", "&", url)


def _parse_html_section(section_title: str, html: str, default_term: str | None) -> list[Posting]:
    soup = BeautifulSoup(html, "html.parser")
    out: list[Posting] = []
    for table in soup.find_all("table"):
        headers = [_clean(th.get_text()).lower() for th in table.find_all("th")]
        if "company" not in headers or "role" not in headers:
            continue
        header_idx = {h: i for i, h in enumerate(headers)}
        six_col = {"company": 0, "role": 1, "location": 2, "terms": 3, "application": 4,
                   "age": 5}
        last_company = ""
        body = table.find("tbody") or table
        for tr in body.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < len(headers):
                continue
            # Some tables omit the Terms header but still have a Terms cell in each row.
            idx = six_col if (len(cells) == 6 and "terms" not in header_idx) else header_idx
            company = _clean(cells[idx["company"]].get_text())
            if company in {"↳", ""}:
                company = last_company
            else:
                last_company = company
            app_cell = cells[idx.get("application", len(cells) - 2)]
            if "🔒" in app_cell.get_text():
                continue
            apply_url, simplify_url = _links(app_cell)
            if not apply_url:
                continue
            role = _clean(cells[idx["role"]].get_text())
            location = _location(cells[idx["location"]]) if "location" in idx else ""
            term = _clean(cells[idx["terms"]].get_text()) if "terms" in idx else default_term
            age = _age_days(cells[idx["age"]].get_text()) if "age" in idx else None
            ext = ""
            if simplify_url:
                m = re.search(r"/p/([0-9a-f-]+)", simplify_url)
                ext = m.group(1) if m else ""
            out.append(_posting(company, role, location, _strip_tracking(apply_url), term,
                                section_title, age, ext))
    return out


def _posting(company, role, location, url, term, section, age, ext) -> Posting:
    desc = (f"{role} at {company}. Listed on SimplifyJobs under '{section}'. "
            f"Term: {term or 'not stated'}. Location: {location or 'not stated'}. "
            "Full description is on the application page.")
    return Posting(
        source="simplify", board="", external_id=ext, company=company, title=role,
        location=location, url=url, description=desc, age_days=age,
        remote="remote" in location.lower(), employment_type=f"Internship ({term})"
        if term else "Internship",
    )


_PIPE_ROW = re.compile(r"^\|(.+)\|\s*$")
_MD_LINK = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
_HREF = re.compile(r'href="([^"]+)"')


def _parse_pipe_section(section_title: str, text: str, default_term: str | None) -> list[Posting]:
    out: list[Posting] = []
    last_company = ""
    for line in text.splitlines():
        m = _PIPE_ROW.match(line.strip())
        if not m:
            continue
        cells = [c.strip() for c in m.group(1).split("|")]
        if len(cells) < 4 or set(cells[0]) <= set("-: ") or cells[0].lower() == "company":
            continue
        comp_m = _MD_LINK.search(cells[0])
        company = _clean(comp_m.group(1) if comp_m else re.sub(r"[*]", "", cells[0]))
        if company in {"↳", ""}:
            company = last_company
        else:
            last_company = company
        app = cells[3]
        if "🔒" in app:
            continue
        hrefs = [h for h in _HREF.findall(app) + [u for _, u in _MD_LINK.findall(app)]
                 if "simplify.jobs" not in h]
        if not hrefs:
            continue
        age = _age_days(cells[4]) if len(cells) > 4 else None
        out.append(_posting(company, _clean(cells[1]), _clean(cells[2].replace("</br>", "; ")),
                            _strip_tracking(hrefs[0]), default_term, section_title, age, ""))
    return out


def parse_simplify_readme(markdown: str, default_term: str | None = "Summer 2027") -> list[Posting]:
    """Parse a SimplifyJobs README into Postings (open roles only)."""
    out: list[Posting] = []
    parts = re.split(r"^## ", markdown, flags=re.M)
    for part in parts:
        title = _clean(part.splitlines()[0]) if part.strip() else ""
        if "<table" in part:
            out.extend(_parse_html_section(title, part, default_term))
        elif "|" in part:
            out.extend(_parse_pipe_section(title, part, default_term))
    seen: set[str] = set()
    unique = []
    for p in out:
        if p.url in seen:
            continue
        seen.add(p.url)
        unique.append(p)
    return unique


def collect_simplify(fetcher: Fetcher) -> list[Posting]:
    out: list[Posting] = []
    for name, term in SIMPLIFY_READMES.items():
        text = fetcher.get_text(RAW.format(name=name))
        if text:
            out.extend(parse_simplify_readme(text, term))
    return out
