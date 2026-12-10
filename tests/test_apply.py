"""Apply kit (Phase 4): ATS detection, form parsing, field mapping, drafts, API, safety."""

import json
import re
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import FIXTURES, ROOT
from fakes import FakeClient

from jobassist.applykit import (
    RawQuestion,
    build_fields,
    build_kit,
    classify,
    detect_ats,
    form_url,
    kit_status,
    match_option,
    modes_for,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
)
from jobassist.db import now
from jobassist.llm import Budget, Claude
from jobassist.models import Posting

FORMS = FIXTURES / "forms"


def gh_questions():
    return parse_greenhouse(json.loads((FORMS / "greenhouse_questions.json").read_text()))


def posting(**kw):
    base = dict(source="greenhouse", board="exampleco", external_id="5456619008",
                company="Example Co", title="IT Support Intern",
                url="https://job-boards.greenhouse.io/exampleco/jobs/5456619008",
                description="Summer 2027 IT support internship. Help desk, Linux, networking.")
    base.update(kw)
    return Posting(**base)


def by_label(fields, text):
    return next(f for f in fields if text.lower() in f["label"].lower())


# ----------------------------------------------------------------- detection
@pytest.mark.parametrize("url,ats,board,job", [
    ("https://job-boards.greenhouse.io/anthropic/jobs/5456619008", "greenhouse", "anthropic",
     "5456619008"),
    ("https://boards.greenhouse.io/acme/jobs/123456", "greenhouse", "acme", "123456"),
    ("https://boards.greenhouse.io/embed/job_app?for=acme&token=777", "greenhouse", "acme",
     "777"),
    ("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply", "lever",
     "palantir", "6ed76ce8-4156-4b60-b120-403538bd66cd"),
    ("https://jobs.ashbyhq.com/ramp/34413f8d-26bf-4bbc-8ade-eb309a0e2245", "ashby", "ramp",
     "34413f8d-26bf-4bbc-8ade-eb309a0e2245"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/x_R1", "workday", "", ""),
    ("https://careers-acme.icims.com/jobs/123/intern/job", "icims", "", ""),
    ("https://www.linkedin.com/jobs/view/123", "linkedin", "", ""),
    ("https://app.joinhandshake.com/jobs/123", "handshake", "", ""),
    ("https://example.com/careers/1", "other", "", ""),
])
def test_detect_ats(url, ats, board, job):
    ref = detect_ats(url)
    assert (ref.ats, ref.board, ref.job_id) == (ats, board, job)


def test_greenhouse_company_site_url_uses_board_and_id():
    ref = detect_ats("https://www.acme.com/careers?gh_jid=4242", "greenhouse", "acme", "4242")
    assert (ref.ats, ref.board, ref.job_id) == ("greenhouse", "acme", "4242")
    assert form_url(ref, "x") == "https://job-boards.greenhouse.io/acme/jobs/4242"


# ----------------------------------------------------------------- parsing
def test_parse_greenhouse_real_shape():
    qs = gh_questions()
    resume = next(q for q in qs if q.label == "Resume/CV")
    assert resume.type == "file" and resume.name == "resume"
    select = next(q for q in qs if "relocation" in q.label)
    assert select.type == "select" and select.options == ["Yes", "No"]
    assert sum(q.eeo for q in qs) == 3


def test_parse_lever_cards_and_captcha():
    from jobassist.applykit import page_has_captcha

    page = (FORMS / "lever_apply.html").read_text()
    qs = parse_lever(page)
    labels = [q.label for q in qs]
    assert "Full name" in labels and "Current company" in labels
    auth = next(q for q in qs if "legally authorized" in q.label)
    assert auth.name == "cards[card-auth][field0]" and auth.options == ["Yes", "No"]
    assert page_has_captcha(page)


def test_parse_ashby():
    qs = parse_ashby(json.loads((FORMS / "ashby_form.json").read_text()))
    assert qs[0].name == "_systemfield_name" and qs[0].required
    assert next(q for q in qs if q.label == "Resume").type == "file"
    assert next(q for q in qs if q.label.startswith("Do you have")).type == "boolean"


# ----------------------------------------------------------------- mapping
def test_field_mapping_greenhouse(profile):
    fields = build_fields(gh_questions(), posting(), profile, has_resume=True,
                          has_cover_letter=False)
    assert by_label(fields, "First Name")["value"] == "Alex"
    assert by_label(fields, "Email")["value"] == profile.contact["email"]
    assert by_label(fields, "Resume/CV")["value"] == "resume"
    assert by_label(fields, "Do you require visa")["value"] == "No"
    assert by_label(fields, "legally authorized")["value"] == "Yes"
    assert by_label(fields, "earliest")["value"] == "June 1, 2027"
    # relocation is conditional on housing: proposed, but the user must approve
    reloc = by_label(fields, "relocation")
    assert reloc["value"] == "Yes" and reloc["status"] == "needs_review"
    # free-text question -> Claude draft needed
    assert by_label(fields, "Why Example Co")["kind"] == "custom"


def test_only_he_answers_legal_consent_and_history(profile):
    fields = build_fields(gh_questions(), posting(), profile, has_resume=True,
                          has_cover_letter=False)
    for text in ("Arbitrate", "interviewed at", "AI Policy", "in-person"):
        f = by_label(fields, text)
        assert f["kind"] == "manual" and f["value"] is None and f["status"] == "needs_you"


def test_eeo_always_declines(profile):
    fields = build_fields(gh_questions(), posting(), profile, has_resume=True,
                          has_cover_letter=False)
    eeo = [f for f in fields if f["kind"] == "eeo"]
    assert len(eeo) == 3
    assert all(re.search(r"decline|don't wish", f["value"], re.I) for f in eeo)


def test_knockout_missing_blocks_the_kit(profile):
    import copy

    from jobassist.profile import Profile

    raw = copy.deepcopy(profile.raw)
    raw["standard_answers"].pop("requires_sponsorship")
    prof = Profile(raw)
    fields = build_fields(gh_questions(), posting(), prof, has_resume=True,
                          has_cover_letter=False)
    assert kit_status(fields) == "blocked"


def test_no_matching_option_needs_him(profile):
    q = RawQuestion(label="Are you legally authorized to work in the US?", type="select",
                    required=True, options=["Citizen", "Permanent resident", "Visa"])
    f = build_fields([q], posting(), profile, has_resume=True, has_cover_letter=False)[0]
    assert f["value"] is None and f["status"] == "needs_you"


def test_match_option():
    assert match_option("Yes", ["Yes", "No"]) == "Yes"
    assert match_option("No", ["Yes, I will", "No, I will not"]) == "No, I will not"
    assert match_option("decline", ["Male", "Decline To Self Identify"]) == \
        "Decline To Self Identify"
    assert match_option("Company website", ["LinkedIn", "Company Website"]) == \
        "Company Website"
    assert match_option("Handshake", ["Agency", "Handshake"]) == "Handshake"
    assert match_option("Yes", ["Maybe"]) is None


def test_library_answers_are_proposed_not_auto_approved(profile):
    from jobassist.applykit import norm_question

    q = RawQuestion(label="Why Example Co?", type="textarea", required=True)
    lib = {norm_question("Why Example Co?"): "Because I like the help desk work."}
    f = build_fields([q], posting(), profile, has_resume=True, has_cover_letter=False,
                     library=lib)[0]
    assert f["value"] and f["status"] == "needs_review"


def test_classify_examples():
    assert classify(RawQuestion("Have you ever worked for us before?", "select")) == "manual"
    assert classify(RawQuestion("What is your GPA?", "text")) == "gpa"
    assert classify(RawQuestion("Tell us about a project you are proud of", "textarea")) == \
        "custom"
    assert classify(RawQuestion("Gender", "select", eeo=False)) == "eeo"
    assert classify(RawQuestion("Cover Letter", "file")) == "cover_letter"


# ----------------------------------------------------------------- Claude drafts
class GhFetcher:
    last_status = 200

    def get_json(self, url, params=None, headers=None):
        assert "boards-api.greenhouse.io/v1/boards/exampleco/jobs/5456619008" in url
        assert params == {"questions": "true"}
        return json.loads((FORMS / "greenhouse_questions.json").read_text())


def test_drafts_are_fact_checked(profile):
    fact = next(f for f in profile.facts.values() if f.usable and f.entry_id.startswith(
        "proj."))

    def handler(tool, kwargs):
        assert tool == "draft_answers"
        user = kwargs["messages"][0]["content"]
        fid = re.search(r"id: (question_19018743008)", user).group(1)
        return {"answers": [{"id": fid, "answer": f"I enjoyed this. {fact.text} I also led "
                                                  "a team of 40 engineers.",
                             "sources": [fact.id]}]}

    claude = Claude("k", Budget(run_cap=1.0), client=FakeClient(handler))
    kit = build_kit(posting(), profile, fetcher=GhFetcher(), has_resume=True,
                    has_cover_letter=False, claude=claude, model="claude-sonnet-5-5")
    assert kit.form_read and kit.ats == "greenhouse"
    why = by_label(kit.fields, "Why Example Co")
    assert why["value"] and why["status"] == "needs_review"
    assert any("40" in x or "led" in x for x in why["flags"])  # invented claims are flagged


def test_unreadable_form_falls_back_to_standard_fields(profile):
    class Down:
        last_status = 404

        def get_json(self, *a, **k):
            return None

    kit = build_kit(posting(), profile, fetcher=Down(), has_resume=True,
                    has_cover_letter=False)
    assert not kit.form_read and "closed" in (kit.form_error or "")
    assert any("usual fields" in w for w in kit.warnings)
    assert by_label(kit.fields, "First Name")["value"] == "Alex"


def test_modes():
    assert modes_for("greenhouse", autosubmit_enabled=True, captcha=None) == [
        "autosubmit", "fill", "kit"]
    assert modes_for("greenhouse", autosubmit_enabled=True, captcha=True) == ["fill", "kit"]
    assert modes_for("greenhouse", autosubmit_enabled=False, captcha=None) == ["fill", "kit"]
    assert modes_for("linkedin", autosubmit_enabled=True, captcha=None) == ["kit"]
    assert modes_for("handshake", autosubmit_enabled=True, captcha=None) == ["kit"]
    assert modes_for("workday", autosubmit_enabled=True, captcha=None) == ["kit"]


# ----------------------------------------------------------------- the filler never submits
def test_local_filler_has_no_submit_path():
    """No call in the local filler targets a submit/apply control, presses Enter, or calls
    form.submit(); clicks only open a combobox or pick an option in its list."""
    import ast

    src = ROOT / "tools" / "fill_local" / "jobassist_fill"
    risky = re.compile(r"submit|apply|enter|requestsubmit", re.I)
    for path in src.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            attr = node.func.attr
            args = [a.value for a in node.args if isinstance(a, ast.Constant)
                    and isinstance(a.value, str)]
            if attr in ("click", "press", "dispatch_event", "tap", "locator", "get_by_role",
                        "get_by_text", "evaluate", "keyboard"):
                for a in args:
                    if attr == "evaluate" and a.startswith("labels =>"):
                        continue
                    assert not risky.search(a), f"{path.name}: {attr}({a!r})"
            assert attr not in ("press", "submit", "request_submit"), \
                f"{path.name} calls .{attr}()"
            if attr == "click":
                owner = ast.unparse(node.func.value)
                assert owner in ("option.first", "box"), f"{path.name}: {owner}.click()"


# ----------------------------------------------------------------- dashboard API
pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402
from test_dashboard import login, seeded, settings  # noqa: E402,F401

from jobassist.web.app import create_app  # noqa: E402


@pytest.fixture
def api(seeded):  # noqa: F811
    s, store, summary = seeded
    app = create_app(s, static_dir=Path("/nonexistent"),
                     task_command=[sys.executable, "-c", "import time; time.sleep(0.2)"])
    with TestClient(app) as c:
        csrf = login(c)
        yield c, csrf, store, summary, s


def first_key(summary):
    return summary.matches[0].key


def test_run_builds_kits_for_new_resumes(api):
    c, csrf, store, summary, s = api
    assert summary.kits == summary.prepared
    v = c.get(f"/api/apply/{first_key(summary)}").json()
    assert v["kit"] and v["kit"]["fields"] and v["modes"][-1] == "kit"
    assert v["files"]["resume"] is True


def test_edit_and_approve_field_remembers_answer(api):
    c, csrf, store, summary, s = api
    key = first_key(summary)
    kit = store.get_kit(key)
    kit["fields"].append({"id": "q-why", "position": 99, "label": "Why do you want this?",
                          "description": "", "type": "textarea", "required": True,
                          "options": [], "name": "", "section": "", "kind": "custom",
                          "key": "custom", "value": None, "status": "needs_review",
                          "note": "", "sources": [], "flags": []})
    store.save_kit(key, kit, kit_status(kit["fields"]), None)
    h = {"X-CSRF-Token": csrf}
    r = c.post(f"/api/apply/{key}/field", json={"id": "q-why", "approve": True}, headers=h)
    assert r.status_code == 400  # empty required answer can't be approved
    r = c.post(f"/api/apply/{key}/field", json={"id": "q-why", "value": "My own words.",
                                                "approve": True}, headers=h)
    assert r.status_code == 200
    f = next(x for x in r.json()["kit"]["fields"] if x["id"] == "q-why")
    assert f["status"] == "approved" and f["value"] == "My own words."
    assert "My own words." in store.library().values()
    # options are enforced
    sel = next((x for x in r.json()["kit"]["fields"] if x["options"]), None)
    if sel:
        bad = c.post(f"/api/apply/{key}/field", json={"id": sel["id"], "value": "Banana"},
                     headers=h)
        assert bad.status_code == 400


def test_mark_submitted(api):
    c, csrf, store, summary, s = api
    key = first_key(summary)
    r = c.post(f"/api/apply/{key}/submitted", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and store.get_application(key)["status"] == "applied"


def test_device_tokens(api):
    c, csrf, store, summary, s = api
    key = first_key(summary)
    h = {"X-CSRF-Token": csrf}
    tok = c.post("/api/devices", json={"name": "Desktop"}, headers=h).json()["token"]
    assert tok.startswith("jaf_")
    assert tok not in json.dumps(c.get("/api/devices").json())  # never shown again
    anon = TestClient(c.app)
    assert anon.get("/api/device/kits").status_code == 401
    dh = {"Authorization": f"Bearer {tok}"}
    items = anon.get("/api/device/kits", headers=dh).json()["items"]
    assert any(i["key"] == key for i in items)
    kit = anon.get(f"/api/device/kit/{key}", headers=dh).json()
    assert kit["files"]["resume"] and kit["form_url"]
    pdf = anon.get(kit["files"]["resume"], headers=dh)
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
    # the dashboard session API is still closed to a device token
    assert anon.get("/api/today", headers=dh).status_code == 401
    r = anon.post(f"/api/device/attempt/{key}", headers=dh,
                  json={"filled": ["Email"], "unfilled": [], "captcha": True})
    assert r.status_code == 200 and store.get_kit(key)["captcha"] is True
    anon.post(f"/api/device/attempt/{key}", headers=dh, json={"submitted": True})
    assert store.get_application(key)["status"] == "applied"
    dev_id = c.get("/api/devices").json()["items"][0]["id"]
    c.delete(f"/api/devices/{dev_id}", headers=h)
    assert anon.get("/api/device/kits", headers=dh).status_code == 401


# ----------------------------------------------------------------- auto-submit rules
def test_autosubmit_refusals(seeded):  # noqa: F811
    from jobassist.autosubmit import Refused, check_live_allowed, preflight

    s, store, summary = seeded
    key = summary.matches[0].key
    with pytest.raises(Refused, match="off"):
        preflight(store, s, key)
    on = replace(s, apply_autosubmit=True)
    kit = store.get_kit(key)
    kit["ats"] = "linkedin"
    store.save_kit(key, kit, "ready", None)
    with pytest.raises(Refused, match="Greenhouse"):
        preflight(store, on, key)
    kit["ats"] = "greenhouse"
    store.save_kit(key, kit, "needs_review", None)
    with pytest.raises(Refused, match="approve every field"):
        preflight(store, on, key)
    store.save_kit(key, kit, "ready", None)
    store.set_kit_captcha(key, True)
    with pytest.raises(Refused, match="CAPTCHA"):
        preflight(store, on, key)
    store.set_kit_captcha(key, False)
    assert preflight(store, on, key)["ats"] == "greenhouse"
    # live: needs a filled dry run approved in the last 30 minutes
    dry = store.add_attempt(key, "dry_run")
    store.finish_attempt(dry, outcome="handed_over")
    with pytest.raises(Refused, match="didn't fill"):
        check_live_allowed(store, on, key, dry)
    store.finish_attempt(dry, outcome="filled")
    with pytest.raises(Refused, match="Approve"):
        check_live_allowed(store, on, key, dry)
    store.approve_attempt(dry)
    assert check_live_allowed(store, on, key, dry)
    from sqlalchemy import update

    from jobassist.db import apply_attempts
    with store.engine.begin() as conn:
        conn.execute(update(apply_attempts).where(apply_attempts.c.id == dry)
                     .values(approved_at=now() - timedelta(minutes=31)))
    with pytest.raises(Refused, match="30 minutes"):
        check_live_allowed(store, on, key, dry)
    store.approve_attempt(dry)
    store.set_status(key, "applied")
    with pytest.raises(Refused, match="already applied"):
        check_live_allowed(store, on, key, dry)


def test_dry_run_api_refuses_when_off(api):
    c, csrf, store, summary, s = api
    r = c.post(f"/api/apply/{first_key(summary)}/dry-run", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 400 and "off" in r.json()["detail"]


# ----------------------------------------------------------------- the filler in a browser
def test_filler_fills_lever_form_and_never_submits(profile, tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    from jobassist_fill.filler import fill_form

    page_path = FORMS / "lever_apply.html"
    qs = parse_lever(page_path.read_text())
    p = posting(source="lever", url="https://jobs.lever.co/examplesoft/a1b2c3d4-0001")
    fields = build_fields(qs, p, profile, has_resume=True, has_cover_letter=False)
    for f in fields:  # the user approves the drafts / their own answers
        if f["kind"] == "custom":
            f.update(value="My character-sheet app project.", status="approved")
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    try:
        with sync_api.sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            page.goto(page_path.as_uri())
            result = fill_form(page, {"fields": fields}, {"resume": resume})
            vals = page.evaluate("""() => ({
                name: document.querySelector('[name=name]').value,
                email: document.querySelector('[name=email]').value,
                org: document.querySelector('[name=org]').value,
                auth: document.querySelector('[name="cards[card-auth][field0]"]:checked')?.value,
                spons: document.querySelector('[name="cards[card-auth][field1]"]:checked')?.value,
                heard: document.querySelector('[name="cards[card-heard][field0]"]').value,
                extra: document.querySelector('[name="cards[card-extra][field0]"]').value,
                notetaker: document.querySelector(
                    '[name="cards[card-notetaker][field0]"]:checked')?.value || null,
                file: document.querySelector('[name=resume]').files.length,
                submitted: window.__submitted })""")
            browser.close()
    except Exception as e:  # no browser installed here
        pytest.skip(f"no Chromium: {e}")
    assert vals["name"] == "Alex Example" and vals["email"] == profile.contact["email"]
    assert vals["org"] == "FreshMart" and vals["auth"] == "Yes" and vals["spons"] == "No"
    assert vals["heard"] == "Company Website" and vals["extra"].startswith("My character-sheet")
    assert vals["file"] == 1
    assert vals["notetaker"] is None  # consent is the user's call: left blank
    assert vals["submitted"] is False
    assert result.captcha is True  # the page loads hCaptcha
    assert any("notetaker" in s.lower() for s in result.skipped)


def test_suspicious_test_site_links_are_flagged():
    from jobassist.filters import suspicious_url

    assert suspicious_url("https://csptest2025.applytojob.com/apply/zkjZABQZka/AI-Intern")
    assert not suspicious_url("https://cornerstone.applytojob.com/apply/x")
    assert not suspicious_url("https://contest.example.com/jobs/1")


def test_add_job_by_hand(api):
    from jobassist.run import cmd_add_job

    c, csrf, store, summary, s = api
    h = {"X-CSRF-Token": csrf}
    assert c.post("/api/jobs/add", json={"url": "not a link", "company": "X", "title": "Y"},
                  headers=h).status_code == 400
    desc = ("Paid remote part-time software engineer intern working on AI red-teaming and "
            "safety infrastructure. Python, FastAPI, Docker, PostgreSQL. " * 6)
    r = c.post("/api/jobs/add", headers=h, json={
        "url": "https://www.example-safety-labs.com/careers", "company": "Example Safety Labs",
        "title": "Software Engineer Intern (Spring Semester)", "location": "Remote",
        "description": desc, "applied": True})
    assert r.status_code == 200
    key = r.json()["key"]
    assert store.get_application(key)["status"] == "applied"
    job = c.get(f"/api/jobs/{key}").json()  # works before it has a score
    assert job["score"] is None and job["company"] == "Example Safety Labs"
    assert cmd_add_job(s, key, use_ai=False, verify_online=False) == 0
    job = c.get(f"/api/jobs/{key}").json()
    assert job["score"] is not None and job["status"] == "applied"
    assert job["verify"]["level"] in ("real", "check", "fake")
    assert any(m["key"] == key for m in c.get("/api/matches").json()["items"])
