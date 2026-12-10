"""Command-line entry point and the daily pipeline.

  jobassist run                 full run: collect, filter, score, tailor, render, Discord
  jobassist run --dry-run       same, but nothing is saved and Discord is not posted
  jobassist run --fixtures DIR  use saved sample feeds instead of the internet
  jobassist collect             only collect and store new postings (no Claude)
  jobassist render-test         render a sample resume to check PDFs work
  jobassist profile-check       validate data/profile.yaml and show what is usable
  jobassist tailor-one KEY      (re)build the resume for one posting (dashboard "Regenerate")
  jobassist cover-letter KEY    write the cover letter for one posting
  jobassist dashboard           start the web dashboard (see README)
  jobassist dashboard-hash      make the DASHBOARD_PASSWORD_HASH value for .env
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import yaml

from .collectors import (
    SIMPLIFY_READMES,
    Fetcher,
    collect_adzuna,
    collect_ashby,
    collect_greenhouse,
    collect_icims,
    collect_jsearch,
    collect_lever,
    collect_simplify,
    collect_usajobs,
    collect_workday,
    detect_board,
    parse_ashby,
    parse_greenhouse,
    parse_lever,
    parse_simplify_readme,
)
from .collectors.base import reset_run_throttle
from .config import Settings, apply_overrides, load_settings
from .coverletter import (
    ClaudeCoverWriter,
    asks_for_cover_letter,
    check_letter,
    heuristic_letter,
    render_letter,
)
from .db import Store
from .enrich import Enricher, is_thin, merge_board_duplicates
from .factcheck import apply_factcheck
from .filters import (
    ROLE_PRIORITY,
    RULES_VERSION,
    CoOpRules,
    apply_filters,
    co_op_check,
    how_heard,
)
from .keyexpiry import AUTH_FAILED_MESSAGE, key_status
from .keywords import KeywordExtractor, extract_keywords, heuristic_keywords, keyword_report
from .llm import AuthFailed, Budget, BudgetExceeded, Claude
from .locations import load_commute_rules
from .models import Posting, ScoreResult
from .notify import (
    Match,
    RunSummary,
    format_text,
    send_alert,
    send_discord,
    summary_to_dict,
)
from .profile import Profile, load_profile
from .render import output_dir_for, render_one_page, slugify
from .runlock import Busy, run_lock
from .scoring import ClaudeScorer, heuristic_score
from .tailor import ClaudeTailor, ensure_all_jobs, heuristic_tailor
from .verify import Net, verify

log = logging.getLogger("jobassist")

COLLECTORS = {"greenhouse": collect_greenhouse, "lever": collect_lever, "ashby": collect_ashby,
              "workday": collect_workday, "icims": collect_icims}
# Sites searched by keyword (rate-limited hosts): learned ones are searched for "intern" only
# and rotated, MAX_LEARNED_ATS_BOARDS per run.
KEYWORD_ATS = {"workday", "icims"}
SEED_FILES = {"workday": "workday.yaml", "icims": "icims.yaml"}


# ------------------------------------------------------------------ collecting
def seed_boards(store: Store, boards_path: Path) -> None:
    files = [boards_path] + [boards_path.parent / f for f in SEED_FILES.values()]
    for path in files:
        if not path.exists():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for ats in COLLECTORS:
            for item in data.get(ats) or []:
                if isinstance(item, str):
                    item = {"slug": item}
                store.add_board(ats, item["slug"], item.get("company"), "seed")


def workday_term_for_run(now: datetime | None = None) -> str:
    """Rotate Workday search words across runs (twice a day): intern, co-op, help desk."""
    from .collectors.workday import DEFAULT_SEARCHES

    now = now or datetime.now(UTC)
    half_days = int(now.timestamp() // 43200)
    return DEFAULT_SEARCHES[half_days % len(DEFAULT_SEARCHES)]


def pick_boards(store: Store, boards: list, max_learned: int) -> list:
    """All seed boards and Greenhouse/Lever/Ashby boards, plus the `max_learned` learned
    Workday/iCIMS sites that were polled longest ago (never-polled first)."""
    polled = store.last_polled()
    keep, learned_kw = [], []
    for b in boards:
        ats, slug, _company, origin = b
        if ats in KEYWORD_ATS and origin == "learned":
            learned_kw.append(b)
        else:
            keep.append(b)
    learned_kw.sort(key=lambda b: (polled.get((b[0], b[1])) is not None,
                                   polled.get((b[0], b[1])) or 0))
    return keep + learned_kw[:max(0, max_learned)]


def load_searches(path: Path) -> dict:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def collect_searches(settings: Settings, store: Store, summary: RunSummary,
                     fetcher: Fetcher) -> list[Posting]:
    """Optional keyword/location search APIs; each runs only when its key is set."""
    cfg = load_searches(settings.searches_path)
    out: list[Posting] = []
    if settings.adzuna_app_id and settings.adzuna_app_key and cfg.get("adzuna"):
        got, calls = collect_adzuna(fetcher, settings.adzuna_app_id, settings.adzuna_app_key,
                                    cfg["adzuna"])
        _count_search(summary, "adzuna", got, calls, fetcher)
        out += got
    js = cfg.get("jsearch") or {}
    if settings.jsearch_api_key and js.get("queries"):
        month = date.today().strftime("%Y-%m")
        key = f"counter.jsearch.{month}"
        used = int(store.get_settings().get(key) or 0)
        allowed = min(int(js.get("max_per_run", 3)),
                      max(0, settings.jsearch_monthly_requests - used))
        queries = js["queries"]
        start = used % len(queries)  # rotate so every query gets its turn across runs
        ordered = queries[start:] + queries[:start]
        got, calls = collect_jsearch(fetcher, settings.jsearch_api_key,
                                     settings.jsearch_provider, ordered, allowed)
        store.put_setting(key, str(used + calls))
        _count_search(summary, "jsearch", got, calls, fetcher)
        out += got
    if settings.usajobs_api_key and settings.usajobs_email and cfg.get("usajobs"):
        got, calls = collect_usajobs(fetcher, settings.usajobs_api_key, settings.usajobs_email,
                                     cfg["usajobs"])
        _count_search(summary, "usajobs", got, calls, fetcher)
        out += got
    return out


def _count_search(summary: RunSummary, name: str, got: list, calls: int,
                  fetcher: Fetcher) -> None:
    stats = summary.sources[name]
    stats.boards += calls  # "boards" = queries for search sources
    stats.postings += len(got)
    if calls and not got and fetcher.last_status not in (200, None):
        stats.failed += 1


def collect_live(settings: Settings, store: Store, summary: RunSummary,
                 max_boards: int = 400) -> list[Posting]:
    fetcher = Fetcher(delay_seconds=settings.http_delay_seconds)
    postings: list[Posting] = []
    try:
        simplify = collect_simplify(fetcher)
        if not simplify:
            summary.sources["simplify"].failed += 1
        summary.learned_boards += learn_boards(store, simplify)
        boards, paused = store.boards_to_poll()
        summary.boards_paused = paused
        boards = pick_boards(store, boards, settings.max_learned_ats_boards)
        rate_limited: dict[str, int] = {}
        for ats, slug, company, origin in boards[:max_boards]:
            stats = summary.sources[ats]
            stats.boards += 1
            if ats in KEYWORD_ATS and origin == "learned":
                mod = collect_workday if ats == "workday" else collect_icims
                got = mod(fetcher, slug, company, searches=("intern",), max_pages=2)
            elif ats == "workday":
                # Workday throttles hard: one search word per site per run, rotating
                got = collect_workday(fetcher, slug, company,
                                      searches=(workday_term_for_run(),), max_pages=2)
            else:
                got = COLLECTORS[ats](fetcher, slug, company)
            if fetcher.last_status == 200:
                store.record_board_result(ats, slug, not_found=False)
            elif fetcher.last_status == 429:
                # this site rate-limited us: not its fault; it is tried again next run
                rate_limited[ats] = rate_limited.get(ats, 0) + 1
            else:
                stats.failed += 1
                summary.failed_boards.append(f"{ats}/{slug}"
                                             + (f" (HTTP {fetcher.last_status})"
                                                if fetcher.last_status else " (no reply)"))
                if fetcher.last_status == 404:
                    store.record_board_result(ats, slug, not_found=True)
            stats.postings += len(got)
            postings.extend(got)
        for ats, n in rate_limited.items():
            summary.errors.append(f"{ats}: {n} site(s) skipped after rate limiting "
                                  "(HTTP 429); retried next run")
        summary.sources["simplify"].postings += len(simplify)
        summary.sources["simplify"].boards += len(SIMPLIFY_READMES)
        postings.extend(collect_searches(settings, store, summary, fetcher))
        postings.extend(simplify)  # after the boards, so full API descriptions win dedupe
    finally:
        # board failures are listed per board in failed_boards; keep the rest as errors
        board_hosts = ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com",
                       "/wday/cxs/", ".icims.com/jobs/search")
        summary.errors.extend([e for e in fetcher.errors
                               if not any(h in e for h in board_hosts)][:20])
        fetcher.close()
    return postings


def collect_fixtures(folder: Path, store: Store, summary: RunSummary) -> list[Posting]:
    out: list[Posting] = []
    gh = folder / "greenhouse_jobs.json"
    if gh.exists():
        out += parse_greenhouse(json.loads(gh.read_text()), "examplehealth", "Example Health")
    lv = folder / "lever_postings.json"
    if lv.exists():
        out += parse_lever(json.loads(lv.read_text()), "examplesoft", "ExampleSoft")
    ab = folder / "ashby_jobs.json"
    if ab.exists():
        out += parse_ashby(json.loads(ab.read_text()), "exampleai", "ExampleAI")
    simplify: list[Posting] = []
    for name, term in (("simplify_readme.md", "Summer 2027"), ("simplify_offseason.md", None)):
        f = folder / name
        if f.exists():
            simplify += parse_simplify_readme(f.read_text(encoding="utf-8"), term)
    summary.learned_boards += learn_boards(store, simplify)
    return out + simplify


def learn_boards(store: Store, postings: list[Posting]) -> int:
    learned = 0
    for p in postings:
        hit = detect_board(p.url)
        if hit and store.add_board(hit[0], hit[1], p.company, "learned"):
            learned += 1
    return learned


def is_claude_score(result) -> bool:
    return not str(result.model or "").startswith("heuristic")


def job_identity(p: Posting) -> str:
    """Company + title, normalized: the same job listed on two domains maps to one key."""
    norm = lambda t: re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()  # noqa: E731
    return f"{norm(p.company)}|{norm(p.title)}"


def unique_jobs(items: list) -> list:
    """Keep the first of several (posting, ...) tuples that are the same job."""
    seen: set[str] = set()
    out = []
    for item in items:
        k = job_identity(item[0])
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


def dedupe(postings: list[Posting]) -> list[Posting]:
    """Drop repeats: the same URL, or the same company + title + location found through
    another source (e.g. a Workday job that Adzuna or JSearch also lists). The first copy
    wins, and collectors run in order of description quality: company boards, then search
    APIs, then SimplifyJobs. SimplifyJobs rows are only de-duplicated by URL here; the
    enrichment step merges them into their board copy (keeping the Summer 2027 term)."""
    seen: set[str] = set()
    out = []
    for p in postings:
        ident = job_identity(p) + "|" + re.sub(r"[^a-z]+", " ", (p.location or "").lower()).strip()
        if p.key in seen or (p.source != "simplify" and ident in seen):
            continue
        seen.add(p.key)
        if p.source != "simplify":
            seen.add(ident)
        out.append(p)
    return out


# ------------------------------------------------------------- shared helpers
def filter_details(f) -> dict:
    """What the dashboard shows about a posting's filters (stored with each score)."""
    return {k: getattr(f, k) for k in (
        "job_type", "location_class", "commute_minutes", "role_family", "needs_housing",
        "work_mode", "hybrid_option", "housing_support", "nearby_state", "pay_min_hourly",
        "pay_max_hourly", "pay_note")}


def posting_from_row(row: dict) -> Posting:
    return Posting(source=row["source"], company=row["company"], title=row["title"],
                   url=row["url"], location=row.get("location") or "",
                   description=row.get("description") or "")


def verify_backlog(store: Store, settings: Settings, net, summary=None) -> int:
    """Verify listings kept before Verify existed (or never checked). Likely fakes are
    skipped with the reasons as the note. Returns how many were skipped."""
    hidden = 0
    for key in store.unverified_open(settings.verify_backfill_per_run):
        row = store.get_posting(key)
        if row is None:
            continue
        v = verify(posting_from_row(row), net, settings.blocked_hosts)
        store.set_verify(key, v.to_dict())
        if v.level == "fake":
            store.set_status(key, "skipped", "Verify: likely fake (" + "; ".join(v.reasons)
                             + ")")
            hidden += 1
    if summary is not None:
        summary.likely_fake += hidden
    return hidden


def make_filters(settings: Settings, profile: Profile, commute):
    answers = profile.standard_answers
    floor = settings.pay_floor_hourly or float(answers.get("pay_floor_hourly") or 15.0)
    preferred = (settings.pay_preferred_hourly
                 or float(answers.get("pay_preferred_min_hourly") or 16.0))

    def filters_for(p: Posting):
        return apply_filters(p, max_age_days=settings.max_posting_age_days, commute=commute,
                             pay_floor=floor, pay_preferred=preferred,
                             blocked_hosts=settings.blocked_hosts)
    return filters_for


class AI:
    """Claude objects for one run, switched off for the rest of the run on auth failure."""

    def __init__(self, settings: Settings, profile: Profile, budget: Budget | None,
                 use_ai: bool, claude_client=None, on_auth_failed=None):
        self.claude = (Claude(settings.anthropic_api_key, budget, client=claude_client)
                       if (use_ai and settings.has_api_key and budget is not None) else None)
        self.scorer = (ClaudeScorer(self.claude, profile, settings.scoring_model)
                       if self.claude else None)
        self.tailor = (ClaudeTailor(self.claude, profile, settings.tailor_model)
                       if self.claude else None)
        self.cover = (ClaudeCoverWriter(self.claude, profile, settings.tailor_model)
                      if self.claude else None)
        self.keywords = (KeywordExtractor(self.claude, settings.scoring_model)
                         if self.claude else None)
        self.ok = self.claude is not None
        self._on_auth_failed = on_auth_failed

    def auth_failed(self) -> None:
        self.ok = False
        if self._on_auth_failed:
            self._on_auth_failed()


def write_cover_letter(p: Posting, f, co_op: str | None, profile: Profile, settings: Settings,
                       ai: AI, errors: list[str], out_dir: Path, name: str):
    """Write, fact-check and render a cover letter. Returns (letter, pdf path or None)."""
    letter = None
    if ai.ok and ai.cover:
        try:
            letter = ai.cover.write(p, f, co_op)
        except AuthFailed:
            ai.auth_failed()
        except BudgetExceeded as e:
            errors.append(str(e))
            ai.ok = False
        except Exception as e:
            errors.append(f"cover letter {p.company}: {type(e).__name__}")
            log.exception("cover letter failed")
    letter = (check_letter(letter, p, f, profile, co_op) if letter is not None
              else heuristic_letter(p, f, profile, co_op))
    pdf = None
    try:
        pdf = str(render_letter(letter.text, profile, out_dir / f"{name}-cover-letter.pdf"))
    except Exception as e:
        errors.append(f"cover letter PDF {p.company}: {type(e).__name__}")
        log.exception("cover letter PDF failed")
    return letter, pdf


def prepare_application(p: Posting, f, result: ScoreResult, *, profile: Profile,
                        settings: Settings, store: Store, ai: AI, out_dir: Path,
                        use_rendercv: bool, errors: list[str],
                        force_cover_letter: bool = False) -> Match:
    """Tailor, fact-check and render the resume (and a cover letter when the posting asks
    for one), save it as a prepared application and return the Discord/dashboard match."""
    # ATS keywords first, so tailoring can use the posting's wording for skills the user has
    keywords, kw_method = heuristic_keywords(p), "heuristic"
    if ai.ok and ai.keywords:
        try:
            keywords, kw_method = extract_keywords(p, ai.keywords)
        except AuthFailed:
            ai.auth_failed()
        except BudgetExceeded as e:
            errors.append(str(e))
            ai.ok = False
    resume = None
    if ai.ok and ai.tailor:
        try:
            resume = ai.tailor.tailor(p, f, keywords)
        except AuthFailed:
            ai.auth_failed()
        except BudgetExceeded as e:
            errors.append(str(e))
            ai.ok = False
        except Exception as e:
            errors.append(f"tailor {p.company}: {type(e).__name__}")
            log.exception("tailoring failed")
    if resume is None:
        resume = heuristic_tailor(p, f, profile)
    audit = ai.claude if (ai.ok and settings.llm_factcheck and resume.model != "heuristic") \
        else None
    try:
        checked = apply_factcheck(resume, profile, audit, settings.scoring_model)
    except AuthFailed:
        ai.auth_failed()
        checked = apply_factcheck(resume, profile)
    resume = ensure_all_jobs(checked, profile)
    name = f"{slugify(f'{p.company}-{p.title}', 50)}-{p.key[:6]}"
    rendered = render_one_page(resume, profile, out_dir, name, use_rendercv=use_rendercv)
    notes_path = out_dir / f"{name}.notes.txt"
    notes_path.write_text(
        f"{p.title} - {p.company}\n{p.url}\nScore {result.score}/5: {result.reason}\n"
        f"Co-op: {result.co_op} - {result.co_op_reason}\n"
        f"How you heard about it: {how_heard(p, profile.standard_answers)}\n"
        + (f"Listed pay: about ${f.pay_min_hourly:.2f}-${f.pay_max_hourly:.2f}/hr\n"
           if f.pay_max_hourly is not None else "")
        + f"Resume by: {resume.model}; "
        f"PDF engine: {rendered.get('engine')}\n\nFact-check notes:\n"
        + ("\n".join(f"- {n}" for n in resume.notes) or "- none") + "\n",
        encoding="utf-8")
    store.add_application(p.key, "prepared", rendered.get("pdf"), rendered.get("yaml"),
                          resume.notes, score=result.score, reason=result.reason)
    report = keyword_report(p, resume, profile, keywords, kw_method)
    store.update_application(p.key, keywords_json=report)
    with notes_path.open("a", encoding="utf-8") as fh:
        fh.write(f"\nATS keywords ({kw_method}): {report['coverage']}% on the resume; "
                 f"missing: {', '.join(k['term'] for k in report['missing']) or 'none'}\n")
    cover_pdf = None
    if force_cover_letter or asks_for_cover_letter(p.description):
        letter, cover_pdf = write_cover_letter(p, f, result.co_op, profile, settings, ai,
                                               errors, out_dir, name)
        store.update_application(p.key, cover_letter_text=letter.text,
                                 cover_letter_path=cover_pdf, cover_letter_notes=letter.notes)
    return Match(company=p.company, title=p.title, url=p.url, location=p.location,
                 score=result.score, reason=result.reason, co_op=result.co_op,
                 strengths=result.strengths, gaps=result.gaps,
                 co_op_reason=result.co_op_reason, needs_housing=f.needs_housing,
                 pdf=rendered.get("pdf"), notes=resume.notes, key=p.key,
                 cover_letter=cover_pdf)


def posting_from_db(store: Store, key: str) -> Posting | None:
    row = store.get_posting(key)
    if row is None:
        return None
    try:
        p = Posting.model_validate(json.loads(row["raw"] or "{}"))
    except Exception:
        p = Posting(source=row["source"], company=row["company"], title=row["title"],
                    url=row["url"])
    if row.get("description"):
        p = p.model_copy(update={"description": row["description"]})
    return p


def dashboard_overrides(settings: Settings, store: Store | None) -> Settings:
    try:
        if not store:
            return settings
        stored = store.get_settings()
        blocked = tuple(h for h in (stored.get("blocked_hosts") or "").split() if h)
        return replace(apply_overrides(settings, stored), blocked_hosts=blocked)
    except Exception:  # a missing or old database must never stop a run
        return settings


# --------------------------------------------------------------------- pipeline
def run_pipeline(settings: Settings, *, dry_run: bool = False, fixtures: Path | None = None,
                 use_ai: bool = True, use_rendercv: bool = True,
                 store: Store | None = None,
                 alert: Callable[[str], None] | None = None,
                 claude_client=None, enrich_fetcher: Fetcher | None = None,
                 usage_store: Store | None = None) -> RunSummary:
    reset_run_throttle()
    profile = load_profile(settings.profile_path)
    store = store or Store(":memory:" if dry_run else settings.db_path)
    # Settings changed in the dashboard live in the real database, dry run or not
    settings = dashboard_overrides(
        settings, store if not dry_run else (Store(settings.db_path)
                                             if Path(settings.db_path).exists() else None))
    summary = RunSummary(dry_run=dry_run, dashboard_url=settings.dashboard_url)
    rules = CoOpRules.from_dict(profile.raw.get("co_op"))
    commute = load_commute_rules(settings.locations_path, settings.max_commute_minutes)
    seed_boards(store, settings.boards_path)

    def raise_alert(text: str, key: str | None = None) -> None:
        if key and store.alert_sent(key):
            return
        summary.alerts.append(text)
        if alert:
            alert(text)
        if key and not dry_run:
            store.mark_alert(key)

    # API key expiry ----------------------------------------------------------
    status = key_status(settings.anthropic_key_expires)
    if settings.has_api_key:
        summary.key_status = status.summary
        if use_ai and status.level in ("warn", "expired"):
            raise_alert(status.message(), status.alert_key)

    raw = (collect_fixtures(fixtures, store, summary) if fixtures
           else collect_live(settings, store, summary))
    raw, summary.merged = merge_board_duplicates(dedupe(raw))
    summary.collected = len(raw)
    summary.new = sum(1 for p in raw if store.add_posting_if_new(p))

    # Claude setup ---------------------------------------------------------
    # Spend is always recorded in the real database, dry run or not, so the monthly cap
    # counts every dollar.
    will_call_claude = use_ai and settings.has_api_key
    if usage_store is None:
        usage_store = (Store(settings.db_path) if dry_run and will_call_claude else store)
    budget = Budget(run_cap=settings.run_budget_usd, month_spent=usage_store.month_spend(),
                    month_cap=settings.monthly_budget_usd,
                    on_usage=lambda **u: usage_store.add_usage(
                        u["model"], u["purpose"], u["input_tokens"], u["output_tokens"],
                        u["cache_read"], u["cache_write"], u["cost"]))
    def on_auth_failed() -> None:
        if not summary.auth_failed:
            summary.auth_failed = True
            raise_alert(AUTH_FAILED_MESSAGE)

    ai = AI(settings, profile, budget, will_call_claude, claude_client, on_auth_failed)
    scorer = ai.scorer
    filters_for = make_filters(settings, profile, commute)
    swept = store.skip_postings_on_hosts(settings.blocked_hosts)
    if swept:
        log.info("skipped %d listed jobs on blocked sites", len(swept))
    verify_fetcher = None if fixtures else Fetcher(settings.http_delay_seconds)
    net = Net(verify_fetcher, store, settings.verify_max_lookups) if verify_fetcher else None
    verdicts: dict[str, dict] = {}

    def check_real(p: Posting, f) -> bool:
        """Verify the job; a likely fake is recorded as filtered out. True to keep it."""
        v = verify(p, net, settings.blocked_hosts)
        verdicts[p.key] = v.to_dict()
        if v.level != "fake":
            return True
        summary.likely_fake += 1
        f.reasons.append("Verify: likely fake (" + "; ".join(v.reasons) + ")")
        f.keep = False
        record_filtered(p, f)
        store.set_verify(p.key, v.to_dict())
        return False

    def record_filtered(p: Posting, f) -> None:
        store.add_score(p.key, kept=0, filter_reasons=f.reasons, job_type=f.job_type,
                        role_family=f.role_family, location_class=f.location_class,
                        needs_housing=int(f.needs_housing), rules_version=RULES_VERSION,
                        details=filter_details(f))

    # Which postings need a decision this run? Anything collected now that has no result
    # under the current RULES_VERSION. A heuristic-only score counts as done only while
    # Claude is unavailable, so those postings get a real score once a key works.
    pending = []
    for p in raw:
        prev = store.latest_score(p.key, RULES_VERSION)
        if prev is None or (prev["kept"] and prev["model"] == "heuristic" and ai.ok):
            pending.append(p)
    summary.pending = len(pending)

    # filter, enrich thin listings, filter again -------------------------------------
    first_pass = []
    for p in pending:
        f = filters_for(p)
        if not f.keep:
            record_filtered(p, f)
            continue
        first_pass.append((p, f, heuristic_score(p, f, co_op_check(p, f, rules), profile)))
    first_pass.sort(key=lambda c: -c[2].score)

    enricher = Enricher(store, enrich_fetcher if enrich_fetcher is not None
                        else (None if fixtures else Fetcher(settings.http_delay_seconds)),
                        max_fetches=settings.enrich_max_per_run,
                        time_budget_s=settings.enrich_time_budget_minutes * 60)
    candidates = []
    try:
        for p, f, _pre in first_pass:
            enriched = enricher.enrich(p)
            if enriched:
                f = filters_for(p)  # pay, work mode, housing and role from the full text
                if not f.keep:
                    record_filtered(p, f)
                    continue
            if not check_real(p, f):
                continue
            coop = co_op_check(p, f, rules)
            candidates.append((p, f, coop, heuristic_score(p, f, coop, profile),
                               enriched or not is_thin(p)))
    finally:
        if enricher.fetcher is not None and enrich_fetcher is None:
            errs = enricher.fetcher.errors
            summary.errors.extend(errs[:15])
            if len(errs) > 15:
                summary.errors.append(f"...and {len(errs) - 15} more enrichment errors")
            enricher.fetcher.close()
    summary.enrich = enricher.stats
    try:
        verify_backlog(store, settings, net, summary)
    finally:
        if verify_fetcher is not None:
            verify_fetcher.close()
    summary.kept = len(candidates)
    for c in candidates:
        fam = c[1].role_family
        summary.role_mix[fam] = summary.role_mix.get(fam, 0) + 1
    # Best first; among equals prefer full descriptions, co-op-likely roles and the four
    # target fields, so Claude's limited scoring budget goes where it matters.
    candidates.sort(key=lambda c: (-c[3].score, not c[4],
                                   {"likely": 0, "check": 1, "no": 2}[c[2].status],
                                   ROLE_PRIORITY.get(c[1].role_family, 0) < 3))

    # score -------------------------------------------------------------------
    scored: list[tuple[Posting, object, object, ScoreResult]] = []
    ai_calls = 0
    for p, f, coop, pre, _full in candidates:
        result = pre
        if ai.ok and scorer and ai_calls < settings.max_scored_per_run and pre.score >= 2:
            ai_calls += 1
            try:
                result = scorer.score(p, f, coop)
                summary.scored_by_ai += 1
            except AuthFailed:
                ai.auth_failed()
            except BudgetExceeded as e:
                summary.errors.append(str(e))
                ai.ok = False
            except Exception as e:  # one bad call shouldn't stop the run
                summary.errors.append(f"score {p.company}: {type(e).__name__}")
                log.exception("scoring failed")
        elif ai.ok and scorer and pre.score >= 2:
            summary.left_for_later += 1  # stays "heuristic", so the next run scores it
        elif ai.ok and scorer:
            # too weak to spend a Claude call on; record it as decided for these rules
            result = pre.model_copy(update={"model": "heuristic-low"})
        store.add_score(p.key, kept=1, filter_reasons=f.reasons, job_type=f.job_type,
                        role_family=f.role_family, location_class=f.location_class,
                        needs_housing=int(f.needs_housing), score=result.score,
                        reason=result.reason, strengths=result.strengths, gaps=result.gaps,
                        co_op=result.co_op,
                        co_op_reason=result.co_op_reason, model=result.model,
                        rules_version=RULES_VERSION,
                        details={**filter_details(f), "verify": verdicts.get(p.key)})
        scored.append((p, f, coop, result))

    # Score spread of Claude's scores this run (keyword-only scores are not counted)
    for _p, _f, _c, r in scored:
        if is_claude_score(r):
            summary.score_spread[r.score] = summary.score_spread.get(r.score, 0) + 1

    # Worth a look: Claude's good-but-not-great matches (3/5), listed without a resume.
    # Keyword-only 3s are left out: they haven't been read by Claude yet.
    looks = [s for s in scored if s[3].score == 3 and is_claude_score(s[3])]
    looks.sort(key=lambda s: ({"likely": 0, "check": 1, "no": 2}[s[3].co_op],
                              ROLE_PRIORITY.get(s[1].role_family, 0) < 3))
    looks = unique_jobs(looks)
    for p, f, _coop, result in looks[:5]:
        summary.worth_a_look.append(Match(
            company=p.company, title=p.title, url=p.url, location=p.location,
            score=result.score, reason=result.reason, co_op=result.co_op,
            strengths=result.strengths, gaps=result.gaps,
            co_op_reason=result.co_op_reason, needs_housing=f.needs_housing, key=p.key))

    # tailor + render -----------------------------------------------------------
    top = [s for s in scored
           if s[3].score >= settings.score_cutoff and not store.has_application(s[0].key)]
    top.sort(key=lambda s: (-s[3].score, {"likely": 0, "check": 1, "no": 2}[s[3].co_op]))
    top = unique_jobs(top)  # one resume per job, even if it is listed on two sites
    out_dir = output_dir_for(settings.output_dir, date.today())
    for p, f, _coop, result in top[: settings.max_tailored_per_run]:
        summary.matches.append(prepare_application(
            p, f, result, profile=profile, settings=settings, store=store, ai=ai,
            out_dir=out_dir, use_rendercv=use_rendercv, errors=summary.errors,
            force_cover_letter=result.score >= 4 and ai.ok))
        summary.prepared += 1

    # apply kits for the new resumes: the form's questions and drafted answers ------------
    made = [s[0] for s in top[: settings.max_tailored_per_run]]
    if made and not dry_run:
        kit_fetcher = None if fixtures else Fetcher(settings.http_delay_seconds)
        try:
            for p in made:
                try:
                    build_kit_for(p, store=store, settings=settings, profile=profile,
                                  claude=ai.claude if ai.ok else None, fetcher=kit_fetcher,
                                  fetch=kit_fetcher is not None)
                    summary.kits += 1
                except AuthFailed:
                    ai.auth_failed()
                except Exception as e:  # a kit problem never stops the run
                    summary.errors.append(f"apply kit {p.company}: {type(e).__name__}")
                    log.exception("apply kit failed")
        finally:
            if kit_fetcher is not None:
                kit_fetcher.close()

    # email: read the job inbox (read-only), update statuses, suggest follow-ups ---------
    if not dry_run and not fixtures:
        from .mail import mail_configured, run_mail_step

        if mail_configured(settings):
            try:
                summary.mail = run_mail_step(settings, store, profile,
                                             ai.claude if ai.ok else None)
            except AuthFailed:
                ai.auth_failed()
            except Exception as e:
                summary.errors.append(f"email check: {type(e).__name__}: {e}"[:200])
                log.exception("email step failed")

    summary.cost_usd = budget.spent
    summary.month_cost_usd = budget.month_spent + budget.spent
    return summary


# ------------------------------------------------------------------------- CLI
def _sample_posting() -> Posting:
    return Posting(source="sample", company="Sample Company", title="IT Support Intern",
                   location="Springfield, ST", url="https://example.com/jobs/1",
                   description="Summer 2027 IT help desk internship: troubleshooting, Linux, "
                               "networking basics, documentation.",
                   employment_type="Intern")


def cmd_render_test(settings: Settings, use_rendercv: bool) -> int:
    profile = load_profile(settings.profile_path)
    p = _sample_posting()
    f = apply_filters(p)
    resume = ensure_all_jobs(apply_factcheck(heuristic_tailor(p, f, profile), profile), profile)
    res = render_one_page(resume, profile, settings.output_dir / "render-test", "sample-resume",
                          use_rendercv=use_rendercv)
    print(json.dumps(res, indent=2))
    return 0 if res.get("pdf") else 1


def cmd_profile_check(settings: Settings) -> int:
    profile: Profile = load_profile(settings.profile_path)
    usable = [f for f in profile.facts.values() if f.usable]
    held = [f.id for f in profile.facts.values() if not f.usable]
    print(f"Profile OK: {len(profile.entries)} entries, {len(profile.facts)} facts "
          f"({len(usable)} usable), {len(profile.skills)} skills "
          f"({len(profile.usable_skills())} usable).")
    if held:
        print("Held back until you approve them: " + ", ".join(held))
    held_skills = [s.name for s in profile.skills.values() if not s.usable]
    if held_skills:
        print("Skills needing confirmation: " + ", ".join(held_skills))
    missing = [k for k, v in profile.standard_answers.items() if v in (None, "")]
    if missing:
        print("Standard answers still empty: " + ", ".join(missing))
    return 0


def _one_posting(settings: Settings, key: str):
    """Load a stored posting with fresh filters and its latest score (for one-off actions)."""
    store = Store(settings.db_path)
    settings = dashboard_overrides(settings, store)
    p = posting_from_db(store, key)
    if p is None:
        raise SystemExit(f"no posting with key {key}")
    profile = load_profile(settings.profile_path)
    commute = load_commute_rules(settings.locations_path, settings.max_commute_minutes)
    f = make_filters(settings, profile, commute)(p)
    row = store.latest_kept_score(key) or {}
    coop = co_op_check(p, f, CoOpRules.from_dict(profile.raw.get("co_op")))
    result = ScoreResult(score=row.get("score") or heuristic_score(p, f, coop, profile).score,
                         reason=row.get("reason") or "", co_op=row.get("co_op") or coop.status,
                         co_op_reason=row.get("co_op_reason") or coop.reason,
                         model=row.get("model") or "heuristic")
    budget = Budget(run_cap=settings.run_budget_usd, month_spent=store.month_spend(),
                    month_cap=settings.monthly_budget_usd,
                    on_usage=lambda **u: store.add_usage(
                        u["model"], u["purpose"], u["input_tokens"], u["output_tokens"],
                        u["cache_read"], u["cache_write"], u["cost"]))
    return settings, store, profile, p, f, result, budget


def cmd_tailor_one(settings: Settings, key: str, use_ai: bool, use_rendercv: bool) -> int:
    settings, store, profile, p, f, result, budget = _one_posting(settings, key)
    errors: list[str] = []
    ai = AI(settings, profile, budget, use_ai)
    app = store.get_application(key) or {}
    m = prepare_application(p, f, result, profile=profile, settings=settings, store=store,
                            ai=ai, out_dir=output_dir_for(settings.output_dir, date.today()),
                            use_rendercv=use_rendercv, errors=errors,
                            force_cover_letter=bool(app.get("cover_letter_text"))
                            or ((result.score or 0) >= 4 and ai.ok))
    print(f"Resume ready: {m.pdf}" + (f"; cover letter: {m.cover_letter}"
                                       if m.cover_letter else ""))
    print(f"Claude cost ${budget.spent:.3f}")
    for e in errors:
        print("error:", e)
    return 0 if m.pdf else 1


def cmd_cover_letter(settings: Settings, key: str, use_ai: bool) -> int:
    settings, store, profile, p, f, result, budget = _one_posting(settings, key)
    errors: list[str] = []
    ai = AI(settings, profile, budget, use_ai)
    name = f"{slugify(f'{p.company}-{p.title}', 50)}-{p.key[:6]}"
    letter, pdf = write_cover_letter(p, f, result.co_op, profile, settings, ai, errors,
                                     output_dir_for(settings.output_dir, date.today()), name)
    store.update_application(key, cover_letter_text=letter.text, cover_letter_path=pdf,
                             cover_letter_notes=letter.notes)
    print(f"Cover letter ({letter.model}, {letter.words} words): {pdf}")
    for n in letter.notes:
        print("fact-check:", n)
    print(f"Claude cost ${budget.spent:.3f}")
    for e in errors:
        print("error:", e)
    return 0


def build_kit_for(p: Posting, *, store: Store, settings: Settings, profile: Profile,
                  claude: Claude | None, fetcher=None, fetch: bool = True) -> dict:
    """Build (or rebuild) the apply kit for one posting and save it. Approved answers from
    an earlier kit for the same posting are kept."""
    from .applykit import blocked_reason, build_kit, kit_status

    app = store.get_application(p.key) or {}
    old = store.get_kit(p.key)
    own_fetcher = fetcher is None and fetch
    if own_fetcher:
        fetcher = Fetcher(settings.http_delay_seconds)
    try:
        kit = build_kit(p, profile, fetcher=fetcher,
                        has_resume=bool(app.get("resume_path")
                                        and Path(app["resume_path"]).exists()),
                        has_cover_letter=bool(app.get("cover_letter_path")
                                              and Path(app["cover_letter_path"]).exists()),
                        library=store.library(), claude=claude, model=settings.tailor_model)
    finally:
        if own_fetcher:
            fetcher.close()
    data = kit.to_json()
    if old:  # keep what the user already approved or typed for the same question
        prev = {f["id"]: f for f in old["fields"]}
        for f in data["fields"]:
            o = prev.get(f["id"])
            if o and o.get("status") == "approved" and o.get("label") == f["label"]:
                f.update(value=o.get("value"), status="approved", note=o.get("note") or "",
                         flags=[])
    store.save_kit(p.key, data, kit_status(data["fields"]), blocked_reason(data["fields"]))
    return store.get_kit(p.key) or data


def cmd_apply_kit(settings: Settings, key: str, use_ai: bool) -> int:
    settings, store, profile, p, _f, _result, budget = _one_posting(settings, key)
    ai = AI(settings, profile, budget, use_ai)
    kit = build_kit_for(p, store=store, settings=settings, profile=profile,
                        claude=ai.claude if ai.ok else None)
    counts: dict[str, int] = {}
    for f in kit["fields"]:
        counts[f["status"]] = counts.get(f["status"], 0) + 1
    print(f"Apply kit for {p.company} - {p.title}: {kit['status']} ({kit['ats']}; "
          + ", ".join(f"{v} {k}" for k, v in sorted(counts.items())) + ")")
    for w in kit.get("warnings") or []:
        print("note:", w)
    print(f"Claude cost ${budget.spent:.3f}")
    return 0


def cmd_add_job(settings: Settings, key: str, use_ai: bool, verify_online: bool = True) -> int:
    """Score a job you added by hand (dashboard "Add a job"). It is kept whatever the
    filters say, since you chose it: their notes are shown on the job page instead."""
    settings, store, profile, p, f, _result, budget = _one_posting(settings, key)
    if is_thin(p):
        fetcher = Fetcher(settings.http_delay_seconds)
        try:
            if Enricher(store, fetcher, max_fetches=1).enrich(p):
                f = make_filters(settings, profile, load_commute_rules(
                    settings.locations_path, settings.max_commute_minutes))(p)
        finally:
            fetcher.close()
    coop = co_op_check(p, f, CoOpRules.from_dict(profile.raw.get("co_op")))
    result = heuristic_score(p, f, coop, profile)
    ai = AI(settings, profile, budget, use_ai)
    if ai.ok and ai.scorer:
        try:
            result = ai.scorer.score(p, f, coop)
        except AuthFailed:
            print(AUTH_FAILED_MESSAGE)
        except Exception as e:  # keep the keyword score
            print(f"Claude scoring failed ({type(e).__name__}); using the keyword score")
    store.add_score(p.key, kept=1, filter_reasons=f.reasons, job_type=f.job_type,
                    role_family=f.role_family, location_class=f.location_class,
                    needs_housing=int(f.needs_housing), score=result.score,
                    reason=result.reason, strengths=result.strengths, gaps=result.gaps,
                    co_op=result.co_op, co_op_reason=result.co_op_reason, model=result.model,
                    rules_version=RULES_VERSION, details=filter_details(f))
    store.ensure_application(p.key)
    try:  # Verify the added job too (shown on its page; never hides a job the user added)
        vf = Fetcher(settings.http_delay_seconds) if verify_online else None
        try:
            net = Net(vf, store, 10) if vf else None
            store.set_verify(p.key, verify(p, net, settings.blocked_hosts).to_dict())
        finally:
            if vf:
                vf.close()
    except Exception:
        log.exception("verify failed")
    print(f"Added {p.company} - {p.title}: {result.score}/5 ({result.model}). "
          f"Claude cost ${budget.spent:.3f}")
    return 0


def cmd_dashboard_hash(password: str | None) -> int:
    import getpass

    from .web.auth import hash_password

    pw = password or getpass.getpass("Dashboard password: ")
    if len(pw) < 10:
        print("Use at least 10 characters.", file=sys.stderr)
        return 1
    if password is None and getpass.getpass("Again: ") != pw:
        print("Passwords don't match.", file=sys.stderr)
        return 1
    # base64-wrapped, so docker compose and dotenv can't mangle the $ signs in the hash
    print("Add this line to .env:\nDASHBOARD_PASSWORD_HASH=" + hash_password(pw))
    return 0


def cmd_dashboard(settings: Settings, host: str, port: int) -> int:
    import uvicorn

    from .web.app import create_app

    uvicorn.run(create_app(settings), host=host, port=port, log_level="info",
                proxy_headers=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jobassist", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", default=".env", help="path to the .env file")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="full pipeline")
    r.add_argument("--dry-run", action="store_true",
                   help="don't save anything or post to Discord (still writes resume files)")
    r.add_argument("--fixtures", type=Path, help="read sample feeds from this folder")
    r.add_argument("--no-ai", action="store_true", help="never call Claude")
    r.add_argument("--no-rendercv", action="store_true", help="use the built-in PDF template")
    sub.add_parser("collect", help="collect and store new postings only")
    rt = sub.add_parser("render-test", help="render a sample resume")
    rt.add_argument("--no-rendercv", action="store_true")
    sub.add_parser("profile-check", help="validate the profile")
    to = sub.add_parser("tailor-one", help="(re)build the resume for one posting")
    to.add_argument("key")
    to.add_argument("--no-ai", action="store_true")
    to.add_argument("--no-rendercv", action="store_true")
    cl = sub.add_parser("cover-letter", help="write the cover letter for one posting")
    cl.add_argument("key")
    cl.add_argument("--no-ai", action="store_true")
    ak = sub.add_parser("apply-kit", help="build the apply kit (form answers) for one posting")
    ak.add_argument("key")
    ak.add_argument("--no-ai", action="store_true")
    dr = sub.add_parser("apply-dry-run", help="server dry run: fill the form, screenshot, "
                                              "never submit")
    dr.add_argument("key")
    sb = sub.add_parser("apply-submit", help="submit after your approval of a dry run")
    sb.add_argument("key")
    sb.add_argument("attempt", type=int)
    aj = sub.add_parser("add-job", help="score a job added by hand in the dashboard")
    aj.add_argument("key")
    aj.add_argument("--no-ai", action="store_true")
    mc = sub.add_parser("mail-check", help="read the job inbox now (read-only)")
    mc.add_argument("--no-ai", action="store_true")
    db = sub.add_parser("dashboard", help="start the web dashboard")
    db.add_argument("--host", default="0.0.0.0",  # inside the container; compose limits it
                    help="address to listen on (default 0.0.0.0 inside Docker)")
    db.add_argument("--port", type=int, default=8800)
    dh = sub.add_parser("dashboard-hash", help="hash a dashboard password for .env")
    dh.add_argument("--password", help="(for scripts) the password; omit to be prompted")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = load_settings(args.env)

    if args.cmd == "profile-check":
        return cmd_profile_check(settings)
    if args.cmd == "render-test":
        return cmd_render_test(settings, not args.no_rendercv)
    if args.cmd == "dashboard-hash":
        return cmd_dashboard_hash(args.password)
    if args.cmd == "dashboard":
        return cmd_dashboard(settings, args.host, args.port)
    if args.cmd in ("tailor-one", "cover-letter", "apply-kit", "apply-dry-run",
                    "apply-submit", "mail-check", "add-job"):
        label = f"{args.cmd} {getattr(args, 'key', '')}".strip()
        try:
            with run_lock(settings.db_path, label):
                if args.cmd == "add-job":
                    return cmd_add_job(settings, args.key, not args.no_ai)
                if args.cmd == "apply-kit":
                    return cmd_apply_kit(settings, args.key, not args.no_ai)
                if args.cmd == "apply-dry-run":
                    from .autosubmit import cmd_dry_run
                    return cmd_dry_run(settings, args.key)
                if args.cmd == "apply-submit":
                    from .autosubmit import cmd_submit
                    return cmd_submit(settings, args.key, args.attempt)
                if args.cmd == "mail-check":
                    from .mail import cmd_mail_check
                    return cmd_mail_check(settings, use_ai=not args.no_ai)
                if args.cmd == "tailor-one":
                    return cmd_tailor_one(settings, args.key, not args.no_ai,
                                          not args.no_rendercv)
                return cmd_cover_letter(settings, args.key, not args.no_ai)
        except Busy as e:
            print(f"Busy: {e} is running. Try again when it finishes.", file=sys.stderr)
            return 75
    if args.cmd == "collect":
        store = Store(settings.db_path)
        summary = RunSummary()
        seed_boards(store, settings.boards_path)
        new = [p for p in dedupe(collect_live(settings, store, summary))
               if store.add_posting_if_new(p)]
        print(f"{len(new)} new postings stored; {store.posting_count()} total; "
              f"{summary.learned_boards} new boards learned.")
        if summary.source_line():
            print(summary.source_line())
        if summary.failed_boards:
            print("Boards that failed: " + ", ".join(summary.failed_boards))
        for e in summary.errors:
            print("error:", e)
        return 0

    def alert(text: str) -> None:
        if args.dry_run or not settings.discord_webhook_url:
            print("ALERT: " + text.replace("**", ""), file=sys.stderr)
        elif not send_alert(settings.discord_webhook_url, text):
            print("warning: Discord alert failed: " + text, file=sys.stderr)

    try:
        with run_lock(settings.db_path, "dry run" if args.dry_run else "run"):
            run_store = None if args.dry_run else Store(settings.db_path)
            run_id = run_store.start_run(os.environ.get("JOBASSIST_TRIGGER", "cli")) \
                if run_store else None
            try:
                summary = run_pipeline(settings, dry_run=args.dry_run, fixtures=args.fixtures,
                                       use_ai=not args.no_ai,
                                       use_rendercv=not args.no_rendercv, alert=alert,
                                       store=run_store)
            except Exception:
                if run_store:
                    run_store.finish_run(run_id, False, {"errors": ["run crashed; see logs"]})
                raise
            if run_store:
                run_store.finish_run(run_id, True, summary_to_dict(summary))
    except Busy as e:
        print(f"Skipped: {e} is already running.", file=sys.stderr)
        return 0
    print(format_text(summary))
    if not args.dry_run:
        if settings.discord_webhook_url:
            if not send_discord(settings.discord_webhook_url, summary):
                print("warning: Discord post failed", file=sys.stderr)
        else:
            print("note: DISCORD_WEBHOOK_URL not set; summary printed only", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
