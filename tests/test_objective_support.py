"""Certifications in progress, the optional objective, two-column skills, support entry."""

import pytest

from jobassist.factcheck import apply_factcheck, check_bullet, check_cert_claims, check_objective
from jobassist.filters import FilterResult
from jobassist.models import Posting, TailoredBullet
from jobassist.render import pdf_page_count, render_one_page, skill_layout, skill_rows
from jobassist.tailor import certifications_for, heuristic_objective, heuristic_tailor


def _f(family):
    return FilterResult(keep=True, reasons=[], job_type="internship", role_family=family,
                        location_class="remote")


def _p(title="IT Services Intern", company="Globex"):
    return Posting(source="greenhouse", company=company, title=title,
                   url="https://x.y/it", description="Help desk, Windows, networking.")


# ---------------------------------------------------------------- certifications
def test_profile_holds_no_earned_certification(profile):
    cert = profile.certifications["cert.secplus"]
    assert not cert.earned and cert.display == "CompTIA Security+ — in progress"
    assert all(not c.earned for c in profile.certifications.values())


@pytest.mark.parametrize("text", [
    "Security+ certified technician.",
    "Holds CompTIA Security+.",
    "CompTIA Security+ certification earned in 2026.",
    "Skilled in CompTIA Security+ concepts.",  # mentioned without "in progress"
])
def test_cert_claims_that_imply_earned_are_rejected(profile, text):
    assert check_cert_claims(text, profile)


@pytest.mark.parametrize("text", [
    "CompTIA Security+ — in progress",
    "Studying for CompTIA Security+ (in progress).",
    "Set up Tailscale for friends.",  # no certification mentioned at all
])
def test_cert_in_progress_wording_is_accepted(profile, text):
    assert check_cert_claims(text, profile) == []


def test_bullet_check_rejects_certified_claim(profile):
    b = TailoredBullet(text="Security+ certified; helped friends set up Tailscale.",
                       sources=["sup.informal.b1"])
    r = check_bullet(b, "sup.informal", profile)
    assert not r.ok


def test_secplus_only_for_it_and_networking_roles(profile):
    assert certifications_for(profile, "it-support") == ["cert.secplus"]
    assert certifications_for(profile, "networking-security") == ["cert.secplus"]
    assert certifications_for(profile, "ai") == []
    assert certifications_for(profile, "qa") == []


# ---------------------------------------------------------------- objective
def test_heuristic_objective_for_it_support_passes_the_checker(profile):
    text, sources = heuristic_objective(_p(), _f("it-support"), profile)
    assert text and "IT Services Intern" in text and "Globex" in text
    assert len(text) <= 300
    assert check_objective(text, sources, profile, "IT Services Intern", "Globex").ok


def test_no_heuristic_objective_for_ai_or_qa(profile):
    for fam in ("ai", "qa"):
        text, sources = heuristic_objective(_p("Applied AI Intern", "Acme Corp"), _f(fam),
                                            profile)
        assert text is None and sources == []


@pytest.mark.parametrize("text", [
    # a number the cited facts don't state
    "CS student seeking the IT Services Intern role at Globex, with 5 years of Linux server "
    "administration.",
    # a tool the profile doesn't list
    "CS student seeking the IT Services Intern role at Globex, skilled in Active Directory and "
    "Linux server administration.",
    # a certification claim
    "Security+ certified CS student seeking the IT Services Intern role at Globex.",
])
def test_objective_with_new_claims_is_rejected(profile, text):
    r = check_objective(text, ["skill.linux", "proj.homelab.b1"], profile,
                        "IT Services Intern", "Globex")
    assert not r.ok


def test_failing_objective_is_dropped_with_a_note(profile):
    r = heuristic_tailor(_p(), _f("it-support"), profile)
    r.objective = "Expert network engineer with 10 years of experience at Globex."
    checked = apply_factcheck(r, profile)
    assert checked.objective is None
    assert any("objective" in n.lower() for n in checked.notes)


# ---------------------------------------------------------------- support + skills layout
def test_it_resume_has_support_entry_and_secplus(profile):
    r = apply_factcheck(heuristic_tailor(_p(), _f("it-support"), profile), profile)
    assert r.support and r.support[0].entry_id == "sup.informal"
    assert r.certification_ids == ["cert.secplus"]
    assert r.objective


def test_ai_resume_has_no_objective_or_cert(profile):
    p = _p("Applied AI Intern", "Acme Corp")
    r = apply_factcheck(heuristic_tailor(p, _f("ai"), profile), profile)
    assert r.objective is None and r.certification_ids == []


def test_skill_layout_pairs_short_groups_and_gives_long_ones_a_line():
    rows = [("Tools", "Git, GitHub"), ("Languages", "SQL, C#"),
            ("Systems", "Linux, Introductory DNS, firewall, mail-server and remote-access "
                        "configuration, Tailscale"),
            ("Databases", "MySQL/MariaDB")]
    lines = skill_layout(rows)
    assert lines == [[rows[0], rows[1]], [rows[2]], [rows[3]]]


def test_skill_rows_show_secplus_as_in_progress(profile):
    r = heuristic_tailor(_p(), _f("it-support"), profile)
    rows = dict(skill_rows(r, profile))
    assert rows["Certifications"] == "CompTIA Security+ — in progress"


@pytest.mark.parametrize("use_rendercv", [False, True])
def test_it_resume_with_support_renders_one_page(profile, tmp_path, use_rendercv):
    r = apply_factcheck(heuristic_tailor(_p(), _f("it-support"), profile), profile)
    res = render_one_page(r, profile, tmp_path, "it", use_rendercv=use_rendercv)
    assert res["pdf"] and pdf_page_count(res["pdf"]) == 1
    assert r.support, "the support entry should survive trimming"
