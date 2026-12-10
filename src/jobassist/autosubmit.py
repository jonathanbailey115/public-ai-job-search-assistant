"""Optional server-side auto-submit (Milestone D). Off unless APPLY_AUTOSUBMIT=1.

Two steps, each a separate command started from the dashboard:

  apply-dry-run KEY       open the hosted form in headless Chromium, fill it from the kit,
                          take screenshots, close WITHOUT submitting.
  apply-submit KEY ID     only after the user pressed "Approve & submit" on that dry run
                          (within 30 minutes): fill again, check nothing changed, press the
                          form's submit button once, and confirm the thank-you page.

Hard rules (each one aborts to "handed_over"; the kit stays usable for filling by hand):
  - Greenhouse, Lever and Ashby hosted forms only; never LinkedIn, Indeed or Handshake;
  - the kit must be "ready" (every required answer present and approved);
  - any CAPTCHA or bot challenge on the page, visible or not, stops it: they are never
    solved or bypassed;
  - an email-code prompt, login wall or unknown required field stops it;
  - the live values must match the approved dry run exactly;
  - one live submission per 5 minutes, APPLY_MAX_PER_DAY per day, never twice for the same
    job (or the same company and title within 90 days), and never retried automatically.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path

from .applykit import FILLABLE_ATS, NEVER_AUTOMATE
from .config import Settings
from .db import Store, now

log = logging.getLogger("jobassist.autosubmit")

APPROVAL_TTL = timedelta(minutes=30)
MIN_GAP = timedelta(minutes=5)
CONFIRM_RE = re.compile(r"thank you for (applying|your application|your interest)|"
                        r"application (has been |was )?(submitted|received)|"
                        r"we.?ve received your application|successfully submitted", re.I)
EMAIL_CODE_RE = re.compile(r"verification code|enter the code|check your email for a code|"
                           r"security code", re.I)
SUBMIT_SELECTORS = {
    "greenhouse": ['button[type="submit"]:has-text("Submit")', 'button:has-text("Submit '
                                                               'application")'],
    "lever": ["#btn-submit", 'button[type="submit"]:has-text("Submit")'],
    "ashby": ['button:has-text("Submit Application")', 'button[type="submit"]'],
}


class Refused(Exception):
    """A rule says no; the message is shown to the user."""


def preflight(store: Store, settings: Settings, key: str) -> dict:
    """The kit, if every rule allows a server run for this job; raises Refused otherwise."""
    if not settings.apply_autosubmit:
        raise Refused("Auto-submit is off (APPLY_AUTOSUBMIT=0).")
    kit = store.get_kit(key)
    if kit is None:
        raise Refused("Build the apply kit first.")
    if kit["ats"] in NEVER_AUTOMATE or kit["ats"] not in FILLABLE_ATS:
        raise Refused(f"Auto-submit only works on Greenhouse, Lever and Ashby forms, not "
                      f"{kit['ats']}.")
    if kit.get("captcha") is True:
        raise Refused("This form has a CAPTCHA, so it can't be auto-submitted. Use "
                      "'Fill in my browser' instead.")
    if kit["status"] != "ready":
        raise Refused("Answer and approve every field in the kit first.")
    app = store.get_application(key) or {}
    if app.get("status") in ("applied", "interviewing", "assessment", "offer", "rejected"):
        raise Refused("You've already applied to this job.")
    if any(a["outcome"] == "submitted" for a in store.attempts_for(key)):
        raise Refused("This job was already submitted.")
    posting = store.get_posting(key) or {}
    for other in store.all_applications():
        if (other["posting_key"] != key and other.get("company") == posting.get("company")
                and other.get("title") == posting.get("title")
                and other.get("applied_at")
                and now() - other["applied_at"] < timedelta(days=90)):
            raise Refused("You applied to the same company and title in the last 90 days.")
    return kit


def _browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise Refused("The server image has no browser. Rebuild with INSTALL_BROWSER=1 "
                      "(see docs/APPLYING.md).") from e
    try:
        from jobassist_fill.filler import fill_form, page_has_captcha
    except ImportError as e:
        raise Refused("The form filler isn't installed in the image.") from e
    return sync_playwright, fill_form, page_has_captcha


def _files(store: Store, key: str) -> dict[str, Path]:
    app = store.get_application(key) or {}
    out = {}
    for kind, col in (("resume", "resume_path"), ("cover_letter", "cover_letter_path")):
        p = app.get(col)
        if p and Path(p).exists():
            out[kind] = Path(p)
    return out


def _shot_dir(settings: Settings, key: str, attempt: int) -> Path:
    d = Path(settings.db_path).parent / "apply" / key / str(attempt)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _blockers(page, page_has_captcha) -> str | None:
    if page_has_captcha(page):
        return "captcha"
    try:
        body = page.inner_text("body")[:20000]
    except Exception:
        body = ""
    if EMAIL_CODE_RE.search(body):
        return "email code"
    if re.search(r"\b(sign in|log in) to (apply|continue)\b", body, re.I):
        return "login wall"
    return None


def dry_run(store: Store, settings: Settings, key: str) -> dict:
    kit = preflight(store, settings, key)
    sync_playwright, fill_form, page_has_captcha = _browser()
    attempt = store.add_attempt(key, "dry_run", device="server")
    shots: list[str] = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(kit["form_url"], wait_until="networkidle", timeout=60_000)
            blocker = _blockers(page, page_has_captcha)
            if blocker:
                if blocker == "captcha":
                    store.set_kit_captcha(key, True)
                browser.close()
                store.finish_attempt(attempt, outcome="handed_over", abort_reason=blocker)
                return {"attempt": attempt, "outcome": "handed_over", "reason": blocker}
            result = fill_form(page, kit, _files(store, key))
            d = _shot_dir(settings, key, attempt)
            page.screenshot(path=str(d / "filled.png"), full_page=True)
            shots.append(str((d / "filled.png").relative_to(Path(settings.db_path).parent)))
            browser.close()
    except Exception as e:  # noqa: BLE001 - every failure hands over, nothing submitted
        store.finish_attempt(attempt, outcome="aborted", abort_reason=f"{type(e).__name__}")
        return {"attempt": attempt, "outcome": "aborted", "reason": type(e).__name__}
    store.set_kit_captcha(key, False)
    ok = not result.unfilled and not result.skipped
    store.finish_attempt(attempt, outcome="filled" if ok else "handed_over",
                         abort_reason=None if ok else "some fields couldn't be filled",
                         filled=result.filled, unfilled=result.unfilled + result.skipped,
                         values_hash=result.values_hash, screenshots=shots)
    return {"attempt": attempt, "outcome": "filled" if ok else "handed_over",
            "unfilled": result.unfilled + result.skipped}


def check_live_allowed(store: Store, settings: Settings, key: str, dry_id: int) -> dict:
    kit = preflight(store, settings, key)
    dry = store.get_attempt(dry_id)
    if not dry or dry["posting_key"] != key or dry["mode"] != "dry_run":
        raise Refused("That dry run doesn't belong to this job.")
    if dry["outcome"] != "filled":
        raise Refused("The dry run didn't fill every field.")
    if not dry.get("approved_at") or now() - dry["approved_at"] > APPROVAL_TTL:
        raise Refused("Approve the dry run again (approvals last 30 minutes).")
    recent = store.live_attempts_since(now() - timedelta(days=1))
    if any(now() - a["started"] < MIN_GAP for a in recent):
        raise Refused("One auto-submit every 5 minutes; try again shortly.")
    if len(recent) >= settings.apply_max_per_day:
        raise Refused(f"Daily limit reached ({settings.apply_max_per_day}).")
    return kit | {"dry": dry}


def live_submit(store: Store, settings: Settings, key: str, dry_id: int) -> dict:
    kit = check_live_allowed(store, settings, key, dry_id)
    dry = kit.pop("dry")
    sync_playwright, fill_form, page_has_captcha = _browser()
    attempt = store.add_attempt(key, "live", device="server", approved_at=dry["approved_at"])
    shots: list[str] = []

    def finish(outcome: str, reason: str | None = None, **extra) -> dict:
        store.finish_attempt(attempt, outcome=outcome, abort_reason=reason,
                             screenshots=shots, **extra)
        return {"attempt": attempt, "outcome": outcome, "reason": reason}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.goto(kit["form_url"], wait_until="networkidle", timeout=60_000)
            blocker = _blockers(page, page_has_captcha)
            if blocker:
                browser.close()
                return finish("handed_over", blocker)
            result = fill_form(page, kit, _files(store, key))
            if result.values_hash != dry.get("values_hash"):
                browser.close()
                return finish("handed_over", "answers changed since the approved dry run")
            if result.unfilled or result.skipped:
                browser.close()
                return finish("handed_over", "some fields couldn't be filled")
            d = _shot_dir(settings, key, attempt)
            page.screenshot(path=str(d / "before-submit.png"), full_page=True)
            shots.append(str((d / "before-submit.png").relative_to(
                Path(settings.db_path).parent)))
            button = None
            for sel in SUBMIT_SELECTORS.get(kit["ats"], []):
                loc = page.locator(sel)
                if loc.count() == 1:
                    button = loc
                    break
            if button is None:
                browser.close()
                return finish("handed_over", "couldn't find exactly one submit button")
            button.click()
            try:
                page.wait_for_function(
                    "re => new RegExp(re, 'i').test(document.body.innerText)",
                    arg=CONFIRM_RE.pattern, timeout=30_000)
                confirmed = True
            except Exception:
                confirmed = False
            page.screenshot(path=str(d / "after-submit.png"), full_page=True)
            shots.append(str((d / "after-submit.png").relative_to(
                Path(settings.db_path).parent)))
            blocker = _blockers(page, page_has_captcha)
            browser.close()
    except Exception as e:  # noqa: BLE001
        # We may or may not have clicked submit: never retry, tell the user to check email.
        return finish("submit_failed", f"{type(e).__name__}; check your email before "
                                       "trying again")
    if confirmed:
        store.set_status(key, "applied", "submitted by the server after your approval")
        return finish("submitted", None, filled=result.filled,
                      values_hash=result.values_hash)
    reason = ("a CAPTCHA appeared after submit" if blocker == "captcha"
              else "no confirmation page; check your email before trying again")
    return finish("submit_failed", reason)


def _notify(settings: Settings, text: str) -> None:
    if settings.discord_webhook_url:
        from .notify import send_alert

        send_alert(settings.discord_webhook_url, text)


def cmd_dry_run(settings: Settings, key: str) -> int:
    store = Store(settings.db_path)
    try:
        res = dry_run(store, settings, key)
    except Refused as e:
        print(f"Not run: {e}")
        return 1
    print(f"Dry run {res['attempt']}: {res['outcome']}"
          + (f" ({res.get('reason')})" if res.get("reason") else ""))
    return 0


def cmd_submit(settings: Settings, key: str, attempt: int) -> int:
    store = Store(settings.db_path)
    try:
        res = live_submit(store, settings, key, attempt)
    except Refused as e:
        print(f"Not submitted: {e}")
        return 1
    posting = store.get_posting(key) or {}
    name = f"{posting.get('company')} - {posting.get('title')}"
    if res["outcome"] == "submitted":
        _notify(settings, f"✅ Submitted: {name}.")
    else:
        _notify(settings, f"✋ Needs you: {name} ({res.get('reason')}).")
    print(f"Live attempt {res['attempt']}: {res['outcome']}"
          + (f" ({res.get('reason')})" if res.get("reason") else ""))
    return 0
