"""Commute rules: which on-site/hybrid locations are reachable from your home city.

Everything here comes from data/locations.yaml; the defaults are a fictional example."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Place:
    name: str
    minutes: int
    state_optional: bool = False


@dataclass(frozen=True)
class CommuteRules:
    max_commute_minutes: int = 60
    long_commute_max_minutes: int = 95
    places: tuple[Place, ...] = field(default_factory=tuple)
    home_city: str = "Springfield"
    home_state: tuple[str, str] = ("ST", "Example State")  # (abbreviation, full name)
    nearby_states: tuple[tuple[str, str], ...] = (
        ("ST", "Example State"), ("OH", "Ohio"), ("IN", "Indiana"), ("TN", "Tennessee"))

    def in_home_state(self, text: str) -> bool:
        abbr, name = self.home_state
        return bool(re.search(rf"(?:,|\b)\s*{re.escape(abbr)}\b", text or "")
                    or (name and re.search(rf"\b{re.escape(name)}\b", text or "", re.I)))

    def in_nearby_state(self, location: str) -> bool:
        loc = location or ""
        for abbr, name in self.nearby_states:
            if re.search(rf"(?:,|\b)\s*{re.escape(abbr)}\b", loc) or (
                    name and re.search(rf"\b{re.escape(name)}\b", loc, re.I)):
                return True
        # a state_optional place (e.g. a city just over the state line) counts as nearby
        return any(p.state_optional and re.search(rf"\b{re.escape(p.name)}\b", loc, re.I)
                   for p in self.places)

    @classmethod
    def from_dict(cls, data: dict | None, max_override: int | None = None) -> CommuteRules:
        data = data or {}
        places = tuple(Place(str(p["name"]), int(p["minutes"]), bool(p.get("state_optional")))
                       for p in data.get("places") or [])
        home = data.get("home_state") or {}
        home_state = (str(home.get("abbr", "ST")), str(home.get("name", "")))
        nearby = tuple((str(s.get("abbr", "")), str(s.get("name", "")))
                       for s in data.get("nearby_states") or []) or (home_state,)
        return cls(
            max_commute_minutes=max_override or int(data.get("max_commute_minutes", 60)),
            long_commute_max_minutes=int(data.get("long_commute_max_minutes", 95)),
            places=places or DEFAULT_PLACES,
            home_city=str(data.get("home_city") or "your home city"),
            home_state=home_state,
            nearby_states=nearby,
        )

    def drive_minutes(self, location: str) -> int | None:
        """Shortest drive time of any known place named in the location string, else None.

        Each ';'-separated option is checked on its own, so "Springfield, ST; Austin, TX"
        counts Springfield (with the example home state ST).
        """
        best: int | None = None
        for option in re.split(r"[;|]", location or ""):
            in_state = self.in_home_state(option)
            for place in self.places:
                if not re.search(rf"\b{re.escape(place.name)}\b", option, re.I):
                    continue
                if not (in_state or place.state_optional):
                    continue
                best = place.minutes if best is None else min(best, place.minutes)
            if best is None and in_state and not re.search(r"remote", option, re.I):
                # the home state, or an unlisted town in it: treat as a long commute to be checked
                best = self.long_commute_max_minutes
        return best


DEFAULT_PLACES = (  # fictional example; real values come from data/locations.yaml
    Place("Springfield", 0), Place("Cedar Falls", 20), Place("Maple Ridge", 25),
    Place("Riverside", 35), Place("Fairview", 40), Place("Pine Valley", 45),
    Place("Capital City", 80), Place("Lakeport", 90, state_optional=True),
)

DEFAULT_COMMUTE = CommuteRules(places=DEFAULT_PLACES)


def load_commute_rules(path: str | Path | None, max_override: int | None = None) -> CommuteRules:
    if path and Path(path).exists():
        with open(path, encoding="utf-8") as fh:
            return CommuteRules.from_dict(yaml.safe_load(fh), max_override)
    if max_override:
        return CommuteRules(max_commute_minutes=max_override, places=DEFAULT_PLACES)
    return DEFAULT_COMMUTE
