"""Profile rules from the sample profile: React, npm-not-Node, the job-search assistant project,
AI tools, home-server and FreshMart details, Recipe Planner figures held for approval."""

import pytest

from jobassist.factcheck import check_bullet, check_never_claims, check_target_claims
from jobassist.filters import FilterResult
from jobassist.models import Posting, TailoredBullet
from jobassist.tailor import heuristic_objective, heuristic_tailor


def _b(text, *sources):
    return TailoredBullet(text=text, sources=list(sources))


def test_new_profile_entries(profile):
    assert profile.skills["skill.react"].usable
    assert "React" in profile.entries["proj.planner"].data["technologies"]
    assert not any("node" in s.name.lower() for s in profile.skills.values())
    ai_tools = {s.name for s in profile.skills.values() if s.category == "AI tools"}
    assert ai_tools == {"Claude API", "Claude Code (AI-assisted development)",
                        "Cline (AI coding assistant in VS Code)", "LM Studio (local LLMs)"}
    ja = profile.entries["proj.jobassist"]
    assert ja.usable and ja.data.get("url") is None and len(ja.facts) == 4


def test_planner_repo_figures_wait_for_approval(profile):
    drafts = [f for f in profile.facts.values() if f.id.startswith("proj.planner.d")]
    assert drafts and all(not f.usable for f in drafts)
    r = check_bullet(_b(drafts[0].text, drafts[0].id), "proj.planner", profile)
    assert not r.ok


def test_react_is_accepted_for_recipe_planner(profile):
    r = check_bullet(_b("Developed a modular character-builder and campaign-data application "
                        "in React for home cooks.", "proj.planner.b1"),
                     "proj.planner", profile)
    assert r.ok, r.problems


@pytest.mark.parametrize("text", [
    "Built REST services in Node.js.", "Experienced with NodeJS.", "node js backend work",
])
def test_node_claims_rejected(text, profile):
    assert check_never_claims(text, profile)


@pytest.mark.parametrize("text", ["npm (Node.js tooling)", "Used npm and Vite builds.",
                                  "Configured network nodes in Packet Tracer."])
def test_node_tooling_wording_allowed(text, profile):
    assert check_never_claims(text, profile) == []


def test_bullet_claiming_node_is_rejected(profile):
    r = check_bullet(_b("Built a React and Node.js meal planner."
                        "", "proj.planner.b1"), "proj.planner", profile)
    assert not r.ok


GROCER = ("Fulfill 15–25 online orders per shift against store targets of 95% on-time "
          "pickup and 98% order accuracy.")


@pytest.mark.parametrize("text", [
    "Fulfill 15–25 online orders per shift, consistently meeting the 98% order accuracy target.",
    "Exceed store targets of 95% on-time pickup while fulfilling 15–25 orders per shift.",
    "Fulfill 15–25 online orders per shift with 98% order accuracy.",  # target stated as a result
    "Fulfill 15–25 online orders per shift at 99% order accuracy.",  # new number
])
def test_freshmart_targets_never_become_achievements(profile, text):
    assert not check_bullet(_b(text, "exp.grocer.b5"), "exp.grocer", profile).ok


def test_freshmart_targets_as_targets_are_fine(profile):
    assert check_bullet(_b(GROCER, "exp.grocer.b5"), "exp.grocer", profile).ok
    assert check_bullet(_b("Fulfill 15–25 online orders per shift against store "
                           "targets for on-time pickup and order accuracy.", "exp.grocer.b5"),
                        "exp.grocer", profile).ok


def test_target_check_only_applies_to_target_facts():
    assert check_target_claims("Met customers at the pickup area.", "Pick items for orders.") == []


def test_home_server_facts_have_no_uptime_claims(profile):
    for fid in ("proj.homelab.b5", "proj.homelab.b6"):
        assert profile.facts[fid].usable and "%" not in profile.facts[fid].text
    r = check_bullet(_b("Host four self-hosted services on a Debian Linux server with "
                        "99.9% uptime.",
                        "proj.homelab.b5"), "proj.homelab", profile)
    assert not r.ok


def _f(family):
    return FilterResult(keep=True, reasons=[], job_type="internship", role_family=family,
                        location_class="remote")


def test_objective_uses_exact_posting_title(profile):
    p = Posting(source="x", company="Globex", title="IT Services Intern - Summer 2027",
                url="https://x.y/1")
    text, _ = heuristic_objective(p, _f("it-support"), profile)
    assert "seeking the IT Services Intern - Summer 2027 position at Globex" in text


def test_ai_resume_leads_with_job_search_assistant(profile):
    p = Posting(source="x", company="Acme Corp", title="Applied AI Intern", url="https://x.y/2",
                description="Build LLM-powered tools with Python and APIs.")
    r = heuristic_tailor(p, _f("ai"), profile)
    assert r.projects[0].entry_id == "proj.jobassist"
    assert "skill.claudeapi" in r.skill_ids
