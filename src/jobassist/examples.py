"""Reference resumes (data/examples/*.yaml) and the resume guide (data/resume_guide.md).

Each example is a hand-picked one-page selection of the user's own profile facts for one kind
of role. The tailoring step uses the matching example as few-shot guidance for Claude and as
the starting selection when no AI is available. Examples hold fact ids only, never text, so
they can't introduce claims the profile doesn't make.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

from .models import TailoredBullet, TailoredEntry, TailoredResume
from .profile import Profile


def _find_data() -> Path:
    """data/ next to the working directory (Docker: /app/data), else the repo's data/."""
    for d in (Path("data"), Path(__file__).resolve().parents[2] / "data"):
        if (d / "examples").is_dir():
            return d
    return Path("data")


DATA = _find_data()
EXAMPLES_DIR = DATA / "examples"
GUIDE_PATH = DATA / "resume_guide.md"

# which example to use for each role family
FAMILY_EXAMPLE = {
    "it-support": "it_support_networking",
    "networking-security": "it_support_networking",
    "ai": "ai_industry",
    "software": "ai_industry",
    "qa": "qa_testing",
    "other": "it_support_networking",
}


def _data_dir(override: Path | None) -> Path:
    return override if override is not None else EXAMPLES_DIR


@lru_cache(maxsize=16)
def _load(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_example(family: str | None, examples_dir: Path | None = None) -> dict | None:
    name = FAMILY_EXAMPLE.get(family or "other", FAMILY_EXAMPLE["other"])
    path = _data_dir(examples_dir) / f"{name}.yaml"
    if not path.exists():
        return None
    ex = dict(_load(str(path)))
    ex["name"] = name
    return ex


def load_guide(path: Path | None = None) -> str:
    """The guide without its source list (Claude needs the rules, not the links)."""
    p = path or GUIDE_PATH
    if not p.exists():
        return ""
    text = p.read_text(encoding="utf-8")
    return text.split("\n## Sources", 1)[0].strip()


def example_skill_ids(example: dict) -> list[str]:
    out: list[str] = []
    for ids in (example.get("skills") or {}).values():
        out.extend(ids or [])
    return out


def example_to_resume(example: dict, profile: Profile) -> TailoredResume:
    """The example as a resume, keeping only facts and skills that exist and are usable."""

    def entries(key: str) -> list[TailoredEntry]:
        out = []
        for item in example.get(key) or []:
            eid = item.get("entry_id")
            if eid not in profile.entries:
                continue
            bullets = [TailoredBullet(text=profile.facts[f].text, sources=[f])
                       for f in item.get("fact_ids") or []
                       if f in profile.facts and profile.facts[f].usable
                       and f.startswith(eid + ".")]
            if bullets:
                out.append(TailoredEntry(entry_id=eid, bullets=bullets))
        return out

    skills = [s for s in example_skill_ids(example)
              if s in profile.skills and profile.skills[s].usable]
    edu = [f for f in example.get("education_fact_ids") or []
           if f in profile.facts and profile.facts[f].usable]
    return TailoredResume(experience=entries("experience"), projects=entries("projects"),
                          support=entries("support"),
                          skill_ids=skills, education_fact_ids=edu,
                          certification_ids=[c for c in example.get("certification_ids") or []
                                             if c in profile.certifications],
                          model=f"example:{example.get('name', '?')}")


def example_for_prompt(example: dict, profile: Profile) -> str:
    """A readable rendering of the example for Claude: which facts, in which order."""
    lines = [f"REFERENCE RESUME for {', '.join(example.get('families') or [])} roles "
             f"(a model of good choices, not a template to copy blindly)",
             f"Why: {str(example.get('rationale', '')).strip()}",
             "Education lines: " + ", ".join(example.get("education_fact_ids") or [])]
    for group, ids in (example.get("skills") or {}).items():
        names = [profile.skills[s].name for s in ids or [] if s in profile.skills]
        lines.append(f"Skills / {group}: {', '.join(names)}")
    if example.get("objective"):
        lines.append("Objective: yes (" + str(example.get("objective")).strip() + ")")
    else:
        lines.append("Objective: none")
    for key, title in (("projects", "PROJECTS"), ("support", "TECHNICAL SUPPORT EXPERIENCE"),
                       ("experience", "EXPERIENCE")):
        lines.append(title + ":")
        for item in example.get(key) or []:
            lines.append(f"  {item.get('entry_id')}:")
            for f in item.get("fact_ids") or []:
                if f in profile.facts:
                    lines.append(f"    - [{f}] {profile.facts[f].text}")
    return "\n".join(lines)
