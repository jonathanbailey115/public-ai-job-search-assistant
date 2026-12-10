"""Apply kit: everything one application form asks for, in form order, ready to copy.

Flow (see docs/APPLYING.md and docs/HOW_IT_WORKS.md):
  1. detect the applicant tracking system (ATS) from the posting URL;
  2. read the form's questions where a public read-only source exists
     (Greenhouse job board API, Lever's hosted form page, Ashby's hosted-page API);
  3. map each question to an answer source:
       profile   name, email, phone, links, school (from profile.yaml contact/education)
       settings  knockout answers (work authorization, sponsorship, start date, relocation,
                 pay, how you heard) from profile.yaml standard_answers only
       file      the tailored resume / cover letter PDFs
       eeo       demographic questions: always "decline to answer"
       custom    free-text questions: Claude drafts from profile facts, fact-checked,
                 and each draft needs the user's approval
       manual    anything only the user can decide (legal agreements, consents, "have you
                 interviewed here before", puzzles, years-of-experience gates)
  4. the dashboard shows the kit; the local filler (tools/fill_local) and the optional
     server dry run read the same kit.

Nothing here ever submits a form.
"""

from __future__ import annotations

import html
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any
from urllib.parse import parse_qs, urlparse

from .collectors.base import html_to_text
from .coverletter import check_paragraph
from .filters import how_heard
from .llm import AuthFailed, BudgetExceeded, Claude
from .models import Posting
from .profile import Profile

log = logging.getLogger("jobassist.applykit")

# ATSs whose hosted forms the filler knows; everything else is kit-only (copy and paste).
FILLABLE_ATS = {"greenhouse", "lever", "ashby"}
# Sites whose terms ban automation: never filled or submitted by code.
NEVER_AUTOMATE = {"linkedin", "indeed", "handshake"}

FIELD_KINDS = ("profile", "settings", "file", "eeo", "custom", "manual")

# Field status: ok (ready), approved (the user approved it), needs_review (proposed, the user must
# approve), needs_you (only the user can answer), blocked (a knockout answer is missing).
DONE = {"ok", "approved"}


# ------------------------------------------------------------------ ATS detection
@dataclass
class AtsRef:
    ats: str
    board: str = ""  # Greenhouse board token / Lever company / Ashby org
    job_id: str = ""


_GH = re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?[^#]*|"
                 r"([A-Za-z0-9_-]+)/jobs/(\d+))", re.I)
_LEVER = re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)/([0-9a-f-]{8,})", re.I)
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{8,})", re.I)


def detect_ats(url: str, source: str = "", board: str = "", external_id: str = "") -> AtsRef:
    u = url or ""
    low = u.lower()
    m = _GH.search(u)
    if m:
        if m.group(1):
            return AtsRef("greenhouse", m.group(1).lower(), m.group(2))
        qs = parse_qs(urlparse(u).query)
        return AtsRef("greenhouse", (qs.get("for") or [board])[0].lower(),
                      (qs.get("token") or [external_id])[0])
    if "gh_jid=" in low and source == "greenhouse":
        qs = parse_qs(urlparse(u).query)
        return AtsRef("greenhouse", board.lower(), (qs.get("gh_jid") or [external_id])[0])
    if source == "greenhouse" and board and external_id:
        return AtsRef("greenhouse", board.lower(), str(external_id))
    m = _LEVER.search(u)
    if m:
        return AtsRef("lever", m.group(1), m.group(2))
    m = _ASHBY.search(u)
    if m:
        return AtsRef("ashby", m.group(1), m.group(2))
    for name, needle in (("workday", "myworkdayjobs.com"), ("icims", ".icims.com"),
                         ("linkedin", "linkedin.com"), ("indeed", "indeed.com"),
                         ("handshake", "joinhandshake.com"), ("smartrecruiters",
                                                              "smartrecruiters.com")):
        if needle in low:
            return AtsRef(name)
    return AtsRef("other")


def form_url(ref: AtsRef, url: str) -> str:
    if ref.ats == "greenhouse" and ref.board and ref.job_id:
        return f"https://job-boards.greenhouse.io/{ref.board}/jobs/{ref.job_id}"
    if ref.ats == "lever" and ref.board and ref.job_id:
        return f"https://jobs.lever.co/{ref.board}/{ref.job_id}/apply"
    if ref.ats == "ashby" and ref.board and ref.job_id:
        return f"https://jobs.ashbyhq.com/{ref.board}/{ref.job_id}/application"
    return url


# ------------------------------------------------------------------ raw questions
@dataclass
class RawQuestion:
    label: str
    type: str  # text | textarea | select | multiselect | boolean | file | location | phone
    required: bool = False
    options: list[str] = field(default_factory=list)
    name: str = ""  # input name/id on the hosted form (selector hint for the filler)
    description: str = ""
    section: str = ""
    eeo: bool = False


_GH_TYPES = {"input_text": "text", "textarea": "textarea", "input_file": "file",
             "input_hidden": "hidden", "multi_value_single_select": "select",
             "multi_value_multi_select": "multiselect"}


def parse_greenhouse(data: dict) -> list[RawQuestion]:
    out: list[RawQuestion] = []

    def add(q: dict, section: str = "", eeo: bool = False) -> None:
        fields = q.get("fields") or []
        if not fields:
            return
        # "Resume/CV" has a file field and a paste-text alternative: keep the file one
        f = next((x for x in fields if x.get("type") == "input_file"), fields[0])
        typ = _GH_TYPES.get(f.get("type", ""), "text")
        if typ == "hidden":
            return
        out.append(RawQuestion(
            label=" ".join(str(q.get("label") or "").split()), type=typ,
            required=bool(q.get("required")),
            options=[str(v.get("label")) for v in f.get("values") or []],
            name=str(f.get("name") or ""), description=html_to_text(q.get("description")),
            section=section, eeo=eeo))

    for q in data.get("questions") or []:
        add(q)
    for q in data.get("location_questions") or []:
        add(q, "Location")
    for block in data.get("compliance") or []:
        for q in block.get("questions") or []:
            add(q, "Voluntary self-identification", eeo=True)
    demo = data.get("demographic_questions") or {}
    for q in (demo.get("questions") or []) if isinstance(demo, dict) else []:
        opts = [str(a.get("label")) for a in q.get("answer_options") or []]
        out.append(RawQuestion(label=str(q.get("label") or ""), type="select",
                               required=bool(q.get("required")), options=opts,
                               name=str(q.get("id") or ""),
                               section="Voluntary self-identification", eeo=True))
    return out


_LEVER_STD = [  # (input name, label, type)
    ("resume", "Resume/CV", "file"), ("name", "Full name", "text"),
    ("email", "Email", "text"), ("phone", "Phone", "text"),
    ("location", "Current location", "location"), ("org", "Current company", "text"),
    ("urls[LinkedIn]", "LinkedIn URL", "text"), ("urls[GitHub]", "GitHub URL", "text"),
    ("urls[Portfolio]", "Portfolio URL", "text"), ("urls[Other]", "Other website", "text"),
    ("comments", "Additional information", "textarea"),
]
_LEVER_TYPES = {"multiple-choice": "select", "multiple-select": "multiselect",
                "dropdown": "select", "textarea": "textarea", "text": "text",
                "file-upload": "file"}


def parse_lever(page: str) -> list[RawQuestion]:
    out: list[RawQuestion] = []
    for name, label, typ in _LEVER_STD:
        m = re.search(rf'<input[^>]*name="{re.escape(name)}"[^>]*>', page) or (
            re.search(rf'<textarea[^>]*name="{re.escape(name)}"', page))
        if m:
            out.append(RawQuestion(label=label, type=typ, name=name,
                                   required="required" in m.group(0)))
    for m in re.finditer(r'name="cards\[([^\]]+)\]\[baseTemplate\]"\s+value="([^"]*)"', page):
        card_id = m.group(1)
        try:
            card = json.loads(html.unescape(m.group(2)))
        except ValueError:
            continue
        for i, f in enumerate(card.get("fields") or []):
            out.append(RawQuestion(
                label=" ".join(str(f.get("text") or "").split()),
                type=_LEVER_TYPES.get(f.get("type", ""), "text"),
                required=bool(f.get("required")),
                options=[str(o.get("text")) for o in f.get("options") or []],
                name=f"cards[{card_id}][field{i}]",
                description=html_to_text(f.get("description")),
                section=str(card.get("text") or "")))
    # EEO survey (US postings): radio groups named eeo[gender] etc.
    for kind in ("gender", "race", "veteran", "disability"):
        if f'name="eeo[{kind}]"' in page:
            opts = re.findall(rf'name="eeo\[{kind}\]"[^>]*value="([^"]*)"', page)
            out.append(RawQuestion(label=kind.capitalize(), type="select",
                                   options=[html.unescape(o) for o in opts if o],
                                   name=f"eeo[{kind}]", section="EEO", eeo=True))
    return out


_ASHBY_TYPES = {"String": "text", "Email": "text", "Phone": "phone", "LongText": "textarea",
                "File": "file", "Boolean": "boolean", "ValueSelect": "select",
                "MultiValueSelect": "multiselect", "Location": "location", "Date": "text",
                "Number": "text", "Score": "select"}

ASHBY_QUERY = (
    "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) "
    "{ jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, "
    "jobPostingId: $jobPostingId) { id title applicationForm { id sections { title "
    "fieldEntries { ... on FormFieldEntry { id field isRequired descriptionHtml } } } } } }")


def parse_ashby(data: dict) -> list[RawQuestion]:
    posting = ((data or {}).get("data") or {}).get("jobPosting") or {}
    form = posting.get("applicationForm") or {}
    out: list[RawQuestion] = []
    for section in form.get("sections") or []:
        for e in section.get("fieldEntries") or []:
            f = e.get("field") or {}
            if not f or f.get("isDeactivated"):
                continue
            out.append(RawQuestion(
                label=" ".join(str(f.get("title") or "").split()),
                type=_ASHBY_TYPES.get(str(f.get("type")), "text"),
                required=bool(e.get("isRequired")),
                options=[str(v.get("label")) for v in f.get("selectableValues") or []],
                name=str(f.get("path") or ""),
                description=html_to_text(e.get("descriptionHtml")),
                section=str(section.get("title") or "")))
    return out


_CAPTCHA = re.compile(r"recaptcha|hcaptcha|turnstile|challenges\.cloudflare|arkoselabs|"
                      r"funcaptcha", re.I)


def page_has_captcha(page: str) -> bool:
    return bool(_CAPTCHA.search(page or ""))


def fetch_questions(ref: AtsRef, fetcher) -> tuple[list[RawQuestion] | None, str | None,
                                                    bool | None]:
    """(questions, error, captcha_seen). None questions = couldn't read the form."""
    try:
        if ref.ats == "greenhouse" and ref.board and ref.job_id:
            data = fetcher.get_json(f"https://boards-api.greenhouse.io/v1/boards/{ref.board}"
                                    f"/jobs/{ref.job_id}", params={"questions": "true"})
            if data is None:
                return None, _status_text(fetcher), None
            return parse_greenhouse(data), None, None
        if ref.ats == "lever" and ref.board and ref.job_id:
            page = fetcher.get_text(f"https://jobs.lever.co/{ref.board}/{ref.job_id}/apply")
            if page is None:
                return None, _status_text(fetcher), None
            return parse_lever(page), None, page_has_captcha(page)
        if ref.ats == "ashby" and ref.board and ref.job_id:
            data = fetcher.post_json(
                "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting",
                {"operationName": "ApiJobPosting", "query": ASHBY_QUERY,
                 "variables": {"organizationHostedJobsPageName": ref.board,
                               "jobPostingId": ref.job_id}})
            if data is None:
                return None, _status_text(fetcher), None
            qs = parse_ashby(data)
            return (qs or None), (None if qs else "form not found"), None
    except Exception as e:  # a parser bug must not stop the kit
        log.exception("reading the form failed")
        return None, f"{type(e).__name__}", None
    return None, None, None


def _status_text(fetcher) -> str:
    st = getattr(fetcher, "last_status", None)
    if st == 404:
        return "the posting is gone (HTTP 404); it may be closed"
    return f"couldn't read the form (HTTP {st})" if st else "couldn't read the form"


# ------------------------------------------------------------------ standard fields
def standard_questions(ats: str) -> list[RawQuestion]:
    """For forms we can't read: the fields nearly every application asks for."""
    return [RawQuestion(label=lbl, type=typ, required=req) for lbl, typ, req in (
        ("First Name", "text", True), ("Last Name", "text", True), ("Email", "text", True),
        ("Phone", "phone", True), ("Location (City, State)", "location", False),
        ("Resume", "file", True), ("Cover Letter", "file", False),
        ("LinkedIn Profile", "text", False), ("GitHub / Portfolio", "text", False),
        ("School", "text", False), ("Degree", "text", False), ("Major", "text", False),
        ("Graduation date", "text", False), ("GPA", "text", False),
        ("Are you legally authorized to work in the United States?", "select", True),
        ("Will you now or in the future require visa sponsorship?", "select", True),
        ("Earliest start date", "text", False),
        ("Are you willing to relocate?", "select", False),
        ("Desired pay", "text", False),
        ("How did you hear about this position?", "text", False),
    )]


# ------------------------------------------------------------------ classification
def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower()).strip()


def norm_question(s: str) -> str:
    return " ".join(_norm(s).split())


_EEO = re.compile(r"\b(gender|race|racial|ethnic|ethnicity|hispanic|latino|veteran|"
                  r"disabilit|sexual orientation|transgender|pronoun|lgbt)", re.I)
_DECLINE = re.compile(r"decline|don.?t wish|do not wish|prefer not|not to (say|disclose|"
                      r"answer|self)|choose not|rather not|not disclose|wish not", re.I)
# Questions only the user may answer (legal, consent, history with the company, puzzles).
_MANUAL = re.compile(
    r"arbitrat|agree|agreement|consent|acknowledg|certify|attest|privacy|terms|policy|"
    r"signature|sign here|interviewed|worked (for|at|with) (us|\w+ before)|previously "
    r"(employed|worked|applied)|former employee|relative|related to|referr|referred|"
    r"conflict of interest|non.?compete|background check|drug|convicted|criminal|felony|"
    r"18 years|eighteen|over the age|age of|years of (professional )?experience|"
    r"minimum of \d+ years|in.?person|on.?site|hybrid|office|travel|shift|weekend|"
    r"night|overtime|text message|sms|whatsapp|notetaker|recording|secret|encoded|"
    r"language skill|languages|fluent|security clearance.*(able|eligible|obtain)", re.I)


@dataclass
class Rule:
    pattern: re.Pattern
    key: str


_RULES = [Rule(re.compile(p, re.I), k) for p, k in (
    (r"^first name|^preferred first|^given name", "first_name"),
    (r"^last name|^surname|^family name", "last_name"),
    (r"^(full |legal )?name$|^your name|^full legal name|^legal name", "full_name"),
    (r"e-?mail", "email"),
    (r"phone|mobile|cell", "phone"),
    (r"resume|\bcv\b", "resume"),
    (r"cover letter", "cover_letter"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"website|portfolio|personal (site|url)|other url|blog", "website"),
    (r"current (company|employer)|present employer|^company$", "current_company"),
    (r"current (title|position|role)", "current_title"),
    (r"(school|university|college|institution)", "school"),
    (r"\bmajor\b|field of study|area of study|discipline", "major"),
    (r"\bdegree\b", "degree"),
    (r"graduat", "graduation"),
    (r"\bgpa\b|grade point", "gpa"),
    (r"(legally )?authori[sz]ed to work|eligib\w* to work|right to work|work "
     r"authori[sz]ation", "work_auth"),
    (r"sponsor", "sponsorship"),
    (r"citizen", "citizen"),
    (r"security clearance|clearance", "clearance"),
    (r"earliest|start date|available to start|availability to start|when can you start|"
     r"when .*start", "start_date"),
    (r"relocat", "relocate"),
    (r"(desired|expected|expectation|requested).*(pay|salary|compensation|wage|rate)|"
     r"(pay|salary|compensation|wage).*(expect|desired|requirement)|hourly rate", "pay"),
    (r"how (did )?you (hear|find|learn)|where did you (hear|find|learn)|referral source|"
     r"^source$", "how_heard"),
    (r"transportation", "transportation"),
    (r"address from which|city.*state|location|where (are you|do you) (located|live|"
     r"plan)|current city|^city$|address", "location"),
)]


def classify(q: RawQuestion) -> str:
    """Return a profile/settings key, 'eeo', 'manual' or 'custom'."""
    label = q.label or ""
    text = f"{label} {q.description}"
    if q.eeo or (_EEO.search(label) and q.type in ("select", "multiselect", "boolean")):
        return "eeo"
    if q.type == "file":
        if re.search(r"cover", label, re.I):
            return "cover_letter"
        if re.search(r"resume|\bcv\b", label, re.I):
            return "resume"
        return "manual"
    for rule in _RULES:
        if rule.pattern.search(label):
            # "Agreement to ..." about relocation etc. still goes to manual
            if rule.key in ("location",) and _MANUAL.search(label):
                break
            return rule.key
    if _MANUAL.search(text):
        return "manual"
    if q.type in ("textarea",) or (q.type == "text" and len(label) > 40):
        return "custom"
    if q.type in ("select", "multiselect", "boolean"):
        return "manual"
    return "manual"


# ------------------------------------------------------------------ answers
_YES = re.compile(r"^\s*(yes|y|true|i am|i do|i will|i can)\b", re.I)
_NO = re.compile(r"^\s*(no|n|false|i am not|i do not|i don.?t|i will not|i won.?t)\b", re.I)


def match_option(value: str | bool | None, options: list[str]) -> str | None:
    """Pick the option that means `value` (Yes/No/decline/free text)."""
    if value is None or not options:
        return None if options else (None if value is None else str(value))
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    v = str(value).strip()
    low = v.lower()
    for o in options:
        if o.strip().lower() == low:
            return o
    if low == "decline":
        return next((o for o in options if _DECLINE.search(o)), None)
    if low in ("yes", "no"):
        pat = _YES if low == "yes" else _NO
        hit = [o for o in options if pat.search(o)]
        return hit[0] if len(hit) == 1 else (hit[0] if hit else None)
    for o in options:  # "Handshake" vs "Handshake (job board)"
        ol = o.lower()
        if ol.startswith(low) or low.startswith(ol) or (len(low) > 3 and low in ol):
            return o
    return None


def _pretty_date(value) -> str:
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return f"{d:%B} {d.day}, {d.year}"


def _grad(profile: Profile) -> str:
    edu = next(iter(profile.entries_of("education")), None)
    end = str((edu.data.get("end_date") if edu else "") or "")
    try:
        y, m = end.split("-")[:2]
        return f"{date(int(y), int(m), 1):%B} {y}"
    except (ValueError, TypeError):
        return end


def _current_job(profile: Profile) -> tuple[str, str]:
    for e in profile.entries_of("experience"):
        if str(e.data.get("end_date") or "").lower() in ("present", "current", ""):
            return str(e.data.get("company") or ""), str(e.data.get("position") or "")
    return "", ""


@dataclass
class Answer:
    value: str | None
    status: str = "ok"
    note: str = ""


def profile_answer(key: str, q: RawQuestion, p: Posting, profile: Profile,
                   housing_offered: bool | None = None) -> Answer:
    c = profile.contact
    a = profile.standard_answers
    name = str(c.get("name") or "").split()
    edu = next(iter(profile.entries_of("education")), None)
    gh = f"https://github.com/{c['github']}" if c.get("github") else None
    li = f"https://www.linkedin.com/in/{c['linkedin']}" if c.get("linkedin") else None

    def missing(what: str) -> Answer:
        return Answer(None, "blocked", f"Set {what} in profile.yaml standard_answers first")

    if key == "first_name":
        return Answer(name[0] if name else None)
    if key == "last_name":
        return Answer(name[-1] if len(name) > 1 else None)
    if key == "full_name":
        return Answer(c.get("name"))
    if key == "email":
        return Answer(c.get("email"))
    if key == "phone":
        return Answer(c.get("phone"))
    if key == "location":
        return Answer(c.get("location"))
    if key == "linkedin":
        return Answer(li)
    if key in ("github", "website"):
        return Answer(gh, note="Your GitHub (you have no personal website yet)"
                      if key == "website" else "")
    if key == "current_company":
        return Answer(_current_job(profile)[0] or None)
    if key == "current_title":
        return Answer(_current_job(profile)[1] or None)
    if key == "school":
        return Answer(edu.data.get("institution") if edu else None)
    if key == "degree":
        if not edu:
            return Answer(None, "needs_you")
        deg = {"BS": "Bachelor of Science", "BA": "Bachelor of Arts"}.get(
            str(edu.data.get("degree")), str(edu.data.get("degree")))
        return Answer(deg)
    if key == "major":
        area = str(edu.data.get("area") or "") if edu else ""
        return Answer(re.sub(r"\s*\(.*\)", "", area) or None)
    if key == "graduation":
        return Answer(_grad(profile) or None, note="Expected")
    if key == "gpa":
        gpa = next((re.search(r"\d\.\d+", f.text).group(0) for f in profile.facts.values()
                    if f.id.endswith(".gpa") and f.usable and re.search(r"\d\.\d+", f.text)),
                   None)
        return Answer(gpa)
    if key == "work_auth":
        if not a.get("work_authorization"):
            return missing("work_authorization")
        return Answer("Yes")
    if key == "sponsorship":
        if a.get("requires_sponsorship") is None:
            return missing("requires_sponsorship")
        return Answer("Yes" if a["requires_sponsorship"] else "No")
    if key == "citizen":
        if a.get("us_citizen") is None:
            return Answer(None, "needs_you", "U.S. citizen? Not in your standard answers")
        return Answer("Yes" if a["us_citizen"] else "No")
    if key == "clearance":
        if q.type in ("select", "boolean"):
            return Answer("No", note=str(a.get("security_clearance") or ""))
        return Answer(str(a.get("security_clearance") or "None currently held"))
    if key == "start_date":
        if not a.get("earliest_start_date"):
            return missing("earliest_start_date")
        return Answer(_pretty_date(a["earliest_start_date"]))
    if key == "relocate":
        rule = a.get("relocate_for_summer_if_housing")
        if not rule:
            return missing("relocate_for_summer_if_housing")
        if q.type in ("select", "boolean"):
            if housing_offered:
                return Answer("Yes", note="The posting mentions housing or relocation help")
            return Answer("Yes", "needs_review",
                          "You'd relocate only if they provide housing or relocation help. "
                          "Check the posting, then approve or change")
        return Answer("Yes, for a 10-12 week internship if housing or relocation help is "
                      "provided", "needs_review", str(rule))
    if key == "pay":
        if not a.get("desired_pay"):
            return missing("desired_pay")
        if q.type == "text" and re.search(r"number|numeric|\$|amount|hourly rate", q.label,
                                          re.I):
            return Answer(f"{float(a.get('pay_preferred_min_hourly') or 16):g}")
        return Answer(str(a["desired_pay"]))
    if key == "how_heard":
        return Answer(how_heard(p, a))
    if key == "transportation":
        if a.get("reliable_transportation") is None:
            return Answer(None, "needs_you")
        return Answer("Yes" if a["reliable_transportation"] else "No")
    return Answer(None, "needs_you")


# ------------------------------------------------------------------ kit
@dataclass
class Kit:
    key: str
    ats: str
    form_url: str
    fields: list[dict]
    form_read: bool
    form_error: str | None = None
    captcha: bool | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return kit_status(self.fields)

    def to_json(self) -> dict:
        return {"key": self.key, "ats": self.ats, "form_url": self.form_url,
                "fields": self.fields, "form_read": self.form_read,
                "form_error": self.form_error, "captcha": self.captcha,
                "warnings": self.warnings}


def kit_status(fields: list[dict]) -> str:
    """blocked > needs_review > ready. Optional fields never block."""
    req = [f for f in fields if f.get("required")]
    if any(f["status"] == "blocked" for f in fields):
        return "blocked"
    if any(f["status"] not in DONE for f in req) or any(
            f["status"] == "needs_review" for f in fields):
        return "needs_review"
    return "ready"


def blocked_reason(fields: list[dict]) -> str | None:
    for f in fields:
        if f["status"] == "blocked":
            return f"{f['label']}: {f.get('note') or 'missing answer'}"
    return None


def build_fields(questions: list[RawQuestion], p: Posting, profile: Profile, *,
                 has_resume: bool, has_cover_letter: bool,
                 library: dict[str, str] | None = None,
                 housing_offered: bool | None = None) -> list[dict]:
    library = library or {}
    out: list[dict] = []
    seen: set[str] = set()
    for i, q in enumerate(questions):
        kind_key = classify(q)
        fid = q.name or f"q{i}"
        if fid in seen:
            fid = f"{fid}#{i}"
        seen.add(fid)
        f: dict[str, Any] = {
            "id": fid, "position": i, "label": q.label, "description": q.description[:600],
            "type": q.type, "required": q.required, "options": q.options, "name": q.name,
            "section": q.section, "kind": "manual", "key": kind_key, "value": None,
            "status": "needs_you", "note": "", "sources": [], "flags": []}
        if kind_key == "eeo":
            f["kind"] = "eeo"
            opt = match_option("decline", q.options) if q.options else "Decline to answer"
            if opt:
                f.update(value=opt, status="ok", note="Decline to answer (your default)")
            else:
                f.update(status="ok" if not q.required else "needs_you",
                         note="Optional: leave blank (no 'decline' option)")
        elif kind_key in ("resume", "cover_letter"):
            f["kind"] = "file"
            have = has_resume if kind_key == "resume" else has_cover_letter
            if have:
                f.update(value=kind_key, status="ok")
            elif kind_key == "cover_letter" and not q.required:
                f.update(status="ok", note="Optional; no cover letter made for this job")
            else:
                f.update(status="needs_you", note=f"Make the {kind_key.replace('_', ' ')} "
                                                  "first (button on the job page)")
        elif kind_key == "custom":
            f["kind"] = "custom"
            prev = library.get(norm_question(q.label))
            if prev:
                f.update(value=prev, status="needs_review",
                         note="Your approved answer from an earlier application")
            else:
                f.update(status="needs_review", note="Draft needed")
        elif kind_key == "manual":
            f["kind"] = "manual"
            prev = library.get(norm_question(q.label))
            pick = match_option(prev, q.options) if (prev and q.options) else prev
            if pick:
                f.update(value=pick, status="needs_review",
                         note="Your answer from an earlier application; check it still fits")
            else:
                f.update(note="Only you can answer this one" + (
                    "" if q.required else " (optional)"),
                    status="needs_you" if q.required else "ok")
        else:
            ans = profile_answer(kind_key, q, p, profile, housing_offered)
            f["kind"] = "settings" if kind_key in (
                "work_auth", "sponsorship", "citizen", "clearance", "start_date",
                "relocate", "pay", "how_heard", "transportation") else "profile"
            value = ans.value
            if value is not None and q.options:
                picked = match_option(value, q.options)
                if picked is None:
                    f.update(status="needs_you", note=f"Suggested '{value}', but no option "
                                                      "matches; pick one yourself")
                    value = None
                else:
                    value = picked
            if value is not None:
                f.update(value=value, status=ans.status, note=ans.note)
            elif ans.status == "blocked":
                f.update(status="blocked", note=ans.note)
            else:
                f.update(status="needs_you" if q.required else "ok",
                         note=ans.note or ("Not in your profile" if q.required
                                           else "Optional; not in your profile"))
        out.append(f)
    return out


# ------------------------------------------------------------------ Claude drafts
ANSWER_SYSTEM = """You draft answers to job-application questions for {name}, using
ONLY the facts in their profile below.

Rules:
- Write in first person, plain and specific. No exaggeration, no buzzwords.
- Every answer must cite the fact ids it relies on in "sources". Do not add numbers, dates,
  tools, employers or achievements that are not in the cited facts.
- You may name the company, its product or the role from the posting, and say what you hope
  to learn there, but never claim experience with something that is not in the facts.
- Never claim a skill or tool the profile lists under never_claim, and never call a
  certification earned when the profile marks it in progress.
- Length: short questions 1-3 sentences; "why us" or "tell us about" questions 120-220
  words unless the question asks for a length.
- If the facts can't truthfully answer the question, return an empty answer and say why in
  "cannot_answer". Never guess.

PROFILE
"""

def answer_system(profile: Profile) -> str:
    """ANSWER_SYSTEM with the person's name from the profile."""
    name = (profile.contact or {}).get("name") or "the candidate"
    return ANSWER_SYSTEM.replace("{name}", name)


ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"answers": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "answer": {"type": "string"},
            "sources": {"type": "array", "items": {"type": "string"}},
            "cannot_answer": {"type": "string"},
        },
        "required": ["id", "answer", "sources"]}}},
    "required": ["answers"],
}


def check_answer(text: str, sources: list[str], profile: Profile, posting_text: str
                 ) -> list[str]:
    """Same truthfulness rules as cover-letter paragraphs."""
    problems = check_paragraph(text, sources, profile, posting_text)
    # short answers can't be "much longer than the sources" in a meaningful way
    return [x for x in problems if not x.startswith("much longer")] if len(text) < 1600 \
        else problems


def draft_custom_answers(fields: list[dict], p: Posting, profile: Profile, claude: Claude,
                         model: str) -> list[str]:
    """Fill custom fields that have no value with fact-checked drafts. Returns errors."""
    todo = [f for f in fields if f["kind"] == "custom" and not f.get("value")]
    if not todo:
        return []
    qs = "\n".join(f"- id: {f['id']}\n  question: {f['label']}"
                   + (f"\n  details: {f['description'][:300]}" if f.get("description") else "")
                   + ("\n  (required)" if f.get("required") else "") for f in todo)
    user = (f"POSTING\nCompany: {p.company}\nTitle: {p.title}\nLocation: {p.location}\n\n"
            f"Description:\n{(p.description or '')[:6000]}\n\nQUESTIONS\n{qs}\n\n"
            "Draft an answer for each question id.")
    try:
        data, _cost = claude.call_tool(
            model=model, purpose="apply_answers",
            system_static=answer_system(profile) + profile.summary_for_prompt(), system_dynamic="",
            user=user, tool_name="draft_answers",
            tool_description="Return a drafted answer for each question id.",
            schema=ANSWER_SCHEMA, max_tokens=2500, reserve=0.02)
    except AuthFailed:
        raise
    except BudgetExceeded as e:
        return [f"answers not drafted: {e}"]
    except Exception as e:
        log.exception("answer drafting failed")
        return [f"answers not drafted: {type(e).__name__}"]
    by_id = {f["id"]: f for f in todo}
    posting_text = f"{p.company} {p.title} {p.description}"
    for item in data.get("answers") or []:
        f = by_id.get(str(item.get("id")))
        if f is None:
            continue
        text = str(item.get("answer") or "").strip()
        sources = [str(s) for s in item.get("sources") or []]
        if not text:
            f.update(note="Claude couldn't answer from your profile: "
                     + (str(item.get("cannot_answer") or "no matching facts"))[:200],
                     status="needs_you" if f.get("required") else "ok")
            continue
        flags = check_answer(text, sources, profile, posting_text)
        f.update(value=text, sources=sources, flags=flags, status="needs_review",
                 note=("Draft from your profile; fact-check found problems, edit before "
                       "approving" if flags else "Draft from your profile facts; read and "
                                                 "approve"))
    return []


def housing_offered(text: str) -> bool:
    return bool(re.search(r"housing (stipend|provided|assistance|support)|relocation "
                          r"(assistance|stipend|support|package|bonus)|corporate housing|"
                          r"provided housing", text or "", re.I))


def build_kit(p: Posting, profile: Profile, *, fetcher=None, has_resume: bool,
              has_cover_letter: bool, library: dict[str, str] | None = None,
              claude: Claude | None = None, model: str = "") -> Kit:
    ref = detect_ats(p.url, p.source, p.board, p.external_id)
    url = form_url(ref, p.url)
    questions, error, captcha = (None, None, None)
    if fetcher is not None and ref.ats in FILLABLE_ATS:
        questions, error, captcha = fetch_questions(ref, fetcher)
    warnings: list[str] = []
    read = bool(questions)
    if not questions:
        questions = standard_questions(ref.ats)
        if ref.ats in FILLABLE_ATS:
            warnings.append(f"Couldn't read this form's questions ({error or 'no data'}); "
                            "showing the usual fields. Check the form for extra questions.")
        else:
            warnings.append("This site's questions can't be read automatically; these are "
                            "the usual fields. Copy what the form asks for.")
    if ref.ats in NEVER_AUTOMATE:
        warnings.append(f"{ref.ats.capitalize()} doesn't allow automated applying. Use the "
                        "kit and apply by hand.")
    fields = build_fields(questions, p, profile, has_resume=has_resume,
                          has_cover_letter=has_cover_letter, library=library,
                          housing_offered=housing_offered(p.description))
    if claude is not None:
        warnings.extend(draft_custom_answers(fields, p, profile, claude, model))
    return Kit(key=p.key, ats=ref.ats, form_url=url, fields=fields, form_read=read,
               form_error=error, captcha=captcha, warnings=warnings)


def modes_for(ats: str, *, autosubmit_enabled: bool, captcha: bool | None) -> list[str]:
    """Ways to apply, best first."""
    modes = []
    if ats in FILLABLE_ATS and autosubmit_enabled and captcha is not True:
        modes.append("autosubmit")
    if ats not in NEVER_AUTOMATE and ats not in ("workday", "icims"):
        modes.append("fill")
    modes.append("kit")
    return modes
