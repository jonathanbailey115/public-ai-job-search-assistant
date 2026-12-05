"""ATS keyword check: which of the posting's skills, tools and keywords the resume shows.

Each posting keyword lands in one of three groups:
  have             - on the tailored resume, in the posting's own wording;
  say_differently  - the user has it (a usable profile fact or skill) but the resume doesn't
                     use the posting's wording; the suggestion names the fact that supports it;
  missing          - not in the profile. Never added to a resume: this is information only.

Extraction uses Claude Haiku with a forced tool when AI is on (terms are kept only if they
literally occur in the posting, so nothing is invented), otherwise a vocabulary scan.
"""

from __future__ import annotations

import logging
import re

from .factcheck import TECH_TERMS, _has
from .models import Posting, TailoredResume
from .profile import Profile

log = logging.getLogger(__name__)

# Non-technology keywords recruiters and ATS filters commonly search for.
DOMAIN_TERMS = [
    "help desk", "technical support", "it support", "desktop support", "troubleshooting",
    "ticketing", "customer service", "documentation", "testing", "test cases",
    "quality assurance", "qa", "debugging", "data annotation", "data labeling",
    "prompt engineering", "large language models", "llms", "generative ai", "ai",
    "artificial intelligence", "data analysis", "data pipelines", "networking", "routing",
    "switching", "ip addressing", "network security", "cybersecurity", "security",
    "operating systems", "windows", "macos", "hardware", "microsoft 365", "office 365",
    "excel", "rest", "agile", "version control", "object-oriented programming",
    "databases", "relational databases", "database design", "web development", "frontend",
    "front-end", "backend", "full stack", "user interface", "self-hosted", "virtualization",
    "system administration", "scripting", "automation", "communication", "teamwork",
    "problem solving", "problem-solving", "attention to detail", "remote access",
]

# Posting wording -> profile wordings that mean the same thing. Used only to suggest the
# posting's wording where a profile fact already says it another way.
SYNONYMS: dict[str, list[str]] = {
    "version control": ["git", "github"],
    "sql": ["mysql", "mariadb", "parameterized sql"],
    "relational databases": ["relational database design", "mysql", "sql"],
    "databases": ["mysql", "relational database", "database"],
    "database design": ["relational database design", "schema"],
    "large language models": ["claude api", "llms", "local llms"],
    "llms": ["claude api", "local llms"],
    "llm": ["claude api", "local llms"],
    "generative ai": ["claude api", "ai-powered", "ai-assisted"],
    "ai": ["claude api", "ai-powered", "ai-assisted"],
    "artificial intelligence": ["claude api", "ai-powered"],
    "troubleshooting": ["troubleshot", "troubleshooting", "debugging"],
    "debugging": ["debugging", "troubleshooting"],
    "networking": ["tailscale private networking", "network design", "networking"],
    "system administration": ["linux server administration", "set up and manage a personal "
                              "linux server"],
    "self-hosted": ["home linux server", "personal linux server", "self-hosted"],
    "frontend": ["react", "component-based frontend"],
    "front-end": ["react", "component-based frontend"],
    "web development": ["react", "typescript", "html", "css"],
    "user interface": ["react", "component-based frontend", "windows forms"],
    "quality assurance": ["input validation", "fact-checking", "validate"],
    "testing": ["validate", "verified", "fact-checking"],
    "object-oriented programming": ["java", "c#"],
    "rest": ["fastapi"],
    "apis": ["claude api", "jsearch api", "fastapi"],
    "api": ["claude api", "jsearch api", "fastapi"],
    "customer service": ["customer service", "customer-service", "customers"],
    "remote access": ["remote-access", "tailscale"],
    "ip addressing": ["ip addressing"],
    "teamwork": ["team project", "collaborated", "team"],
}

# Words too generic to report on their own (they produce noise, not ATS value).
_SKIP = {"c", "r", "api", "apis", "ai", "security", "communication", "automation"}

KEYWORD_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "keywords": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string",
                             "description": "The posting's exact wording, e.g. 'Active "
                                            "Directory', 'help desk', 'Python'."},
                    "kind": {"type": "string", "enum": ["skill", "tool", "keyword"]},
                    "required": {"type": "boolean",
                                 "description": "True when listed as required/minimum."},
                },
                "required": ["term", "kind"],
            },
        },
    },
    "required": ["keywords"],
}

KEYWORD_SYSTEM = """You extract the skills, tools and keywords an applicant tracking system
would match in a job posting. Rules:
- Copy each term exactly as the posting writes it. Never add terms that are not in the text.
- Only concrete, searchable items: languages, tools, platforms, technical skills, methods,
  and a few role keywords (e.g. "help desk", "ticketing", "customer service").
- Skip company names, benefits, locations, pay, degree names and generic filler
  ("fast-paced", "self-starter").
- At most 30 terms, most important first. Mark required=true for required/minimum ones."""


def _vocab() -> list[str]:
    return [t for t in dict.fromkeys(TECH_TERMS + DOMAIN_TERMS) if len(t) > 1]


def heuristic_keywords(p: Posting) -> list[dict]:
    """Vocabulary terms that occur in the posting, in order of first appearance."""
    text = f"{p.title}\n{p.description}"
    found = []
    for term in _vocab():
        if term in _SKIP:
            continue
        m = re.search(rf"(?<![A-Za-z0-9#+.]){re.escape(term)}(?![A-Za-z0-9#+])", text, re.I)
        if m:
            found.append((m.start(), m.group(0)))
    found.sort()
    out, seen = [], set()
    for _, term in found:
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append({"term": term, "kind": "keyword", "required": False})
    return out[:30]


class KeywordExtractor:
    """Claude Haiku extraction with a forced tool; terms must occur in the posting."""

    def __init__(self, claude, model: str):
        self.claude = claude
        self.model = model

    def extract(self, p: Posting) -> list[dict]:
        user = (f"Job title: {p.title}\nCompany: {p.company}\n\nPosting:\n"
                f"{p.description[:7000]}")
        data, _ = self.claude.call_tool(
            model=self.model, purpose="keywords", system_static=KEYWORD_SYSTEM,
            system_dynamic="", user=user, tool_name="list_keywords",
            tool_description="Return the posting's ATS keywords.",
            schema=KEYWORD_TOOL_SCHEMA, max_tokens=900, reserve=0.001)
        return clean_keywords(data.get("keywords") or [], p)


def clean_keywords(items: list, p: Posting) -> list[dict]:
    """Keep terms that really occur in the posting; dedupe; cap at 30."""
    text = f"{p.title}\n{p.description}"
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        term = " ".join(str(it.get("term") or "").split())[:60]
        if not term or term.lower() in seen or not _has(term, text):
            continue
        seen.add(term.lower())
        kind = it.get("kind") if it.get("kind") in ("skill", "tool", "keyword") else "keyword"
        out.append({"term": term, "kind": kind, "required": bool(it.get("required"))})
    return out[:30]


def extract_keywords(p: Posting, extractor: KeywordExtractor | None = None
                     ) -> tuple[list[dict], str]:
    """(keywords, method). Falls back to the vocabulary scan on any AI problem."""
    if extractor is not None:
        try:
            kws = extractor.extract(p)
            if kws:
                return kws, "ai"
        except Exception as e:  # AuthFailed / budget are handled by the caller's AI state
            if type(e).__name__ in ("AuthFailed", "BudgetExceeded"):
                raise
            log.warning("keyword extraction failed, using the vocabulary scan: %s", e)
    return heuristic_keywords(p), "heuristic"


# ----------------------------------------------------------------- classification
def resume_text(resume: TailoredResume, profile: Profile) -> str:
    """All the words a reader (or an ATS) sees on the resume."""
    parts: list[str] = []
    if resume.objective:
        parts.append(resume.objective)
    for sid in resume.skill_ids:
        if sid in profile.skills:
            parts.append(profile.skills[sid].name)
    for cid in resume.certification_ids:
        if cid in profile.certifications:
            parts.append(profile.certifications[cid].display)
    for fid in resume.education_fact_ids:
        if fid in profile.facts:
            parts.append(profile.facts[fid].text)
    for e in profile.entries_of("education"):
        parts += [str(v) for v in e.data.values() if isinstance(v, str)]
    for group in (resume.projects, resume.experience, resume.support):
        for te in group:
            entry = profile.entries.get(te.entry_id)
            if entry is not None:
                parts.append(entry.label)
                parts += [str(t) for t in entry.data.get("technologies") or []]
                if entry.data.get("position"):
                    parts.append(str(entry.data["position"]))
            parts += [b.text for b in te.bullets]
    return "\n".join(parts)


def _profile_sources(profile: Profile) -> list[tuple[str, str]]:
    """(id, text) for every usable fact, skill and entry technology list."""
    out = [(s.id, s.name) for s in profile.usable_skills()]  # skills first: clearest evidence
    out += [(f.id, f.text) for f in profile.facts.values() if f.usable]
    for e in profile.entries.values():
        if e.usable and e.data.get("technologies"):
            out.append((e.id, ", ".join(map(str, e.data["technologies"]))))
    return out


def _find(term: str, sources: list[tuple[str, str]]) -> str | None:
    return next((sid for sid, text in sources if _has(term, text)), None)


def classify(keywords: list[dict], resume: TailoredResume, profile: Profile) -> dict:
    """The three groups plus coverage. Missing keywords are reported, never added."""
    on_resume = resume_text(resume, profile)
    sources = _profile_sources(profile)
    have, say, missing = [], [], []
    for kw in keywords:
        term = kw["term"]
        item = {"term": term, "kind": kw.get("kind", "keyword"),
                "required": bool(kw.get("required"))}
        if _has(term, on_resume):
            have.append(item)
            continue
        sid = _find(term, sources)
        if sid:
            say.append({**item, "evidence": sid, "profile_wording": term,
                        "suggestion": f"Your profile has \"{term}\" ({sid}) but this resume "
                                      f"doesn't show it; include that fact or skill."})
            continue
        alt = next(((w, _find(w, sources)) for w in SYNONYMS.get(term.lower(), [])
                    if _find(w, sources)), None)
        if alt:
            wording, sid = alt
            say.append({**item, "evidence": sid, "profile_wording": wording,
                        "suggestion": f"You show this as \"{wording}\" ({sid}). Use the "
                                      f"posting's word \"{term}\" only where that fact "
                                      f"supports it."})
            continue
        missing.append(item)
    total = len(keywords)
    return {
        "have": have, "say_differently": say, "missing": missing,
        "coverage": round(100 * len(have) / total) if total else None,
        "coverage_with_suggestions": (round(100 * (len(have) + len(say)) / total)
                                      if total else None),
    }


def title_check(p: Posting, resume: TailoredResume) -> dict:
    """Does the resume name the posting's exact job title (in the objective)?"""
    from .tailor import exact_title

    title = exact_title(p.title)
    found = bool(title) and title.lower() in (resume.objective or "").lower()
    return {"title": title, "on_resume": found,
            "where": "objective" if found else None,
            "note": ("Objective names the exact title." if found else
                     "No objective on this resume, so the title isn't named."
                     if not resume.objective else
                     "The objective doesn't use the posting's exact title.")}


def bullets_with_numbers(resume: TailoredResume) -> dict:
    """Bullets that carry a real number (all numbers come from verified facts)."""
    bullets = [b.text for g in (resume.projects, resume.experience, resume.support)
               for te in g for b in te.bullets]
    n = sum(1 for b in bullets if re.search(r"\d", b))
    return {"with_numbers": n, "total": len(bullets)}


def keyword_report(p: Posting, resume: TailoredResume, profile: Profile,
                   keywords: list[dict], method: str) -> dict:
    return {"method": method, "keywords": keywords, **classify(keywords, resume, profile),
            "title": title_check(p, resume), "numbers": bullets_with_numbers(resume)}


def keywords_for_prompt(keywords: list[dict], profile: Profile) -> str:
    """Posting keywords for the tailoring prompt: which the user has (say them the posting's way)
    and which they lack (never claim)."""
    if not keywords:
        return ""
    sources = _profile_sources(profile)
    has, lacks = [], []
    for kw in keywords:
        term = kw["term"]
        sid = _find(term, sources)
        if sid is None:
            alt = next((_find(w, sources) for w in SYNONYMS.get(term.lower(), [])
                        if _find(w, sources)), None)
            sid = alt
        (has if sid else lacks).append(f"{term} ({sid})" if sid else term)
    lines = ["POSTING KEYWORDS (ATS)"]
    if has:
        lines.append("The person has these (supporting id in brackets). Prefer the posting's exact "
                     "wording for them where the cited fact or skill supports it: "
                     + "; ".join(has))
    if lacks:
        lines.append("NOT in the profile. Never add or imply them: " + "; ".join(lacks))
    return "\n".join(lines)
