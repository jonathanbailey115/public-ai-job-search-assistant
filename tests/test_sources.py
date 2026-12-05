"""Workday, iCIMS and the optional search APIs (Adzuna, JSearch, USAJOBS)."""

import json
from dataclasses import replace

import httpx
import pytest
from conftest import FIXTURES

from jobassist.collectors import (
    collect_icims,
    collect_workday,
    detect_board,
    parse_adzuna,
    parse_icims_list,
    parse_jsearch,
    parse_usajobs,
    parse_workday_list,
)
from jobassist.collectors.base import Fetcher
from jobassist.collectors.workday import parse_workday_detail, posted_age_days, workday_detail_url
from jobassist.db import Store
from jobassist.enrich import Enricher
from jobassist.models import Posting, normalize_url
from jobassist.notify import RunSummary
from jobassist.run import collect_searches, dedupe, pick_boards, seed_boards

SRC = FIXTURES / "sources"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    from conftest import ROOT

    from jobassist.config import load_settings

    for k in ("ADZUNA_APP_ID", "ADZUNA_APP_KEY", "JSEARCH_API_KEY", "USAJOBS_API_KEY",
              "USAJOBS_EMAIL", "SEARCHES_PATH"):
        monkeypatch.delenv(k, raising=False)
    s = load_settings(env_file=None)
    return replace(s, searches_path=ROOT / "data" / "searches.yaml",
                   db_path=tmp_path / "t.db")


def load(name):
    return json.loads((SRC / name).read_text())


def fetcher_for(handler):
    f = Fetcher(delay_seconds=0, sleep=lambda s: None)
    f.client = httpx.Client(transport=httpx.MockTransport(handler))
    return f


# ------------------------------------------------------------------ detection / urls
@pytest.mark.parametrize("url,expected", [
    ("https://acme.wd5.myworkdayjobs.com/Acme_External_Careers/job/Capital City-ST/X_R-1",
     ("workday", "acme.wd5/Acme_External_Careers")),
    ("https://globex.wd5.myworkdayjobs.com/en-US/US_External_Careers/job/x_1",
     ("workday", "globex.wd5/US_External_Careers")),
    ("https://initech.wd503.myworkdayjobs.com/Careers", ("workday", "initech.wd503/Careers")),
    ("https://careers-globex.icims.com/jobs/5317/us-st-springfield/job",
     ("icims", "careers-globex")),
    ("https://example.com/careers", None),
])
def test_detect_board_workday_icims(url, expected):
    assert detect_board(url) == expected


def test_workday_urls_normalize_without_locale():
    a = "https://globex.wd5.myworkdayjobs.com/en-US/US_External_Careers/job/X_1"
    b = "https://globex.wd5.myworkdayjobs.com/US_External_Careers/job/X_1"
    assert normalize_url(a) == normalize_url(b)


def test_workday_detail_url():
    url = ("https://acme.wd5.myworkdayjobs.com/en-US/Acme_External_Careers/job/"
           "Capital City-ST/Tech-Intern_R-1/apply")
    assert workday_detail_url(url) == ("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/"
                                       "Acme_External_Careers/job/Capital City-ST/Tech-Intern_R-1")
    assert workday_detail_url("https://boards.greenhouse.io/x/jobs/1") is None


# ------------------------------------------------------------------ Workday
def test_parse_workday_list():
    posts = parse_workday_list(load("workday_jobs.json"), "acme.wd5/Careers", "Acme")
    assert [p.title for p in posts][:2] == ["IT Support Intern - Summer 2027",
                                             "Cybersecurity Co-op"]
    p = posts[0]
    assert p.source == "workday" and p.company == "Acme" and p.location == "Springfield, ST"
    assert p.url == ("https://acme.wd5.myworkdayjobs.com/Careers/job/Springfield-ST/"
                     "IT-Support-Intern---Summer-2027_R-1001")
    assert p.age_days == 3 and posts[1].age_days == 0 and posts[2].age_days == 30
    assert posts[1].remote is True


@pytest.mark.parametrize("text,days", [("Posted Today", 0), ("Posted Yesterday", 1),
                                       ("Posted 12 Days Ago", 12), ("", None)])
def test_posted_age_days(text, days):
    assert posted_age_days(text) == days


def test_collect_workday_posts_each_search_and_dedupes():
    bodies = []

    def handler(req):
        assert req.method == "POST" and req.url.path == "/wday/cxs/acme/Careers/jobs"
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json=load("workday_jobs.json"))

    f = fetcher_for(handler)
    posts = collect_workday(f, "acme.wd5/Careers", "Acme", searches=("intern", "IT support"))
    assert [b["searchText"] for b in bodies] == ["intern", "IT support"]
    assert len(posts) == 3 and f.last_status == 200


def test_collect_workday_404_reported():
    f = fetcher_for(lambda req: httpx.Response(404))
    assert collect_workday(f, "nope.wd1/Site", "Nope") == [] and f.last_status == 404


def test_workday_detail_parsed():
    text, loc = parse_workday_detail(load("workday_job_detail.json"))
    assert "ServiceNow" in text and "$18 - $20 per hour" in text and loc == "Springfield, ST"
    assert "Workplace type: Hybrid" in text


def test_enrich_workday_posting_uses_detail_endpoint(tmp_path):
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json=load("workday_job_detail.json"))

    store = Store(tmp_path / "t.db")
    p = parse_workday_list(load("workday_jobs.json"), "acme.wd5/Careers", "Acme")[0]
    store.add_posting_if_new(p)
    e = Enricher(store, fetcher_for(handler))
    assert e.enrich(p) is True
    assert "/wday/cxs/acme/Careers/job/Springfield-ST/" in seen[0]
    assert "Active Directory" in p.description and "SimplifyJobs" not in p.description


# ------------------------------------------------------------------ iCIMS
def test_parse_icims_list():
    posts = parse_icims_list((SRC / "icims_search.html").read_text(), "careers-globex", "Globex")
    titles = {p.external_id: p.title for p in posts}
    assert titles == {"5317": "IT Services Intern", "5515": "Intern, Civil Engineering",
                      "5600": "IT Intern (Remote)"}
    it = next(p for p in posts if p.external_id == "5317")
    assert it.location == "Springfield, ST"
    assert it.url == "https://careers-globex.icims.com/jobs/5317/it-services-intern/job"
    assert next(p for p in posts if p.external_id == "5600").location == "Remote, US"


def test_collect_icims_searches_and_stops_on_repeat_page():
    calls = []

    def handler(req):
        calls.append(dict(req.url.params))
        return httpx.Response(200, text=(SRC / "icims_search.html").read_text())

    posts = collect_icims(fetcher_for(handler), "careers-globex", "Globex", searches=("intern",))
    assert len(posts) == 3
    assert calls[0]["searchKeyword"] == "intern" and calls[0]["in_iframe"] == "1"
    assert len(calls) == 2  # second page repeated the first, so it stopped


def test_enrich_icims_fetches_bare_page(tmp_path):
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, text="<html><body><p>" + "Support the help desk. " * 20
                              + "</p></body></html>")

    store = Store(tmp_path / "t.db")
    p = parse_icims_list((SRC / "icims_search.html").read_text(), "careers-globex", "Globex")[0]
    store.add_posting_if_new(p)
    assert Enricher(store, fetcher_for(handler)).enrich(p)
    assert seen[0].endswith("/job?in_iframe=1")


# ------------------------------------------------------------------ search APIs
def test_parse_adzuna():
    posts = parse_adzuna(load("adzuna.json"))
    assert posts[0].title == "IT Intern" and posts[0].company == "Example Manufacturing"
    assert "$17.00 - $19.00 per hour" in posts[0].description
    assert "per year" in posts[1].description


def test_parse_jsearch():
    posts = parse_jsearch(load("jsearch.json"))
    assert posts[0].company == "Globex Aerospace" and posts[0].location == "Springfield, ST"
    assert posts[1].remote is True and "Remote" in posts[1].location
    assert "$20.00 - $24.00 per hour" in posts[1].description


def test_parse_usajobs():
    p = parse_usajobs(load("usajobs.json"))[0]
    assert p.company == "U.S. Army Corps of Engineers"
    assert p.location == "Capital City, Example State"
    assert "Help desk support" in p.description and "$19.50 - $25.30 per hour" in p.description
    assert "Who may apply: Students" in p.description


def _search_handler(req):
    host = req.url.host
    if host == "api.adzuna.com":
        assert req.url.params["app_id"] == "id"
        return httpx.Response(200, json=load("adzuna.json"))
    if host == "api.openwebninja.com":
        assert req.headers["x-api-key"] == "js"
        return httpx.Response(200, json=load("jsearch.json"))
    if host == "data.usajobs.gov":
        assert req.headers["authorization-key"] == "uj"
        assert req.headers["user-agent"] == "me@example.com"
        return httpx.Response(200, json=load("usajobs.json"))
    return httpx.Response(404)


def test_collect_searches_skips_sources_without_keys(settings, tmp_path):
    store = Store(tmp_path / "t.db")
    summary = RunSummary()
    got = collect_searches(settings, store, summary, fetcher_for(_search_handler))
    assert got == [] and summary.sources["jsearch"].boards == 0


def test_collect_searches_with_keys_and_jsearch_monthly_cap(settings, tmp_path):
    store = Store(tmp_path / "t.db")
    s = replace(settings, adzuna_app_id="id", adzuna_app_key="k", jsearch_api_key="js",
                usajobs_api_key="uj", usajobs_email="me@example.com",
                jsearch_monthly_requests=4)
    summary = RunSummary()
    got = collect_searches(s, store, summary, fetcher_for(_search_handler))
    assert {p.source for p in got} == {"adzuna", "jsearch", "usajobs"}
    assert summary.sources["jsearch"].boards == 3  # max_per_run in data/searches.yaml
    assert summary.sources["usajobs"].postings == 3  # one per configured query
    # 3 of 4 monthly JSearch requests used: the next run may make only 1
    summary2 = RunSummary()
    collect_searches(s, store, summary2, fetcher_for(_search_handler))
    assert summary2.sources["jsearch"].boards == 1
    summary3 = RunSummary()
    collect_searches(s, store, summary3, fetcher_for(_search_handler))
    assert summary3.sources["jsearch"].boards == 0


# ------------------------------------------------------------------ pipeline plumbing
def test_seed_files_and_learned_rotation(settings, tmp_path):
    from conftest import ROOT

    data = tmp_path / "data"
    data.mkdir()
    (data / "boards.yaml").write_text((ROOT / "data" / "boards.yaml").read_text())
    (data / "workday.yaml").write_text(
        "workday:\n  - {slug: acme.wd5/Acme_External_Careers, company: Acme Corp}\n")
    (data / "icims.yaml").write_text("icims:\n  - {slug: careers-globex, company: Globex}\n")
    store = Store(tmp_path / "t.db")
    seed_boards(store, data / "boards.yaml")
    boards = {(a, s) for a, s, _ in store.list_boards()}
    assert ("workday", "acme.wd5/Acme_External_Careers") in boards  # case kept
    assert ("icims", "careers-globex") in boards
    assert ("greenhouse", "notion") in boards or ("ashby", "notion") in boards
    for i in range(5):
        store.add_board("workday", f"t{i}.wd1/Site", None, "learned")
    store.record_board_result("workday", "t0.wd1/Site", not_found=False)  # polled recently
    poll, _ = store.boards_to_poll()
    picked = pick_boards(store, poll, max_learned=3)
    learned = [b[1] for b in picked if b[0] == "workday" and b[3] == "learned"]
    assert len(learned) == 3 and "t0.wd1/Site" not in learned
    assert ("workday", "acme.wd5/Acme_External_Careers") in {(b[0], b[1])
                                                                     for b in picked}


def test_dedupe_same_job_from_two_sources():
    a = Posting(source="workday", company="Globex", title="IT Services Intern",
                location="Springfield, ST", url="https://careers-globex.icims.com/jobs/5317/x/job")
    b = Posting(source="jsearch", company="Globex", title="IT Services Intern",
                location="Springfield, ST", url="https://example-ats.com/globex/5317")
    c = Posting(source="jsearch", company="Globex", title="IT Services Intern",
                location="Capital City, ST", url="https://example-ats.com/globex/5318")
    assert [p.url for p in dedupe([a, b, c])] == [a.url, c.url]


def test_icims_location_from_row_feeds_commute_filter():
    from jobassist.filters import apply_filters

    p = parse_icims_list((SRC / "icims_search.html").read_text(), "careers-globex", "Globex")[0]
    p.description += " Summer 2027 internship."
    f = apply_filters(p)
    assert f.location_class == "commutable" and f.role_family == "it-support"


def test_icims_title_label_is_stripped():
    from jobassist.collectors.icims import parse_icims_list
    html = (
        '<div class="row"><a href="https://jobs-initech.icims.com/jobs/27219/x/job">'
        '<span class="sr-only field-label">Title</span>'
        "<span>Summer Internship | Knowledge Management and AI</span></a></div>"
        '<div class="row"><a href="https://jobs-initech.icims.com/jobs/27220/y/job">'
        "Title IT Intern</a></div>"
    )
    titles = sorted(p.title for p in parse_icims_list(html, "jobs-initech", "Initech"))
    assert titles == ["IT Intern", "Summer Internship | Knowledge Management and AI"]


def test_workday_term_rotates_twice_a_day():
    from datetime import UTC, datetime

    from jobassist.run import workday_term_for_run
    terms = {workday_term_for_run(datetime(2026, 12, 5, h, tzinfo=UTC)) for h in (1, 13)}
    terms |= {workday_term_for_run(datetime(2026, 12, 6, 1, tzinfo=UTC))}
    assert terms == {"intern", "co-op", "help desk"}


def test_jsearch_v2_response_shape():
    from jobassist.collectors.searches import parse_jsearch
    job = {"job_id": "x1", "job_title": "IT Intern", "employer_name": "Globex",
           "job_apply_link": "https://globex.example/apply/1", "job_city": "Springfield",
           "job_state": "ST", "job_is_remote": False}
    v1 = parse_jsearch({"status": "OK", "data": [job]})
    v2 = parse_jsearch({"status": "OK", "data": {"cursor": "abc", "jobs": [job]}})
    assert [p.title for p in v1] == [p.title for p in v2] == ["IT Intern"]
    assert parse_jsearch({"status": "OK", "data": {"cursor": None}}) == []
