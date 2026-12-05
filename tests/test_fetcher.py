import httpx

from jobassist.collectors.base import Fetcher


def make(handler):
    sleeps = []
    f = Fetcher(delay_seconds=0, sleep=sleeps.append)
    f.client = httpx.Client(transport=httpx.MockTransport(handler))
    return f, sleeps


def test_429_retries_once_then_skips_only_that_site_for_the_run():
    hits = []

    def handler(req):
        hits.append(str(req.url))
        if req.url.host.startswith("acme."):
            return httpx.Response(429, headers={"retry-after": "5"})
        return httpx.Response(200, text="ok")

    f, sleeps = make(handler)
    assert f.get("https://acme.wd5.myworkdayjobs.com/job/1") is None
    assert f.last_status == 429 and len(hits) == 2 and 5.0 in sleeps
    # the same site is skipped without a request...
    assert f.get("https://acme.wd5.myworkdayjobs.com/job/2") is None and len(hits) == 2
    # ...but another company's Workday site still works (limits are per tenant)
    r = f.get("https://globex.wd1.myworkdayjobs.com/job/3")
    assert r is not None and len(hits) == 3
    assert f.throttled_hosts == {"acme.wd5.myworkdayjobs.com"}


def test_429_then_success():
    codes = iter([429, 200])

    def handler(req):
        return httpx.Response(next(codes), text="ok")

    f, _ = make(handler)
    r = f.get("https://jobs.example.com/x")
    assert r is not None and r.text == "ok" and not f.throttled_hosts


def test_slow_hosts_spaced_out():
    f, sleeps = make(lambda req: httpx.Response(200, text="ok"))
    f.get("https://a.wd5.myworkdayjobs.com/1")
    f.get("https://a.wd5.myworkdayjobs.com/2")
    assert any(s > 5 for s in sleeps)  # same company's site: full gap
    sleeps.clear()
    f.get("https://b.wd5.myworkdayjobs.com/3")
    assert sleeps and max(sleeps) < 4  # another company: only the small domain gap


def test_rate_limited_enrichment_is_deferred_not_failed(tmp_path):
    from jobassist.db import Store
    from jobassist.enrich import Enricher
    from jobassist.models import Posting

    f, _ = make(lambda req: httpx.Response(429))
    store = Store(tmp_path / "t.db")
    p = Posting(source="simplify", company="Acme", title="IT Intern", location="Remote",
                url="https://acme.wd5.myworkdayjobs.com/job/IT-Intern_1",
                description="IT Intern at Acme. Listed on SimplifyJobs under 'x'. "
                            "Full description is on the application page.")
    store.add_posting_if_new(p)
    e = Enricher(store, f)
    assert e.enrich(p) is False
    assert e.stats.deferred == 1 and e.stats.failed == 0
    assert not store.enrich_recently_failed(p.key)


def test_202_bot_check_is_quiet():
    f, _ = make(lambda req: httpx.Response(202, text=""))
    assert f.get("https://careers.example.com/job/1") is None
    assert f.errors == [] and f.last_status == 202


def test_domain_breaker_skips_whole_slow_domain_after_three_429s():
    from jobassist.collectors import base

    base.reset_run_throttle()
    hits = []

    def handler(req):
        hits.append(req.url.host)
        return httpx.Response(429, headers={"retry-after": "0"})

    f, _ = make(handler)
    for t in ("a", "b", "c"):
        f.get(f"https://{t}.wd5.myworkdayjobs.com/x")
    assert "myworkdayjobs.com" in base.RUN_THROTTLED_DOMAINS
    n = len(hits)
    # a fresh Fetcher (enrichment uses its own) also skips the domain without a request
    g, _ = make(handler)
    assert g.get("https://d.wd1.myworkdayjobs.com/y") is None and len(hits) == n
    # other domains are unaffected
    ok, _ = make(lambda req: httpx.Response(200, text="ok"))
    assert ok.get("https://boards-api.greenhouse.io/v1/boards/x/jobs") is not None
    base.reset_run_throttle()


def test_success_resets_the_domain_streak():
    from jobassist.collectors import base

    base.reset_run_throttle()
    codes = iter([429, 429, 429, 429, 200, 429, 429, 429, 429])
    f, _ = make(lambda req: httpx.Response(next(codes)))
    f.get("https://a.wd5.myworkdayjobs.com/1")   # 429, 429 -> site a skipped, streak 1
    f.get("https://b.wd5.myworkdayjobs.com/1")   # 429, 429 -> streak 2
    f.get("https://c.wd5.myworkdayjobs.com/1")   # 200 -> streak 0
    assert "myworkdayjobs.com" not in base.RUN_THROTTLED_DOMAINS
    base.reset_run_throttle()


def test_enrichment_time_budget(tmp_path):
    from jobassist.db import Store
    from jobassist.enrich import Enricher

    f, _ = make(lambda req: httpx.Response(200, text="x" * 2000))
    e = Enricher(Store(tmp_path / "t.db"), f, time_budget_s=-1)  # already past the deadline
    from jobassist.models import Posting
    p = Posting(source="simplify", company="A", title="IT Intern", url="https://a.example/1",
                description="IT Intern at A. Listed on SimplifyJobs. Full description is on "
                            "the application page.")
    assert e.enrich(p) is False and e.stats.skipped_cap == 1
