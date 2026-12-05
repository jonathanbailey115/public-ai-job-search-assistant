from dataclasses import replace

import pytest
from conftest import FIXTURES, TODAY

from jobassist.collectors.simplify import _posting
from jobassist.db import Store
from jobassist.enrich import Enricher, ats_job_ref, merge_board_duplicates
from jobassist.filters import apply_filters
from jobassist.models import Posting

LONG = "Responsibilities include helping our team. " * 10  # > 200 characters


class FakeFetcher:
    """Answers from a dict of url -> JSON/text; records requests like the real Fetcher."""

    def __init__(self, responses: dict):
        self.responses = responses
        self.requests: list[str] = []
        self.errors: list[str] = []
        self.last_status = None

    def get_json(self, url, params=None):
        self.requests.append(url)
        value = self.responses.get(url)
        self.last_status = 200 if value is not None else 404
        return value

    def get_text(self, url):
        return self.get_json(url)

    def close(self):
        pass


def simplify(title="IT Support Intern", url="https://job-boards.greenhouse.io/acme/jobs/123",
             location="Springfield, ST"):
    return _posting("Acme", title, location, url, "Summer 2027",
                    "Software Engineering Internship Roles", 3, "")


@pytest.mark.parametrize("url,ref", [
    ("https://job-boards.greenhouse.io/acme/jobs/4530529009?utm_source=Simplify",
     ("greenhouse", "acme", "4530529009")),
    ("https://boards.greenhouse.io/acme/jobs/77", ("greenhouse", "acme", "77")),
    ("https://jobs.lever.co/spotify/e7f1ad5a-0cde-4c1b-ba0b-b8fcbde00304/apply",
     ("lever", "spotify", "e7f1ad5a-0cde-4c1b-ba0b-b8fcbde00304")),
    ("https://jobs.ashbyhq.com/openai/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/application",
     ("ashby", "openai", "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b")),
    ("https://jobs.jobvite.com/mckinstry/job/oVobBfwP", None),
])
def test_ats_job_ref(url, ref):
    assert ats_job_ref(url) == ref


def test_board_copy_replaces_simplify_row():
    board = Posting(source="greenhouse", board="acme", external_id="123", company="Acme",
                    title="IT Support Intern", url="https://boards.greenhouse.io/acme/jobs/123",
                    description="Full text")
    out, merged = merge_board_duplicates([board, simplify()])
    assert merged == 1 and out == [board]
    assert board.employment_type == "Internship (Summer 2027)"  # term kept from Simplify


def test_enrich_greenhouse_and_cache():
    store = Store(None)
    p = simplify()
    store.add_posting_if_new(p)
    api = "https://boards-api.greenhouse.io/v1/boards/acme/jobs/123"
    fetcher = FakeFetcher({api: {"content": f"&lt;p&gt;{LONG} Pay: $14/hr&lt;/p&gt;",
                                 "location": {"name": "Springfield, ST"}}})
    e = Enricher(store, fetcher)
    assert e.enrich(p) and "Pay: $14/hr" in p.description
    assert e.stats.fetched == 1
    # the enriched text re-runs the filters: $14/hr is under his $15 floor
    assert not apply_filters(p, today=TODAY).keep

    again = simplify()
    e2 = Enricher(store, FakeFetcher({}))
    assert e2.enrich(again) and e2.stats.from_cache == 1 and e2.fetcher.requests == []


def test_enrich_lever_ashby_and_page():
    store = Store(None)
    lever = simplify(url="https://jobs.lever.co/acme/e7f1ad5a-0cde-4c1b-ba0b-b8fcbde00304")
    ashby = simplify(url="https://jobs.ashbyhq.com/acme/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b")
    page = simplify(url="https://jobs.jobvite.com/acme/job/xyz")
    for p in (lever, ashby, page):
        store.add_posting_if_new(p)
    fetcher = FakeFetcher({
        "https://api.lever.co/v0/postings/acme/e7f1ad5a-0cde-4c1b-ba0b-b8fcbde00304":
            {"descriptionPlain": LONG, "workplaceType": "hybrid",
             "categories": {"location": "Capital City, ST"}},
        "https://api.ashbyhq.com/posting-api/job-board/acme":
            {"jobs": [{"id": "0F1E2D3C-4B5A-6978-8A9B-0C1D2E3F4A5B", "descriptionPlain": LONG,
                       "compensation": {"compensationTierSummary": "$20 - $24 per hour"}}]},
        "https://jobs.jobvite.com/acme/job/xyz": f"<html><body><p>{LONG}</p></body></html>",
    })
    e = Enricher(store, fetcher)
    assert all(e.enrich(p) for p in (lever, ashby, page))
    assert "Workplace type: hybrid" in lever.description
    assert "$20 - $24 per hour" in ashby.description
    assert apply_filters(ashby, today=TODAY).pay_max_hourly == 24.0
    assert e.stats.fetched == 3


def test_enrich_failure_is_not_retried_for_a_week_and_cap_applies():
    store = Store(None)
    a, b = simplify(url="https://x.example/a"), simplify(url="https://x.example/b")
    for p in (a, b):
        store.add_posting_if_new(p)
    e = Enricher(store, FakeFetcher({}), max_fetches=1)
    assert not e.enrich(a) and e.stats.failed == 1
    assert not e.enrich(b) and e.stats.skipped_cap == 1
    e2 = Enricher(store, FakeFetcher({}))
    assert not e2.enrich(a) and e2.fetcher.requests == []  # failed recently: skipped
    assert not e2.enrich(b) and e2.fetcher.requests == ["https://x.example/b"]


def test_pipeline_enriches_thin_candidates(tmp_path):
    from conftest import ROOT

    from jobassist.config import load_settings
    from jobassist.run import run_pipeline

    s = replace(load_settings(None), profile_path=ROOT / "data" / "profile.example.yaml",
                boards_path=ROOT / "data" / "boards.yaml", output_dir=tmp_path / "o",
                db_path=tmp_path / "db.sqlite", max_posting_age_days=100000,
                anthropic_api_key=None)
    fetcher = FakeFetcher({})
    summary = run_pipeline(s, dry_run=True, fixtures=FIXTURES, use_ai=False,
                           use_rendercv=False, enrich_fetcher=fetcher)
    # only SimplifyJobs rows that passed the hard filters are fetched
    assert fetcher.requests and all("greenhouse.io/v1/boards/examplehealth" not in u
                                    for u in fetcher.requests)
    # an ATS posting whose API call fails falls back to its page: at most two requests each
    assert 0 < summary.enrich.failed <= len(fetcher.requests) <= 2 * summary.enrich.failed
    assert not (tmp_path / "db.sqlite").exists()  # dry run without Claude touches no DB
