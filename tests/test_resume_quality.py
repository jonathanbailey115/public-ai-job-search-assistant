"""Resume layout: reference examples, fuller selection, relevance-ordered trimming."""

import pytest

from jobassist.examples import (
    FAMILY_EXAMPLE,
    example_for_prompt,
    example_to_resume,
    load_example,
    load_guide,
)
from jobassist.factcheck import apply_factcheck
from jobassist.filters import FilterResult
from jobassist.models import Posting, TailoredBullet, TailoredEntry, TailoredResume
from jobassist.render import build_rendercv_dict, trim_once
from jobassist.tailor import TAILOR_SYSTEM, ClaudeTailor, heuristic_tailor
from tests.fakes import FakeClient


@pytest.mark.parametrize("name", sorted(set(FAMILY_EXAMPLE.values())))
def test_examples_use_only_real_usable_ids(profile, name):
    import yaml

    from jobassist.examples import EXAMPLES_DIR

    ex = yaml.safe_load((EXAMPLES_DIR / f"{name}.yaml").read_text())
    assert ex["status"] == "draft_for_review" and ex["rationale"]
    for key in ("projects", "experience", "support"):
        for item in ex.get(key) or []:
            assert item["entry_id"] in profile.entries
            for f in item["fact_ids"]:
                assert f.startswith(item["entry_id"] + ".") and profile.facts[f].usable
    for ids in ex["skills"].values():
        for s in ids:
            assert profile.skills[s].usable
    for f in ex["education_fact_ids"]:
        assert profile.facts[f].usable
    # the example passes the fact checker untouched (verbatim facts)
    r = example_to_resume({**ex, "name": name}, profile)
    checked = apply_factcheck(r, profile)
    assert [len(e.bullets) for e in checked.projects] == [len(e.bullets) for e in r.projects]
    assert len(r.projects) >= 3 and len(r.skill_ids) >= 14


def _f(family):
    return FilterResult(keep=True, reasons=[], job_type="internship", role_family=family,
                        location_class="remote")


@pytest.mark.parametrize("family,must_have,course", [
    ("it-support", {"proj.homelab", "proj.netdesign"}, "edu.esu.coursework_networking"),
    ("networking-security", {"proj.homelab", "proj.netdesign"},
     "edu.esu.coursework_security"),
    ("ai", {"proj.planner"}, "edu.esu.coursework_software"),
    ("qa", {"proj.calendar", "proj.hotel"}, "edu.esu.coursework_software"),
])
def test_heuristic_layout_is_full_not_one_bullet_each(profile, family, must_have, course):
    p = Posting(source="greenhouse", company="Acme", title="Intern", url="https://x.y/1",
                description="Internship working with Linux, SQL and Python.")
    r = heuristic_tailor(p, _f(family), profile)
    ids = [e.entry_id for e in r.projects]
    assert must_have <= set(ids) and 3 <= len(ids) <= 4
    assert len(r.projects[0].bullets) >= 3
    assert all(len(e.bullets) >= 2 for e in r.projects)
    assert len(r.experience[0].bullets) == 2
    assert 14 <= len(r.skill_ids) <= 22
    if family in ("it-support",):
        assert {"skill.linux", "skill.tailscale", "skill.packettracer"} <= set(r.skill_ids)
    assert course in r.education_fact_ids and "edu.esu.gpa" in r.education_fact_ids


def test_posting_named_skill_is_included(profile):
    p = Posting(source="greenhouse", company="Acme", title="QA Intern", url="https://x.y/2",
                description="You will use Cisco Packet Tracer and XAMPP.")
    r = heuristic_tailor(p, _f("qa"), profile)
    assert "skill.packettracer" in r.skill_ids and "skill.xampp" in r.skill_ids


def _resume(n_proj=4, bullets=(4, 3, 3, 2), jobs=(2, 2, 2, 1)):
    def entry(eid, k):
        return TailoredEntry(entry_id=eid, bullets=[TailoredBullet(text=f"{eid}{i}",
                                                                   sources=[f"{eid}.b{i}"])
                                                    for i in range(k)])
    return TailoredResume(projects=[entry(f"p{i}", bullets[i]) for i in range(n_proj)],
                          experience=[entry(f"e{i}", jobs[i]) for i in range(len(jobs))],
                          skill_ids=[f"s{i}" for i in range(22)])


def test_trim_cuts_least_relevant_first_and_never_collapses_everything():
    r = _resume()
    trim_once(r)  # first cut: the last (least relevant) project with spare bullets
    assert [len(e.bullets) for e in r.projects] == [4, 3, 2, 2]
    for _ in range(3):
        trim_once(r)
    assert [len(e.bullets) for e in r.projects] == [3, 2, 2, 2]
    # next: older jobs' second bullets, the current job keeps 2
    for _ in range(2):
        trim_once(r)
    assert [len(e.bullets) for e in r.experience] == [2, 1, 1, 1]
    trim_once(r)
    assert len(r.skill_ids) == 16
    trim_once(r)
    assert len(r.projects) == 3
    while trim_once(r):
        pass
    assert len(r.projects) == 2 and all(len(e.bullets) >= 2 for e in r.projects)


def test_rendercv_hides_time_spans_and_uses_chosen_education(profile):
    r = TailoredResume(education_fact_ids=["edu.esu.gpa", "edu.esu.coursework_networking"])
    d = build_rendercv_dict(r, profile)
    assert d["design"]["sections"]["show_time_spans_in"] == []
    hl = d["cv"]["sections"]["education"][0]["highlights"]
    assert hl[0].startswith("Cumulative GPA") and hl[1].startswith("Networking coursework")


def test_claude_tailor_gets_guide_and_family_example(profile):
    seen = {}

    def handler(tool, kw):
        seen["system"] = kw["system"]
        return {"experience": [], "projects": [], "skill_ids": [],
                "education_fact_ids": ["edu.esu.gpa", "edu.esu.coursework_security"]}

    from jobassist.llm import Budget, Claude
    claude = Claude("k", Budget(run_cap=1, month_spent=0, month_cap=15),
                    client=FakeClient(handler))
    t = ClaudeTailor(claude, profile, "claude-sonnet-5-5")
    p = Posting(source="greenhouse", company="A", title="Network Intern", url="https://x.y/3",
                description="Routing and switching.")
    r = t.tailor(p, _f("networking-security"))
    static, dynamic = seen["system"][0]["text"], seen["system"][1]["text"]
    assert "(Objective), Education, Technical Skills, Projects" in static
    assert "Never invent metrics" in static
    assert "{guide}" not in static and "Sources" not in static
    assert "REFERENCE RESUME" in dynamic and "proj.homelab" in dynamic
    assert r.education_fact_ids == ["edu.esu.gpa", "edu.esu.coursework_security"]
    assert "Never give every project a single bullet" in TAILOR_SYSTEM


def test_guide_and_examples_load():
    assert "Fitting one page" in load_guide()
    assert load_example("it-support")["name"] == "it_support_networking"
    assert load_example("unknown-family")["name"] == "it_support_networking"


def test_example_prompt_lists_fact_text(profile):
    text = example_for_prompt(load_example("qa"), profile)
    assert "[proj.calendar.b3]" in text and "validation" in text.lower()
