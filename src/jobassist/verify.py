"""Is this job real? A quick check before the user spends time (or Claude money) on it.

`verify(p, ...)` returns a Verdict with a level and the reasons behind it:

  real   the link goes to the company's own hiring system (Greenhouse, Lever, Workday, ...),
         or the job was found on the company's own job board
  check  nothing proves it fake, but nothing confirms it either; the reasons say what to look at
  fake   a strong scam sign: blocked site, fee, check or equipment-purchase scheme, interview
         over a chat app, or a company website registered a few months ago

No check can prove a job is real. "real" means the usual scam signs are absent and the job
sits where the company itself posts jobs. Network lookups (company job boards, domain age)
are optional: pass `net=None` to check the text and link only.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .filters import blocked_host, host_of
from .models import Posting

log = logging.getLogger("jobassist")

LEVELS = ("real", "check", "fake")

# Hiring systems companies post jobs on themselves. A link here belongs to the company's board.
ATS_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "myworkdaysite.com",
    "workday.com", "icims.com", "smartrecruiters.com", "jobvite.com", "bamboohr.com",
    "workable.com", "recruitee.com", "breezy.hr", "applytojob.com", "rippling.com",
    "paylocity.com", "adp.com", "ultipro.com", "ukg.com", "taleo.net", "successfactors.com",
    "successfactors.eu", "oraclecloud.com", "dayforcehcm.com", "jazzhr.com", "teamtailor.com",
    "pinpointhq.com", "gem.com", "usajobs.gov", "careers-page.com", "personio.de",
    "personio.com", "eightfold.ai", "avature.net", "phenompeople.com", "brassring.com",
)
# Sources whose postings come straight from a company's own board.
DIRECT_SOURCES = ("greenhouse", "lever", "ashby", "workday", "icims", "usajobs")
# Big job boards: real jobs are posted here, but so are scams, so they prove nothing alone.
JOB_BOARDS = ("indeed.com", "linkedin.com", "joinhandshake.com", "ziprecruiter.com",
              "glassdoor.com", "simplyhired.com", "monster.com", "careerbuilder.com",
              "dice.com", "wellfound.com", "builtin.com", "adzuna.com", "google.com")
FREE_MAIL = re.compile(r"[\w.+-]+@(?:gmail|yahoo|outlook|hotmail|aol|proton(?:mail)?|icloud|"
                       r"gmx|mail)\.(?:com|me|net)\b", re.I)

# Strong signs: any one of these makes a posting "fake".
_SCAM = [
    (re.compile(r"\b(?:telegram|whatsapp|signal app|wickr|google hangouts?)\b[^.]{0,60}"
                r"\b(?:interview|chat|contact|message|reach)|"
                r"\b(?:interview|contact|reach|message)(?:s|ed|ing)?\b[^.]{0,60}"
                r"\b(?:telegram|whatsapp|wickr|google hangouts?)\b", re.I),
     "interviews or contact over a chat app (Telegram, WhatsApp...): a common scam"),
    (re.compile(r"(?:send|mail|deposit|issue)[^.]{0,30}\b(?:check|cheque)\b[^.]{0,80}"
                r"\b(?:equipment|supplies|laptop|software|office)|\b(?:purchase|buy)\b[^.]{0,40}"
                r"\b(?:equipment|laptop|supplies)\b[^.]{0,60}\b(?:reimburs|refund|vendor)",
                re.I),
     "you would buy equipment with a check they send: the fake-check scam"),
    (re.compile(r"\bgift cards?\b|\b(?:bitcoin|crypto(?:currency)?|usdt|zelle|cash ?app|"
                r"wire transfer|western union|moneygram)\b[^.]{0,60}\b(?:pay|send|deposit|"
                r"transfer|fee)", re.I),
     "mentions gift cards, crypto or wire payments"),
    (re.compile(r"(?:share|provide|send)[^.]{0,30}\b(?:bank account|ssn|social security "
                r"number|routing number)\b[^.]{0,40}\b(?:before|to (?:apply|be considered)|"
                r"with (?:your )?application)", re.I),
     "asks for bank or Social Security details before hiring"),
]
# Weaker signs: each adds a reason and keeps the job at "check" at best.
_WARN = [
    (re.compile(r"no interview (?:required|needed)|hired (?:immediately|on the spot)|"
                r"start (?:earning|making money) (?:today|immediately)", re.I),
     "promises hiring with no interview"),
    (re.compile(r"\$\s?(?:3[5-9]|[4-9]\d|\d{3,})\s*(?:/|per|an?)\s*h(?:ou)?r", re.I),
     None),  # handled with "no experience" below
    (re.compile(r"reship|package (?:forwarding|inspection)|receive packages at (?:your )?home",
                re.I), "package reshipping from home: a common scam"),
]
_NO_EXPERIENCE = re.compile(r"no experience (?:required|needed|necessary)", re.I)
_HIGH_PAY = _WARN[1][0]


@dataclass
class Verdict:
    level: str = "check"
    reasons: list[str] = field(default_factory=list)  # why, plain English
    good: list[str] = field(default_factory=list)  # what checked out
    checked_at: str = ""

    def to_dict(self) -> dict:
        return {"level": self.level, "reasons": self.reasons, "good": self.good,
                "checked_at": self.checked_at}


def on_hosts(host: str, hosts) -> bool:
    return any(host == h or host.endswith("." + h) for h in hosts)


def registrable(host: str) -> str:
    """example.co.uk -> example.co.uk, jobs.acme.com -> acme.com (good enough here)."""
    parts = host.split(".")
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "ac",
                                                                   "gov", "net"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def slug(name: str) -> str:
    name = re.sub(r"\b(inc|llc|ltd|corp|corporation|co|company|group|holdings)\b\.?", "",
                  (name or "").lower())
    return re.sub(r"[^a-z0-9]", "", name)


def company_in_host(company: str, host: str) -> bool:
    s = slug(company)
    return len(s) >= 3 and s[:12] in host.replace("-", "").replace(".", "")


def _words(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (t or "").lower())
            if w not in {"the", "and", "of", "a", "an", "to", "in", "for", "remote", "hybrid",
                         "summer", "2026", "2027", "us", "usa"}}


def same_title(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / min(len(wa), len(wb)) >= 0.75


class Net:
    """The network lookups, with a per-run cap and a cache in app_settings."""

    def __init__(self, fetcher, store=None, max_lookups: int = 40):
        self.fetcher, self.store, self.left = fetcher, store, max_lookups

    def _cached(self, key: str):
        return (self.store.get_settings().get(key) if self.store else None)

    def _cache(self, key: str, value: str) -> None:
        if self.store:
            self.store.put_setting(key, value)

    def domain_age_days(self, domain: str, today: datetime) -> int | None:
        key = f"rdap_registered:{domain}"
        reg = self._cached(key)
        if reg is None:
            if self.left <= 0:
                return None
            self.left -= 1
            try:
                data = self.fetcher.get_json(f"https://rdap.org/domain/{domain}")
            except Exception:
                data = None
            reg = ""
            for ev in (data or {}).get("events") or []:
                if ev.get("eventAction") == "registration":
                    reg = str(ev.get("eventDate") or "")[:10]
            self._cache(key, reg or "unknown")
        if not reg or reg == "unknown":
            return None
        try:
            d = datetime.fromisoformat(reg).replace(tzinfo=UTC)
        except ValueError:
            return None
        return (today - d).days

    def board_titles(self, company: str) -> list[tuple[str, str]] | None:
        """(title, url) of jobs on the company's Greenhouse, Lever or Ashby board, if it has
        one under the obvious name. None when nothing was looked up."""
        s = slug(company)
        if len(s) < 3 or self.left <= 0:
            return None
        self.left -= 1
        out: list[tuple[str, str]] = []
        tries = [
            (f"https://boards-api.greenhouse.io/v1/boards/{s}/jobs",
             lambda d: [(j.get("title", ""), j.get("absolute_url", ""))
                        for j in (d or {}).get("jobs") or []]),
            (f"https://api.lever.co/v0/postings/{s}?mode=json",
             lambda d: [(j.get("text", ""), j.get("hostedUrl", ""))
                        for j in (d if isinstance(d, list) else [])]),
            (f"https://api.ashbyhq.com/posting-api/job-board/{s}",
             lambda d: [(j.get("title", ""), j.get("jobUrl", ""))
                        for j in (d or {}).get("jobs") or []]),
        ]
        for url, parse in tries:
            try:
                data = self.fetcher.get_json(url)
            except Exception:
                data = None
            if data:
                out.extend(parse(data))
        return out


def verify(p: Posting, net: Net | None = None, blocked: tuple[str, ...] = (),
           today: datetime | None = None) -> Verdict:
    today = today or datetime.now(UTC)
    v = Verdict(checked_at=today.isoformat(timespec="seconds"))
    text = f"{p.title}\n{p.description or ''}"
    host = host_of(p.url)

    # --- strong signs --------------------------------------------------------
    site = blocked_host(p.url, blocked)
    if site:
        v.reasons.append(f"the link goes to {site}, a blocked pay-to-apply or scam site")
    for rx, why in _SCAM:
        if rx.search(text):
            v.reasons.append(why)
    fake = bool(v.reasons)

    # --- where the link goes -------------------------------------------------
    direct = (p.source or "").lower() in DIRECT_SOURCES
    on_ats = on_hosts(host, ATS_HOSTS)
    on_board = on_hosts(host, JOB_BOARDS)
    own_site = bool(host) and company_in_host(p.company, host) and not on_board
    confirmed = False
    if direct or on_ats:
        v.good.append("the apply link is on the company's own hiring system")
        confirmed = True
    elif own_site:
        v.good.append(f"the apply link is on the company's own website ({host})")
    elif on_board:
        v.reasons.append(f"the link goes to a job board ({registrable(host)}), not the company")
    elif host:
        v.reasons.append(f"the link goes to {registrable(host)}, which isn't the company's site "
                         "or a hiring system companies use")

    # --- weaker signs --------------------------------------------------------
    if not (p.company or "").strip() or slug(p.company) in ("", "confidential", "unknown",
                                                           "privatecompany", "undisclosed"):
        v.reasons.append("no company name")
    if FREE_MAIL.search(p.description or ""):
        v.reasons.append("asks you to contact a personal email (Gmail, Yahoo...) instead of a "
                         "company address")
    for rx, why in (_WARN[0], _WARN[2]):
        if rx.search(text):
            v.reasons.append(why)
    if _NO_EXPERIENCE.search(text) and _HIGH_PAY.search(text):
        v.reasons.append("high pay with no experience needed")

    # --- network: company's own board, domain age ----------------------------
    if net is not None and not fake:
        if not confirmed:
            jobs = net.board_titles(p.company)
            match = next((u for t, u in jobs or [] if same_title(t, p.title)), None)
            if match:
                v.good.append("the same job is on the company's own job board")
                v.reasons = [r for r in v.reasons if not r.startswith("the link goes to")]
                confirmed = True
        if host and not on_ats and not on_board and not direct:
            age = net.domain_age_days(registrable(host), today)
            if age is not None and age < 180:
                v.reasons.append(f"the website {registrable(host)} was registered {age} days ago")
                fake = True
            elif age is not None and age < 365:
                v.reasons.append(f"the website {registrable(host)} is less than a year old")
            elif age is not None:
                v.good.append(f"{registrable(host)} has been registered for {age // 365}+ years")

    if fake:
        v.level = "fake"
    elif not v.reasons and (confirmed or (own_site and any("registered for" in g
                                                             for g in v.good))):
        v.level = "real"
    else:
        v.level = "check"
        if not v.reasons:
            v.reasons.append("couldn't confirm the job on the company's own careers page")
    return v
