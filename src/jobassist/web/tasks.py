"""Background jobs started from the dashboard: a full run, a regenerated resume or a cover
letter. Each runs the normal CLI in a subprocess; the CLI takes the shared run lock, so a
dashboard job and the timer's run never overlap."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from ..runlock import current


class Tasks:
    def __init__(self, db_path: Path, log_path: Path, command: list[str] | None = None):
        self.db_path = Path(db_path)
        self.log_path = Path(log_path)
        self.command = command or [sys.executable, "-m", "jobassist.run"]
        self.proc: subprocess.Popen | None = None
        self.label: str | None = None
        self.started: float | None = None
        self.exit_code: int | None = None
        self._lock = threading.Lock()

    def busy_started(self) -> float | None:
        """When the current job (ours or the timer's) started, as a Unix time."""
        if self.proc is not None and self.proc.poll() is None:
            return self.started
        held = current(self.db_path)
        return held.get("started") if held else None

    def busy(self) -> str | None:
        """What is running now (this dashboard's job or a run from the timer), or None."""
        if self.proc is not None and self.proc.poll() is None:
            return self.label
        held = current(self.db_path)
        return held.get("what") if held else None

    def start(self, label: str, args: list[str]) -> bool:
        with self._lock:
            if self.busy():
                return False
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log = open(self.log_path, "w", encoding="utf-8")  # noqa: SIM115
            log.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {label}\n")
            log.flush()
            env = dict(os.environ, JOBASSIST_TRIGGER="dashboard", PYTHONUNBUFFERED="1")
            self.proc = subprocess.Popen([*self.command, *args], stdout=log,
                                         stderr=subprocess.STDOUT, env=env)
            log.close()
            self.label, self.started, self.exit_code = label, time.time(), None
            threading.Thread(target=self._wait, daemon=True).start()
            return True

    def _wait(self) -> None:
        proc = self.proc
        if proc is not None:
            code = proc.wait()
            if proc is self.proc:
                self.exit_code = code

    def status(self, lines: int = 60) -> dict:
        tail = ""
        if self.log_path.exists():
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
            tail = "\n".join(text.splitlines()[-lines:])
        running = self.proc is not None and self.proc.poll() is None
        return {"busy": self.busy(), "busy_started": self.busy_started(),
                "label": self.label, "running": running,
                "started": self.started, "exit_code": self.exit_code, "log": tail}
