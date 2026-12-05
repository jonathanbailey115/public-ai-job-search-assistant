"""API key expiry reminders.

the user's Claude API key is rotated every 30 days. ANTHROPIC_KEY_EXPIRES=YYYY-MM-DD in .env
says when the current key stops working. Each run checks it:
  - 7, 3 and 1 days before expiry: one Discord warning per threshold (a missed run still
    gets the warning on the next run, because the alert is sent for the threshold crossed);
  - on or after the expiry date: a warning on every run until the date is updated.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

KEYS_URL = "https://platform.claude.com/settings/keys"
WARN_THRESHOLDS = (7, 3, 1)

ROTATE_STEPS = (
    f"1. Open {KEYS_URL} and create a new API key (copy it right away).\n"
    "2. On your server: `nano ~/job-search-assistant/.env` and replace ANTHROPIC_API_KEY.\n"
    "3. In the same file, set ANTHROPIC_KEY_EXPIRES to the new key's expiry date (YYYY-MM-DD).\n"
    "4. Save. The next scheduled run picks it up, or run it now with "
    "`sudo systemctl start jobassist.service`.\n"
    "5. Delete the old key in the Console."
)


@dataclass
class KeyStatus:
    expires: date | None
    days_left: int | None
    level: str  # unknown | ok | warn | expired
    threshold: int | None  # which warning threshold applies (7, 3, 1), or 0 when expired

    @property
    def summary(self) -> str:
        if self.level == "unknown":
            return "API key expiry date not set (ANTHROPIC_KEY_EXPIRES)"
        if self.level == "expired":
            return f"API key EXPIRED on {self.expires.isoformat()}"
        day_word = "day" if self.days_left == 1 else "days"
        return f"API key expires {self.expires.isoformat()} ({self.days_left} {day_word} left)"

    @property
    def alert_key(self) -> str | None:
        """Identifies one warning so it is sent once (expired: once per run, so None)."""
        if self.level == "warn":
            return f"key-expiry:{self.expires.isoformat()}:{self.threshold}"
        return None

    def message(self) -> str:
        if self.level == "expired":
            head = (f"**Claude API key expired on {self.expires.isoformat()}.** Once Claude "
                    "rejects it, runs fall back to free keyword scoring until you rotate it.")
        else:
            head = (f"**Claude API key expires in {self.days_left} "
                    f"{'day' if self.days_left == 1 else 'days'}** "
                    f"({self.expires.isoformat()}). Rotate it before then:")
        return f"{head}\n{ROTATE_STEPS}"


def parse_expiry(value: str | None) -> date | None:
    if not value or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def key_status(expires: date | None, today: date | None = None) -> KeyStatus:
    if expires is None:
        return KeyStatus(None, None, "unknown", None)
    today = today or date.today()
    days_left = (expires - today).days
    if days_left <= 0:
        return KeyStatus(expires, days_left, "expired", 0)
    crossed = [t for t in WARN_THRESHOLDS if days_left <= t]
    if crossed:
        return KeyStatus(expires, days_left, "warn", min(crossed))
    return KeyStatus(expires, days_left, "ok", None)


AUTH_FAILED_MESSAGE = (
    "**API key invalid or expired.** Claude rejected the key (authentication error), so this "
    "run stopped calling Claude and used free keyword scoring instead.\n" + ROTATE_STEPS
)
