"""Ask about this job: the ask service (ask.py) and its dashboard/device API."""

import sys
from pathlib import Path

import pytest
from fakes import FakeClient

from jobassist import ask as ask_mod
from jobassist.applykit import norm_question
from jobassist.ask import AskError, ask_question
from jobassist.llm import Budget, Claude
from jobassist.profile import load_profile

FACT = "proj.jobassist.b1"
COVER = ("I am excited to apply for this internship because I like fixing real problems. "
         "At home I run a Linux server for friends.")


def fake_claude(handler, budget: Budget | None = None):
    client = FakeClient(handler)
    return Claude("test", budget or Budget(run_cap=1.0), client=client), client


def answer(text, sources=(FACT,), **extra):
    def handler(tool, kwargs):
        return {"answer": text, "sources": list(sources), **extra}
    return handler


@pytest.fixture
def ctx(seeded):  # noqa: F811
    st, store, summary = seeded
    key = summary.matches[0].key
    store.update_application(key, cover_letter_text=COVER)
    store.remember_answer(norm_question("Why do you like Linux?"), "Why do you like Linux?",
                          "I enjoy running my own server.")
    return st, store, load_profile(st.profile_path), key


def test_context_includes_posting_resume_cover_and_library(ctx):
    st, store, profile, key = ctx
    claude, client = fake_claude(answer("I set up a job-search assistant for myself."))
    r = ask_question(store, st, profile, key, "Why this role?", claude=claude)
    kw = client.messages.calls[0]
    user = kw["messages"][0]["content"]
    posting = store.get_posting(key)
    assert posting["title"] in user
    assert "I am excited to apply for this internship" in user
    assert "I enjoy running my own server." in user
    import yaml
    data = yaml.safe_load(Path(store.get_application(key)["resume_yaml"]).read_text())
    bullets = [h for sec in data["cv"]["sections"].values() for e in sec
               if isinstance(e, dict) for h in e.get("highlights") or []]
    assert any(b in user for b in bullets if len(b) > 40)
    assert r["answer"] == "I set up a job-search assistant for myself."
    assert r["reused"] is False and r["status"] == "draft" and r["id"]
    assert store.get_ask(r["id"])["question"] == "Why this role?"
    assert set(r) >= {"id", "posting_key", "question", "char_limit", "answer", "sources",
                      "flags", "chars", "reused", "cannot_answer", "status", "created"}


def test_char_limit_retry_then_flag(ctx):
    st, store, profile, key = ctx
    claude, client = fake_claude(answer("I like servers. " * 75))  # 1,200 chars
    r = ask_question(store, st, profile, key, "Tell us about you.", char_limit=1000,
                     claude=claude)
    assert len(client.messages.calls) == 2
    assert "1000" in client.messages.calls[1]["messages"][0]["content"]
    assert "over the 1000-character limit" in r["flags"]
    assert r["answer"] and r["chars"] == len(r["answer"])


def test_char_limit_met_on_retry_no_flag(ctx):
    st, store, profile, key = ctx
    replies = iter(["I like servers. " * 75, "I like servers."])
    claude, client = fake_claude(lambda t, k: {"answer": next(replies), "sources": [FACT]})
    r = ask_question(store, st, profile, key, "Tell us about you.", char_limit=100,
                     claude=claude)
    assert r["answer"] == "I like servers." and not any("limit" in f for f in r["flags"])


def test_invented_claim_flagged(ctx):
    st, store, profile, key = ctx
    claude, _ = fake_claude(answer("I led a team of 40 engineers on my server project."))
    r = ask_question(store, st, profile, key, "Leadership?", claude=claude)
    assert r["flags"]


def test_library_reuse_no_claude_call(ctx):
    st, store, profile, key = ctx
    claude, client = fake_claude(answer("new"))
    r = ask_question(store, st, profile, key, "why do you like LINUX", claude=claude)
    assert r["reused"] is True and r["answer"] == "I enjoy running my own server."
    assert len(client.messages.calls) == 0
    # too long for the limit, or fresh=True: Claude writes a new one
    r = ask_question(store, st, profile, key, "Why do you like Linux?", claude=claude,
                     fresh=True)
    assert r["reused"] is False and len(client.messages.calls) == 1


def test_empty_answer_returns_reason(ctx):
    st, store, profile, key = ctx
    claude, _ = fake_claude(answer("", sources=(), cannot_answer="No facts about Rust"))
    r = ask_question(store, st, profile, key, "Rust experience?", claude=claude)
    assert r["answer"] == "" and r["cannot_answer"] == "No facts about Rust"
    assert r["flags"] == []


def test_budget_exceeded_429(ctx):
    st, store, profile, key = ctx
    claude, client = fake_claude(answer("x"), Budget(run_cap=1.0, month_spent=15.0,
                                                    month_cap=15.0))
    with pytest.raises(AskError) as e:
        ask_question(store, st, profile, key, "Why us?", claude=claude)
    assert e.value.status == 429 and "Monthly Claude budget reached" in str(e.value)
    assert store.asks_for(key) == [] and len(client.messages.calls) == 0


def test_bad_input(ctx):
    st, store, profile, key = ctx
    claude, _ = fake_claude(answer("x"))
    for q, lim in (("", None), ("x" * 2001, None), ("ok?", 10), ("ok?", 20000)):
        with pytest.raises(AskError) as e:
            ask_question(store, st, profile, key, q, char_limit=lim, claude=claude)
        assert e.value.status == 400
    with pytest.raises(AskError) as e:
        ask_question(store, st, profile, "nope", "Why?", claude=claude)
    assert e.value.status == 404


def test_no_api_key_503(ctx):
    st, store, profile, key = ctx
    with pytest.raises(AskError) as e:
        ask_question(store, st, profile, key, "A brand new question?")
    assert e.value.status == 503


# ------------------------------------------------------------------ API
from fastapi.testclient import TestClient  # noqa: E402
from test_dashboard import login, seeded, settings  # noqa: E402,F401

from jobassist.web.app import create_app  # noqa: E402


@pytest.fixture
def api(seeded, monkeypatch):  # noqa: F811
    s, store, summary = seeded
    calls = []

    def make(store_, settings_):
        claude, client = fake_claude(answer("I built a job-search assistant."))
        calls.append(client)
        return claude

    monkeypatch.setattr(ask_mod, "make_claude", make)
    app = create_app(s, static_dir=Path("/nonexistent"),
                     task_command=[sys.executable, "-c", "pass"])
    with TestClient(app) as c:
        csrf = login(c)
        yield c, csrf, store, summary.matches[0].key, calls


def test_ask_api_flow(api):
    c, csrf, store, key, calls = api
    h = {"X-CSRF-Token": csrf}
    r = c.post(f"/api/jobs/{key}/ask", headers=h,
               json={"question": "Why do you want this job?", "char_limit": 500})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["answer"] == "I built a job-search assistant." and a["char_limit"] == 500
    items = c.get(f"/api/jobs/{key}/asks").json()["items"]
    assert [i["id"] for i in items] == [a["id"]]
    r = c.post(f"/api/asks/{a['id']}", headers=h, json={"answer": "My own words."})
    assert r.json()["answer"] == "My own words." and r.json()["status"] == "draft"
    assert r.json()["flags"] == []
    r = c.post(f"/api/asks/{a['id']}", headers=h, json={"approve": True})
    assert r.json()["status"] == "approved"
    assert store.library()[norm_question("Why do you want this job?")] == "My own words."
    # asked again: reused from the library without Claude
    n = len(calls)
    r = c.post(f"/api/jobs/{key}/ask", headers=h, json={"question": "why do you want this job"})
    assert r.json()["reused"] is True and len(calls) == n
    r = c.post(f"/api/jobs/{key}/ask", headers=h,
               json={"question": "why do you want this job", "fresh": True})
    assert r.json()["reused"] is False
    # the kit is untouched
    assert store.get_kit(key) is None or all(
        f.get("value") != "My own words." for f in store.get_kit(key)["fields"])
    # bad input, CSRF, approve empty
    assert c.post(f"/api/jobs/{key}/ask", headers=h, json={"question": ""}).status_code == 400
    assert c.post(f"/api/jobs/{key}/ask", json={"question": "x?"}).status_code == 403
    assert c.post("/api/asks/99999", headers=h, json={"approve": True}).status_code == 404


def test_approve_empty_answer_refused(api):
    c, csrf, store, key, calls = api
    aid = store.add_ask(posting_key=key, question="Rust?", answer="", status="draft")
    r = c.post(f"/api/asks/{aid}", headers={"X-CSRF-Token": csrf}, json={"approve": True})
    assert r.status_code == 400


def test_device_ask_requires_token(api):
    c, csrf, store, key, calls = api
    assert c.post("/api/device/ask", json={"key": key, "question": "Why?"}).status_code == 401
    assert c.post("/api/device/ask", json={"key": key, "question": "Why?"},
                  headers={"Authorization": "Bearer nope"}).status_code == 401
    token = c.post("/api/devices", headers={"X-CSRF-Token": csrf},
                   json={"name": "Opera"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r = c.post("/api/device/ask", headers=h, json={"key": key, "question": "Why?"})
    assert r.status_code == 200, r.text
    aid = r.json()["id"]
    r = c.post(f"/api/device/asks/{aid}", headers=h, json={"approve": True})
    assert r.json()["status"] == "approved"
    assert c.post("/api/device/ask", headers=h,
                  json={"key": "nope", "question": "Why?"}).status_code == 404
    # a device token can't use the session routes (fresh client: no session cookie)
    with TestClient(c.app) as bare:
        assert bare.get(f"/api/jobs/{key}/asks", headers=h).status_code == 401


def test_rate_limit_21st_ask_429(api):
    c, csrf, store, key, calls = api
    h = {"X-CSRF-Token": csrf}
    for i in range(20):
        r = c.post(f"/api/jobs/{key}/ask", headers=h, json={"question": f"Question {i}?"})
        assert r.status_code == 200, r.text
    r = c.post(f"/api/jobs/{key}/ask", headers=h, json={"question": "One more?"})
    assert r.status_code == 429


# ------------------------------------------------------------------ browser helper: job matching
from datetime import datetime, timedelta  # noqa: E402

from sqlalchemy import select, update  # noqa: E402

from jobassist.ask import match_jobs, recent_jobs  # noqa: E402
from jobassist.db import applications, postings  # noqa: E402

GH_URL = "https://boards.greenhouse.io/acmesoft/jobs/4012345"
LEVER_UUID = "a1b2c3d4-0000-1111-2222-333344445555"


def _set_url(store, key, url):
    with store.engine.begin() as c:
        c.execute(update(postings).where(postings.c.key == key).values(url=url))


def _set_updated(store, key, minutes_ago):
    with store.engine.begin() as c:
        c.execute(update(applications).where(applications.c.posting_key == key)
                  .values(updated=datetime(2026, 12, 10, 12) - timedelta(minutes=minutes_ago)))


def test_match_jobs_by_posting_and_form_url(seeded):  # noqa: F811
    st, store, summary = seeded
    k1, k2, k3 = [m.key for m in summary.matches[:3]]
    _set_url(store, k1, GH_URL)
    _set_url(store, k2, "https://boards.greenhouse.io/acmesoft/jobs/4099999")
    _set_url(store, k3, "https://acme-careers.example.com/openings")  # posting page elsewhere
    store.save_kit(k3, {"ats": "lever", "form_url": f"https://jobs.lever.co/acme/{LEVER_UUID}"
                        "/apply", "fields": []}, "ready", None)
    _set_updated(store, k1, 30)
    _set_updated(store, k2, 5)

    # Greenhouse job id in the page URL matches first; the same board (other job) after
    got = match_jobs(store, GH_URL + "?gh_src=abc#app")
    assert [g["key"] for g in got] == [k1, k2]
    assert set(got[0]) >= {"key", "company", "title", "status"}
    assert got[0]["status"] == "prepared"
    # gh_jid form on the company's own site still finds the job
    assert match_jobs(store, "https://acmesoft.example.org/careers?gh_jid=4012345")[0]["key"] \
        == k1
    # the kit's form URL (Lever uuid) matches
    assert match_jobs(store, f"https://jobs.lever.co/acme/{LEVER_UUID}/apply")[0]["key"] == k3
    # same host, no id: ranked by last update (k2 newer than k1)
    assert [g["key"] for g in match_jobs(store, "https://boards.greenhouse.io/acmesoft")] \
        == [k2, k1]
    # unrelated host
    assert match_jobs(store, "https://www.example.net/jobs/4012345x") == []
    assert match_jobs(store, "") == [] and match_jobs(store, "not a url") == []
    # skipped jobs are left out; limit applies
    store.set_status(k2, "skipped", "not for me")
    assert [g["key"] for g in match_jobs(store, GH_URL)] == [k1]
    assert len(match_jobs(store, "https://boards.greenhouse.io/acmesoft", limit=1)) == 1


def test_match_jobs_ats_ids():
    from jobassist.ask import job_ids
    assert "R123456" in job_ids(
        "https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Springfield-IL/IT-Intern_R123456")
    assert "1234" in job_ids("https://careers-acme.icims.com/jobs/1234/it-intern/job")
    assert "98765" in job_ids(
        "https://recruiting.paylocity.com/Recruiting/Jobs/Details/98765")
    assert LEVER_UUID in job_ids(f"https://jobs.ashbyhq.com/acme/{LEVER_UUID}/application")
    assert "4012345" in job_ids("https://x.example.com/careers?gh_jid=4012345")


def test_recent_jobs_statuses(seeded):  # noqa: F811
    st, store, summary = seeded
    keys = [m.key for m in summary.matches[:3]]
    with store.engine.begin() as conn:
        extra = [r.key for r in conn.execute(
            select(postings.c.key).where(postings.c.key.notin_(keys)).limit(20)).all()]
    assert len(extra) >= 16
    statuses = ["applied", "interviewing", "rejected"]
    for k, s in zip(keys, statuses, strict=True):
        store.set_status(k, s)
    for i, k in enumerate(extra):
        store.set_status(k, "assessment" if i < 16 else "skipped")
    for i, k in enumerate(keys + extra):
        _set_updated(store, k, i)  # keys[0] newest
    got = recent_jobs(store)
    assert len(got) == 15
    assert [g["key"] for g in got[:2]] == keys[:2]  # applied, interviewing; rejected left out
    assert all(g["status"] in ("prepared", "applied", "assessment", "interviewing")
               for g in got)
    assert set(got[0]) >= {"key", "company", "title", "status"}


def test_device_jobs_endpoints(api):
    c, csrf, store, key, calls = api
    _set_url(store, key, GH_URL)
    assert c.get("/api/device/jobs", params={"url": GH_URL}).status_code == 401
    assert c.get("/api/device/recent-jobs").status_code == 401
    assert c.get("/api/device/recent-jobs",
                 headers={"Authorization": "Bearer nope"}).status_code == 401
    token = c.post("/api/devices", headers={"X-CSRF-Token": csrf},
                   json={"name": "Opera"}).json()["token"]
    h = {"Authorization": f"Bearer {token}"}
    r = c.get("/api/device/jobs", params={"url": GH_URL}, headers=h)
    assert r.status_code == 200 and r.json()["items"][0]["key"] == key
    assert c.get("/api/device/version").status_code == 401
    from jobassist.ask import EXTENSION_VERSION
    assert c.get("/api/device/version", headers=h).json() == {"extension": EXTENSION_VERSION}
    r = c.get("/api/device/recent-jobs", headers=h)
    assert r.status_code == 200 and key in [i["key"] for i in r.json()["items"]]
    assert c.get("/api/device/jobs", headers=h).json()["items"] == []


def test_extension_version_matches_manifest():
    import json as _json

    from conftest import ROOT

    from jobassist.ask import EXTENSION_VERSION

    manifest = _json.loads((ROOT / "tools" / "browser_helper" / "manifest.json").read_text())
    assert manifest["version"] == EXTENSION_VERSION


def test_how_did_you_hear_answers_from_the_posting_source(ctx):
    st, store, profile, key = ctx
    claude, client = fake_claude(answer("should not be used"))
    r = ask_question(store, st, profile, key, "How did you hear about this job?", claude=claude)
    assert len(client.messages.calls) == 0
    assert r["answer"] and r["cannot_answer"] in (None, "") and r["status"] == "draft"
