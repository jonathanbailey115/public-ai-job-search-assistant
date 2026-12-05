"""Shared HTTP fetching and helpers for collectors."""

from __future__ import annotations

import html
import logging
import re
import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

log = logging.getLogger("jobassist.collect")

USER_AGENT = "jobassist/0.1 (personal job search assistant; read-only)"


# Hosts that rate-limit quickly get a longer gap between requests to the same host.
SLOW_HOSTS = {"myworkdayjobs.com": 6.0, "myworkdaysite.com": 6.0, "icims.com": 4.0,
              "jibeapply.com": 4.0, "taleo.net": 4.0, "successfactors.com": 4.0}
MAX_RETRY_AFTER = 30.0  # longest we wait on a Retry-After header before giving up for the run


def _full_host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


DOMAIN_MIN_GAP = 3.0  # seconds between any two requests to the same slow domain
DOMAIN_BREAKER = 3  # this many 429s in a row from different sites of a slow domain ...
# ... and the whole domain is skipped for the rest of the run. Shared by every Fetcher in
# the process (collection and enrichment use separate Fetchers); reset at the start of a run.
RUN_THROTTLED_DOMAINS: set[str] = set()


def reset_run_throttle() -> None:
    RUN_THROTTLED_DOMAINS.clear()


def _host_key(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


class Fetcher:
    """Polite, read-only HTTP client: one request at a time, fixed delay, no retry loops.

    Rate limits (HTTP 429): it waits per Retry-After (up to 30 s) and tries once more. If the
    host still says 429, the host is marked throttled and skipped for the rest of the run, so
    those pages are tried again on a later run instead of being hammered.
    """

    def __init__(self, delay_seconds: float = 1.0, timeout: float = 20.0,
                 sleep=time.sleep):
        self.delay = delay_seconds
        self.client = httpx.Client(timeout=timeout, headers={"User-Agent": USER_AGENT},
                                   follow_redirects=True)
        self._sleep = sleep
        self._last = 0.0
        self._host_last: dict[str, float] = {}
        self.throttled_hosts: set[str] = set()
        self._domain_429_streak: dict[str, int] = {}
        self.errors: list[str] = []
        self.last_status: int | None = None  # HTTP status of the latest request (None = no reply)

    def _wait(self, domain: str, host: str) -> None:
        """Global delay, plus spacing for slow domains: per site (e.g. one Workday tenant)
        and a smaller gap across the whole domain."""
        gap = time.monotonic() - self._last
        if gap < self.delay:
            self._sleep(self.delay - gap)
        host_gap = SLOW_HOSTS.get(domain)
        if host_gap:
            waits = []
            if host in self._host_last:
                waits.append(host_gap - (time.monotonic() - self._host_last[host]))
            if domain in self._host_last:
                waits.append(DOMAIN_MIN_GAP - (time.monotonic() - self._host_last[domain]))
            wait = max(waits, default=0)
            if wait > 0:
                self._sleep(wait)
        self._last = time.monotonic()
        self._host_last[host] = self._last
        self._host_last[domain] = self._last

    @staticmethod
    def _retry_after(r: httpx.Response) -> float:
        try:
            return min(float(r.headers.get("retry-after", "10")), MAX_RETRY_AFTER)
        except ValueError:
            return 10.0

    def get(self, url: str, params: dict | None = None,
            headers: dict | None = None) -> httpx.Response | None:
        return self.request("GET", url, params=params, headers=headers)

    def post_json(self, url: str, body: dict, headers: dict | None = None):
        """POST a JSON body (read-only search endpoints such as Workday's) and parse JSON."""
        r = self.request("POST", url, json=body, headers=headers)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            self.errors.append(f"{url}: invalid JSON")
            return None

    def request(self, method: str, url: str, params: dict | None = None,
                headers: dict | None = None, json: dict | None = None
                ) -> httpx.Response | None:
        domain = _host_key(url)
        host = _full_host(url)  # rate limits are per site (e.g. one Workday tenant)
        self.last_status = None
        if host in self.throttled_hosts or domain in RUN_THROTTLED_DOMAINS:
            self.last_status = 429
            return None
        r = None
        for attempt in range(2):
            self._wait(domain, host)
            try:
                r = self.client.request(method, url, params=params, headers=headers,
                                        json=json)
            except httpx.HTTPError as e:
                self.errors.append(f"{url}: {type(e).__name__}")
                log.warning("fetch failed %s: %s", url, e)
                return None
            if r.status_code != 429 or attempt == 1:
                break
            wait = self._retry_after(r)
            log.info("rate limited by %s; waiting %.0fs and retrying once", host, wait)
            self._sleep(wait)
        self.last_status = r.status_code
        if 200 < r.status_code < 300:
            # e.g. HTTP 202 from a bot-check page: no content to use, but not an error
            log.info("fetch %s -> HTTP %s (no content); skipping quietly", url, r.status_code)
            return None
        if domain in SLOW_HOSTS:
            if r.status_code == 429:
                streak = self._domain_429_streak.get(domain, 0) + 1
                self._domain_429_streak[domain] = streak
                if streak >= DOMAIN_BREAKER and domain not in RUN_THROTTLED_DOMAINS:
                    RUN_THROTTLED_DOMAINS.add(domain)
                    self.errors.append(f"{domain}: {streak} sites in a row rate-limited us "
                                       "(HTTP 429); skipping all of it until next run")
                    log.warning("%s: %d 429s in a row; skipping the domain for this run",
                                domain, streak)
            else:
                self._domain_429_streak[domain] = 0
        if r.status_code == 429:
            self.throttled_hosts.add(host)
            self.errors.append(f"{url}: HTTP 429 (rate limited; {host} skipped until next run)")
            log.warning("fetch %s -> HTTP 429; skipping %s for this run", url, host)
            return None
        if r.status_code != 200:
            self.errors.append(f"{url}: HTTP {r.status_code}")
            log.warning("fetch %s -> HTTP %s", url, r.status_code)
            return None
        return r

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None):
        r = self.get(url, params, headers)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError:
            self.errors.append(f"{url}: invalid JSON")
            return None

    def get_text(self, url: str) -> str | None:
        r = self.get(url)
        return r.text if r is not None else None

    def close(self) -> None:
        self.client.close()


def html_to_text(raw: str | None) -> str:
    """Greenhouse sends HTML-escaped HTML; unescape then strip tags."""
    if not raw:
        return ""
    text = html.unescape(raw)
    if "<" in text:
        text = BeautifulSoup(text, "html.parser").get_text("\n")
    text = re.sub(r"[ \t\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def parse_iso(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):  # Lever: epoch milliseconds
        return datetime.fromtimestamp(value / 1000, tz=UTC).replace(tzinfo=None)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt


_BOARD_PATTERNS = [
    ("greenhouse", re.compile(
        r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?"
        r"([A-Za-z0-9_-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)", re.I)),
]
# Workday: https://{tenant}.{wdN}.myworkdayjobs.com/[locale/]{site}/...  -> "tenant.wdN/site"
_WORKDAY = re.compile(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/"
                      r"(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)", re.I)
# iCIMS: https://{portal}.icims.com/jobs/...  -> "portal"
_ICIMS = re.compile(r"https?://([a-z0-9-]+)\.icims\.com/jobs", re.I)
_WORKDAY_NOT_SITES = {"wday", "job", "jobs", "details", "apply"}


def detect_board(url: str) -> tuple[str, str] | None:
    """Return (ats, slug) if a URL points at a Greenhouse, Lever, Ashby, Workday or iCIMS board.

    Workday slugs are "tenant.wdN/site"; iCIMS slugs are the portal name before .icims.com.
    """
    m = _WORKDAY.search(url or "")
    if m and m.group(3).lower() not in _WORKDAY_NOT_SITES:
        return "workday", f"{m.group(1).lower()}.{m.group(2).lower()}/{m.group(3)}"
    m = _ICIMS.search(url or "")
    if m and m.group(1).lower() not in {"www", "careers", "jobs"}:
        return "icims", m.group(1).lower()
    for ats, pat in _BOARD_PATTERNS:
        m = pat.search(url or "")
        if m:
            slug = m.group(1).strip().lower()
            if slug in {"embed", "jobs", "job_app"}:
                continue
            return ats, slug
    return None
