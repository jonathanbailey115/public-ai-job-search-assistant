import sys
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import FIXTURES, ROOT

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from jobassist.config import load_settings  # noqa: E402
from jobassist.db import Store  # noqa: E402
from jobassist.notify import build_payload  # noqa: E402
from jobassist.run import main, run_pipeline  # noqa: E402
from jobassist.runlock import run_lock  # noqa: E402
from jobassist.web.app import create_app  # noqa: E402
from jobassist.web.auth import hash_password, verify_password  # noqa: E402

PASSWORD = "correct horse battery"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "DISCORD_WEBHOOK_URL", "ANTHROPIC_KEY_EXPIRES",
              "DASHBOARD_URL", "DASHBOARD_PASSWORD_HASH", "DASHBOARD_SECRET"):
        monkeypatch.delenv(k, raising=False)
    s = load_settings(env_file=None)
    return replace(s, profile_path=ROOT / "data" / "profile.example.yaml",
                   boards_path=ROOT / "data" / "boards.yaml", output_dir=tmp_path / "output",
                   db_path=tmp_path / "state" / "test.db", max_posting_age_days=100000,
                   dashboard_password_hash=hash_password(PASSWORD),
                   dashboard_url="http://100.64.0.1:8800")


@pytest.fixture
def seeded(settings):
    """A real (non-dry) run on the fixture feeds: postings, scores and 3 prepared resumes."""
    store = Store(settings.db_path)
    summary = run_pipeline(settings, fixtures=FIXTURES, use_ai=False, use_rendercv=False,
                           store=store)
    assert summary.prepared == 3
    return settings, store, summary


def login(client: TestClient) -> str:
    r = client.post("/api/login", json={"password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()["csrf"]


@pytest.fixture
def client(seeded):
    settings, _store, _summary = seeded
    app = create_app(settings, static_dir=Path("/nonexistent"),
                     task_command=[sys.executable, "-c", "import time; time.sleep(1.5)"])
    with TestClient(app) as c:
        yield c


def test_password_hash_round_trip():
    h = hash_password("hunter2hunter2")
    assert h.startswith("b64:") and "$" not in h
    assert verify_password(h, "hunter2hunter2")
    assert not verify_password(h, "wrong")
    from base64 import urlsafe_b64decode
    raw = urlsafe_b64decode(h[4:]).decode()
    assert verify_password(raw.replace("$", "$$"), "hunter2hunter2")  # compose-escaped form
    assert not verify_password(None, "x") and not verify_password("garbage", "x")


def test_requires_login_and_password_configured(seeded):
    settings, _, _ = seeded
    with TestClient(create_app(replace(settings, dashboard_password_hash=None),
                               static_dir=Path("/nonexistent"))) as c:
        assert c.get("/api/me").json() == {"logged_in": False, "configured": False}
        assert c.get("/api/today").status_code == 503
        assert c.post("/api/login", json={"password": PASSWORD}).status_code == 503
    with TestClient(create_app(settings, static_dir=Path("/nonexistent"))) as c:
        assert c.get("/api/today").status_code == 401
        assert c.get("/api/me").json()["logged_in"] is False


def test_login_rate_limit(client):
    for _ in range(5):
        assert client.post("/api/login", json={"password": "nope"}).status_code == 401
    assert client.post("/api/login", json={"password": PASSWORD}).status_code == 429


def test_csrf_required_for_changes(client):
    csrf = login(client)
    key = client.get("/api/matches").json()["items"][0]["key"]
    assert client.post(f"/api/jobs/{key}/approve").status_code == 403
    assert client.post(f"/api/jobs/{key}/approve",
                       headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post(f"/api/jobs/{key}/approve",
                       headers={"X-CSRF-Token": csrf}).status_code == 200
    assert client.get("/api/me").json()["csrf"] == csrf


def test_today_matches_and_review(client):
    login(client)
    today = client.get("/api/today").json()
    assert len(today["ready"]) == 3 and today["counts"]["prepared"] == 3
    assert today["key"]["has_key"] is False and today["spend"]["cap"] == 15.0
    items = client.get("/api/matches").json()["items"]
    top = items[0]
    assert top["status"] == "prepared" and top["has_resume"]
    assert {"score", "co_op", "location_class", "work_mode", "pay_max_hourly"} <= set(top)

    job = client.get(f"/api/jobs/{top['key']}").json()
    questions = {a["question"]: a["answer"] for a in job["answers"]}
    assert questions["How did you hear about this position?"] == "Company website"
    assert questions["Will you now or in the future require visa sponsorship?"] == "No"
    assert questions["Earliest start date"] == "June 1, 2027"
    assert job["description"] and job["url"].startswith("https://")

    pdf = client.get(f"/api/jobs/{top['key']}/resume.pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    assert "inline" in pdf.headers["content-disposition"]
    dl = client.get(f"/api/jobs/{top['key']}/resume.pdf?download=1")
    assert "attachment" in dl.headers["content-disposition"]
    assert "Alex_Example_Resume" in dl.headers["content-disposition"]
    png = client.get(f"/api/jobs/{top['key']}/resume.png")
    assert png.status_code == 200 and png.content.startswith(b"\x89PNG")
    # no AI in this run, so no cover letter was forced
    assert client.get(f"/api/jobs/{top['key']}/cover-letter.pdf").status_code == 404
    assert client.get("/api/jobs/nope").status_code == 404


def test_files_outside_output_are_never_served(client, seeded, tmp_path):
    _, store, _ = seeded
    login(client)
    key = client.get("/api/matches").json()["items"][0]["key"]
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(b"%PDF secret")
    store.update_application(key, resume_path=str(secret))
    assert client.get(f"/api/jobs/{key}/resume.pdf").status_code == 404
    store.update_application(key, resume_path="output/../../etc/passwd")
    assert client.get(f"/api/jobs/{key}/resume.pdf").status_code == 404


def test_status_flows(client, seeded):
    _, store, _ = seeded
    csrf = login(client)
    h = {"X-CSRF-Token": csrf}
    keys = [i["key"] for i in client.get("/api/matches").json()["items"][:3]]

    r = client.post(f"/api/jobs/{keys[0]}/approve", headers=h).json()
    assert r["status"] == "applied" and r["apply_url"].startswith("https://")
    app_row = store.get_application(keys[0])
    assert app_row["status"] == "applied" and app_row["applied_at"] is not None

    client.post(f"/api/jobs/{keys[1]}/skip", headers=h, json={"reason": "too far"})
    assert store.get_application(keys[1])["skip_reason"] == "too far"

    assert client.post(f"/api/jobs/{keys[2]}/status", headers=h,
                       json={"status": "bogus"}).status_code == 400
    client.post(f"/api/jobs/{keys[2]}/status", headers=h,
                json={"status": "interviewing", "note": "phone screen Tue"})
    apps = client.get("/api/applications").json()["items"]
    by_key = {a["key"]: a for a in apps}
    assert by_key[keys[2]]["status"] == "interviewing"
    assert [e["status"] for e in by_key[keys[2]]["history"]] == ["prepared", "interviewing"]
    # applied/skipped postings are never prepared again by a later run
    assert store.has_application(keys[1])


def test_edits_cover_letter_and_answers(client, seeded):
    _, store, _ = seeded
    csrf = login(client)
    h = {"X-CSRF-Token": csrf}
    key = client.get("/api/matches").json()["items"][0]["key"]
    text = "Dear Hiring Team,\n\nI would like to apply.\n\nSincerely,\nAlex Example"
    r = client.put(f"/api/jobs/{key}/edits", headers=h,
                   json={"cover_letter_text": text,
                         "answers": {"Desired pay": "$17/hour",
                                     "Why do you want this job?": "I enjoy helping people."},
                         "user_notes": "ask about parking"})
    assert r.status_code == 200, r.text
    job = client.get(f"/api/jobs/{key}").json()
    assert job["cover_letter_text"] == text and job["has_cover_letter_pdf"]
    answers = {a["question"]: a for a in job["answers"]}
    assert answers["Desired pay"]["answer"] == "$17/hour" and answers["Desired pay"]["edited"]
    assert answers["Why do you want this job?"]["edited"]
    assert job["user_notes"] == "ask about parking"
    cl = client.get(f"/api/jobs/{key}/cover-letter.pdf")
    assert cl.status_code == 200 and cl.content.startswith(b"%PDF")
    assert client.put(f"/api/jobs/{key}/edits", headers=h, json={}).status_code == 400


def test_settings_override_env_and_worker_uses_them(client, seeded):
    settings, store, _ = seeded
    csrf = login(client)
    h = {"X-CSRF-Token": csrf}
    bad = client.put("/api/settings", headers=h, json={"score_cutoff": 9})
    assert bad.status_code == 400 and "score_cutoff" in bad.json()["errors"]
    assert client.put("/api/settings", headers=h,
                      json={"max_tailored_per_run": 1, "monthly_budget_usd": 10}).status_code == 200
    items = {i["name"]: i for i in client.get("/api/settings").json()["items"]}
    assert items["max_tailored_per_run"]["value"] == 1
    assert items["max_tailored_per_run"]["overridden"]
    assert items["score_cutoff"]["value"] == 4 and not items["score_cutoff"]["overridden"]
    assert client.get("/api/today").json()["spend"]["cap"] == 10.0

    # a fresh database seen by the worker: the override limits resumes to one
    fresh = Store(settings.db_path.parent / "fresh.db")
    fresh.put_setting("max_tailored_per_run", "1")
    s = run_pipeline(replace(settings, db_path=settings.db_path.parent / "fresh.db"),
                     fixtures=FIXTURES, use_ai=False, use_rendercv=False, store=fresh)
    assert s.prepared == 1
    # clearing an override goes back to .env
    client.put("/api/settings", headers=h, json={"max_tailored_per_run": None})
    items = {i["name"]: i for i in client.get("/api/settings").json()["items"]}
    assert items["max_tailored_per_run"]["value"] == 5


def test_run_now_respects_the_lock(client, seeded):
    settings, _, _ = seeded
    csrf = login(client)
    h = {"X-CSRF-Token": csrf}
    with run_lock(settings.db_path, "run"):
        r = client.post("/api/run", headers=h)
        assert r.status_code == 409 and "run" in r.json()["detail"]
    r = client.post("/api/run", headers=h)
    assert r.status_code == 200
    assert client.post("/api/run", headers=h).status_code == 409  # still running
    status = client.get("/api/run").json()
    assert status["running"] and status["label"] == "Run now"
    key = client.get("/api/matches").json()["items"][0]["key"]
    assert client.post(f"/api/jobs/{key}/regenerate", headers=h).status_code == 409


def test_cli_run_records_history_and_skips_when_locked(settings, tmp_path, monkeypatch,
                                                        capsys):
    env = tmp_path / ".env"
    env.write_text("")
    for k, v in {"PROFILE_PATH": str(settings.profile_path),
                 "BOARDS_PATH": str(settings.boards_path),
                 "DB_PATH": str(settings.db_path), "OUTPUT_DIR": str(settings.output_dir),
                 "MAX_POSTING_AGE_DAYS": "100000", "JOBASSIST_TRIGGER": "timer"}.items():
        monkeypatch.setenv(k, v)
    with run_lock(settings.db_path, "run"):
        assert main(["--env", str(env), "run", "--fixtures", str(FIXTURES), "--no-ai",
                     "--no-rendercv"]) == 0
    assert "Skipped" in capsys.readouterr().err
    assert main(["--env", str(env), "run", "--fixtures", str(FIXTURES), "--no-ai",
                 "--no-rendercv"]) == 0
    runs = Store(settings.db_path).last_runs()
    assert len(runs) == 1 and runs[0]["ok"] == 1 and runs[0]["trigger"] == "timer"
    assert runs[0]["summary"]["prepared"] == 3
    assert {"greenhouse", "lever", "ashby", "simplify", "workday", "icims"} <= set(
        runs[0]["summary"]["sources"])


def test_cli_tailor_one_and_cover_letter(seeded, tmp_path, monkeypatch, capsys):
    settings, store, summary = seeded
    env = tmp_path / ".env"
    env.write_text("")
    for k, v in {"PROFILE_PATH": str(settings.profile_path),
                 "DB_PATH": str(settings.db_path), "OUTPUT_DIR": str(settings.output_dir),
                 "MAX_POSTING_AGE_DAYS": "100000"}.items():
        monkeypatch.setenv(k, v)
    key = summary.matches[0].key
    store.set_status(key, "applied")
    assert main(["--env", str(env), "tailor-one", key, "--no-ai", "--no-rendercv"]) == 0
    assert store.get_application(key)["status"] == "applied"  # regenerate keeps status
    assert main(["--env", str(env), "cover-letter", key, "--no-ai"]) == 0
    out = capsys.readouterr().out
    assert "Cover letter (heuristic" in out
    app_row = store.get_application(key)
    assert app_row["cover_letter_text"].startswith("Dear Hiring Team,")
    assert Path(app_row["cover_letter_path"]).read_bytes().startswith(b"%PDF")


def test_discord_links_to_dashboard(seeded):
    _, _, summary = seeded
    payload = build_payload(summary)
    assert "[Open dashboard](http://100.64.0.1:8800)" in payload["content"]
    assert f"http://100.64.0.1:8800/#/job/{summary.matches[0].key}" in \
        payload["embeds"][0]["description"]


def test_frontend_is_served_when_built(seeded, tmp_path):
    settings, _, _ = seeded
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>app</html>")
    (dist / "assets" / "app.js").write_text("console.log(1)")
    with TestClient(create_app(settings, static_dir=dist)) as c:
        r = c.get("/")
        assert r.status_code == 200 and "app" in r.text
        assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
        assert c.get("/assets/app.js").status_code == 200


def test_png_preview_failure_is_a_clean_503(client, monkeypatch):
    """If the PNG renderer is missing (Pillow wasn't installed in the image), the endpoint
    answers 503 with a message instead of crashing; the page then falls back to the PDF."""
    from jobassist.web import app as app_mod

    def boom(path):
        raise ImportError("No module named 'PIL'")

    monkeypatch.setattr(app_mod, "render_png", boom)
    login(client)
    top = client.get("/api/matches").json()["items"][0]
    r = client.get(f"/api/jobs/{top['key']}/resume.png?v=fresh")
    assert r.status_code == 503 and "Open the PDF" in r.json()["detail"].replace("open", "Open")


def test_pillow_is_a_declared_dependency():
    import tomllib
    from pathlib import Path

    deps = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert any(d.lower().startswith("pillow") for d in deps["project"]["dependencies"])


def test_card_relabels_remote_title(client, seeded):
    from jobassist.models import Posting

    _s, store, _sum = seeded
    p = Posting(source="jsearch", company="Progressive Technology",
                title="Remote QA / Software Testing Intern (No Experience Required)",
                location="", url="https://example.com/remote-qa",
                description="Test web apps. This role is remote or hybrid.")
    store.add_posting_if_new(p)
    store.add_score(p.key, kept=1, score=4, reason="x", co_op="check", model="heuristic",
                    rules_version=1, details={"location_class": "other", "needs_housing": True})
    login(client)
    card = next(c for c in client.get("/api/matches").json()["items"] if c["key"] == p.key)
    assert card["location_class"] == "remote" and card["needs_housing"] is False
    assert card["hybrid_option"] is True


def test_skip_as_scam_blocks_the_site(client, seeded):
    from jobassist.run import dashboard_overrides

    s, store, summary = seeded
    csrf = login(client)
    key = summary.matches[0].key
    from sqlalchemy import update

    from jobassist.db import postings
    with store.engine.begin() as c:
        c.execute(update(postings).where(postings.c.key == key)
                  .values(url="https://writerjobusa.example-scam.com/qa-intern/"))
        other = summary.matches[1].key
        c.execute(update(postings).where(postings.c.key == other)
                  .values(url="https://writerjobusa.example-scam.com/another/"))
    r = client.post(f"/api/jobs/{key}/skip", headers={"X-CSRF-Token": csrf},
                    json={"reason": "Scam or pay-to-apply", "block_site": True})
    assert r.json()["blocked"] == "writerjobusa.example-scam.com"
    assert dashboard_overrides(s, store).blocked_hosts == ("writerjobusa.example-scam.com",)
    from sqlalchemy import select

    from jobassist.db import applications
    with store.engine.connect() as c:
        st = c.execute(select(applications.c.status)
                       .where(applications.c.posting_key == other)).scalar()
    assert st == "skipped"


def test_verify_endpoint_and_backlog(client, seeded, monkeypatch):
    from sqlalchemy import update

    from jobassist import verify as vmod
    from jobassist.db import postings, scores
    from jobassist.run import verify_backlog

    monkeypatch.setattr(vmod.Net, "board_titles", lambda self, company: None)
    monkeypatch.setattr(vmod.Net, "domain_age_days", lambda self, domain, today: None)
    s, store, summary = seeded
    csrf = login(client)
    key = summary.matches[0].key
    r = client.post(f"/api/jobs/{key}/verify", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200 and r.json()["level"] in ("real", "check")
    assert client.get(f"/api/jobs/{key}").json()["verify"]["level"] == r.json()["level"]

    # an older listing that turns out to be a scam is skipped by the next run
    other = summary.matches[1].key
    with store.engine.begin() as c:
        c.execute(update(postings).where(postings.c.key == other).values(
            description="Interviews are held on Telegram. We send you a check for equipment."))
        c.execute(update(scores).where(scores.c.posting_key == other).values(details="{}"))
    hidden = verify_backlog(store, s, None)
    assert hidden >= 1
    job = client.get(f"/api/jobs/{other}").json()
    assert job["status"] == "skipped" and job["verify"]["level"] == "fake"
    assert verify_backlog(store, s, None) == 0  # already checked
