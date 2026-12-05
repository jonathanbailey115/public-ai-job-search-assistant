"""Truthfulness checks for tailored resume bullets.

Every bullet Claude writes must cite fact ids from profile.yaml. A bullet is REJECTED when it:
  1. cites no facts, unknown facts, unusable facts (drafts / needs_confirmation), or facts
     from a different job/project than the one it is listed under;
  2. contains a number (or spelled-out quantity, month or year) not present in the cited facts;
  3. names a tool, technology or acronym that is neither in the cited facts nor in the
     profile's usable skills / that entry's technologies;
  4. names a different employer or project from the profile;
  5. uses a stronger claim word (led, managed, expert, improved, ...) the cited facts don't use;
  6. is much longer than its sources (a sign of added material);
  7. presents a certification that is only in progress as earned ("certified", "holds"...);
  8. claims a term the profile lists under search.never_claim;
  9. turns a stated target into an achievement ("met the 97% accuracy target").
Rejected bullets fall back to the original fact text. An optional Claude Haiku pass then
flags softer overstatement that rules can't catch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .llm import AuthFailed, Claude
from .models import TailoredBullet, TailoredEntry, TailoredResume
from .profile import Profile

# Technology vocabulary. Anything here that appears in a bullet must be supported.
TECH_TERMS = [
    "python", "java", "javascript", "typescript", "c#", "c++", "c", "golang", "rust",
    "ruby", "php", "kotlin", "swift", "scala", "r", "matlab", "perl", "bash", "powershell",
    "sql", "nosql", "html", "css", "tsx", "jsx", "json", "yaml", "xml", "graphql",
    "react", "angular", "vue", "svelte", "next.js", "node.js", "django",
    "flask", "fastapi", ".net", "asp.net", "blazor", "windows forms", "winforms",
    "wpf", "vite", "webpack", "jquery", "tailwind", "bootstrap",
    "mysql", "mariadb", "postgresql", "postgres", "sqlite", "mongodb", "redis", "oracle",
    "sql server", "dynamodb", "elasticsearch", "snowflake",
    "aws", "azure", "gcp", "google cloud", "docker", "kubernetes", "k8s", "terraform",
    "ansible", "jenkins", "github actions", "gitlab", "ci/cd", "linux", "windows server",
    "active directory", "vmware", "hyper-v", "proxmox", "nginx", "apache", "tailscale",
    "wireguard", "vpn", "dns", "dhcp", "tcp/ip", "firewall", "cisco", "packet tracer",
    "wireshark", "splunk", "siem", "nmap", "metasploit", "burp suite", "okta",
    "selenium", "cypress", "playwright", "jest", "pytest", "junit", "postman", "jira",
    "confluence", "servicenow", "zendesk", "git", "github", "npm", "xampp",
    "tensorflow", "pytorch", "scikit-learn", "pandas", "numpy", "llm", "openai", "claude",
    "machine learning", "deep learning", "nlp", "computer vision", "power bi", "tableau",
    "salesforce", "sap", "scrum", "api", "apis", "microservices",
]

# Claim words that make a bullet stronger than the facts unless the facts use them too.
STRONG_WORDS = [
    "led", "lead", "leading", "managed", "manage", "managing", "supervised", "supervise",
    "spearheaded", "headed", "directed", "oversaw", "oversee", "mentored", "architected",
    "owned", "pioneered", "founded", "expert", "expertise", "advanced", "senior",
    "proficient", "mastered", "mastery", "extensive", "significantly", "dramatically",
    "increased", "improved", "reduced", "boosted", "optimized", "saved", "revenue", "award",
    "awarded", "enterprise", "scalable", "deployed", "launched", "shipped", "production-grade",
    "automated", "automation", "machine learning", "ai-powered", "secured", "hardened",
    "penetration", "certified", "certification", "professional", "lead developer",
]

SPELLED_NUMBERS = ["two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
                   "eleven", "twelve", "fifteen", "twenty", "thirty", "fifty", "hundred",
                   "hundreds", "thousand", "thousands", "million", "millions", "dozen",
                   "dozens", "double", "doubled", "triple", "tripled", "half"]
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]

_NUM = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)*")
_ACRONYM = re.compile(r"\b[A-Z][A-Z0-9]{1,}[a-z]?\b")
_CAMEL = re.compile(r"\b[A-Z][a-z]+[A-Z][A-Za-z]+\b|\b[A-Za-z]+\.(?:js|net|io|py)\b")
_WORD_CHARS = r"[A-Za-z0-9#+.]"

# Acronyms that are ordinary English in a resume, not technology claims.
_HARMLESS_ACRONYMS = {"I", "A", "US", "USA", "OK", "ID", "ST"}


def _has(term: str, text: str) -> bool:
    """Case-insensitive whole-term search that also works for c#, c++, .net, node.js."""
    pat = rf"(?<!{_WORD_CHARS}){re.escape(term)}(?!{_WORD_CHARS[:-2]}])"
    return re.search(pat, text, re.I) is not None


def _norm_num(n: str) -> str:
    return n.replace(",", "")


# A certification that is not earned may only appear with one of these qualifiers ...
_IN_PROGRESS = re.compile(r"in progress|preparing|studying|working toward|pursuing", re.I)
# ... and never with words that say or imply it is held.
_EARNED_WORDS = re.compile(
    r"\b(certified|certification holder|holds?|holding|earned|obtained|achieved|passed|"
    r"credentialed|licensed)\b", re.I)


def check_never_claims(text: str, profile: Profile | None) -> list[str]:
    """Terms the profile says must never be claimed (search.never_claim in profile.yaml).

    Each rule has a regex `pattern` and optional `allowed` phrasings that may mention it,
    e.g. pattern "node\\.?js", allowed ["npm (Node.js tooling)"].
    """
    rules = ((profile.raw.get("search") or {}).get("never_claim") or []) if profile else []
    problems = []
    for rule in rules:
        pat = rule.get("pattern") if isinstance(rule, dict) else None
        if not pat:
            continue
        cleaned = text or ""
        for ok in rule.get("allowed") or []:
            cleaned = re.sub(re.escape(ok), "", cleaned, flags=re.I)
        if re.search(rf"\b(?:{pat})\b", cleaned, re.I):
            allowed = ", ".join(rule.get("allowed") or []) or "nothing"
            problems.append(f"claims '{pat}', which the profile says never to claim "
                            f"(allowed: {allowed})")
    return problems


# Words that turn a target the facts only name into an achievement.
_ACHIEVED = re.compile(
    r"\b(meet|meets|met|meeting|exceed\w*|achiev\w*|hit|hits|hitting|beat\w*|surpass\w*|"
    r"maintain\w*|consistently|reach\w*|attain\w*|outperform\w*|above|while keeping)\b", re.I)


def check_target_claims(text: str, source_text: str) -> list[str]:
    """A fact like "... against store targets of 30 seconds per item and 97% accuracy" states
    the targets, not that the person meets them. Bullets may repeat the targets only as targets."""
    m = re.search(r"\btargets?\b", source_text or "", re.I)
    if not m:
        return []
    problems = []
    if _ACHIEVED.search(text):
        problems.append("says a target was met or exceeded; the facts only state the target")
    target_nums = {_norm_num(n) for n in _NUM.findall(source_text[m.start():])}
    used = {_norm_num(n) for n in _NUM.findall(text)} & target_nums
    if used and not re.search(r"\btargets?\b", text, re.I):
        problems.append("uses a target figure without calling it a target")
    return problems


def _cert_keywords(cert) -> list[str]:
    """Words that identify a certification in text: its name and its distinctive parts."""
    words = [cert.name]
    for part in re.split(r"\s+", cert.name):
        if len(part) > 3 or any(ch in part for ch in "+#"):
            words.append(part)
    return words


def check_cert_claims(text: str, profile: Profile) -> list[str]:
    """Problems with how the text presents certifications that are not earned."""
    problems: list[str] = []
    for cert in profile.certifications.values():
        if cert.earned:
            continue
        mentioned = any(_has(w, text) for w in _cert_keywords(cert))
        if not mentioned:
            continue
        if _EARNED_WORDS.search(text):
            problems.append(f"presents {cert.name} as earned; it is {cert.status}")
        elif not _IN_PROGRESS.search(text):
            problems.append(f"mentions {cert.name} without saying it is in progress")
    if _EARNED_WORDS.search(text) and re.search(r"\bcertif", text, re.I) and not any(
            c.earned for c in profile.certifications.values()):
        problems.append("claims a certification; none is earned")
    return problems


@dataclass
class CheckResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def check_bullet(bullet: TailoredBullet, entry_id: str, profile: Profile) -> CheckResult:
    problems: list[str] = []
    text = bullet.text.strip()
    if not text:
        return CheckResult(False, ["empty bullet"])

    # 1. sources -----------------------------------------------------------
    if not bullet.sources:
        return CheckResult(False, ["cites no facts"])
    cited = []
    for sid in bullet.sources:
        fact = profile.facts.get(sid)
        if fact is None:
            problems.append(f"unknown fact id {sid}")
        elif not fact.usable:
            problems.append(f"fact {sid} is a draft or needs confirmation")
        elif fact.entry_id != entry_id:
            problems.append(f"fact {sid} belongs to {fact.entry_id}, not {entry_id}")
        else:
            cited.append(fact)
    if problems:
        return CheckResult(False, problems)

    source_text = " ".join(f.text for f in cited)
    entry = profile.entries.get(entry_id)
    entry_terms = " ".join(map(str, (entry.data.get("technologies") or []))) if entry else ""
    skills_text = " ".join(s.name for s in profile.usable_skills())
    known_tech_text = f"{source_text} {entry_terms} {skills_text}"

    # 2. numbers, quantities, months -----------------------------------------
    src_nums = {_norm_num(n) for n in _NUM.findall(source_text)}
    for n in _NUM.findall(text):
        if _norm_num(n) not in src_nums:
            problems.append(f"number '{n}' is not in the cited facts")
    for word in SPELLED_NUMBERS + MONTHS:
        if _has(word, text) and not _has(word, source_text):
            if word == "may" and not re.search(r"\bMay\b", text):
                continue  # the verb "may", not the month
            problems.append(f"quantity/date word '{word}' is not in the cited facts")

    # 3. technologies --------------------------------------------------------
    for term in TECH_TERMS:
        if len(term) == 1:
            continue  # "c" and "r" are too ambiguous as words
        if _has(term, text) and not _has(term, known_tech_text):
            problems.append(f"names '{term}', which is not in the profile")
    for tok in set(_ACRONYM.findall(text)) | set(_CAMEL.findall(text)):
        if tok in _HARMLESS_ACRONYMS:
            continue
        if not _has(tok, known_tech_text) and not _has(tok, entry.label if entry else ""):
            problems.append(f"names '{tok}', which is not in the cited facts or skills")

    # 4. other employers / projects ---------------------------------------------
    for other in profile.entries.values():
        if other.id == entry_id:
            continue
        name = other.data.get("company") or other.data.get("institution")
        if name and len(name) > 3 and _has(name, text) and not _has(name, source_text):
            problems.append(f"mentions {name}, which is a different entry")

    # 5. stronger claims -------------------------------------------------------
    for word in STRONG_WORDS:
        if _has(word, text) and not _has(word, source_text):
            problems.append(f"claim word '{word}' is stronger than the cited facts")

    # 6. added material -------------------------------------------------------
    if len(text) > 1.8 * len(source_text) + 40:
        problems.append("much longer than its sources; may add material")

    # 7. certifications ----------------------------------------------------------
    problems += check_cert_claims(text, profile)

    # 8. never-claim terms / 9. targets stated as achievements ----------------------
    problems += check_never_claims(text, profile)
    problems += check_target_claims(text, source_text)

    return CheckResult(not problems, problems)


OBJECTIVE_MAX_CHARS = 330  # about 2-3 lines at resume width


def _education_header_text(profile: Profile) -> str:
    from .render import _pretty

    parts = []
    for e in profile.entries_of("education"):
        d = e.data
        parts += [str(d.get(k) or "") for k in ("institution", "degree", "area", "location")]
        if d.get("end_date"):
            parts.append(_pretty(d.get("end_date")))
    return " ".join(parts) + " Computer Science (CS) student"


def check_objective(text: str, sources: list[str], profile: Profile, target_title: str = "",
                    target_company: str = "") -> CheckResult:
    """The objective may frame cited facts and name the posting's role and company, nothing
    more: no new numbers, tools, claims or certifications."""
    text = " ".join((text or "").split())
    if not text:
        return CheckResult(False, ["empty objective"])
    problems: list[str] = []
    if len(text) > OBJECTIVE_MAX_CHARS:
        problems.append(f"objective is {len(text)} characters (max {OBJECTIVE_MAX_CHARS})")
    if len(re.findall(r"[.!?](?:\s|$)", text)) > 3:
        problems.append("objective is more than 3 sentences")
    cited = []
    for sid in sources or []:
        if sid in profile.facts and profile.facts[sid].usable:
            cited.append(profile.facts[sid].text)
        elif sid in profile.skills and profile.skills[sid].usable:
            cited.append(profile.skills[sid].name)
        else:
            problems.append(f"unknown or unusable source {sid}")
    if not cited:
        problems.append("objective cites no facts")
    if problems:
        return CheckResult(False, problems)

    target = f"{target_title} {target_company}"
    source_text = " ".join(cited)
    known = " ".join([source_text, " ".join(s.name for s in profile.usable_skills()),
                      _education_header_text(profile), target])
    nums = {_norm_num(n) for n in _NUM.findall(known)}
    for n in _NUM.findall(text):
        if _norm_num(n) not in nums:
            problems.append(f"number '{n}' is not in the cited facts or the posting title")
    for term in TECH_TERMS:
        if len(term) > 1 and _has(term, text) and not _has(term, known):
            problems.append(f"names '{term}', which is not in the profile")
    for tok in set(_ACRONYM.findall(text)) | set(_CAMEL.findall(text)):
        if tok not in _HARMLESS_ACRONYMS and not _has(tok, known):
            problems.append(f"names '{tok}', which is not in the cited facts or skills")
    for word in STRONG_WORDS:
        if _has(word, text) and not _has(word, source_text) and not _has(word, target):
            problems.append(f"claim word '{word}' is stronger than the cited facts")
    problems += check_cert_claims(text, profile)
    problems += check_never_claims(text, profile)
    problems += check_target_claims(text, source_text)
    return CheckResult(not problems, problems)


OVERSTATE_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "overstated": {"type": "boolean"},
                    "why": {"type": "string"},
                },
                "required": ["index", "overstated"],
            },
        }
    },
    "required": ["results"],
}

OVERSTATE_SYSTEM = """You audit resume bullets for honesty. For each bullet you get the
original facts it was written from. Mark overstated=true if the bullet claims more than the
facts support: bigger scope, more responsibility, leadership, results or impact not stated,
technologies or skills not stated, solo credit for team work, or certainty the facts don't give.
Rewording, reordering and shortening are fine. Be strict but not pedantic."""


def llm_overstatement_pass(items: list[tuple[str, str]], claude: Claude,
                           model: str) -> list[str | None]:
    """items: (bullet, source facts). Returns a reason per item if overstated, else None."""
    if not items:
        return []
    lines = []
    for i, (bullet, src) in enumerate(items):
        lines.append(f"[{i}] BULLET: {bullet}\n    FACTS: {src}")
    data, _ = claude.call_tool(
        model=model, purpose="factcheck", system_static=OVERSTATE_SYSTEM, system_dynamic="",
        user="\n".join(lines), tool_name="record_audit",
        tool_description="Record the honesty audit for each bullet.", schema=OVERSTATE_SCHEMA,
        max_tokens=1200,
    )
    out: list[str | None] = [None] * len(items)
    for r in data.get("results", []):
        i = r.get("index")
        if isinstance(i, int) and 0 <= i < len(items) and r.get("overstated"):
            out[i] = str(r.get("why") or "overstated")
    return out


def _clean_entries(entries: list[TailoredEntry], kind: str, profile: Profile,
                   notes: list[str]) -> list[TailoredEntry]:
    cleaned: list[TailoredEntry] = []
    seen_entries: set[str] = set()
    for entry in entries:
        e = profile.entries.get(entry.entry_id)
        if e is None or e.kind != kind or not e.usable or entry.entry_id in seen_entries:
            notes.append(f"dropped {kind} '{entry.entry_id}': unknown, draft or duplicate")
            continue
        seen_entries.add(entry.entry_id)
        used: set[str] = set()
        bullets: list[TailoredBullet] = []
        for b in entry.bullets:
            result = check_bullet(b, entry.entry_id, profile)
            if result.ok:
                bullets.append(b)
                used.update(b.sources)
                continue
            fallback = next((profile.facts[s] for s in b.sources
                             if s in profile.facts and profile.facts[s].entry_id == entry.entry_id
                             and profile.facts[s].usable and s not in used), None)
            if fallback:
                bullets.append(TailoredBullet(text=fallback.text, sources=[fallback.id]))
                used.add(fallback.id)
                notes.append(f"{entry.entry_id}: replaced a bullet with original fact "
                             f"{fallback.id} ({'; '.join(result.problems[:2])})")
            else:
                notes.append(f"{entry.entry_id}: dropped a bullet "
                             f"({'; '.join(result.problems[:2])})")
        if bullets:
            cleaned.append(TailoredEntry(entry_id=entry.entry_id, bullets=bullets))
    return cleaned


def apply_factcheck(resume: TailoredResume, profile: Profile, claude: Claude | None = None,
                    model: str | None = None) -> TailoredResume:
    """Return a copy of the resume with every bullet verified or replaced."""
    notes = list(resume.notes)
    experience = _clean_entries(resume.experience, "experience", profile, notes)
    projects = _clean_entries(resume.projects, "project", profile, notes)
    support = _clean_entries(resume.support, "support", profile, notes)
    certs = [c for c in dict.fromkeys(resume.certification_ids) if c in profile.certifications]
    objective, objective_sources = None, []
    if resume.objective:
        res = check_objective(resume.objective, resume.objective_sources, profile,
                              resume.target_title, resume.target_company)
        if res.ok:
            objective = " ".join(resume.objective.split())
            objective_sources = list(resume.objective_sources)
        else:
            notes.append(f"dropped the objective ({'; '.join(res.problems[:2])})")
    skill_ids = [s for s in dict.fromkeys(resume.skill_ids)
                 if s in profile.skills and profile.skills[s].usable]

    if claude is not None and model:
        rewritten: list[tuple[TailoredEntry, int]] = []
        items: list[tuple[str, str]] = []
        for entry in experience + projects + support:
            for i, b in enumerate(entry.bullets):
                src = " ".join(profile.facts[s].text for s in b.sources)
                if b.text != src:  # only audit bullets that differ from the original fact
                    rewritten.append((entry, i))
                    items.append((b.text, src))
        try:
            flags = llm_overstatement_pass(items, claude, model)
        except AuthFailed:
            raise
        except Exception as e:  # a failed audit must never block the run
            notes.append(f"overstatement audit skipped: {type(e).__name__}")
            flags = [None] * len(items)
        for (entry, i), why in zip(rewritten, flags, strict=True):
            if why:
                b = entry.bullets[i]
                first = profile.facts[b.sources[0]]
                entry.bullets[i] = TailoredBullet(text=first.text, sources=[first.id])
                notes.append(f"{entry.entry_id}: audit reverted a bullet to {first.id} ({why})")

    education = [i for i in dict.fromkeys(resume.education_fact_ids)
                 if i.startswith("edu.") and i in profile.facts and profile.facts[i].usable]
    return TailoredResume(experience=experience, projects=projects, support=support,
                          skill_ids=skill_ids, certification_ids=certs,
                          objective=objective, objective_sources=objective_sources,
                          target_title=resume.target_title,
                          target_company=resume.target_company,
                          education_fact_ids=education,
                          model=resume.model, cost_usd=resume.cost_usd, notes=notes)
