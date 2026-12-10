"""Email tracking (Phase 3): parsing, prefilter, matching, classification, status rules,
read-only IMAP use, follow-up drafts."""

from datetime import datetime, timedelta
from email.message import EmailMessage

import pytest
from fakes import FakeClient

from jobassist.db import Store, now
from jobassist.llm import Budget, Claude
from jobassist.mail import (
    Mailbox,
    classify_rules,
    follow_up_draft,
    is_job_mail,
    match_application,
    parse_message,
    process_messages,
    run_mail_step,
    suggest_follow_ups,
    target_status,
)
from jobassist.models import Posting


def raw_email(frm, subject, body, html=None, date="Mon, 07 Dec 2026 09:00:00 -0500",
              mid="<a1@x>"):
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"], m["Message-ID"] = frm, subject, date, mid
    m["To"] = "alex.example@example.com"
    m.set_content(body)
    if html:
        m.add_alternative(html, subtype="html")
    return m.as_bytes()


def msg(frm="Acme Recruiting <no-reply@greenhouse.io>", subject="Thank you for applying",
        text="Thanks for your application to the IT Support Intern role at Acme.",
        when=datetime(2026, 12, 7, 14), mid="<m1@x>"):
    raw = raw_email(frm, subject, text, mid=mid)
    m = parse_message(1, raw)
    m.date = when
    return m


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    for key, company, title in (("k1", "Acme Corp", "IT Support Intern"),
                                ("k2", "Globex", "QA Intern")):
        p = Posting(source="greenhouse", company=company, title=title,
                    url=f"https://job-boards.greenhouse.io/x/jobs/{key}")
        s.add_posting_if_new(p)
        # re-key to the test keys for readability
        from sqlalchemy import update

        from jobassist.db import postings
        with s.engine.begin() as c:
            c.execute(update(postings).where(postings.c.key == p.key).values(key=key))
        s.set_status(key, "applied")
    return s


def test_parse_strips_quotes_and_html():
    raw = raw_email("Bob <bob@acme.com>", "Re: interview",
                    "Can you do Tuesday?\n\nOn Mon, Dec 7, 2026 Alex wrote:\n> old text",
                    html="<p>Can you do Tuesday?</p>")
    m = parse_message(7, raw)
    assert m.text == "Can you do Tuesday?" and m.domain == "acme.com"
    assert m.message_id == "<a1@x>" and m.date == datetime(2026, 12, 7, 14, 0)


def test_prefilter():
    assert is_job_mail(msg(), [])  # ATS sender
    assert is_job_mail(msg(frm="Sam <sam@acme.com>", subject="Your application",
                           text="About the intern role"), ["Acme Corp"])
    assert not is_job_mail(msg(frm="Mom <mom@gmail.com>", subject="Dinner Sunday?",
                               text="Bring rolls"), ["Acme Corp"])
    assert not is_job_mail(msg(frm="Store <deals@shop.com>", subject="Big sale",
                               text="50% off"), [])


def test_match_needs_a_clear_winner(store):
    apps = [dict(a, external_id=None) for a in store.all_applications()]
    app, score = match_application(msg(frm="Acme Corp <jobs@acme.com>"), apps)
    assert app and app["posting_key"] == "k1" and score >= 60
    app, _ = match_application(msg(frm="Someone <x@other.com>", subject="Hello",
                                   text="general note"), apps)
    assert app is None


def test_status_never_moves_backwards():
    assert target_status("applied", "interview") == "interviewing"
    assert target_status("interviewing", "confirmation") is None
    assert target_status("offer", "rejection") is None
    assert target_status("interviewing", "rejection") == "rejected"
    assert target_status("skipped", "interview") is None
    assert target_status("prepared", "confirmation") == "applied"


def test_rules_classifier_is_never_confident_enough_to_auto_change():
    c = classify_rules(msg(subject="Update on your application",
                           text="Unfortunately we decided to move forward with other "
                                "candidates."))
    assert c.label == "rejection" and c.confidence < 0.85


def test_claude_confident_match_updates_status_and_pings(store):
    def handler(tool, kwargs):
        return {"label": "interview", "confidence": 0.95, "company": "Acme Corp",
                "job_title": "IT Support Intern",
                "evidence": "we'd like to schedule a phone interview",
                "deadline": "2026-12-10", "action_needed": "pick a time"}

    claude = Claude("k", Budget(run_cap=1), client=FakeClient(handler))
    pings = []
    stats = process_messages(
        [msg(frm="Acme Corp <talent@acme.com>", subject="Interview request",
             text="Hi Alex, we'd like to schedule a phone interview.")],
        store, claude=claude, model="claude-haiku-5-5",
        ping=lambda t: pings.append(t) or True, dashboard_url="http://h:8800")
    assert stats.status_changes == 1 and stats.unsure == 0
    assert store.get_application("k1")["status"] == "interviewing"
    assert pings and "Interview" in pings[0] and "2026-12-10" in pings[0]
    assert "talent@acme.com" not in pings[0]  # no sender address in Discord
    e = store.list_emails()[0]
    assert e["posting_key"] == "k1" and len(e["snippet"]) <= 500 and e["reviewed"] == 1


def test_low_confidence_goes_to_inbox_not_status(store):
    def handler(tool, kwargs):
        return {"label": "rejection", "confidence": 0.6, "evidence": "next steps"}

    claude = Claude("k", Budget(run_cap=1), client=FakeClient(handler))
    stats = process_messages([msg(frm="Acme Corp <talent@acme.com>", subject="Next steps",
                                  text="About your application")],
                             store, claude=claude, model="m")
    assert stats.unsure == 1 and store.get_application("k1")["status"] == "applied"


def test_other_mail_is_not_stored(store):
    def handler(tool, kwargs):
        return {"label": "other", "confidence": 0.9, "evidence": ""}

    claude = Claude("k", Budget(run_cap=1), client=FakeClient(handler))
    process_messages([msg(subject="Your application newsletter", mid="<n@x>")], store,
                     claude=claude, model="m")
    assert store.list_emails() == []


def test_follow_up_after_silence(store):
    from sqlalchemy import update

    from jobassist.db import applications
    with store.engine.begin() as c:
        c.execute(update(applications).where(applications.c.posting_key == "k2")
                  .values(applied_at=now() - timedelta(days=20)))
    assert suggest_follow_ups(store, "Alex Example", 14) == 1
    assert suggest_follow_ups(store, "Alex Example", 14) == 0  # only once
    f = store.open_follow_ups()[0]
    assert f["posting_key"] == "k2" and "QA Intern" in f["subject"]
    subject, body = follow_up_draft({"title": "QA Intern", "company": "Globex",
                                     "applied_at": datetime(2026, 11, 2)}, "Alex", 14)
    assert "November 2" in body and body.endswith("Alex")


class FakeImap:
    """Records every IMAP command so the test can prove the mailbox is only read."""

    def __init__(self, messages):
        self.messages = messages
        self.commands = []

    def __call__(self, host, port):
        return self

    def login(self, user, pw):
        self.commands.append(("LOGIN", user))

    def select(self, folder, readonly=False):
        self.commands.append(("SELECT", folder, readonly))
        return "OK", [b"3"]

    def response(self, name):
        return name, [b"42"]

    def uid(self, cmd, *args):
        self.commands.append(("UID", cmd) + args)
        if cmd == "SEARCH":
            return "OK", [" ".join(str(u) for u in self.messages).encode()]
        if cmd == "FETCH":
            uid = int(args[0])
            return "OK", [(b"1 (BODY[] {10}", self.messages[uid]), b")"]
        raise AssertionError(cmd)

    def logout(self):
        self.commands.append(("LOGOUT",))


def test_imap_is_read_only_and_incremental(store, tmp_path):
    from dataclasses import replace

    from conftest import ROOT

    from jobassist.config import load_settings
    from jobassist.profile import load_profile

    settings = replace(load_settings(None), db_path=tmp_path / "t.db",
                       gmail_imap_user="u@gmail.com", gmail_imap_app_password="x",
                       discord_webhook_url=None, anthropic_api_key=None)
    imap = FakeImap({5: raw_email("Acme Corp <talent@acme.com>", "Thank you for applying",
                                  "Thanks for applying to Acme Corp.", mid="<i1@x>"),
                     6: raw_email("Mom <mom@gmail.com>", "Dinner", "rolls", mid="<i2@x>")})
    prof = load_profile(ROOT / "data" / "profile.example.yaml")
    factory = lambda: Mailbox("u@gmail.com", "x", "INBOX", factory=imap)  # noqa: E731
    stats = run_mail_step(settings, store, prof, None, ping=lambda t: True,
                          mailbox_factory=factory)
    assert stats["scanned"] == 2 and stats["job_emails"] == 1
    assert ("SELECT", "INBOX", True) in imap.commands  # EXAMINE (read-only)
    fetches = [c for c in imap.commands if c[:2] == ("UID", "FETCH")]
    assert fetches and all("BODY.PEEK[]" in c[3] for c in fetches)
    allowed = {"LOGIN", "SELECT", "UID", "LOGOUT"}
    assert {c[0] for c in imap.commands} <= allowed
    assert not any(c[1] in ("STORE", "COPY", "MOVE", "EXPUNGE") for c in imap.commands
                   if c[0] == "UID")
    assert store.email_state("INBOX")["last_uid"] == 6
    # next run asks only for newer UIDs
    imap.commands.clear()
    imap.messages = {}
    run_mail_step(settings, store, prof, None, ping=lambda t: True, mailbox_factory=factory)
    assert ("UID", "SEARCH", None, "UID 7:*") in imap.commands


def test_inbox_resolve_api(api_client):
    c, csrf, store, key = api_client
    h = {"X-CSRF-Token": csrf}
    store.set_status(key, "applied")
    eid = store.add_email(message_id="<q@x>", received_at=now(), from_name="Recruiter",
                          from_domain="acme.com", subject="Next steps", snippet="Hi",
                          label="interview", confidence=0.6, evidence="next steps",
                          posting_key=None, reviewed=0)
    data = c.get("/api/inbox").json()
    assert data["configured"] is False and data["unsure"][0]["id"] == eid
    r = c.post(f"/api/inbox/{eid}/resolve", json={"action": "confirm", "posting_key": key},
               headers=h)
    assert r.status_code == 200
    assert store.get_application(key)["status"] == "interviewing"
    assert c.get("/api/inbox").json()["unsure"] == []
    assert c.post("/api/inbox/check", headers=h).status_code == 400  # not set up


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    import sys
    from dataclasses import replace
    from pathlib import Path

    from conftest import FIXTURES, ROOT
    from fastapi.testclient import TestClient
    from test_dashboard import PASSWORD, login

    from jobassist.config import load_settings
    from jobassist.run import run_pipeline
    from jobassist.web.app import create_app
    from jobassist.web.auth import hash_password

    for k in ("ANTHROPIC_API_KEY", "DISCORD_WEBHOOK_URL", "GMAIL_IMAP_USER",
              "GMAIL_IMAP_APP_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    s = replace(load_settings(None), profile_path=ROOT / "data" / "profile.example.yaml",
                boards_path=ROOT / "data" / "boards.yaml", output_dir=tmp_path / "out",
                db_path=tmp_path / "state" / "t.db", max_posting_age_days=100000,
                dashboard_password_hash=hash_password(PASSWORD))
    store = Store(s.db_path)
    summary = run_pipeline(s, fixtures=FIXTURES, use_ai=False, use_rendercv=False,
                           store=store)
    app = create_app(s, static_dir=Path("/nonexistent"),
                     task_command=[sys.executable, "-c", "pass"])
    with TestClient(app) as c:
        yield c, login(c), store, summary.matches[0].key
