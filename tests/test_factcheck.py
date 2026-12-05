import pytest
from fakes import FakeClient

from jobassist.factcheck import apply_factcheck, check_bullet
from jobassist.llm import Budget, Claude
from jobassist.models import TailoredBullet as B
from jobassist.models import TailoredEntry, TailoredResume


def check(profile, text, sources, entry):
    return check_bullet(B(text=text, sources=sources), entry, profile)


def test_verbatim_fact_passes(profile):
    f = profile.facts["exp.grocer.b1"]
    assert check(profile, f.text, [f.id], "exp.grocer").ok


def test_faithful_rewording_passes(profile):
    r = check(profile, "Picked items for online grocery orders across the store and brought "
              "them to the pickup area.", ["exp.grocer.b1"], "exp.grocer")
    assert r.ok, r.problems


def test_merging_two_facts_from_same_entry_passes(profile):
    r = check(profile, "Implemented parameterized SQL queries for event loading and role-based "
              "permission checks for company-wide events.",
              ["proj.calendar.b2", "proj.calendar.b4"], "proj.calendar")
    assert r.ok, r.problems


def test_real_numbers_from_facts_pass(profile):
    assert check(profile, "Processed 20+ transactions per shift with speed and accuracy.",
                 ["exp.diner.b1"], "exp.diner").ok


@pytest.mark.parametrize("text,sources,entry,expect", [
    # invented numbers / quantities / dates
    ("Processed 50+ transactions per shift.", ["exp.diner.b1"], "exp.diner", "number '50'"),
    ("Picked 100 online grocery orders per shift.", ["exp.grocer.b1"], "exp.grocer",
     "number '100'"),
    ("Reduced order errors by 30% while picking orders.", ["exp.grocer.b1"], "exp.grocer",
     "number '30'"),
    ("Trained five new employees on company procedures.", ["exp.diner.b3"], "exp.diner",
     "'five'"),
    ("Hosted self-hosted services for hundreds of users.", ["proj.homelab.b2"],
     "proj.homelab", "'hundreds'"),
    ("Began managing the server in March.", ["proj.homelab.b1"], "proj.homelab",
     "'march'"),
    # invented tools / technologies
    ("Deployed self-hosted services with Docker and Kubernetes on Linux.", ["proj.homelab.b1"],
     "proj.homelab", "kubernetes"),
    ("Built the calendar's REST API in Node.js.", ["proj.calendar.b1"], "proj.calendar",
     "node.js"),
    ("Wrote automated Selenium tests for the character builder.", ["proj.planner.b6"],
     "proj.planner", "selenium"),
    ("Configured AWS VPC networking for the home server.", ["proj.homelab.b3"],
     "proj.homelab", "aws"),
    ("Used ServiceNow to triage customer questions.", ["exp.grocer.b4"], "exp.grocer",
     "servicenow"),
    # stronger claims than the facts
    ("Led the team that built the calendar application with C# and MySQL/MariaDB.",
     ["proj.calendar.b1"], "proj.calendar", "'led'"),
    ("Managed the pickup department's online grocery orders.", ["exp.grocer.b1"], "exp.grocer",
     "'managed'"),
    ("Expert in relational database design for the library checkout system.",
     ["proj.hotel.b1"], "proj.hotel", "'expert'"),
    ("Improved order fulfillment by staging baskets for scheduled pickups.", ["exp.grocer.b2"],
     "exp.grocer", "'improved'"),
    # citation problems
    ("Picked online grocery orders.", [], "exp.grocer", "cites no facts"),
    ("Picked online grocery orders.", ["exp.grocer.b99"], "exp.grocer", "unknown fact"),
    ("Designed a normalized database schema.", ["proj.hotel.b1"], "exp.grocer",
     "belongs to proj.hotel"),
    # other employers
    ("Helped FreshMart customers choose garden supplies.", ["exp.hardware.b1"], "exp.hardware",
     "FreshMart"),
])
def test_adversarial_bullets_rejected(profile, text, sources, entry, expect):
    r = check(profile, text, sources, entry)
    assert not r.ok
    assert any(expect.lower() in p.lower() for p in r.problems), r.problems


def test_padding_rejected(profile):
    src = profile.facts["exp.diner.b4"].text
    long = src + " " + " ".join(["Consistently exceeded expectations every single day."] * 3)
    r = check(profile, long, ["exp.diner.b4"], "exp.diner")
    assert not r.ok and any("longer" in p for p in r.problems)


def test_draft_project_rejected(held_profile):
    r = check(held_profile, "Designed a secure network in Cisco Packet Tracer.",
              ["proj.netdesign.b1"], "proj.netdesign")
    assert not r.ok and any("draft" in p.lower() for p in r.problems)


def test_confirmed_items_are_usable(profile):
    assert profile.skills["skill.java"].usable
    assert profile.facts["proj.netdesign.b2"].usable


def test_java_needs_confirmation_is_not_usable(held_profile):
    profile = held_profile
    assert not profile.skills["skill.java"].usable
    r = check(profile, "Built the character builder in Java and TypeScript.", ["proj.planner.b1"],
              "proj.planner")
    assert not r.ok and any("java" in p for p in r.problems)


def test_apply_factcheck_replaces_and_drops(held_profile):
    profile = held_profile
    resume = TailoredResume(
        experience=[TailoredEntry(entry_id="exp.grocer", bullets=[
            B(text="Led a team of 12 pickup associates.", sources=["exp.grocer.b2"]),
            B(text="Picked items for online grocery orders.", sources=["exp.grocer.b1"]),
            B(text="Made things up.", sources=["exp.nope.b1"]),
        ])],
        projects=[TailoredEntry(entry_id="proj.netdesign", bullets=[
            B(text="Designed a network.", sources=["proj.netdesign.b1"])])],
        skill_ids=["skill.java", "skill.linux", "skill.linux", "skill.fake"],
    )
    out = apply_factcheck(resume, profile)
    texts = [b.text for b in out.experience[0].bullets]
    assert texts[0] == profile.facts["exp.grocer.b2"].text  # fell back to the original fact
    assert texts[1] == "Picked items for online grocery orders."
    assert len(texts) == 2  # unknown-source bullet dropped
    assert out.projects == []  # draft project removed
    assert out.skill_ids == ["skill.linux"]
    assert any("replaced" in n for n in out.notes) and any("dropped" in n for n in out.notes)


def test_llm_audit_reverts_flagged_bullets(profile):
    def handler(tool, kwargs):
        assert tool == "record_audit"
        return {"results": [{"index": 0, "overstated": True, "why": "adds scope"}]}

    budget = Budget(run_cap=1.0)
    claude = Claude("test", budget, client=FakeClient(handler))
    resume = TailoredResume(experience=[TailoredEntry(entry_id="exp.grocer", bullets=[
        B(text="Picked items for online grocery orders.", sources=["exp.grocer.b1"])])])
    out = apply_factcheck(resume, profile, claude, "claude-haiku-5-5")
    assert out.experience[0].bullets[0].text == profile.facts["exp.grocer.b1"].text
    assert any("audit reverted" in n for n in out.notes)
    assert budget.calls == 1 and budget.spent > 0


def test_llm_audit_failure_does_not_block(profile):
    claude = Claude("test", Budget(run_cap=1.0),
                    client=FakeClient(lambda tool, kw: RuntimeError("boom")))
    resume = TailoredResume(experience=[TailoredEntry(entry_id="exp.grocer", bullets=[
        B(text="Picked items for online grocery orders.", sources=["exp.grocer.b1"])])])
    out = apply_factcheck(resume, profile, claude, "claude-haiku-5-5")
    assert out.experience[0].bullets[0].text == "Picked items for online grocery orders."
    assert any("audit skipped" in n for n in out.notes)
