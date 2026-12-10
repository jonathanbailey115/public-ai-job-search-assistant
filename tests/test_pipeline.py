import re
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from conftest import FIXTURES, ROOT
from fakes import AuthenticationError, FakeClient

from jobassist.config import load_settings
from jobassist.db import Store
from jobassist.keyexpiry import KEYS_URL
from jobassist.notify import build_payload, format_text
from jobassist.render import pdf_page_count
from jobassist.run import main, run_pipeline


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for k in ("ANTHROPIC_API_KEY", "DISCORD_WEBHOOK_URL", "ANTHROPIC_KEY_EXPIRES"):
        monkeypatch.delenv(k, raising=False)
    s = load_settings(env_file=None)
    return replace(s, profile_path=ROOT / "data" / "profile.example.yaml",
                   boards_path=ROOT / "data" / "boards.yaml", output_dir=tmp_path / "output",
                   db_path=tmp_path / "state" / "test.db", max_posting_age_days=100000)


def test_dry_run_without_ai_produces_one_page_resumes(settings):
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_ai=False,
                     use_rendercv=False)
    assert s.collected == 20 and s.new == 20
    assert s.prepared == 3
    titles = [m.title for m in s.matches]
    assert titles[0] == "IT Support Intern - Summer 2027"
    assert "QA Engineering Intern (Summer 2027)" in titles
    for m in s.matches:
        assert Path(m.pdf).exists() and pdf_page_count(m.pdf) == 1
        assert m.notes == []  # verbatim facts always pass the checker
    assert s.cost_usd == 0 and not s.alerts


def test_resume_yaml_is_valid_rendercv(settings):
    rendercv_model = pytest.importorskip("rendercv.schema.models.rendercv_model")
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_ai=False,
                     use_rendercv=False)
    yml = Path(s.matches[0].pdf).with_suffix(".yaml")
    model = rendercv_model.RenderCVModel.model_validate(yaml.safe_load(yml.read_text()))
    assert model.cv.name == "Alex Example"


def _ai_handler(tool, kwargs):
    if tool == "record_score":
        user = kwargs["messages"][0]["content"]
        return {"score": 5 if "QA Engineering" in user else 2, "reason": "fits",
                "co_op": "likely", "co_op_reason": "summer"}
    if tool == "build_resume":
        return {
            "experience": [{"entry_id": "exp.grocer", "bullets": [
                {"text": "Picked online grocery orders throughout the store.",
                 "sources": ["exp.grocer.b1"]},
                {"text": "Led a team of 9 pickup associates.", "sources": ["exp.grocer.b2"]},
            ]}],
            "projects": [{"entry_id": "proj.planner", "bullets": [
                {"text": "Verified milestones with TypeScript compilation and Vite builds.",
                 "sources": ["proj.planner.b6"]}]}],
            "skill_ids": ["skill.git", "skill.typescript", "skill.java"],
        }
    if tool == "record_audit":
        return {"results": [{"index": 0, "overstated": False}]}
    raise AssertionError(tool)


def test_ai_path_scores_tailors_checks_and_records_usage(settings):
    settings = replace(settings, anthropic_api_key="test-key")
    client = FakeClient(_ai_handler)
    store = Store(settings.db_path)
    s = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, claude_client=client,
                     store=store)
    assert s.scored_by_ai >= 3
    assert [m.title for m in s.matches] == ["QA Engineering Intern (Summer 2027)"]
    m = s.matches[0]
    assert any("replaced a bullet" in n for n in m.notes)  # the "Led a team of 9" bullet
    assert s.cost_usd > 0 and store.month_spend() == pytest.approx(s.cost_usd)
    notes = Path(m.pdf).with_suffix(".notes.txt").read_text()
    assert "Fact-check notes" in notes and "claude-sonnet-5-5" in notes
    # Every job is still on the resume even though Claude only returned one
    data = yaml.safe_load(Path(m.pdf).with_suffix(".yaml").read_text())
    companies = [e["company"] for e in data["cv"]["sections"]["experience"]]
    assert companies == ["FreshMart", "ESU Campus Bookstore", "Springfield Hardware",
                         "Main Street Diner"]
    assert "Typst" not in str(data["cv"]["sections"]["technical_skills"])  # never invented


def test_auth_failure_falls_back_and_alerts_once(settings):
    settings = replace(settings, anthropic_api_key="expired-key")
    client = FakeClient(lambda tool, kw: AuthenticationError("invalid x-api-key"))
    alerts = []
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_rendercv=False,
                     claude_client=client, alert=alerts.append)
    assert s.auth_failed and len(alerts) == 1
    assert "API key invalid or expired" in alerts[0] and KEYS_URL in alerts[0]
    assert len(client.messages.calls) == 1  # stopped calling Claude after the first 401
    assert s.prepared == 3 and s.scored_by_ai == 0  # fell back to keyword scoring
    assert "rejected" in format_text(s)


def test_key_expiry_warning_sent_once_per_threshold(settings, monkeypatch):
    from datetime import date, timedelta

    settings = replace(settings, anthropic_api_key="k",
                       anthropic_key_expires=date.today() + timedelta(days=3))
    store = Store(settings.db_path)
    alerts = []
    for _ in range(2):
        s = run_pipeline(settings, fixtures=FIXTURES, use_ai=True, use_rendercv=False,
                         store=store, alert=alerts.append,
                         claude_client=FakeClient(_ai_handler))
    assert len(alerts) == 1 and "expires in 3 days" in alerts[0]
    assert "3 days left" in s.key_status

    expired = replace(settings, anthropic_key_expires=date.today() - timedelta(days=1))
    alerts.clear()
    for _ in range(2):
        run_pipeline(expired, fixtures=FIXTURES, use_rendercv=False, store=store,
                     alert=alerts.append, claude_client=FakeClient(_ai_handler))
    assert len(alerts) == 2 and all("expired" in a for a in alerts)


def test_no_expiry_alert_without_api_key(settings):
    from datetime import date

    alerts = []
    s = run_pipeline(replace(settings, anthropic_key_expires=date(2020, 1, 1)), dry_run=True,
                     fixtures=FIXTURES, use_rendercv=False, alert=alerts.append)
    assert alerts == [] and s.key_status == ""


def test_seen_postings_are_not_reprocessed(settings):
    store = Store(settings.db_path)
    first = run_pipeline(settings, fixtures=FIXTURES, use_ai=False, use_rendercv=False,
                         store=store)
    second = run_pipeline(settings, fixtures=FIXTURES, use_ai=False, use_rendercv=False,
                          store=store)
    assert first.new == 20 and second.new == 0 and second.prepared == 0
    assert first.learned_boards > 0 and second.learned_boards == 0
    assert ("greenhouse", "tactilemedical") in {(a, s) for a, s, _ in store.list_boards()}


def test_discord_payload(settings):
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_ai=False,
                     use_rendercv=False)
    s.key_status = "API key expires 2027-01-01 (20 days left)"
    payload = build_payload(s)
    assert "3 resumes ready" in payload["content"] and "20 days left" in payload["content"]
    assert payload["embeds"][0]["title"].startswith("5/5")
    assert "Co-op credit" in payload["embeds"][0]["description"]
    assert payload["allowed_mentions"] == {"parse": []}


def test_cli_profile_check_and_render_test(settings, tmp_path, monkeypatch, capsys):
    env = tmp_path / ".env"
    env.write_text("SCORE_CUTOFF=4\n")
    monkeypatch.setenv("PROFILE_PATH", str(ROOT / "data" / "profile.example.yaml"))
    monkeypatch.setenv("OUTPUT_DIR", f"{tmp_path}/o")
    assert main(["--env", str(env), "profile-check"]) == 0
    out = capsys.readouterr().out
    assert "Profile OK" in out and "work_authorization" not in out
    # only the Recipe Planner figures counted from the repo wait for Alex's approval
    held = re.search(r"Held back until you approve them: (.*)", out)
    assert held and all(x.strip().startswith("proj.planner.d") for x in held.group(1).split(","))
    assert main(["--env", str(env), "render-test", "--no-rendercv"]) == 0
    assert (tmp_path / "o" / "render-test" / "sample-resume.pdf").exists()


def _score_all(score):
    def handler(tool, kwargs):
        if tool == "record_score":
            return {"score": score, "reason": "ok", "co_op": "check", "co_op_reason": "?"}
        return _ai_handler(tool, kwargs)
    return handler


def test_over_cap_postings_are_scored_in_later_runs(settings):
    settings = replace(settings, anthropic_api_key="k", max_scored_per_run=2)
    store = Store(settings.db_path)
    client = FakeClient(_score_all(2))
    first = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, store=store,
                         claude_client=client)
    assert first.scored_by_ai == 2 and first.left_for_later > 0
    second = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, store=store,
                          claude_client=client)
    assert second.new == 0 and second.scored_by_ai == 2  # the next ones in line
    assert second.pending < first.pending


def test_scored_postings_skipped_until_rules_change(settings, monkeypatch):
    import jobassist.run as run_mod

    settings = replace(settings, anthropic_api_key="k")
    store = Store(settings.db_path)
    client = FakeClient(_score_all(2))
    first = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, store=store,
                         claude_client=client)
    assert first.scored_by_ai > 0
    again = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, store=store,
                         claude_client=client)
    assert again.pending == 0 and again.scored_by_ai == 0
    monkeypatch.setattr(run_mod, "RULES_VERSION", run_mod.RULES_VERSION + 1)
    bumped = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False, store=store,
                          claude_client=client)
    assert bumped.pending == first.pending and bumped.scored_by_ai == first.scored_by_ai


def test_keyword_scores_get_a_claude_score_once_a_key_works(settings):
    store = Store(settings.db_path)
    offline = run_pipeline(settings, fixtures=FIXTURES, use_ai=False, use_rendercv=False,
                           store=store)
    assert offline.prepared == 3
    still_offline = run_pipeline(settings, fixtures=FIXTURES, use_ai=False,
                                 use_rendercv=False, store=store)
    assert still_offline.pending == 0
    online = run_pipeline(replace(settings, anthropic_api_key="k"), fixtures=FIXTURES,
                          use_rendercv=False, store=store,
                          claude_client=FakeClient(_ai_handler))
    assert online.pending == offline.kept and online.scored_by_ai > 0
    assert online.prepared == 0  # resumes already prepared are not made again


def test_dry_run_records_claude_spend_in_real_db(settings):
    settings = replace(settings, anthropic_api_key="k")
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_rendercv=False,
                     claude_client=FakeClient(_ai_handler))
    real = Store(settings.db_path)
    assert s.cost_usd > 0 and real.month_spend() == pytest.approx(s.cost_usd)
    assert real.posting_count() == 0  # postings and scores stay in memory
    s2 = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_rendercv=False,
                      claude_client=FakeClient(_ai_handler))
    assert s2.month_cost_usd == pytest.approx(s.cost_usd + s2.cost_usd)


def test_worth_a_look_lists_threes(settings):
    settings = replace(settings, anthropic_api_key="k")
    s = run_pipeline(settings, dry_run=True, fixtures=FIXTURES, use_rendercv=False,
                     claude_client=FakeClient(_score_all(3)))
    assert s.prepared == 0 and 0 < len(s.worth_a_look) <= 5
    payload = build_payload(s)
    assert payload["embeds"][-1]["title"].startswith("Worth a look")
    assert "Worth a look" in format_text(s)


def test_learned_board_paused_after_three_404s():
    from datetime import timedelta

    from jobassist import db as db_mod

    store = Store(None)
    store.add_board("lever", "cirrus", "Cirrus", "learned")
    store.add_board("lever", "seedco", "SeedCo", "seed")
    for _ in range(3):
        store.record_board_result("lever", "cirrus", not_found=True)
        store.record_board_result("lever", "seedco", not_found=True)
    poll, paused = store.boards_to_poll()
    assert paused == ["lever/cirrus"] and [b[1] for b in poll] == ["seedco"]
    with store.engine.begin() as c:  # a week later it is tried again
        c.execute(db_mod.update(db_mod.boards).values(
            last_404=db_mod.now() - timedelta(days=8)))
    assert store.boards_to_poll()[1] == []
    store.record_board_result("lever", "cirrus", not_found=False)  # a success resets it
    for _ in range(2):
        store.record_board_result("lever", "cirrus", not_found=True)
    assert store.boards_to_poll()[1] == []


def test_old_database_is_upgraded(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE scores (id INTEGER PRIMARY KEY, posting_key VARCHAR NOT NULL, "
                "kept INTEGER NOT NULL, created DATETIME NOT NULL)")
    con.execute("CREATE TABLE boards (id INTEGER PRIMARY KEY, ats VARCHAR NOT NULL, "
                "slug VARCHAR NOT NULL, company VARCHAR, origin VARCHAR, "
                "added DATETIME NOT NULL)")
    con.commit()
    con.close()
    store = Store(path)
    store.add_score("k", kept=1, rules_version=2, score=3, model="heuristic")
    assert store.latest_score("k", 2)["score"] == 3
    store.add_board("lever", "x", None, "learned")
    store.record_board_result("lever", "x", not_found=True)


def test_source_counts_in_summary():
    from jobassist.notify import RunSummary

    s = RunSummary()
    s.sources["greenhouse"].boards, s.sources["greenhouse"].postings = 120, 10907
    s.sources["lever"].boards, s.sources["lever"].failed = 30, 3
    s.boards_paused = ["lever/cirrus"]
    line = s.source_line()
    assert "greenhouse 10,907 (120 boards)" in line and "3 failed" in line
    assert "lever/cirrus" in line and "Sources:" in s.headline()


def test_unique_jobs_merges_same_job_on_two_domains():
    from jobassist.models import Posting
    from jobassist.run import unique_jobs

    a = Posting(source="simplify", company="Acme Corp", title="AI Engineering Design Intern",
                url="https://careers.acme.example/job/1")
    b = Posting(source="simplify", company="Acme Corp ", title="AI Engineering  Design Intern",
                url="https://acme.jibeapply.com/jobs/1")
    c = Posting(source="simplify", company="Acme Corp", title="IT Intern",
                url="https://careers.acme.example/job/2")
    assert [x[0].url for x in unique_jobs([(a,), (b,), (c,)])] == [a.url, c.url]


def test_is_claude_score():
    from types import SimpleNamespace

    from jobassist.run import is_claude_score
    assert is_claude_score(SimpleNamespace(model="claude-haiku-5-5"))
    assert not is_claude_score(SimpleNamespace(model="heuristic"))
    assert not is_claude_score(SimpleNamespace(model="heuristic-low"))


def test_spread_line():
    from jobassist.notify import RunSummary
    s = RunSummary(dry_run=True)
    assert s.spread_line() == ""
    s.score_spread = {4: 1, 3: 8, 2: 55, 1: 56}
    assert s.spread_line() == "Claude scores: 5/5: 0, 4/5: 1, 3/5: 8, 2/5: 55, 1/5: 56"


def test_clip_keeps_whole_words_and_sentences():
    from jobassist.notify import clip
    text = ("Fits the AI target well. Held back from 5 because it asks for hands-on "
            "experience he lacks.")
    assert clip(text, 40) == "Fits the AI target well. ..."  # sentence boundary
    out = clip(text, 60)
    assert out == "Fits the AI target well. Held back from 5 because it asks ..."  # word
    out2 = clip("word " * 40, 50)
    assert out2.endswith(" ...") and not out2[:-4].endswith(" wor")
    assert clip("short", 50) == "short"


def test_role_mix_line():
    from jobassist.notify import RunSummary
    s = RunSummary(dry_run=True)
    assert s.role_mix_line() == ""
    s.role_mix = {"it-support": 50, "networking-security": 27, "qa": 25, "ai": 199,
                  "software": 705}
    assert s.role_mix_line() == ("By field: IT support 50, networking/security 27, QA 25, "
                                 "AI 199, software 705")
    assert "By field:" in s.headline()


def test_high_scores_get_a_cover_letter_with_the_resume(settings):
    settings = replace(settings, anthropic_api_key="test-key")
    store = Store(settings.db_path)
    s = run_pipeline(settings, fixtures=FIXTURES, use_rendercv=False,
                     claude_client=FakeClient(_ai_handler), store=store)
    assert s.matches and all(m.score >= 4 for m in s.matches)
    for m in s.matches:
        assert store.get_application(m.key)["cover_letter_text"]
        assert m.cover_letter and Path(m.cover_letter).exists()


def test_no_forced_cover_letter_without_ai(settings):
    """Without Claude there's no point forcing a template letter for every 4-5."""
    store = Store(settings.db_path)
    s = run_pipeline(settings, fixtures=FIXTURES, use_ai=False, use_rendercv=False, store=store)
    for m in s.matches:
        app = store.get_application(m.key)
        assert not app["cover_letter_text"] or "cover letter" in (
            store.get_posting(m.key)["description"] or "").lower()
