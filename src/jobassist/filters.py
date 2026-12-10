"""Hard filters and the internship-for-credit (co-op) eligibility check.

Everything here is plain rules, no Claude calls, so it is cheap, predictable and testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime

from .locations import DEFAULT_COMMUTE, CommuteRules
from .models import CoOpCheck, FilterResult, Posting

# ---------------------------------------------------------------- job type
_INTERN = re.compile(r"\bintern(ship)?s?\b|\bco-?op\b|\bapprentice", re.I)
_COOP = re.compile(r"\bco-?op\b", re.I)
_PART_TIME = re.compile(r"\bpart[- ]?time\b|\bparttime\b|\bhourly\b", re.I)
_ENTRY = re.compile(r"\b(entry[- ]level|junior|jr\.?|associate|new grad|graduate|level i\b|"
                    r"tier 1|tier i\b|technician)\b", re.I)
_SENIOR = re.compile(r"\b(senior|sr\.?|staff|principal|lead|manager|director|head of|vp|"
                     r"vice president|architect|chief|distinguished|expert)\b", re.I)
_YEARS_REQUIRED = re.compile(r"\b([3-9]|1[0-9])\+?\s*(?:or more\s*)?years? of (?:professional |"
                             r"relevant |industry )?experience", re.I)

# Bump whenever filters or scoring change in a way that should re-evaluate postings that
# were already decided. Every score row stores the version it was made under.
# 5: profile adds the job-search assistant project, React and AI tools
# 4: summary / strengths / gaps written to you; 3: U.S. citizen
RULES_VERSION = 5

# ------------------------------------------------------------ role family
# Each family: patterns that count in a TITLE. "IT" and "ML" are matched case-sensitively so
# the English word "it" and units like "ml" never count.
_I = re.I
ROLE_FAMILIES: list[tuple[str, list[re.Pattern]]] = [
    ("networking-security", [re.compile(
        r"\b(network|cyber|infosec|firewall|vpn|noc\b|soc\b|penetration|pen ?test|"
        r"vulnerabilit|identity and access|iam\b|grc\b|threat|"
        r"(?:information|it|cloud|network|application|product|data|security) security|"
        r"security (?:analyst|engineer|operations|intern|specialist|administrator|"
        r"architect|research|co-?op|technician))", _I)]),
    ("it-support", [
        re.compile(r"\b(?:IT|I\.T\.)(?:\b|/)"),  # case-sensitive on purpose
        re.compile(
            r"\b(information technology|help ?desk|service ?desk|desktop support|"
            r"technical support|tech support|support technician|support specialist|"
            r"systems? admin|sysadmin|system administrator|infrastructure|end[- ]user|"
            r"field technician|computer technician|it operations|linux|windows admin|"
            r"site reliability|devops)", _I)]),
    ("qa", [re.compile(r"\b(?:QA|SDET)\b"),
            re.compile(r"\b(quality assurance|quality engineer|software test|test(?:ing)? "
                       r"(?:engineer|analyst|automation|intern|co-?op)|automation test|"
                       r"tester\b)", _I)]),
    ("ai", [re.compile(r"\b(?:AI|A\.I\.|ML|LLMs?|MLOps|GenAI)\b"),
            re.compile(r"\b(artificial intelligence|machine learning|mlops|data annotat|"
                       r"data label|annotation specialist|model evaluation|ai trainer|"
                       r"prompt engineer|generative ai|large language model|deep learning)",
                       _I)]),
    ("software", [re.compile(
        r"\b(software|developer|engineer(ing)?|programmer|full[- ]?stack|front[- ]?end|"
        r"back[- ]?end|web dev|application dev|computer science|data)", _I)]),
]
# Phrases strong enough to classify a vague title ("Summer Intern") from the description.
_STRONG_PHRASES: list[tuple[str, list[re.Pattern]]] = [
    ("networking-security", [re.compile(
        r"\b(cybersecurity|cyber security|information security|network (?:engineer|"
        r"administrat|security|operations)|security operations|soc analyst|"
        r"penetration test|firewall)", _I)]),
    ("it-support", [re.compile(r"\bIT (?:support|help ?desk|operations|department|team)\b"),
                    re.compile(r"\b(information technology|help ?desk|service desk|"
                               r"desktop support|technical support|system administrat)", _I)]),
    ("qa", [re.compile(r"\bQA\b"),
            re.compile(r"\b(quality assurance|software testing|test automation|"
                       r"test cases)", _I)]),
    ("ai", [re.compile(r"\b(?:LLMs?|AI/ML|MLOps)\b"),
            re.compile(r"\b(machine learning|artificial intelligence|data annotation|"
                       r"data labeling|model evaluation|large language model|"
                       r"generative ai|ai models?)\b", _I)]),
]
_FALLBACK_WINDOW = 600  # characters of description to look at for vague titles
_SIMPLIFY_BOILERPLATE = re.compile(r"^.*?Listed on SimplifyJobs under '[^']*'\..*?"
                                   r"Full description is on the application page\.", re.S)


def _matches(patterns: list[re.Pattern], text: str) -> bool:
    return any(p.search(text) for p in patterns)


# Not-tech roles to drop even if a word above matches by accident.
_NON_TECH = re.compile(r"\b(marketing|sales|account executive|recruit|human resources|\bhr\b|"
                       r"finance|accounting|legal|paralegal|nurse|clinical|mechanical engineer|"
                       r"civil engineer|electrical engineer|chemical|hardware engineer|"
                       r"business development|graphic design|social media|content writer|"
                       r"barista|cashier|warehouse|driver)\b", re.I)

ROLE_PRIORITY = {"it-support": 3, "networking-security": 3, "qa": 3, "ai": 3, "software": 1,
                 "other": 0}

_GRAD_ONLY = re.compile(r"\b(phd|ph\.d|doctoral|research scientist|postdoc|mba|master'?s)\b",
                        re.I)

# ---------------------------------------------------------------- location
_REMOTE = re.compile(r"\bremote\b|\banywhere\b|work from home|\bwfh\b", re.I)


_NON_US = re.compile(
    r"\b(uk|united kingdom|england|london|ireland|dublin|canada|ontario|\bon\b,? canada|"
    r"toronto|vancouver|montreal|quebec|bc\b|india|bangalore|bengaluru|hyderabad|germany|"
    r"berlin|munich|france|paris|netherlands|amsterdam|spain|madrid|italy|poland|sweden|"
    r"stockholm|switzerland|zurich|israel|tel aviv|singapore|japan|tokyo|china|shanghai|"
    r"beijing|hong kong|taiwan|korea|seoul|australia|sydney|melbourne|brazil|mexico|"
    r"philippines|emea|apac|latam|europe)\b", re.I)


def is_outside_us(location: str) -> bool:
    """True when a location names only non-US places (e.g. 'London, UK', 'Toronto, ON')."""
    if not location or not _NON_US.search(location):
        return False
    parts = [x.strip() for x in re.split(r"[;|/]", location) if x.strip()]
    return all(_NON_US.search(x) for x in parts)


def classify_job_type(p: Posting) -> str:
    text = f"{p.title} {p.employment_type or ''}"
    if _COOP.search(text):
        return "co-op"
    if _INTERN.search(text):
        return "internship"
    if _PART_TIME.search(text) or (p.employment_type or "").lower() in {"parttime", "part-time"}:
        return "part-time"
    if _ENTRY.search(p.title):
        return "entry-level"
    if (p.employment_type or "").lower() in {"fulltime", "full-time", "full time"}:
        return "full-time"
    return "unknown"


def classify_role(p: Posting) -> str:
    title = p.title
    if _NON_TECH.search(title):
        return "other"
    for family, patterns in ROLE_FAMILIES:
        if _matches(patterns, title):
            return family
    # Vague titles ("Summer Intern"): only a strong phrase near the top of the real
    # description counts. SimplifyJobs placeholder text never does.
    head = _SIMPLIFY_BOILERPLATE.sub("", p.description or "").strip()[:_FALLBACK_WINDOW]
    for family, patterns in _STRONG_PHRASES:
        if _matches(patterns, head):
            return family
    return "other"


_HYBRID = re.compile(r"\bhybrid\b|"
                     r"\b\d\s*(?:-\s*\d\s*)?days? (?:a|per) week in (?:the )?office", re.I)
_ONSITE = re.compile(r"\bon-?site\b|\bin[- ]office\b|\bin[- ]person\b|fully in[- ]office", re.I)
_HOUSING = re.compile(r"\bhousing\b|relocation (?:assistance|stipend|package|support|bonus)|"
                      r"\blodging\b|\bcorporate apartment|"
                      r"relocation (?:will be )?(?:provided|covered)",
                      re.I)
_NO_HOUSING_REASON = ("beyond driving distance: a move or temporary housing is on you, "
                      "so only worth it if the company provides housing "
                      "or relocation help")


_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?)\s*(k\b)?"
_PAY_RANGE = re.compile(_MONEY + r"(?:\s*(?:-|\u2013|\u2014|to)\s*" + _MONEY + r")?"
                        r"\s*(?:/|per|an|a)?\s*(hour|hr|h\b|year|yr|annually|annual|month|week)?",
                        re.I)
_UNPAID = re.compile(r"\bunpaid\b|\bno (?:monetary )?compensation\b|\bvolunteer position\b", re.I)
HOURS_PER_YEAR = 2080


def _to_hourly(amount: str, k: str | None, unit: str | None) -> float | None:
    v = float(amount.replace(",", ""))
    if k:
        v *= 1000
    unit = (unit or "").lower()
    if unit in {"hour", "hr", "h"}:
        return v
    if unit in {"year", "yr", "annually", "annual"} or v >= 20000:
        return v / HOURS_PER_YEAR
    if unit == "month":
        return v * 12 / HOURS_PER_YEAR
    if unit == "week":
        return v / 40
    if 7 <= v <= 150:  # a bare small number next to pay words is almost always hourly
        return v
    return None


def parse_pay(text: str) -> tuple[float | None, float | None, bool]:
    """(min hourly, max hourly, unpaid) from posting text; None when no pay is stated."""
    text = text or ""
    if _UNPAID.search(text):
        return None, None, True
    lows: list[float] = []
    highs: list[float] = []
    for m in _PAY_RANGE.finditer(text):
        a, ak, b, bk, unit = m.groups()
        lo = _to_hourly(a, ak or bk, unit)
        hi = _to_hourly(b, bk, unit) if b else lo
        if lo is None or hi is None or lo > 500 or hi > 500:
            continue
        lows.append(lo)
        highs.append(hi)
    if not lows:
        return None, None, False
    return round(min(lows), 2), round(max(highs), 2), False


def how_heard(p: Posting, answers: dict | None = None) -> str:
    """Answer for "How did you hear about this role?" based on where the posting came from."""
    table = (answers or {}).get("how_heard") or {}
    if not isinstance(table, dict):
        return str(table)
    src = (p.source or "").lower()
    for key in ("handshake", "linkedin", "indeed"):
        if key in src and table.get(key):
            return table[key]
    return table.get("default", "Company website")


_REMOTE_TEXT = re.compile(
    r"fully remote|100% remote|remote (?:position|role|opportunity|option|internship)|"
    r"(?:this|the) (?:position|role|internship|job) is remote|"
    r"work(?:ing)? remotely|remote[- ]first|remote or hybrid|hybrid or remote|"
    r"remote/hybrid|hybrid/remote|work from home (?:position|role|opportunity)", re.I)
_NOT_REMOTE = re.compile(
    r"\b(?:not|no|never|unable to|cannot|can't|won't)\b[^.]{0,40}\b(?:remote|work from home|"
    r"telework|telecommut)|non-remote|"
    r"remote[^.]{0,30}\b(?:unavailable|not (?:available|possible|offered|permitted|an option))|"
    r"occasional remote|remote (?:days?|work) (?:may be|is) (?:allowed|permitted) after", re.I)
_HYBRID_WORK = re.compile(
    r"\bhybrid\b(?! cloud| infrastructure| environment| it| network| app)[^.]{0,20}"
    r"\b(?:schedule|work|role|position|option|model|arrangement|basis)\b|"
    r"remote or hybrid|hybrid or remote|remote/hybrid|hybrid/remote|\bhybrid,? remote\b|"
    r"^\s*hybrid\b", re.I | re.M)


def remote_signals(p: Posting) -> tuple[bool, bool]:
    """(remote, hybrid_option) from the location line, the title, or clear remote wording at
    the start of the description ("fully remote", "remote or hybrid"); negations veto the
    description. Hybrid counts only as a work arrangement, not "hybrid cloud"."""
    loc = p.location or ""
    text = (p.description or "")[:3000]
    remote = bool(p.remote or _REMOTE.search(loc) or re.search(r"\bremote\b", p.title or "",
                                                                 re.I))
    if not remote and _REMOTE_TEXT.search(text) and not _NOT_REMOTE.search(text):
        remote = True
    hybrid = remote and bool(re.search(r"\bhybrid\b", loc, re.I)
                             or _HYBRID_WORK.search(f"{p.title}\n{text}"))
    return remote, hybrid


def work_mode(p: Posting) -> str:
    """remote | hybrid | onsite | unknown, from the location line, the title and the start
    of the text."""
    loc = p.location or ""
    if remote_signals(p)[0]:
        return "remote"
    text = f"{loc} {(p.description or '')[:3000]}"
    if _HYBRID.search(text):
        return "hybrid"
    if _ONSITE.search(text):
        return "onsite"
    return "unknown"


def housing_support(p: Posting) -> str:
    return "offered" if _HOUSING.search(p.description or "") else "not-mentioned"


def in_nearby_state(location: str, commute: CommuteRules = DEFAULT_COMMUTE) -> bool:
    """Is the location in one of the nearby states from data/locations.yaml?"""
    return commute.in_nearby_state(location)


def classify_location(p: Posting, commute: CommuteRules = DEFAULT_COMMUTE
                      ) -> tuple[str, int | None]:
    """remote | commutable | long-commute | other, plus the drive time in minutes."""
    loc = p.location or ""
    if remote_signals(p)[0]:
        return "remote", None
    minutes = commute.drive_minutes(loc)
    if minutes is None:
        return "other", None
    if minutes <= commute.max_commute_minutes:
        return "commutable", minutes
    if minutes <= commute.long_commute_max_minutes:
        return "long-commute", minutes
    return "other", minutes


def posting_age_days(p: Posting, today: datetime | None = None) -> int | None:
    if p.age_days is not None:
        return p.age_days
    if p.posted_at is None:
        return None
    today = today or datetime.now(UTC).replace(tzinfo=None)
    return max(0, (today - p.posted_at).days)


def apply_filters(p: Posting, max_age_days: int = 30, today: datetime | None = None,
                  commute: CommuteRules = DEFAULT_COMMUTE, pay_floor: float = 15.0,
                  pay_preferred: float = 16.0,
                  blocked_hosts: tuple[str, ...] = ()) -> FilterResult:
    reasons: list[str] = []
    job_type = classify_job_type(p)
    role = classify_role(p)
    loc, minutes = classify_location(p, commute)
    needs_housing = False
    keep = True

    if _SENIOR.search(p.title) and job_type not in {"internship", "co-op"}:
        keep = False
        reasons.append("senior-level title")
    m = _YEARS_REQUIRED.search(p.description or "")
    if m and job_type not in {"internship", "co-op"}:
        keep = False
        reasons.append(f"asks for {m.group(1)}+ years of experience")

    if _GRAD_ONLY.search(p.title):
        keep = False
        reasons.append("aimed at graduate students (PhD/research scientist/master's)")

    if is_outside_us(p.location):
        keep = False
        reasons.append("outside the United States")

    if job_type in {"full-time", "unknown"} and not _ENTRY.search(p.title):
        keep = False
        reasons.append("not an internship, co-op, part-time or entry-level role")

    if role == "other":
        keep = False
        reasons.append("not an IT, networking/security, QA, AI or software role")

    mode = work_mode(p)
    support = "n/a"
    nearby = in_nearby_state(p.location or "", commute)
    if loc == "long-commute":
        # long drives are worth it only for a hybrid job (fewer trips).
        if mode == "onsite":
            keep = False
            reasons.append(f"fully on-site about {minutes} min away; long drives only for hybrid")
        elif mode == "hybrid":
            reasons.append(f"long commute (about {minutes} min drive), hybrid so fewer trips")
        else:
            reasons.append(f"long commute (about {minutes} min drive): only worth it if hybrid, "
                           f"check the schedule")
    if loc == "other":
        if job_type in {"internship", "co-op"}:
            needs_housing = True
            support = housing_support(p)
            if support == "offered":
                reasons.append("needs a summer move; posting mentions housing or relocation help")
            else:
                reasons.append(_NO_HOUSING_REASON)
            if not nearby:
                reasons.append("not in one of your nearby states")
        else:
            keep = False
            reasons.append(f"not remote and not within a {commute.long_commute_max_minutes}"
                           f"-minute drive of {commute.home_city}")

    pay_lo, pay_hi, unpaid = parse_pay(p.description or "")
    pay_note = ""
    if unpaid:
        keep = False
        pay_note = "unpaid"
        reasons.append("unpaid")
    elif pay_hi is not None and pay_hi < pay_floor:
        keep = False
        pay_note = "below floor"
        reasons.append(f"pays about ${pay_hi:.2f}/hr, under the ${pay_floor:.0f}/hr minimum")
    elif pay_hi is not None and pay_hi < pay_preferred:
        pay_note = "below preferred"
        reasons.append(f"pays about ${pay_hi:.2f}/hr, under ${pay_preferred:.0f}/hr: "
                       f"only if the benefits are good")

    age = posting_age_days(p, today)
    if age is not None and age > max_age_days:
        keep = False
        reasons.append(f"posted {age} days ago")

    site = blocked_host(p.url, blocked_hosts)
    if site:
        keep = False
        reasons.append(f"blocked site ({site}): pay-to-apply or scam")
    elif _PAY_TO_APPLY.search(p.description or ""):
        keep = False
        reasons.append("asks you to pay to apply")
    elif reposter_text(p.description or ""):
        keep = False
        reasons.append("repost site (ad wall, apply button leads off-site): find the job on "
                       "the company's own careers page instead")

    if suspicious_url(p.url):
        reasons.append("the application link looks like a test or demo site: check the job is "
                       "on the company's own careers page before sending personal details")

    return FilterResult(keep=keep, reasons=reasons, job_type=job_type, location_class=loc,
                        role_family=role, needs_housing=needs_housing, commute_minutes=minutes,
                        hybrid_option=remote_signals(p)[1],
                        work_mode=mode, housing_support=support, nearby_state=nearby,
                        pay_min_hourly=pay_lo, pay_max_hourly=pay_hi, pay_note=pay_note)


_SUSPICIOUS_HOST = re.compile(r"(^|[.\-])(test|demo|sandbox|staging|qa|dev)\d*([.\-]|$)|"
                              r"(test|demo|sandbox)\d{2,}", re.I)


# Sites that charge to apply or wrap real jobs in paid "job app testing" funnels, and
# WordPress test sites that redirect to them. More are added from the dashboard when the user skips
# a job as "Scam or pay-to-apply" (app_settings "blocked_hosts").
BLOCKED_HOSTS = ("handpickedjobs.com", "wpcomstaging.com", "theelitejob.com",
                 "writerjobusa.com")
_PAY_TO_APPLY = re.compile(r"application fee|registration fee|processing fee|pay (?:a |the )?"
                           r"(?:small |one-time )?fee to (?:apply|start|join)|membership fee "
                           r"to apply|purchase (?:a |our )?(?:training|starter) kit", re.I)


def host_of(url: str) -> str:
    from urllib.parse import urlparse

    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def blocked_host(url: str, extra: tuple[str, ...] | list[str] = ()) -> str | None:
    """The blocked domain this URL is on (itself or a subdomain), or None."""
    host = host_of(url)
    for b in (*BLOCKED_HOSTS, *extra):
        b = b.strip().lower().removeprefix("www.")
        if b and (host == b or host.endswith("." + b)):
            return b
    return None


def suspicious_url(url: str) -> bool:
    """Apply links on a host like csptest2025.applytojob.com or demo-co.example.com."""
    from urllib.parse import urlparse

    host = urlparse(url or "").hostname or ""
    first = host.split(".")[0] if host.count(".") >= 2 else ""
    return bool(first and _SUSPICIOUS_HOST.search(first))


# Repost sites copy jobs behind ad walls and "Read Full Description and Apply" buttons that
# lead to sign-up or paid funnels. Their pages carry a recognisable boilerplate.
_REPOSTER = re.compile(r"read (?:the )?full description and apply|we offer a free job service|"
                       r"consolidating (?:job )?opportunities from various sources|"
                       r"scammers have been requesting payments|"
                       r"do not send any money for (?:job )?applications", re.I)


def reposter_text(text: str) -> bool:
    return bool(_REPOSTER.search(text or ""))


# ------------------------------------------------------------- co-op check
@dataclass(frozen=True)
class CoOpRules:
    """Internship-for-credit (co-op) rules and the calendar they depend on (example values).

    Defaults can be overridden with a `co_op:` block in data/profile.yaml.
    """

    hours_needed: int = 240  # 3 credits x 80 hours of CS-related work
    spring_term_ends: date = date(2027, 5, 22)  # last day of the spring term
    earliest_start: date = date(2027, 6, 1)  # first weekday you are free
    summer_term_begins: date = date(2027, 6, 1)  # summer term starts
    latest_good_start: date = date(2027, 7, 15)  # last start that leaves enough summer weeks
    summer_ends: date = date(2027, 8, 14)  # hours must be done within Summer 2027

    @classmethod
    def from_dict(cls, data: dict | None) -> CoOpRules:
        if not data:
            return cls()
        kwargs = {}
        for f in fields(cls):
            if f.name in data and data[f.name] is not None:
                v = data[f.name]
                kwargs[f.name] = int(v) if f.name == "hours_needed" else (
                    v if isinstance(v, date) else date.fromisoformat(str(v)))
        return cls(**kwargs)


DEFAULT_RULES = CoOpRules()
CO_OP_HOURS_NEEDED = DEFAULT_RULES.hours_needed

_SUMMER_2027 = re.compile(r"summer\s*(of\s*)?2027|2027\s*summer|(may|june|july|august)\s*2027",
                          re.I)
_SUMMER = re.compile(r"\bsummer\b|\b(june|july|august)\b", re.I)
_OTHER_TERM = re.compile(r"\b(fall|autumn|winter|spring)\s*(20\d\d)?\b", re.I)
_WEEKS = re.compile(r"(\d{1,2})\s*(?:-|to|–)?\s*(?:\d{1,2}\s*)?-?\s*weeks?", re.I)
_HOURS_PER_WEEK = re.compile(r"(\d{1,2})\s*(?:-|to|–)\s*(\d{1,2})\s*hours?\s*(?:per|a|/)\s*week|"
                             r"(\d{1,2})\s*hours?\s*(?:per|a|/)\s*week", re.I)
_CONTINUING = re.compile(r"\b(ongoing|continu\w*|through (the )?summer|into (the )?summer|"
                         r"year[- ]round|extend\w*)\b", re.I)

_MONTH_NUM = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_DATE_TEXT = re.compile(
    r"\b(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?\s+"
    r"(?:(\d{1,2})(?:st|nd|rd|th)?,?\s*)?(2027)\b", re.I)
_MONTHS_RE = r"(jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?"
_DATE_RANGE = re.compile(
    rf"\b{_MONTHS_RE}\s*(\d{{1,2}})?(?:st|nd|rd|th)?\s*(?:-|–|—|to|through|until)\s*"
    rf"{_MONTHS_RE}\s*(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s*)?(2027)\b", re.I)
_DATE_ISO = re.compile(r"\b(2027)-(\d{2})-(\d{2})\b")
_DATE_US = re.compile(r"\b(\d{1,2})/(\d{1,2})/(2027|27)\b")
_START_WORD = re.compile(r"\b(start|starting|starts|begin|begins|beginning|from|runs?)\b", re.I)


def find_start_date(text: str) -> tuple[date, bool] | None:
    """Best guess of a 2027 start date in a posting: (date, day_known).

    Prefers a date right after a word like "start"/"begins"; otherwise the earliest 2027 date.
    """
    found: list[tuple[int, date, bool]] = []
    for m in _DATE_RANGE.finditer(text):  # "June-August 2027": the start is the first month
        month = _MONTH_NUM[m.group(1)[:3].lower()]
        day = int(m.group(2)) if m.group(2) else None
        try:
            found.append((m.start(), date(2027, month, day or 1), day is not None))
        except ValueError:
            continue
    for m in _DATE_TEXT.finditer(text):
        month = _MONTH_NUM[m.group(1)[:3].lower()]
        day = int(m.group(2)) if m.group(2) else None
        if day is not None and not 1 <= day <= 31:
            continue
        try:
            found.append((m.start(), date(2027, month, day or 1), day is not None))
        except ValueError:
            continue
    for m in _DATE_ISO.finditer(text):
        try:
            found.append((m.start(), date(2027, int(m.group(2)), int(m.group(3))), True))
        except ValueError:
            continue
    for m in _DATE_US.finditer(text):
        try:
            found.append((m.start(), date(2027, int(m.group(1)), int(m.group(2))), True))
        except ValueError:
            continue
    if not found:
        return None
    for pos, d, known in sorted(found):
        if _START_WORD.search(text[max(0, pos - 40):pos]):
            return d, known
    _pos, d, known = min(found, key=lambda x: x[1])
    return d, known


def _hours(text: str, job_type: str) -> tuple[int | None, int]:
    weeks = None
    wm = _WEEKS.search(text)
    if wm:
        weeks = int(wm.group(1))
    hm = _HOURS_PER_WEEK.search(text)
    if hm:
        hpw = int(hm.group(2) or hm.group(3))
    else:
        hpw = 20 if job_type == "part-time" or re.search(r"part[- ]?time", text, re.I) else 40
    return weeks, hpw


def co_op_check(p: Posting, f: FilterResult, rules: CoOpRules = DEFAULT_RULES) -> CoOpCheck:
    """Could this placement count for internship credit (by default 240 hours in Summer 2027)?

    likely: CS-related, starts in the configured start window (or is a summer 2027
            internship with no date given) and is long enough for the hours;
    check:  something needs confirming (length, late start, part-time continuing into summer);
    no:     not CS-related, a permanent full-time job, or it happens outside Summer 2027.
    """
    need = rules.hours_needed
    text = f"{p.title}\n{p.employment_type or ''}\n{p.description}"
    if f.role_family == "other":
        return CoOpCheck(status="no", reason="not computer-science related")
    if f.job_type == "full-time":
        return CoOpCheck(status="no", reason="full-time permanent role, not a co-op placement")

    weeks, hpw = _hours(text, f.job_type)
    part_time = f.job_type == "part-time" or hpw < 30
    continuing = bool(_CONTINUING.search(text))
    summer_any = bool(_SUMMER_2027.search(text) or _SUMMER.search(text))
    other_term = _OTHER_TERM.search(f"{p.title} {p.employment_type or ''}")
    start = find_start_date(text)
    window = (f"{rules.earliest_start:%b} {rules.earliest_start.day}-"
              f"{rules.latest_good_start:%b} {rules.latest_good_start.day}")

    def length_verdict(prefix: str) -> CoOpCheck:
        if weeks is not None:
            total = weeks * hpw
            if total < need:
                return CoOpCheck(status="check", reason=f"{prefix}; about {total} hours "
                                 f"({weeks} weeks x {hpw} h), needs {need}")
            return CoOpCheck(status="likely", reason=f"{prefix}; about {total} hours "
                             f"({weeks} weeks x {hpw} h) meets {need}")
        weeks_needed = -(-need // max(hpw, 1))
        return CoOpCheck(status="likely", reason=f"{prefix}; length not stated - needs about "
                         f"{weeks_needed} weeks at {hpw} h/week to reach {need} hours")

    # 1. an explicit 2027 start date decides most cases
    if start:
        d, day_known = start
        when = d.strftime("%b %-d, %Y") if day_known else d.strftime("%b %Y")
        before_spring_end = (d < rules.spring_term_ends) if day_known else (d.month < 5)
        if before_spring_end:
            if part_time and (continuing or summer_any):
                return CoOpCheck(status="check", reason=f"starts {when}, during the spring "
                                 "term; part-time and continues into summer - only summer "
                                 "hours count")
            return CoOpCheck(status="no", reason=f"starts {when}, before the Spring 2027 term "
                             f"ends ({rules.spring_term_ends:%b %-d}); co-op credit is for "
                             "Summer 2027 work")
        if day_known and d < rules.earliest_start:
            return CoOpCheck(status="check", reason=f"starts {when}, before you're free on "
                             f"{rules.earliest_start:%b %-d}; ask about a later start")
        if d <= rules.latest_good_start or (not day_known and d.month <= 7):
            month_note = ("" if day_known else " (confirm the exact day is after "
                          f"{rules.spring_term_ends:%b %-d})")
            return length_verdict(f"summer 2027 start {when}{month_note}")
        if d <= rules.summer_ends:
            return CoOpCheck(status="check", reason=f"starts {when}, late in the summer; "
                             f"{need} hours must be finished by mid-August")
        return CoOpCheck(status="no", reason=f"starts {when}, after Summer 2027")

    # 2. no date: go by the term named in the title/type
    if f.job_type in {"internship", "co-op"}:
        if other_term and not summer_any:
            term = other_term.group(0).strip()
            if part_time and continuing:
                return CoOpCheck(status="check", reason=f"{term} term, part-time and "
                                 "continuing; only Summer 2027 hours count")
            return CoOpCheck(status="no", reason=f"{term} term only; credit is for Summer "
                             "2027 work")
        if summer_any:
            return length_verdict("summer CS-related internship, start date not stated "
                                  f"(needs to start {window})")
        return CoOpCheck(status="check", reason="term not stated; confirm it runs in Summer "
                         f"2027 (start {window})")

    if f.job_type == "part-time":
        weeks_needed = -(-need // max(hpw, 1))
        return CoOpCheck(status="check",
                         reason=f"part-time CS role: counts only if it continues through Summer "
                                f"2027 (~{weeks_needed} summer weeks at {hpw} h/week)")
    return CoOpCheck(status="check", reason="entry-level CS role; confirm summer timing and "
                                            "employer approval")
