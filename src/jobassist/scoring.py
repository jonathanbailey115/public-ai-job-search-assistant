"""Score postings 1-5 against the profile.

HeuristicScorer: free keyword scoring, used in --dry-run without an API key and as a
pre-sort so Claude only sees the most promising postings.
ClaudeScorer: Claude Haiku with the profile in a cached system prompt.
"""

from __future__ import annotations

import re

from .filters import ROLE_PRIORITY
from .llm import Claude
from .models import CoOpCheck, FilterResult, Posting, ScoreResult
from .profile import Profile

_FAMILY_TAGS = {
    "it-support": {"it-support", "linux", "customer-service"},
    "networking-security": {"networking", "security", "linux"},
    "qa": {"qa", "database"},
    "ai": {"ai", "qa"},
    "software": {"web", "database", "qa"},
    "other": set(),
}

_SKILL_WORDS = re.compile(r"[a-z][a-z0-9#+./-]{1,}")


def heuristic_score(p: Posting, f: FilterResult, coop: CoOpCheck, profile: Profile) -> ScoreResult:
    """0-100 internal points mapped to 1-5. Transparent and cheap."""
    pts = 0.0
    why: list[str] = []
    prio = ROLE_PRIORITY.get(f.role_family, 0)
    pts += prio * 12
    if prio >= 3:
        why.append(f"{f.role_family} role")
    elif prio:
        why.append("software role (lower priority)")

    pts += {"internship": 20, "co-op": 22, "part-time": 14, "entry-level": 10}.get(f.job_type, 0)
    pts += {"commutable": 14, "remote": 12, "long-commute": 7}.get(f.location_class, 0)
    if f.location_class == "long-commute":
        if f.work_mode == "hybrid":
            why.append(f"hybrid, long commute (~{f.commute_minutes} min)")
        else:
            pts -= 6
            why.append(f"long commute (~{f.commute_minutes} min), check if hybrid")
    if f.needs_housing:
        if f.housing_support == "offered":
            pts -= 4 if f.nearby_state else 8
            why.append("summer move with housing/relocation help"
                       + ("" if f.nearby_state else ", farther state"))
        else:
            pts -= 12 if f.nearby_state else 18
            why.append("summer move, no housing help mentioned"
                       + ("" if f.nearby_state else ", farther state"))
    if f.pay_note == "below preferred":
        pts -= 6
        why.append(f"pay ~${f.pay_max_hourly:.2f}/hr, check benefits")
    elif f.pay_max_hourly is not None:
        why.append(f"pay up to ~${f.pay_max_hourly:.2f}/hr")
    pts += {"likely": 14, "check": 4, "no": -6}[coop.status]
    if coop.status == "likely":
        why.append("co-op eligible")

    text = f"{p.title} {p.description}".lower()
    hits = [s.name for s in profile.usable_skills()
            if len(s.name) > 2 and s.name.lower().split(" (")[0] in text]
    pts += min(len(hits), 6) * 2
    if hits:
        why.append("mentions " + ", ".join(hits[:4]))

    score = 1 if pts < 30 else 2 if pts < 45 else 3 if pts < 60 else 4 if pts < 72 else 5
    return ScoreResult(score=score, reason="; ".join(why) or "weak match", co_op=coop.status,
                       co_op_reason=coop.reason, model="heuristic")


SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "minimum": 1, "maximum": 5,
                  "description": "5 = excellent fit for the person now; 1 = poor fit"},
        "summary": {"type": "string",
                    "description": "ONE short sentence to the person in second person ('you', "
                                   "'your'), plain words, under 25 words: what the role is and "
                                   "the main reason it does or doesn't fit. Example: 'Remote "
                                   "applied-AI internship at $22-30/hr that lines up with your "
                                   "TypeScript and Python projects.'"},
        "strengths": {"type": "array", "items": {"type": "string"}, "maxItems": 4,
                      "description": "2-4 short phrases (under 12 words each), second person: "
                                     "what in your profile matches the posting."},
        "gaps": {"type": "array", "items": {"type": "string"}, "maxItems": 3,
                 "description": "0-3 short phrases (under 14 words each), second person: "
                                "requirements you don't show yet, or things to check."},
        "co_op": {"type": "string", "enum": ["likely", "check", "no"]},
        "co_op_reason": {"type": "string",
                         "description": "Short, second person, e.g. 'Runs May-Aug; confirm "
                                        "it starts after your term ends.'"},
    },
    "required": ["score", "summary", "strengths", "gaps", "co_op", "co_op_reason"],
}

SCORE_SYSTEM = """You screen job postings for one person, {name}.

WHO THEY ARE AND WHAT THEY WANT (from their profile):
{preferences}

Score honestly against ONLY the profile below. Do not assume skills the profile does not list.
A posting that requires experience the person lacks scores low even if the topic is right.
If the description is short or missing (some listings only give a title, company and term),
judge from what is there and say what to check; do not score below 3 only because details are
missing.
Scale: 5 = strong fit, apply now; 4 = good fit; 3 = possible stretch; 2 = weak; 1 = no.

Write everything you record TO the person, in second person ("you", "your"); never "he",
"she", "they" or their name. Keep the summary to one plain sentence and put details in the
strengths and gaps lists instead of joining them into one long sentence.

PROFILE (fact ids in brackets):
"""


def score_system(profile: Profile) -> str:
    search = profile.raw.get("search") or {}
    prefs = str(search.get("preferences") or "No preferences given: judge general fit.").strip()
    name = (profile.raw.get("contact") or {}).get("name") or "the candidate"
    return SCORE_SYSTEM.format(name=name, preferences=prefs)


class ClaudeScorer:
    def __init__(self, claude: Claude, profile: Profile, model: str):
        self.claude = claude
        self.model = model
        self.system = score_system(profile) + profile.summary_for_prompt()

    def score(self, p: Posting, f: FilterResult, coop: CoOpCheck) -> ScoreResult:
        user = (
            f"POSTING\nCompany: {p.company}\nTitle: {p.title}\nLocation: {p.location}\n"
            f"Type (from source): {p.employment_type or 'not stated'}\n"
            f"Rule-based checks: job type={f.job_type}, field={f.role_family}, "
            f"location={f.location_class}"
            f"{f' (~{f.commute_minutes} min drive)' if f.commute_minutes else ''}, "
            f"work mode={f.work_mode}, needs housing={f.needs_housing}, "
            f"housing help={f.housing_support}, nearby state={f.nearby_state}, "
            f"listed pay (hourly)={f.pay_min_hourly}-{f.pay_max_hourly}, "
            f"co-op pre-check={coop.status} ({coop.reason})\n\n"
            f"Description:\n{p.description[:6000]}\n\nRecord your assessment."
        )
        data, cost = self.claude.call_tool(
            model=self.model, purpose="score", system_static=self.system, system_dynamic="",
            user=user, tool_name="record_score",
            tool_description="Record the fit score for this posting.", schema=SCORE_SCHEMA,
            max_tokens=600,
        )
        summary = str(data.get("summary") or data.get("reason") or "").strip()
        strengths = [str(x).strip() for x in (data.get("strengths") or []) if str(x).strip()]
        gaps = [str(x).strip()
                for x in (data.get("gaps") or data.get("missing_requirements") or [])
                if str(x).strip()]
        co_op = data.get("co_op") if data.get("co_op") in {"likely", "check", "no"} else "check"
        return ScoreResult(score=max(1, min(5, int(data.get("score", 1)))), reason=summary,
                           strengths=strengths[:4], gaps=gaps[:3],
                           co_op=co_op, co_op_reason=str(data.get("co_op_reason", coop.reason)),
                           model=self.model, cost_usd=cost)
