"""Fill an application form from an apply kit with Playwright.

This module only types, selects, ticks and attaches files. It has no code that presses a
submit or apply button: the person (or, for the optional server auto-submit, a separate
module on the server, after the user's approval) does that.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

CAPTCHA_RE = re.compile(r"recaptcha|hcaptcha|turnstile|challenges\.cloudflare|arkoselabs|"
                        r"funcaptcha", re.I)
DONE = {"ok", "approved"}


@dataclass
class FillResult:
    filled: list[str] = field(default_factory=list)
    unfilled: list[str] = field(default_factory=list)  # had a value but couldn't place it
    skipped: list[str] = field(default_factory=list)  # no value yet (the user answers)
    captcha: bool = False
    values_hash: str = ""

    def as_dict(self) -> dict:
        return {"filled": self.filled, "unfilled": self.unfilled, "skipped": self.skipped,
                "captcha": self.captcha, "values_hash": self.values_hash}


def values_hash(fields: list[dict]) -> str:
    """Hash of what will be entered, to spot a change between a dry run and a live run."""
    items = sorted((f["id"], str(f.get("value"))) for f in fields if fillable(f))
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()[:16]


def fillable(f: dict) -> bool:
    return f.get("status") in DONE and f.get("value") not in (None, "")


def page_has_captcha(page) -> bool:
    """A CAPTCHA or bot challenge on the page (visible or not)."""
    try:
        srcs = page.evaluate(
            "() => [...document.querySelectorAll('iframe,script')].map(e => e.src || '')"
            ".concat([...document.querySelectorAll('[data-sitekey],.h-captcha,.g-recaptcha,"
            ".cf-turnstile')].map(() => 'captcha'))")
    except Exception:
        return False
    return any(CAPTCHA_RE.search(s or "") for s in srcs)


def _css_attr(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _locate(page, f: dict):
    """The input for a field: by name/id hint first, then by its label text."""
    name = f.get("name") or ""
    tries = []
    if name:
        n = _css_attr(name)
        tries += [f'[name="{n}"]', f'[id="{n}"]']
    for sel in tries:
        loc = page.locator(sel)
        try:
            if loc.count():
                return loc
        except Exception:
            continue
    label = (f.get("label") or "").strip()
    if label:
        try:
            loc = page.get_by_label(label[:80], exact=False)
            if loc.count():
                return loc
        except Exception:
            pass
    return None


def _kind(loc) -> str:
    try:
        return loc.first.evaluate(
            "e => (e.getAttribute('role') === 'combobox' ? 'combobox' : "
            "e.tagName.toLowerCase() + ':' + (e.type || ''))")
    except Exception:
        return ""


def fill_one(page, f: dict, files: dict[str, Path]) -> bool:
    value = str(f.get("value"))
    loc = _locate(page, f)
    if f.get("kind") == "file":
        path = files.get(value)
        if path is None:
            return False
        if loc is None or "file" not in _kind(loc):
            loc = page.locator('input[type="file"]').nth(0 if value == "resume" else 1)
        try:
            loc.first.set_input_files(str(path))
            return True
        except Exception:
            return False
    if loc is None:
        return False
    kind = _kind(loc)
    try:
        if kind.startswith("input:radio") or kind.startswith("input:checkbox"):
            n = _css_attr(f.get("name") or "")
            target = page.locator(f'[name="{n}"][value="{_css_attr(value)}"]')
            if not target.count():
                target = page.get_by_label(value, exact=True)
            if not target.count() and f.get("type") == "boolean":
                if value.lower() in ("yes", "true"):
                    loc.first.check()
                    return True
                return value.lower() in ("no", "false")
            target.first.check()
            return True
        if kind.startswith("select:"):
            loc.first.select_option(label=value)
            return True
        if kind == "combobox":
            box = loc.first
            box.click()
            box.fill(value)
            page.wait_for_timeout(400)
            option = page.get_by_role("option", name=value, exact=False)
            if option.count():
                option.first.click()  # an option in the dropdown list, not a button
                return True
            # No matching option. Never press Enter here: in a form, Enter can send it.
            box.fill("")
            return False
        loc.first.fill(value)
        return True
    except Exception:
        return False


def fill_form(page, kit: dict, files: dict[str, Path]) -> FillResult:
    result = FillResult(captcha=page_has_captcha(page))
    fields = kit.get("fields") or []
    result.values_hash = values_hash(fields)
    for f in fields:
        label = f.get("label") or f.get("id")
        if not fillable(f):
            if f.get("status") not in DONE or f.get("required"):
                result.skipped.append(label)
            continue
        if fill_one(page, f, files):
            result.filled.append(label)
        else:
            result.unfilled.append(label)
    return result


HIGHLIGHT_JS = """labels => {
  for (const el of document.querySelectorAll('label, legend, .application-label, div')) {
    const t = (el.innerText || '').trim().toLowerCase();
    if (!t || t.length > 300) continue;
    for (const l of labels) {
      if (t.startsWith(l.toLowerCase().slice(0, 40))) {
        el.style.outline = '3px solid #f5c518'; el.style.background = '#fff6cc';
      }
    }
  }
}"""


def highlight(page, labels: list[str]) -> None:
    """Mark fields that still need the user in yellow."""
    if labels:
        with contextlib.suppress(Exception):
            page.evaluate(HIGHLIGHT_JS, labels)
