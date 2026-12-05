"""Cover letters built from the same facts-only profile as the resume.

Layout: greeting, an opening about the role (Claude, posting facts only), two or three body
paragraphs about the person (Claude, every paragraph cites profile fact ids), and a closing the
program writes itself from standard answers (start date, co-op), so dates are never invented.

Every Claude paragraph is checked like a resume bullet: cited facts must exist and be usable;
numbers, tools and employers must come from the cited facts (or, for the posting's own
numbers, the posting); no stronger claim words than the facts use. A failing paragraph is
dropped. If too little survives, a verbatim-facts letter is used instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .factcheck import (
    _ACRONYM,
    _CAMEL,
    _HARMLESS_ACRONYMS,
    _NUM,
    MONTHS,
    SPELLED_NUMBERS,
    STRONG_WORDS,
    TECH_TERMS,
    _has,
    _norm_num,
)
from .llm import Claude
from .models import FilterResult, Posting
from .profile import Profile

_CL_ASK = re.compile(r"cover\s*letter", re.I)
_CL_NO = re.compile(
    r"\b(no|without(?: a)?|not require\w*|n't need|don't need)\s+(?:a\s+)?cover\s*letters?\b|"
    r"cover\s*letters?\s+(?:is|are)\s+not\s+(?:required|needed|necessary)", re.I)
_LEARNING = re.compile(r"\b(learn|learning|grow|growing|develop my|build my|eager|excited to|"
                       r"look forward|hope to|interested in|explore)\b", re.I)
_SELF_CLAIM = re.compile(r"\bI(?:'ve| have| had| built| developed| worked| used| led| managed|"
                         r" created| designed| implemented| configured)\b")
MIN_WORDS, MAX_WORDS = 180, 420


def asks_for_cover_letter(text: str) -> bool:
    text = text or ""
    return bool(_CL_ASK.search(text)) and not _CL_NO.search(text)


@dataclass
class CoverParagraph:
    text: str
    sources: list[str] = field(default_factory=list)


@dataclass
class CoverLetter:
    greeting: str
    opening: str
    body: list[CoverParagraph]
    closing: str
    signoff: str
    model: str = "heuristic"
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        parts = [self.greeting, self.opening, *[p.text for p in self.body], self.closing,
                 self.signoff]
        return "\n\n".join(x.strip() for x in parts if x and x.strip())

    @property
    def words(self) -> int:
        return len(self.text.split())


def _pretty_date(value) -> str:
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        return str(value)
    return f"{d:%B} {d.day}, {d.year}"


def closing_paragraph(p: Posting, f: FilterResult | None, profile: Profile,
                      co_op: str | None = None) -> str:
    start = profile.standard_answers.get("earliest_start_date")
    parts = []
    if start:
        parts.append(f"I am available to start as early as {_pretty_date(start)}")
    is_intern = f is not None and f.job_type in {"internship", "co-op"}
    edu = next(iter(profile.entries_of("education")), None)
    school = edu.data.get("institution") if edu else None
    if is_intern and co_op in {"likely", "check"} and school:
        parts.append(f"and I plan to complete this internship for academic credit at {school}")
    first = (" ".join(parts) + ".") if parts else ""
    return (f"{first} Thank you for considering my application. I would welcome the chance "
            f"to talk about how I can contribute to the {p.title} role.").strip()


def signoff(profile: Profile) -> str:
    c = profile.contact
    lines = ["Sincerely,", c.get("name", "")]
    contact = " | ".join(x for x in (c.get("email"), c.get("phone")) if x)
    if contact:
        lines.append(contact)
    return "\n".join(lines)


# ---------------------------------------------------------------- checking
def check_paragraph(text: str, sources: list[str], profile: Profile,
                    posting_text: str) -> list[str]:
    """Problems with one body paragraph (empty list = OK)."""
    problems: list[str] = []
    text = (text or "").strip()
    if not text:
        return ["empty paragraph"]
    if not sources:
        return ["cites no facts"]
    cited = []
    for sid in sources:
        fact = profile.facts.get(sid)
        if fact is None:
            problems.append(f"unknown fact id {sid}")
        elif not fact.usable:
            problems.append(f"fact {sid} is a draft or needs confirmation")
        else:
            cited.append(fact)
    if problems:
        return problems
    source_text = " ".join(f.text for f in cited)
    cited_entries = {f.entry_id for f in cited}
    entry_terms = " ".join(
        " ".join(map(str, profile.entries[e].data.get("technologies") or []))
        + " " + profile.entries[e].label for e in cited_entries if e in profile.entries)
    skills_text = " ".join(s.name for s in profile.usable_skills())
    known = f"{source_text} {entry_terms} {skills_text}"

    src_nums = {_norm_num(n) for n in _NUM.findall(source_text)}
    post_nums = {_norm_num(n) for n in _NUM.findall(posting_text)}
    for n in _NUM.findall(text):
        if _norm_num(n) not in src_nums | post_nums:
            problems.append(f"number '{n}' is not in the cited facts or the posting")
    for word in SPELLED_NUMBERS + MONTHS:
        if _has(word, text) and not _has(word, source_text) and not _has(word, posting_text):
            if word == "may" and not re.search(r"\bMay\b", text):
                continue
            problems.append(f"quantity/date word '{word}' is not supported")

    # Technologies: from the profile, or from the posting only in a "want to learn" sentence
    sentences = re.split(r"(?<=[.!?])\s+", text)
    for sent in sentences:
        learning = bool(_LEARNING.search(sent)) and not _SELF_CLAIM.search(sent)
        for term in TECH_TERMS:
            if len(term) == 1 or not _has(term, sent) or _has(term, known):
                continue
            if learning and _has(term, posting_text):
                continue
            problems.append(f"names '{term}', which is not in the profile")
        for tok in set(_ACRONYM.findall(sent)) | set(_CAMEL.findall(sent)):
            if tok in _HARMLESS_ACRONYMS or _has(tok, known):
                continue
            if _has(tok, posting_text) and (learning or not _SELF_CLAIM.search(sent)):
                continue  # the company's own product or team name
            problems.append(f"names '{tok}', which is not in the cited facts or skills")

    for other in profile.entries.values():
        if other.id in cited_entries:
            continue
        name = other.data.get("company") or other.data.get("institution")
        if name and len(name) > 3 and _has(name, text) and not _has(name, source_text):
            problems.append(f"mentions {name} without citing it")

    for word in STRONG_WORDS:
        if _has(word, text) and not _has(word, source_text):
            problems.append(f"claim word '{word}' is stronger than the cited facts")

    if len(text) > 1.6 * len(source_text) + 220:
        problems.append("much longer than its sources; may add material")
    return problems


def check_opening(text: str, posting_text: str) -> list[str]:
    """The opening may only talk about the role and company, using the posting's facts."""
    problems = []
    if _SELF_CLAIM.search(text):
        problems.append("opening makes experience claims (those belong in cited paragraphs)")
    post_nums = {_norm_num(n) for n in _NUM.findall(posting_text)}
    for n in _NUM.findall(text):
        if _norm_num(n) not in post_nums:
            problems.append(f"number '{n}' is not in the posting")
    for word in STRONG_WORDS:
        if _has(word, text) and not _has(word, posting_text):
            problems.append(f"claim word '{word}'")
    return problems


# ---------------------------------------------------------------- building
def _relevant_facts(profile: Profile, p: Posting, f: FilterResult | None, kind: str,
                    k: int) -> list:
    from .tailor import _relevance, _wanted_tags

    wanted = _wanted_tags(f) if f else {"teamwork"}
    ptext = f"{p.title} {p.description}"
    facts = [x for e in profile.entries_of(kind) for x in e.facts if x.usable]
    facts.sort(key=lambda x: -_relevance(x.tags, wanted, x.text, ptext))
    return facts[:k]


def heuristic_letter(p: Posting, f: FilterResult | None, profile: Profile,
                     co_op: str | None = None, notes: list[str] | None = None) -> CoverLetter:
    """No-AI letter: the most relevant facts, verbatim, in a fixed frame."""
    edu = next(iter(profile.entries_of("education")), None)
    opening = f"I am applying for the {p.title} position at {p.company}."
    if edu:
        opening += (f" I am a {edu.data.get('degree', '')} {edu.data.get('area', '')} student "
                    f"at {edu.data.get('institution')}.").replace("  ", " ")
    body = []
    proj = _relevant_facts(profile, p, f, "project", 3)
    if proj:
        body.append(CoverParagraph("In my projects: " + " ".join(x.text for x in proj),
                                   [x.id for x in proj]))
    work = _relevant_facts(profile, p, f, "experience", 3)
    if work:
        body.append(CoverParagraph("In my work experience: " + " ".join(x.text for x in work),
                                   [x.id for x in work]))
    return CoverLetter(greeting="Dear Hiring Team,", opening=opening, body=body,
                       closing=closing_paragraph(p, f, profile, co_op),
                       signoff=signoff(profile), model="heuristic", notes=list(notes or []))


COVER_SCHEMA = {
    "type": "object",
    "properties": {
        "opening": {"type": "string",
                    "description": "1-2 sentences: the role, the company, and what in the "
                                   "posting interests the person. No claims about their "
                                   "experience."},
        "paragraphs": {
            "type": "array",
            "description": "2-3 body paragraphs about the person, each citing fact ids.",
            "items": {"type": "object",
                      "properties": {"text": {"type": "string"},
                                     "sources": {"type": "array", "items": {"type": "string"}}},
                      "required": ["text", "sources"]},
        },
    },
    "required": ["opening", "paragraphs"],
}

COVER_SYSTEM = """You write the middle of {name}'s cover letter for one job posting.
The program adds the greeting, the closing (start date, co-op) and the signature itself.

ABSOLUTE RULES (a program checks every paragraph and deletes any that break them):
- opening: 1-2 sentences naming the role and company and what genuinely matches the person in the
  posting. Facts about the company come ONLY from the posting text. No claims about their
  experience in the opening.
- paragraphs: 2-3 short paragraphs (60-110 words each). Every paragraph lists the profile fact
  ids it is based on. Say ONLY what those facts say: no new numbers, tools, results, scope,
  leadership or impact. No "led", "managed", "expert", "advanced", "improved" unless a cited
  fact says so. Team projects stay team projects.
- The letter may say the person wants to learn a tool the posting mentions, but never that
  they have used it unless a cited fact or the skills list says so.
- Plain, sincere, specific. No cliches ("I am writing to express", "passionate", "synergy").
- Total about 250-350 words including the program's closing.

PROFILE (fact ids in brackets):
"""


class ClaudeCoverWriter:
    def __init__(self, claude: Claude, profile: Profile, model: str):
        self.claude = claude
        self.model = model
        self.profile = profile
        name = profile.contact.get("name") or "the candidate"
        self.system = COVER_SYSTEM.replace("{name}", name) + profile.summary_for_prompt()

    def write(self, p: Posting, f: FilterResult | None, co_op: str | None = None
              ) -> CoverLetter:
        user = (f"POSTING\nCompany: {p.company}\nTitle: {p.title}\nLocation: {p.location}\n\n"
                f"Description:\n{p.description[:7000]}\n\nWrite the opening and paragraphs.")
        data, _cost = self.claude.call_tool(
            model=self.model, purpose="cover_letter", system_static=self.system,
            system_dynamic="", user=user, tool_name="write_cover_letter",
            tool_description="Return the cover letter opening and body paragraphs.",
            schema=COVER_SCHEMA, max_tokens=1500, reserve=0.02)
        body = []
        for item in data.get("paragraphs") or []:
            if isinstance(item, dict):
                body.append(CoverParagraph(str(item.get("text", "")),
                                           [str(s) for s in item.get("sources") or []]))
        return CoverLetter(greeting="Dear Hiring Team,", opening=str(data.get("opening", "")),
                           body=body, closing=closing_paragraph(p, f, self.profile, co_op),
                           signoff=signoff(self.profile), model=self.model)


def check_letter(letter: CoverLetter, p: Posting, f: FilterResult | None, profile: Profile,
                 co_op: str | None = None) -> CoverLetter:
    """Drop failing paragraphs; fall back to the verbatim letter when too little is left."""
    posting_text = f"{p.company} {p.title} {p.location} {p.description}"
    notes = list(letter.notes)
    opening = letter.opening
    issues = check_opening(opening, posting_text)
    if issues:
        notes.append(f"opening replaced ({'; '.join(issues[:2])})")
        opening = f"I am applying for the {p.title} position at {p.company}."
    kept = []
    for i, para in enumerate(letter.body, 1):
        issues = check_paragraph(para.text, para.sources, profile, posting_text)
        if issues:
            notes.append(f"paragraph {i} removed ({'; '.join(issues[:2])})")
        else:
            kept.append(para)
    if not kept or (len(letter.body) >= 2 and len(kept) < 2):
        notes.append("too little passed the fact check; used the verbatim-facts letter")
        return heuristic_letter(p, f, profile, co_op, notes)
    out = CoverLetter(greeting=letter.greeting, opening=opening, body=kept,
                      closing=letter.closing, signoff=letter.signoff, model=letter.model,
                      notes=notes)
    if not MIN_WORDS <= out.words <= MAX_WORDS:
        notes.append(f"length {out.words} words (aim for 250-350)")
    return out


# ---------------------------------------------------------------- rendering
def letter_typst(text: str, profile: Profile, today: date | None = None) -> str:
    from .render import _t

    c = profile.contact
    contact = " | ".join(x for x in (c.get("location"), c.get("phone"), c.get("email")) if x)
    today = today or date.today()
    out = [
        '#set page(paper: "us-letter", margin: (x: 1in, y: 0.9in))',
        '#set text(font: "Source Sans 3", size: 11pt)',
        "#set par(justify: false, leading: 0.6em, spacing: 1.1em)",
        f"#text(size: 18pt, weight: \"bold\", {_t(c.get('name', ''))})",
        f"#linebreak()#text(size: 9.5pt, {_t(contact)})",
        "#v(14pt)",
        f"#({_t(f'{today:%B} {today.day}, {today.year}')})",
        "#v(6pt)",
    ]
    for para in text.split("\n\n"):
        lines = [ln for ln in para.split("\n") if ln.strip()]
        out.append("#par(" + " + linebreak() + ".join(_t(ln) for ln in lines) + ")"
                   if len(lines) > 1 else f"#par({_t(para.strip())})")
    return "\n".join(out) + "\n"


def render_letter(text: str, profile: Profile, pdf_path: Path) -> Path:
    import typst

    from .render import _font_dir

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    src = pdf_path.with_suffix(".typ")
    src.write_text(letter_typst(text, profile), encoding="utf-8")
    fonts = _font_dir()
    pdf_path.write_bytes(typst.compile(str(src), font_paths=[fonts] if fonts else []))
    return pdf_path
