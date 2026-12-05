"""Choose and (with Claude) reword profile facts for one posting.

The output always cites fact ids; factcheck.apply_factcheck() verifies it afterwards.
"""

from __future__ import annotations

import re

from .llm import Claude
from .models import FilterResult, Posting, TailoredBullet, TailoredEntry, TailoredResume
from .profile import Entry, Profile
from .scoring import _FAMILY_TAGS

MAX_PROJECTS = 4
MAX_EXPERIENCE = 4
MAX_SKILLS = 22

# relevance tags per role family for choosing resume content (broader than scoring's, since
# AI roles value building and data work even when no fact is tagged "ai")
_TAILOR_TAGS = {
    "it-support": {"it-support", "linux", "networking", "customer-service"},
    "networking-security": {"networking", "security", "linux", "it-support"},
    "qa": {"qa", "database", "security"},
    "ai": {"ai", "web", "qa", "database"},
    "software": {"web", "database", "qa"},
    "other": {"it-support", "web"},
}
# a coursework line per field comes from search.coursework_by_field in profile.yaml
# (the education entry holds several coursework facts; the resume shows one)


def _relevance(tags: list[str], wanted: set[str], text: str, posting_text: str) -> float:
    score = 2.0 * len(set(tags) & wanted)
    words = set(re.findall(r"[a-z][a-z+#.]{2,}", text.lower()))
    ptext = posting_text.lower()
    score += 0.3 * sum(1 for w in words if len(w) > 4 and w in ptext)
    return score


def _wanted_tags(f: FilterResult) -> set[str]:
    return set(_TAILOR_TAGS.get(f.role_family, _FAMILY_TAGS.get(f.role_family, set()))) | {
        "teamwork"}


def education_lines(f: FilterResult, profile: Profile) -> list[str]:
    """The GPA fact (any education fact id ending in .gpa) and one coursework fact for the field."""
    edu_ids = [i for i in profile.facts if i.startswith("edu.")]
    ids = [i for i in edu_ids if i.endswith(".gpa")][:1]
    by_field = (profile.raw.get("search") or {}).get("coursework_by_field") or {}
    course = by_field.get(f.role_family) or by_field.get("default")
    if not course:
        course = next((i for i in edu_ids if ".coursework" in i), None)
    if course:
        ids.append(course)
    return [i for i in ids if i in profile.facts and profile.facts[i].usable]


# Families where an objective usually helps: hands-on server and troubleshooting work
# is spread over projects and informal help, and two lines up top tie it to the role.
OBJECTIVE_FAMILIES = {"it-support", "networking-security"}
# Families that show the informal technical-support section by default.
SUPPORT_FAMILIES = {"it-support", "networking-security"}


def certifications_for(profile: Profile, family: str | None) -> list[str]:
    """Certification ids to show for this role family (in-progress ones only where listed)."""
    return [c.id for c in profile.certifications.values() if c.shown_for(family)]


def exact_title(title: str) -> str:
    """The posting's job title as written (whitespace tidied). Very long titles with
    requisition noise fall back to the cleaned form."""
    t = " ".join((title or "").split())
    return t if len(t) <= 70 else _clean_title(t)


def _clean_title(title: str) -> str:
    t = re.sub(r"\s*[\(\[].*?[\)\]]", "", title or "")  # drop "(Remote)", "[Req 123]"
    t = re.split(r"\s+[-|–—:]\s+", t)[0]  # drop " - Summer 2027", " | Team"
    return " ".join(t.split())[:60]


def heuristic_objective(p: Posting, f: FilterResult, profile: Profile
                        ) -> tuple[str | None, list[str]]:
    """A short, fact-based objective for IT support / networking roles; None for others.

    Built from skill names and facts in the profile plus the posting's own title and company,
    so it passes the objective check without rewording anything.
    """
    if f.role_family not in OBJECTIVE_FAMILIES:
        return None, []
    edu = next(iter(profile.entries_of("education")), None)
    if edu is None:
        return None, []
    want = [("skill.linux", "Linux server administration"),
            ("skill.tailscale", "Tailscale private networking"),
            ("skill.packettracer", "Cisco Packet Tracer"),
            ("skill.ipconfig", "network troubleshooting")]
    have = [(sid, label) for sid, label in want
            if sid in profile.skills and profile.skills[sid].usable]
    if not have:
        return None, []
    labels = [label for _, label in have]
    hands_on = (", ".join(labels[:-1]) + f", and {labels[-1]}") if len(labels) > 2 else \
        " and ".join(labels)
    from .render import _pretty

    role = exact_title(p.title) or "IT"
    at = f" at {p.company}" if p.company and p.company.lower() != "unknown" else ""
    area = str(edu.data.get("area") or "Computer Science").split(" (")[0]
    school = edu.data.get("institution")
    grad = _pretty(edu.data.get("end_date"))
    how = " through a personal home server, a team network design, and helping friends"
    variants = [
        f"{area} student at {school} (graduating {grad}) seeking the {role} position{at}. "
        f"Hands-on with {hands_on}{how} with connection problems.",
        f"{area} student at {school} seeking the {role} position{at}. "
        f"Hands-on with {hands_on}{how}.",
        f"{area} student at {school} seeking the {role} position{at}. "
        f"Hands-on with {hands_on}.",
        f"{area} student seeking the {role} position{at}. Hands-on with {hands_on}.",
    ]
    text = next((v for v in variants if len(v) <= 300), variants[-1])
    sources = [sid for sid, _ in have]
    for fid in ("proj.homelab.b1", "proj.netdesign.b1", "sup.informal.b2"):
        if fid in profile.facts and profile.facts[fid].usable:
            sources.append(fid)
    return text, sources


def _named_in(skill_name: str, text: str) -> bool:
    """True when the posting uses the skill's name (the part before any "(...)")."""
    from .factcheck import _has

    name = skill_name.split(" (")[0].strip()
    return bool(name) and _has(name, text)


def heuristic_tailor(p: Posting, f: FilterResult, profile: Profile,
                     example: dict | None = None) -> TailoredResume:
    """No-AI selection, verbatim facts (always passes the fact checker).

    Starts from the reference resume for this field when there is one (a hand-picked
    selection), then re-ranks projects and bullets by how well they match this posting.
    Layout: 3-4 projects with 2-4 bullets (top project 3-4), every job with 1-2 bullets
    (current job 2), 14-22 skills, GPA + one coursework line for the field.
    """
    from .examples import example_to_resume, load_example

    wanted = _wanted_tags(f)
    ptext = f"{p.title} {p.description}"
    example = example if example is not None else load_example(f.role_family)
    base = example_to_resume(example, profile) if example else None

    def fact_rank(x) -> float:
        return _relevance(x.tags, wanted, x.text, ptext)

    def entry_rank(e: Entry) -> float:
        return _relevance(e.tags, wanted, " ".join(x.text for x in e.facts), ptext)

    def pick(entry: Entry, k: int, preferred: list[str] | None = None) -> TailoredEntry:
        usable = [x for x in entry.facts if x.usable]
        pref = [i for i in preferred or [] if any(x.id == i for x in usable)]
        rest = sorted((x for x in usable if x.id not in pref), key=lambda x: -fact_rank(x))
        chosen = [profile.facts[i] for i in pref] + rest
        return TailoredEntry(entry_id=entry.id, bullets=[
            TailoredBullet(text=x.text, sources=[x.id]) for x in chosen[:k]])

    base_proj = {te.entry_id: [b.sources[0] for b in te.bullets] for te in
                 (base.projects if base else [])}
    base_exp = {te.entry_id: [b.sources[0] for b in te.bullets] for te in
                (base.experience if base else [])}

    # projects: the example's choices first (in its order), then others by relevance
    projects_all = profile.entries_of("project")
    order = list(base_proj)
    ranked = order + [e.id for e in sorted(projects_all, key=lambda e: -entry_rank(e))
                      if e.id not in base_proj]
    # a project that matches this posting strongly can jump ahead of the example's last pick
    chosen_ids = ranked[:MAX_PROJECTS]
    projects = []
    for i, eid in enumerate(chosen_ids):
        entry = profile.entries[eid]
        k = 4 if i == 0 else (3 if i < 2 else 2)
        projects.append(pick(entry, k, base_proj.get(eid)))

    experience = []
    for i, e in enumerate(profile.entries_of("experience")[:MAX_EXPERIENCE]):
        k = 2 if i == 0 else (2 if len(base_exp.get(e.id, [])) >= 2 else 1)
        experience.append(pick(e, k, base_exp.get(e.id)))

    skills_all = profile.usable_skills()
    base_skills = list(base.skill_ids) if base else []
    extra = sorted((s for s in skills_all if s.id not in base_skills),
                   key=lambda s: -(_relevance(s.tags, wanted, s.name, ptext)
                                   + (3 if s.name.lower().split(" (")[0] in ptext.lower()
                                      else 0)))
    # skills the posting names explicitly go first (so trimming keeps them), even if the
    # example left them out: the posting's own words for skills the person really has
    named = [s.id for s in skills_all if _named_in(s.name, ptext)]
    skill_ids = list(dict.fromkeys(named + base_skills + [s.id for s in extra]))[:MAX_SKILLS]
    if not base_skills:
        skill_ids = skill_ids[:18]
    # coursework by field (one example serves IT support and networking/security)
    edu = education_lines(f, profile) or (list(base.education_fact_ids) if base else [])

    # informal tech support: the example's choice, else both bullets for IT/networking roles
    support = list(base.support) if base else []
    if not support and f.role_family in SUPPORT_FAMILIES:
        support = [pick(e, 2) for e in profile.entries_of("support")]
    support = [te for te in support if te.bullets]

    objective, objective_sources = heuristic_objective(p, f, profile)
    return TailoredResume(experience=experience, projects=projects, support=support,
                          skill_ids=skill_ids, education_fact_ids=edu,
                          certification_ids=certifications_for(profile, f.role_family),
                          objective=objective, objective_sources=objective_sources,
                          target_title=p.title, target_company=p.company,
                          model="heuristic" + (f"+{example.get('name')}" if example else ""))


TAILOR_SCHEMA = {
    "type": "object",
    "properties": {
        "experience": {
            "type": "array",
            "description": "Jobs to show, most relevant first. Use entry ids from the profile.",
            "items": {
                "type": "object",
                "properties": {
                    "entry_id": {"type": "string"},
                    "bullets": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "sources": {"type": "array", "items": {"type": "string"},
                                            "description": "Fact ids this bullet is based on."},
                            },
                            "required": ["text", "sources"],
                        },
                    },
                },
                "required": ["entry_id", "bullets"],
            },
        },
        "projects": {},  # same shape as experience, filled in below
        "support": {},  # same shape: the informal technical-support entry, when it helps
        "include_objective": {
            "type": "boolean",
            "description": "True only when a 2-3 line objective helps this application (see "
                           "OBJECTIVE rules). Most resumes should not have one."},
        "objective": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "At most 2-3 lines (~300 "
                                                          "characters)."},
                "sources": {"type": "array", "items": {"type": "string"},
                            "description": "Fact ids and/or skill ids it is based on."},
            },
            "required": ["text", "sources"],
        },
        "skill_ids": {"type": "array", "items": {"type": "string"},
                      "description": "14-22 skill ids, grouped by category in the profile, "
                                     "most relevant first."},
        "education_fact_ids": {"type": "array", "items": {"type": "string"},
                               "description": "Education lines to show: the GPA fact and ONE "
                                              "coursework fact that fits this posting."},
        "notes": {"type": "string", "description": "One line on what you emphasized and why."},
    },
    "required": ["experience", "projects", "skill_ids"],
}
TAILOR_SCHEMA["properties"]["projects"] = TAILOR_SCHEMA["properties"]["experience"]
TAILOR_SCHEMA["properties"]["support"] = TAILOR_SCHEMA["properties"]["experience"]

TAILOR_SYSTEM = """You tailor {name}'s one-page resume to a job posting.

ABSOLUTE RULES (a program checks every bullet and throws away any that break them):
- Use ONLY the facts in the profile below. Every bullet must list the fact ids it is based on,
  and those facts must belong to the job or project the bullet is listed under.
- You may shorten, reorder, merge two facts from the same entry, and swap a word for the
  posting's wording ONLY when the meaning is identical.
- Never add numbers, dates, tools, technologies, results, impact, scope, leadership,
  certifications or anything not stated in the cited facts. No "led", "managed", "improved",
  "expert", "advanced" unless the fact says so. Team projects stay team projects.
- Don't change job titles, employers or dates (the program fills those in from the profile).
- Certifications: only those the profile marks as earned are held. One marked in progress is
  shown by the program where it fits the role. Never write "certified", "holds", "earned" or
  imply an in-progress certification is complete, in a bullet or the objective.

OBJECTIVE (optional; set include_objective=false unless it clearly helps):
- Include one only when it helps: for IT support / help desk / networking / security roles,
  where hands-on server and troubleshooting work needs framing, or when the posting's
  field isn't obvious from the strongest projects. Leave it out otherwise.
- 2-3 lines, plain words, no fluff ("passionate", "results-driven", "dynamic").
- Name the target with the posting's EXACT job title, e.g. "seeking the Applied AI Intern
  position at Acme Corp" (recruiters and ATS match on the title).
- It may name the posting's role and company, the degree and school, and things the cited
  facts or skills state. Nothing else: no years of experience, no numbers, no results.
- List the fact ids and skill ids it relies on in objective.sources.

SUPPORT section: the informal technical support entry (sup.*) is real help-desk-style work.
Include it for IT support, help desk, networking and security roles (both bullets); for QA it
may go in with one bullet if space allows; usually leave it out for software and AI roles.
- Skills: choose only from the listed skill ids.

LAYOUT (one page; the program trims the least relevant bullets if it runs over):
- Projects: the 3-4 most relevant to this posting, most relevant first. The top project gets
  3-4 bullets, the others 2-3. Always consider every project and use its tags to judge fit
  (e.g. homelab / networking projects for IT and security roles, database projects for QA,
  data and backend work, app projects for software and AI roles).
  Never give every project a single bullet.
- Experience: every job, most recent first. The current job gets 2 bullets, older jobs 1-2,
  chosen for skills that transfer to this role (helping people solve problems and answering
  questions for IT support; accuracy and following procedures for QA; training others;
  reliability in a busy setting). Say so only in the facts' own words.
- Skills: 14-22 relevant skill ids; include any skill the posting names that the profile has.
- Education: the GPA fact and ONE coursework fact that fits the posting.

HOUSE STYLE (summarized from university career-center guidance):
{guide}

PROFILE (fact ids in brackets):
"""


class ClaudeTailor:
    def __init__(self, claude: Claude, profile: Profile, model: str):
        from .examples import load_guide

        self.claude = claude
        self.model = model
        self.profile = profile
        self.system = (TAILOR_SYSTEM.replace("{guide}", load_guide() or "(guide missing)")
                       .replace("{name}", profile.contact.get("name") or "the candidate")
                       + profile.summary_for_prompt())

    def tailor(self, p: Posting, f: FilterResult,
               keywords: list[dict] | None = None) -> TailoredResume:
        from .examples import example_for_prompt, load_example

        example = load_example(f.role_family)
        from .keywords import keywords_for_prompt

        dynamic = example_for_prompt(example, self.profile) if example else ""
        kw_text = keywords_for_prompt(keywords or [], self.profile)
        if kw_text:
            dynamic = f"{dynamic}\n\n{kw_text}" if dynamic else kw_text
        user = (f"POSTING\nCompany: {p.company}\nTitle: {p.title}\nLocation: {p.location}\n"
                f"Field: {f.role_family}\n\nDescription:\n{p.description[:7000]}\n\n"
                "Build the tailored resume content. Use the reference resume above as a model "
                "of good choices for this kind of role, and adjust it to this posting.")
        data, cost = self.claude.call_tool(
            model=self.model, purpose="tailor", system_static=self.system,
            system_dynamic=dynamic,
            user=user, tool_name="build_resume",
            tool_description="Return the selected and reworded resume content.",
            schema=TAILOR_SCHEMA, max_tokens=2500, reserve=0.02,
        )

        def entries(key: str) -> list[TailoredEntry]:
            out = []
            for e in data.get(key) or []:
                try:
                    out.append(TailoredEntry.model_validate(e))
                except Exception:  # malformed entry: skip, the checker notes the gap
                    continue
            return out

        notes = [str(data["notes"])] if data.get("notes") else []
        edu = [str(x) for x in data.get("education_fact_ids") or []
               if str(x).startswith("edu.") and str(x) in self.profile.facts]
        objective, objective_sources = None, []
        obj = data.get("objective") if data.get("include_objective") else None
        if isinstance(obj, dict) and str(obj.get("text") or "").strip():
            objective = str(obj["text"]).strip()
            objective_sources = [str(x) for x in obj.get("sources") or []]
        return TailoredResume(experience=entries("experience"), projects=entries("projects"),
                              support=entries("support"),
                              skill_ids=[str(s) for s in data.get("skill_ids") or []],
                              education_fact_ids=edu or education_lines(f, self.profile),
                              certification_ids=certifications_for(self.profile,
                                                                   f.role_family),
                              objective=objective, objective_sources=objective_sources,
                              target_title=p.title, target_company=p.company,
                              model=self.model, cost_usd=cost, notes=notes)


def ensure_all_jobs(resume: TailoredResume, profile: Profile) -> TailoredResume:
    """Every job stays on the resume (gaps look worse than a short bullet)."""
    present = {e.entry_id for e in resume.experience}
    for e in profile.entries_of("experience"):
        if e.id not in present:
            first = next((x for x in e.facts if x.usable), None)
            if first:
                resume.experience.append(TailoredEntry(
                    entry_id=e.id, bullets=[TailoredBullet(text=first.text, sources=[first.id])]))
    order = {e.id: i for i, e in enumerate(profile.entries_of("experience"))}
    resume.experience.sort(key=lambda x: order.get(x.entry_id, 99))
    return resume
