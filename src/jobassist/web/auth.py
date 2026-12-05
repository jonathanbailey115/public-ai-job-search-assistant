"""Dashboard login: one password (argon2 hash in .env), a signed session cookie, CSRF
tokens for every change, and a limit on failed logins."""

from __future__ import annotations

import base64
import hmac
import os
import secrets
import time
from collections import defaultdict, deque
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

SESSION_COOKIE = "jobassist_session"
SESSION_MAX_AGE = 14 * 24 * 3600
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    """The value for DASHBOARD_PASSWORD_HASH. Base64 so the $ signs in an argon2 hash can't
    be mangled by docker compose or dotenv."""
    return "b64:" + base64.urlsafe_b64encode(_hasher.hash(password).encode()).decode()


def _decode(stored: str) -> str:
    stored = stored.strip()
    if stored.startswith("b64:"):
        return base64.urlsafe_b64decode(stored[4:].encode()).decode()
    return stored.replace("$$", "$")


def verify_password(stored_hash: str | None, password: str) -> bool:
    if not stored_hash or not password:
        return False
    try:
        return _hasher.verify(_decode(stored_hash), password)
    except (VerificationError, InvalidHashError, ValueError):
        return False


def load_secret(explicit: str | None, state_dir: Path) -> str:
    """DASHBOARD_SECRET, or a random secret kept in state/ (0600) so sessions survive
    restarts."""
    if explicit:
        return explicit
    path = state_dir / "dashboard_secret"
    if path.exists():
        return path.read_text().strip()
    state_dir.mkdir(parents=True, exist_ok=True)
    value = secrets.token_urlsafe(48)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(value)
    return value


class Sessions:
    def __init__(self, secret: str):
        self.signer = URLSafeTimedSerializer(secret, salt="jobassist-session")

    def new(self) -> tuple[str, str]:
        csrf = secrets.token_urlsafe(24)
        return self.signer.dumps({"u": "owner", "csrf": csrf}), csrf

    def read(self, cookie: str | None) -> dict | None:
        if not cookie:
            return None
        try:
            data = self.signer.loads(cookie, max_age=SESSION_MAX_AGE)
        except (BadSignature, SignatureExpired):
            return None
        return data if isinstance(data, dict) and data.get("u") else None


def csrf_ok(session: dict | None, header: str | None) -> bool:
    return bool(session and header and hmac.compare_digest(str(session.get("csrf", "")),
                                                           header))


class LoginLimiter:
    """At most `limit` failed logins per client in `window` seconds."""

    def __init__(self, limit: int = 5, window: float = 900):
        self.limit = limit
        self.window = window
        self.fails: dict[str, deque] = defaultdict(deque)

    def _trim(self, client: str) -> deque:
        q = self.fails[client]
        cutoff = time.monotonic() - self.window
        while q and q[0] < cutoff:
            q.popleft()
        return q

    def blocked(self, client: str) -> bool:
        return len(self._trim(client)) >= self.limit

    def failed(self, client: str) -> None:
        self._trim(client).append(time.monotonic())

    def reset(self, client: str) -> None:
        self.fails.pop(client, None)
