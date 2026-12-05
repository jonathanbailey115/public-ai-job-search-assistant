"""One run at a time: the timer's run, a dashboard "Run now" and regenerate actions all take
the same lock file in state/. flock works across processes and across Docker containers that
share the state/ folder."""

from __future__ import annotations

import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path


class Busy(RuntimeError):
    pass


def lock_path(db_path: Path) -> Path:
    return Path(db_path).parent / "run.lock"


@contextmanager
def run_lock(db_path: Path, what: str):
    path = lock_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")  # noqa: SIM115 - held for the whole run
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy(current(db_path).get("what") or "another run") from None
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"what": what, "pid": os.getpid(), "started": time.time()}))
        fh.flush()
        yield
    finally:
        try:
            fh.seek(0)
            fh.truncate()
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def current(db_path: Path) -> dict:
    """What holds the lock right now ({} when idle)."""
    path = lock_path(db_path)
    if not path.exists():
        return {}
    with open(path, "a+") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            try:
                return json.loads(fh.read() or "{}") or {"what": "run"}
            except ValueError:
                return {"what": "run"}
        fcntl.flock(fh, fcntl.LOCK_UN)
    return {}
