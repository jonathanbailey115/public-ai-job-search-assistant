import json

from conftest import FIXTURES

from jobassist.collectors import (
    detect_board,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
    parse_simplify_readme,
)
from jobassist.models import normalize_url


def test_greenhouse_parses_and_unescapes_html():
    jobs = parse_greenhouse(json.loads((FIXTURES / "greenhouse_jobs.json").read_text()),
                            "examplehealth", "Example Health")
    assert len(jobs) == 3
    it = jobs[0]
    assert it.title == "IT Support Intern - Summer 2027"
    assert it.location == "Capital City, ST"
    assert "12-week" in it.description and "<p>" not in it.description
    assert it.posted_at.year == 2026 and it.company == "Example Health"
    assert jobs[1].remote is True  # "Remote - US"


def test_lever_parses_lists_and_epoch_dates():
    jobs = parse_lever(json.loads((FIXTURES / "lever_postings.json").read_text()), "examplesoft")
    assert [j.title for j in jobs] == ["QA Engineering Intern (Summer 2027)",
                                       "Staff Security Engineer"]
    qa = jobs[0]
    assert qa.remote is True and qa.employment_type == "Intern"
    assert "Familiarity with Git" in qa.description
    assert qa.posted_at.isoformat().startswith("2026-11-30")


def test_ashby_skips_unlisted_and_adds_compensation():
    jobs = parse_ashby(json.loads((FIXTURES / "ashby_jobs.json").read_text()), "exampleai")
    assert len(jobs) == 2  # the unlisted posting is dropped
    assert jobs[0].remote is True and jobs[0].employment_type == "PartTime"
    assert "$22 - $25 / hr" in jobs[0].description
    assert jobs[1].remote is False


def test_simplify_main_readme():
    jobs = parse_simplify_readme((FIXTURES / "simplify_readme.md").read_text(), "Summer 2027")
    titles = [j.title for j in jobs]
    assert "IT Support Intern" not in titles  # closed (lock) row skipped
    assert len(jobs) == 10
    first = jobs[0]
    assert first.company == "McKinstry" and first.age_days == 0
    assert "utm_source" not in first.url and "ref=Simplify" not in first.url
    assert first.employment_type == "Internship (Summer 2027)"
    # "↳" rows inherit the company above them
    arrow = [j for j in jobs if j.title == "AI Developer Intern - Finance"][0]
    assert arrow.company == "TerraPower"
    # a "5 locations" cell becomes a ;-separated list
    multi = [j for j in jobs if j.location.count(";") >= 4][0]
    assert "Indianapolis, IN" in multi.location and "locations" not in multi.location
    # section title is kept in the description
    assert any("Data Science" in j.description for j in jobs)


def test_simplify_offseason_terms_and_missing_terms_header():
    jobs = parse_simplify_readme((FIXTURES / "simplify_offseason.md").read_text(), None)
    assert len(jobs) == 4
    assert all("Winter 2027" in (j.employment_type or "") for j in jobs)
    ai = [j for j in jobs if j.title == "AI Data Quality Co-op"][0]
    assert ai.company == "Hammond Power Solutions"  # table without a Terms header still parsed


def test_simplify_pipe_table_format():
    md = """## Old format
| Company | Role | Location | Application/Link | Date Posted |
| --- | --- | --- | :---: | :---: |
| **[Acme](https://simplify.jobs/c/Acme)** | IT Intern | Springfield, ST | {apply1} | 2d |
| ↳ | QA Intern | Remote | <a href="https://jobs.lever.co/acme/456"><img alt="Apply"></a> | 1mo |
| **[Shut](https://simplify.jobs/c/Shut)** | Ops Intern | NYC | 🔒 | 3d |
""".format(apply1='<a href="https://jobs.lever.co/acme/123?utm_source=Simplify">'
                   '<img alt="Apply"></a>')
    jobs = parse_simplify_readme(md)
    assert [(j.company, j.title, j.age_days) for j in jobs] == [
        ("Acme", "IT Intern", 2), ("Acme", "QA Intern", 30)]
    assert jobs[0].url == "https://jobs.lever.co/acme/123"


def test_detect_board():
    assert detect_board("https://job-boards.greenhouse.io/tactilemedical/jobs/1") == (
        "greenhouse", "tactilemedical")
    assert detect_board("https://boards.greenhouse.io/Stripe") == ("greenhouse", "stripe")
    assert detect_board("https://jobs.lever.co/spotify/abc/apply") == ("lever", "spotify")
    assert detect_board("https://jobs.ashbyhq.com/notion/xyz") == ("ashby", "notion")
    assert detect_board("https://www.tesla.com/careers/1") is None


def test_normalize_url_drops_tracking_keeps_ids():
    a = normalize_url("https://Example.com/jobs/1/?utm_source=x&gh_jid=55#top")
    assert a == "https://example.com/jobs/1/?gh_jid=55"
