"""jobassist-fill: open an application form in a browser on your PC, fill it from your apply
kit, and leave it open for you to review and submit yourself.

  jobassist-fill --login          save the dashboard address and this PC's device token
  jobassist-fill --list           kits that are ready
  jobassist-fill KEY              fill the form for one job (KEY is shown on the job page)

It never presses Submit. If the page shows a CAPTCHA or asks for an email code, that's
yours to do.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import httpx

from .filler import fill_form, highlight

# Your dashboard address, e.g. http://YOUR-SERVER:8800. Saved by --login; the
# JOBASSIST_SERVER environment variable is used when nothing is saved yet.
DEFAULT_SERVER = os.environ.get("JOBASSIST_SERVER") or "http://localhost:8800"


def _home() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(
        Path.home() / ".config")
    return Path(base) / "jobassist-fill"


def load_config() -> dict:
    path = _home() / "config.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_config(cfg: dict) -> Path:
    path = _home() / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return path


def client(cfg: dict) -> httpx.Client:
    if not cfg.get("token"):
        raise SystemExit("Run `jobassist-fill --login` first.")
    return httpx.Client(base_url=cfg.get("server") or DEFAULT_SERVER, timeout=30,
                        headers={"Authorization": f"Bearer {cfg['token']}"})


def get(c: httpx.Client, url: str, tries: int = 3) -> httpx.Response:
    for i in range(tries):
        try:
            r = c.get(url)
            if r.status_code == 401:
                raise SystemExit("The server didn't accept this PC's token. Make a new one in "
                                 "the dashboard (Settings > Devices) and run --login again.")
            r.raise_for_status()
            return r
        except httpx.TransportError:
            if i == tries - 1:
                raise SystemExit("Can't reach the dashboard. Is the server on and reachable "
                                 "from this PC (same network, VPN or Tailscale)?") from None
            time.sleep(2)
    raise SystemExit("unreachable")


def cmd_login() -> int:
    cfg = load_config()
    server = input(f"Dashboard address [{cfg.get('server') or DEFAULT_SERVER}]: ").strip()
    token = input("Device token (from Settings > Devices): ").strip()
    cfg.update(server=(server or cfg.get("server") or DEFAULT_SERVER).rstrip("/"),
               token=token)
    path = save_config(cfg)
    with client(cfg) as c:
        get(c, "/api/device/kits")
    print(f"Saved to {path}. This PC can now fill forms.")
    return 0


def cmd_list() -> int:
    with client(load_config()) as c:
        kits = get(c, "/api/device/kits").json()["items"]
    if not kits:
        print("No apply kits yet.")
    for k in kits:
        print(f"{k['key']}  [{k['status']:12}] {k['company']} - {k['title']}"
              + ("" if "fill" in k["modes"] else "  (copy/paste only)"))
    return 0


def _launch(p, profile_dir: Path):
    """Microsoft Edge is on every Windows PC; fall back to Playwright's Chromium."""
    for channel in ("msedge", "chrome", None):
        try:
            kwargs = {"headless": False, "no_viewport": True}
            if channel:
                kwargs["channel"] = channel
            return p.chromium.launch_persistent_context(str(profile_dir), **kwargs)
        except Exception:
            continue
    raise SystemExit("Couldn't start a browser. Run `playwright install chromium` and retry.")


def cmd_fill(key: str) -> int:
    from playwright.sync_api import sync_playwright

    cfg = load_config()
    with client(cfg) as c:
        kit = get(c, f"/api/device/kit/{key}").json()
        if "fill" not in kit.get("modes", []):
            print(f"{kit['ats']} forms are copy/paste only. Open the kit in the dashboard.")
            return 1
        tmp = Path(tempfile.mkdtemp(prefix="jobassist-"))
        files: dict[str, Path] = {}
        for kind, url in (kit.get("files") or {}).items():
            if url:
                path = tmp / kit["file_names"][kind]
                path.write_bytes(get(c, url).content)
                files[kind] = path
        print(f"Opening {kit['company']} - {kit['title']} ...")
        with sync_playwright() as p:
            ctx = _launch(p, _home() / "browser-profile")
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(kit["form_url"], wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            result = fill_form(page, kit, files)
            highlight(page, result.unfilled + result.skipped)
            for f in files.values():  # the browser has the files now
                with contextlib.suppress(OSError):
                    f.unlink()
            print(f"\nFilled {len(result.filled)} fields.")
            if result.unfilled:
                print("Couldn't fill (highlighted in yellow): " + "; ".join(result.unfilled))
            if result.skipped:
                print("Yours to answer: " + "; ".join(result.skipped))
            if result.captcha:
                print("This form has a CAPTCHA check. If one appears, it's your turn.")
            print("\nReview everything, then click Submit yourself. Close the browser when "
                  "you're done.")
            c.post(f"/api/device/attempt/{key}", json={**result.as_dict(),
                                                       "submitted": False})
            with contextlib.suppress(Exception):
                page.wait_for_event("close", timeout=0)
            with contextlib.suppress(Exception):
                ctx.close()
        answer = input("Did you submit the application? [y/N]: ").strip().lower()
        if answer in ("y", "yes"):
            c.post(f"/api/device/attempt/{key}", json={"submitted": True})
            print("Marked as applied in the dashboard.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="jobassist-fill", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("key", nargs="?", help="the job's key from the dashboard")
    ap.add_argument("--login", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    if args.login:
        return cmd_login()
    if args.list:
        return cmd_list()
    if not args.key:
        ap.print_help()
        return 1
    return cmd_fill(args.key)


if __name__ == "__main__":
    sys.exit(main())
