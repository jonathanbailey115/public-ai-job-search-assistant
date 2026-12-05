"""Load the master profile and give fast lookups over its facts."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Fact:
    id: str
    text: str
    entry_id: str
    tags: list[str] = field(default_factory=list)
    usable: bool = True  # False when its entry is a draft or the fact needs confirmation


@dataclass
class Entry:
    """An experience, project or education item: fixed header fields plus facts."""

    id: str
    kind: str  # experience | project | education | support (informal technical support)
    data: dict[str, Any]
    facts: list[Fact]
    tags: list[str]
    usable: bool

    @property
    def label(self) -> str:
        d = self.data
        return d.get("company") or d.get("name") or d.get("institution") or self.id


@dataclass
class Certification:
    """A certification. Only status "earned" may ever be presented as held."""

    id: str
    name: str
    status: str  # earned | in_progress
    display: str  # how it is shown, e.g. "CompTIA Security+ — in progress"
    families: list[str]  # role families it is shown for ([] = all)

    @property
    def earned(self) -> bool:
        return self.status == "earned"

    def shown_for(self, family: str | None) -> bool:
        return not self.families or (family in self.families)


@dataclass
class Skill:
    id: str
    name: str
    category: str
    tags: list[str]
    usable: bool


class Profile:
    def __init__(self, raw: dict[str, Any]):
        self.raw = raw
        self.contact: dict[str, Any] = raw.get("contact", {})
        self.standard_answers: dict[str, Any] = raw.get("standard_answers", {}) or {}
        self.entries: dict[str, Entry] = {}
        self.facts: dict[str, Fact] = {}
        self.skills: dict[str, Skill] = {}
        self.certifications: dict[str, Certification] = {}

        for kind, key in (("education", "education"), ("project", "projects"),
                          ("experience", "experience"), ("support", "support")):
            for item in raw.get(key, []) or []:
                usable = item.get("status", "approved") == "approved" and not item.get(
                    "needs_confirmation", False)
                facts = []
                for f in item.get("facts", []) or []:
                    fact = Fact(
                        id=f["id"],
                        text=" ".join(str(f["text"]).split()),
                        entry_id=item["id"],
                        tags=list(f.get("tags", [])),
                        usable=usable and not f.get("needs_confirmation", False)
                        and f.get("status", "approved") == "approved",
                    )
                    self._add_fact(fact)
                    facts.append(fact)
                header = {k: v for k, v in item.items() if k != "facts"}
                entry = Entry(item["id"], kind, header, facts, list(item.get("tags", [])), usable)
                if entry.id in self.entries:
                    raise ValueError(f"duplicate entry id {entry.id}")
                self.entries[entry.id] = entry

        for s in raw.get("skills", []) or []:
            skill = Skill(
                id=s["id"], name=str(s["name"]), category=s.get("category", "Skills"),
                tags=list(s.get("tags", [])), usable=not s.get("needs_confirmation", False),
            )
            if skill.id in self.skills:
                raise ValueError(f"duplicate skill id {skill.id}")
            self.skills[skill.id] = skill

        for c in raw.get("certifications", []) or []:
            status = str(c.get("status", "in_progress"))
            name = str(c["name"])
            self.certifications[c["id"]] = Certification(
                id=c["id"], name=name, status=status,
                display=str(c.get("display") or (name if status == "earned"
                                                  else f"{name} — in progress")),
                families=list(c.get("families", [])))

    def _add_fact(self, fact: Fact) -> None:
        if fact.id in self.facts:
            raise ValueError(f"duplicate fact id {fact.id}")
        self.facts[fact.id] = fact

    # ----- views -------------------------------------------------------------
    def entries_of(self, kind: str, usable_only: bool = True) -> list[Entry]:
        return [e for e in self.entries.values()
                if e.kind == kind and (e.usable or not usable_only)]

    def usable_skills(self) -> list[Skill]:
        return [s for s in self.skills.values() if s.usable]

    def corpus(self) -> str:
        """All usable text the checker treats as 'known': facts, skills, header fields."""
        parts: list[str] = []
        for e in self.entries.values():
            if not e.usable:
                continue
            parts.append(e.label)
            for k in ("position", "degree", "area", "technologies", "location"):
                v = e.data.get(k)
                if isinstance(v, list):
                    parts.extend(str(x) for x in v)
                elif v:
                    parts.append(str(v))
            parts.extend(f.text for f in e.facts if f.usable)
        parts.extend(s.name for s in self.usable_skills())
        return "\n".join(parts)

    def summary_for_prompt(self) -> str:
        """Compact, id-tagged view of the profile for Claude prompts."""
        lines = [f"Name: {self.contact.get('name')} ({self.contact.get('location')})"]
        for kind in ("education", "experience", "project"):
            for e in self.entries_of(kind):
                d = e.data
                head = e.label
                if kind == "experience":
                    head = (f"{d.get('position')} at {d.get('company')}, {d.get('location')} "
                            f"({d.get('start_date')} to {d.get('end_date')})")
                elif kind == "project":
                    head = f"{d.get('name')} [{', '.join(map(str, d.get('technologies', [])))}]"
                elif kind == "education":
                    head = (f"{d.get('degree')} {d.get('area')}, {d.get('institution')} "
                            f"({d.get('end_note') or d.get('end_date')})")
                lines.append(f"\n[{kind}] {e.id}: {head}")
                for f in e.facts:
                    if f.usable:
                        lines.append(f"  - {f.id}: {f.text}")
        for e in self.entries_of("support"):
            d = e.data
            lines.append(f"\n[support] {e.id}: {d.get('name')}, {d.get('location')} "
                         "(informal, no dates)")
            for f in e.facts:
                if f.usable:
                    lines.append(f"  - {f.id}: {f.text}")
        lines.append("\n[skills]")
        for s in self.usable_skills():
            lines.append(f"  - {s.id}: {s.name} ({s.category})")
        if self.certifications:
            lines.append("\n[certifications] (none are earned unless marked earned)")
            for c in self.certifications.values():
                fams = ", ".join(c.families) or "all roles"
                lines.append(f"  - {c.id}: {c.display} [status: {c.status}; show for {fams}]")
        a = self.standard_answers
        elig = []
        if a.get("work_authorization"):
            elig.append(str(a["work_authorization"]))
        if a.get("us_citizen"):
            elig.append("U.S. citizen (meets \"U.S. person\" / export-control requirements)")
        if a.get("requires_sponsorship") is False:
            elig.append("no visa sponsorship needed")
        if a.get("security_clearance"):
            elig.append(f"security clearance: {a['security_clearance']}")
        if elig:
            lines.append("\n[eligibility] " + "; ".join(elig))
        return "\n".join(lines)


def load_profile(path: str | Path) -> Profile:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"{path} not found. Copy the sample and fill in your own facts:\n"
            "  cp data/profile.example.yaml data/profile.yaml"
        )
    with open(path, encoding="utf-8") as fh:
        return Profile(yaml.safe_load(fh))
