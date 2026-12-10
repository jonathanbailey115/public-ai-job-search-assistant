from datetime import datetime

import pytest
from conftest import TODAY

from jobassist.filters import apply_filters, co_op_check, is_outside_us
from jobassist.models import Posting


def P(title, location="Remote", description="", employment_type=None, posted=None, age=None,
      remote=None):
    return Posting(source="test", company="Co", title=title, location=location,
                   url=f"https://example.com/{title}", description=description,
                   employment_type=employment_type, posted_at=posted, age_days=age,
                   remote=remote)


@pytest.mark.parametrize("title,family", [
    ("IT Support Intern", "it-support"),
    ("Help Desk Technician", "it-support"),
    ("Systems Administrator Intern", "it-support"),
    ("Network Security Intern", "networking-security"),
    ("SOC Analyst Co-op", "networking-security"),
    ("QA Engineering Intern", "qa"),
    ("Software Test Intern", "qa"),
    ("AI Data Annotation Specialist", "ai"),
    ("Machine Learning Intern", "ai"),
    ("Software Engineer Intern", "software"),
    ("Marketing Intern", "other"),
    ("Mechanical Engineer Intern", "other"),
])
def test_role_family(title, family):
    assert apply_filters(P(title), today=TODAY).role_family == family


def test_keeps_local_internship():
    f = apply_filters(P("IT Support Intern", "Springfield, ST"), today=TODAY)
    assert f.keep and f.location_class == "commutable" and f.job_type == "internship"
    assert f.commute_minutes == 0


@pytest.mark.parametrize("location,cls,minutes", [
    ("Riverside, ST", "commutable", 35),
    ("Cedar Falls, Example State", "commutable", 20),
    ("Fairview, ST", "commutable", 40),
    ("Pine Valley, ST (Hybrid)", "commutable", 45),
    ("Capital City, ST", "long-commute", 80),
        ("Lakeport, OH", "long-commute", 90),
    ("Oakdale, ST", "long-commute", 95),  # unlisted ST town: flagged to check
    ("Springfield, MA", "other", None),
    ("Riverside, VA", "other", None),
    ("Paris, France", "other", None),
    ("Pine Valley, IL", "other", None),
    ("Austin, TX; Springfield, ST", "commutable", 0),
])
def test_commute_classes(location, cls, minutes):
    f = apply_filters(P("QA Intern", location), today=TODAY)
    assert (f.location_class, f.commute_minutes) == (cls, minutes)


def test_remote_wins():
    f = apply_filters(P("QA Intern", "Anywhere", remote=True), today=TODAY)
    assert f.location_class == "remote"


def test_long_commute_kept_with_note_for_part_time():
    f = apply_filters(P("Help Desk Technician (Part-Time)", "Capital City, ST"), today=TODAY)
    assert f.keep and any("long commute" in r for r in f.reasons)


def test_max_commute_is_configurable():
    from conftest import ROOT

    from jobassist.locations import load_commute_rules
    strict = load_commute_rules(ROOT / "data" / "locations.yaml", max_override=30)
    f = apply_filters(P("QA Intern", "Riverside, ST"), today=TODAY, commute=strict)
    assert f.location_class == "long-commute"
    assert load_commute_rules(ROOT / "data" / "locations.yaml").max_commute_minutes == 60


def test_commute_scores_lower_than_local(profile):
    from jobassist.scoring import heuristic_score
    local = P("IT Support Intern", "Springfield, ST", "Summer 2027, 12 weeks")
    far = P("IT Support Intern", "Capital City, ST", "Summer 2027, 12 weeks")
    s = []
    for p in (local, far):
        f = apply_filters(p, today=TODAY)
        s.append(heuristic_score(p, f, co_op_check(p, f), profile))
    assert "long commute" in s[1].reason
    assert s[0].score >= s[1].score


def test_far_internship_kept_but_needs_housing():
    f = apply_filters(P("Network Security Intern", "San Francisco, CA"), today=TODAY)
    assert f.keep and f.needs_housing


def test_far_part_time_dropped():
    f = apply_filters(P("Help Desk Technician (Part-Time)", "Denver, CO"), today=TODAY)
    assert not f.keep and any("drive of Springfield" in r for r in f.reasons)


def test_senior_and_experience_dropped():
    assert not apply_filters(P("Senior Network Engineer"), today=TODAY).keep
    assert not apply_filters(P("Staff Security Engineer"), today=TODAY).keep
    f = apply_filters(P("IT Support Specialist", description="Requires 5+ years of experience"),
                      today=TODAY)
    assert not f.keep and any("5+" in r for r in f.reasons)


def test_full_time_non_entry_dropped_but_entry_level_kept():
    assert not apply_filters(P("IT Support Specialist", employment_type="FullTime"),
                             today=TODAY).keep
    assert apply_filters(P("Junior IT Support Specialist", "Springfield, ST",
                           employment_type="FullTime"), today=TODAY).keep


def test_grad_only_and_non_us_dropped():
    assert not apply_filters(P("Research Scientist Intern"), today=TODAY).keep
    assert not apply_filters(P("PhD Machine Learning Intern"), today=TODAY).keep
    f = apply_filters(P("QA Intern", "London, UK"), today=TODAY)
    assert not f.keep and "outside the United States" in f.reasons
    assert is_outside_us("Toronto, ON, Canada")
    assert not is_outside_us("Remote in USA; Boulder, CO")
    assert not is_outside_us("London, UK; New York, NY")  # one US option is enough


def test_old_postings_dropped():
    f = apply_filters(P("QA Intern", posted=datetime(2026, 9, 1)), today=TODAY)
    assert not f.keep and any("days ago" in r for r in f.reasons)
    assert apply_filters(P("QA Intern", age=3), today=TODAY).keep
    assert not apply_filters(P("QA Intern", age=60), today=TODAY, max_age_days=30).keep


# ------------------------------------------------------------- co-op (INT 300)
def coop(title, description="", employment_type=None, location="Springfield, ST"):
    p = P(title, location, description, employment_type)
    return co_op_check(p, apply_filters(p, today=TODAY))


def test_coop_summer_internship_with_enough_hours():
    c = coop("IT Intern", "12-week summer internship, June to August 2027, 40 hours/week")
    assert c.status == "likely" and "480" in c.reason


def test_coop_summer_without_length_is_likely_with_caveat():
    c = coop("QA Intern", employment_type="Internship (Summer 2027)")
    assert c.status == "likely" and "length not stated" in c.reason and "Jun 1" in c.reason


def test_coop_too_short():
    c = coop("IT Intern", "A 4-week summer internship.")
    assert c.status == "check" and "160" in c.reason


def test_coop_part_time_summer_hours():
    c = coop("IT Intern", "Summer 2027 internship, 6 weeks, 20 hours per week")
    assert c.status == "check" and "120" in c.reason


def test_coop_other_term_is_no():
    c = coop("Software Developer Co-op", employment_type="Internship (Winter 2027)")
    assert c.status == "no" and "Winter 2027 term only" in c.reason


def test_coop_non_cs_is_no():
    assert coop("Marketing Intern", "Summer 2027").status == "no"


def test_coop_part_time_job_check():
    c = coop("AI Data Annotation (Part-Time)", "15-20 hours per week",
             employment_type="PartTime", location="Remote")
    assert c.status == "check" and "Summer 2027" in c.reason and "12 summer weeks" in c.reason


# ------------------------------------------------- 2027 calendar (start dates)
@pytest.mark.parametrize("desc,status,snippet", [
    ("Internship runs June 1 - August 7, 2027, full-time, 10 weeks.", "likely", "Jun 1, 2027"),
    ("Start date: June 8, 2027. 12-week program.", "likely", "Jun 8, 2027"),
    ("Starts July 12, 2027 for 8 weeks, 40 hours per week.", "likely", "320 hours"),
    ("Starts June 7, 2027; 4 weeks.", "check", "160 hours"),
    ("Starts May 3, 2027 for 12 weeks.", "no", "before the Spring 2027 term ends"),
    ("Spring internship from January 12, 2027 to April 30, 2027.", "no", "Jan 12, 2027"),
    ("Start date 2027-05-26.", "check", "before you're free"),
    ("Begins July 20, 2027.", "check", "late in the summer"),
    ("Begins September 8, 2027.", "no", "after Summer 2027"),
    ("Program dates: June 2027 - August 2027.", "likely", "confirm the exact day"),
])
def test_coop_start_dates(desc, status, snippet):
    c = coop("IT Support Intern", desc)
    assert c.status == status, c.reason
    assert snippet in c.reason


def test_coop_spring_part_time_continuing_into_summer_is_check():
    c = coop("IT Support Intern (Part-Time)",
             "Starts February 1, 2027, 20 hours per week, continuing through the summer.")
    assert c.status == "check" and "only summer hours count" in c.reason


def test_coop_spring_term_title_is_no_but_part_time_continuing_is_check():
    assert coop("IT Intern - Spring 2027").status == "no"
    c = coop("IT Intern - Spring 2027", "Part-time, 15 hours per week, ongoing.")
    assert c.status == "check"


def test_find_start_date_prefers_start_keyword():
    from datetime import date

    from jobassist.filters import find_start_date
    d = find_start_date("Apply by March 1, 2027. The internship starts June 7, 2027.")
    assert d == (date(2027, 6, 7), True)
    assert find_start_date("No dates here") is None


def test_coop_rules_from_profile_override(profile):
    from datetime import date

    from jobassist.filters import CoOpRules
    rules = CoOpRules.from_dict(profile.raw["co_op"])
    assert rules.hours_needed == 240 and rules.earliest_start == date(2027, 6, 1)
    assert rules.latest_good_start == date(2027, 7, 15)
    later = CoOpRules.from_dict({"latest_good_start": "2027-07-31"})
    p = P("IT Support Intern", "Springfield, ST", "Begins July 20, 2027 for 8 weeks.")
    f = apply_filters(p, today=TODAY)
    assert co_op_check(p, f).status == "check"
    assert co_op_check(p, f, later).status == "likely"


def test_long_commute_onsite_dropped_hybrid_kept():
    onsite = apply_filters(P("IT Support Intern", "Capital City, ST",
                             "This is an on-site role, Summer 2027."), today=TODAY)
    assert not onsite.keep and any("hybrid" in r for r in onsite.reasons)
    hybrid = apply_filters(P("IT Support Intern", "Capital City, ST",
                             "Hybrid schedule, 2 days a week in office."), today=TODAY)
    assert hybrid.keep and hybrid.work_mode == "hybrid"
    unknown = apply_filters(P("IT Support Intern", "Lakeport, ST"), today=TODAY)
    assert unknown.keep and any("check the schedule" in r for r in unknown.reasons)


def test_local_onsite_still_fine():
    f = apply_filters(P("Help Desk Intern", "Riverside, ST", "On-site at our Riverside office."),
                      today=TODAY)
    assert f.keep and f.location_class == "commutable"


def test_summer_move_housing_and_nearby_state(profile):
    from jobassist.scoring import heuristic_score
    base = "Summer 2027 internship, 12 weeks."
    cases = {
        "near_housing": P("Network Security Intern", "Columbus, OH",
                          base + " Housing stipend provided."),
        "near_none": P("Network Security Intern", "Columbus, OH", base),
        "far_housing": P("Network Security Intern", "Austin, TX",
                         base + " Relocation assistance."),
        "far_none": P("Network Security Intern", "Austin, TX", base),
    }
    scores = {}
    for k, p in cases.items():
        f = apply_filters(p, today=TODAY)
        assert f.keep and f.needs_housing
        scores[k] = heuristic_score(p, f, co_op_check(p, f), profile).score
        if k.endswith("housing"):
            assert f.housing_support == "offered"
        else:
            assert any("is on you" in r for r in f.reasons)
    assert apply_filters(cases["near_none"], today=TODAY).nearby_state
    assert not apply_filters(cases["far_none"], today=TODAY).nearby_state
    assert scores["near_housing"] >= scores["near_none"] >= scores["far_none"]
    assert scores["far_housing"] >= scores["far_none"]


@pytest.mark.parametrize("text,lo,hi,unpaid", [
    ("Pay: $18 - $22 per hour", 18.0, 22.0, False),
    ("Compensation: $16.50/hr", 16.5, 16.5, False),
    ("Salary range $41,600 - $52,000 a year", 20.0, 25.0, False),
    ("$45k-$50k annually", 21.63, 24.04, False),
    ("This is an unpaid internship for course credit.", None, None, True),
    ("Great culture and snacks.", None, None, False),
])
def test_parse_pay(text, lo, hi, unpaid):
    from jobassist.filters import parse_pay
    assert parse_pay(text) == (lo, hi, unpaid)


def test_pay_rules():
    base = "Summer 2027 internship, Springfield office. "
    low = apply_filters(P("IT Support Intern", "Springfield, ST", base + "Pay: $14/hr"),
                        today=TODAY)
    assert not low.keep and low.pay_note == "below floor"
    mid = apply_filters(P("IT Support Intern", "Springfield, ST", base + "Pay: $15.50/hr"),
                        today=TODAY)
    assert mid.keep and mid.pay_note == "below preferred"
    ok = apply_filters(P("IT Support Intern", "Springfield, ST", base + "Pay: $18/hr"), today=TODAY)
    assert ok.keep and ok.pay_note == ""
    unpaid = apply_filters(P("IT Support Intern", "Springfield, ST", base + "Unpaid."), today=TODAY)
    assert not unpaid.keep and unpaid.pay_note == "unpaid"


def test_how_heard():
    from jobassist.filters import how_heard
    answers = {"how_heard": {"default": "Company website", "handshake": "Handshake"}}
    assert how_heard(P("QA Intern"), answers) == "Company website"
    hs = Posting(source="handshake-alert", company="Co", title="QA Intern", url="https://x.y/1")
    assert how_heard(hs, answers) == "Handshake"


@pytest.mark.parametrize("title,description,family", [
    ("Pharmacy Operations Intern", "We think it is great and it will help patients.", "other"),
    ("Research Intern", "Join our research team. It is a great place to learn.", "other"),
    ("Summer Intern", "Make it count. Pour 5 ml samples into the vials.", "other"),
    ("Security Guard", "", "other"),
    ("IT Support Intern", "", "it-support"),
    ("IT Intern", "", "it-support"),
    ("Help Desk Technician", "", "it-support"),
    ("AI Data Annotation Specialist", "", "ai"),
    ("MLOps Intern", "", "ai"),
    ("QA Intern", "", "qa"),
    ("Security Analyst Intern", "", "networking-security"),
    ("Summer Intern", "You will help train and evaluate machine learning models.", "ai"),
    ("Summer Intern", "Join our IT support team helping 500 employees.", "it-support"),
])
def test_role_family_precision(title, description, family):
    from jobassist.filters import classify_role
    assert classify_role(P(title, description=description)) == family


def test_simplify_placeholder_text_never_classifies():
    from jobassist.collectors.simplify import _posting
    from jobassist.filters import classify_role
    p = _posting("Acme", "Summer Intern", "Remote", "https://x.y/1", "Summer 2027",
                 "Data Science, AI & Machine Learning Internship Roles", 2, "")
    assert classify_role(p) == "other"


def test_remote_in_title_blank_location():
    from jobassist.filters import classify_location, work_mode

    p = P("Remote QA / Software Testing Intern (No Experience Required)", location="",
          description="Summer internship testing web apps.", employment_type="Intern")
    assert classify_location(p)[0] == "remote"
    assert work_mode(p) == "remote"
    assert apply_filters(p, today=TODAY).needs_housing is False


def test_remote_or_hybrid_text():
    from jobassist.filters import remote_signals

    p = P("QA Intern", location="Chicago, IL",
          description="This internship can be remote or hybrid from our Chicago office.")
    assert remote_signals(p) == (True, True)
    f = apply_filters(p, today=TODAY)
    assert f.location_class == "remote" and f.hybrid_option is True


def test_not_remote_negation():
    from jobassist.filters import remote_signals

    p = P("QA Intern", location="Dallas, TX",
          description="This is not a remote position. Work from our Dallas office.")
    assert remote_signals(p) == (False, False)


@pytest.mark.parametrize("text", [
    "We do not offer remote work. Work from our office.",
    "This is not a work from home position.",
    "Remote work is unavailable for this role.",
    "Occasional remote work may be allowed after training.",
])
def test_remote_negations(text):
    from jobassist.filters import remote_signals

    assert remote_signals(P("IT Intern", location="Springfield, IL", description=text))[0] is False


def test_hybrid_cloud_is_not_a_hybrid_option():
    from jobassist.filters import remote_signals

    p = P("Remote IT Intern", location="", description="Help manage hybrid cloud infrastructure.")
    assert remote_signals(p) == (True, False)
    p = P("Remote IT Intern", location="", description="Hybrid schedule available near Austin.")
    assert remote_signals(p) == (True, True)


def test_pay_to_apply_sites_are_dropped():
    p = P("Entry Level QA Engineering Intern (Remote)").model_copy(
        update={"url": "https://writerjobusa.wpcomstaging.com/entry-level-quality-assurance-intern/"})
    f = apply_filters(p, today=TODAY)
    assert f.keep is False and any("pay-to-apply" in r for r in f.reasons)
    p2 = P("QA Intern (Remote)", description="To get started, pay a one-time fee to apply.")
    assert apply_filters(p2, today=TODAY).keep is False
    p3 = P("QA Intern (Remote)").model_copy(update={"url": "https://bad.example.net/qa"})
    assert apply_filters(p3, today=TODAY, blocked_hosts=("example.net",)).keep is False


def test_repost_sites_are_dropped():
    elite = P("Remote QA / Software Testing Intern (No Experience Required)").model_copy(
        update={"url": "https://www.theelitejob.com/job/19409/remote-qa-software-testing-intern"})
    assert apply_filters(elite, today=TODAY).keep is False
    copied = P("QA Intern (Remote)", description=(
        "Attention Job Seekers. We offer a free job service by consolidating opportunities "
        "from various sources on our website. Read Full Description and Apply"))
    f = apply_filters(copied, today=TODAY)
    assert f.keep is False and any("repost site" in r for r in f.reasons)
    real = P("QA Intern (Remote)", description="Test our mobile app. No fee. Apply on Greenhouse.")
    assert apply_filters(real, today=TODAY).keep is True
