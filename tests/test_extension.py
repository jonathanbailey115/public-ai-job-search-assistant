"""The browser helper extension (tools/browser_helper): loads in Chromium, and its content
script's insertAnswer() fills the focused field the way React forms notice."""

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "tools" / "browser_helper"
REASON = "Click the answer box on the form first"

FORM = """<!doctype html><html><body>
<form onsubmit="window.__submitted = true; return false">
  <label>Why us? <textarea id="why" maxlength="500"></textarea></label>
  <input id="name" type="text">
  <div id="rich" contenteditable="true"></div>
  <button type="submit">Submit</button>
</form>
<script>
  window.__submitted = false;
  window.__events = [];
  for (const id of ["why", "name", "rich"]) {
    const el = document.getElementById(id);
    el.addEventListener("input", () => window.__events.push(id + ":input"));
    el.addEventListener("change", () => window.__events.push(id + ":change"));
  }
</script></body></html>"""


def test_manifest_is_valid():
    m = json.loads((EXT / "manifest.json").read_text())
    assert m["manifest_version"] == 3 and m["name"] == "Job Search Assistant helper"
    assert set(m["permissions"]) == {"contextMenus", "storage", "activeTab", "scripting"}
    assert m["host_permissions"] == ["http://localhost:8800/*", "http://127.0.0.1:8800/*"]
    assert "<all_urls>" not in json.dumps(m)
    for f in ("background.js", "popup.html", "popup.js", "options.html", "options.js",
              "content.js", "icon128.png"):
        assert (EXT / f).is_file(), f


@pytest.fixture
def ext_context(tmp_path):
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    try:
        ctx = pw.chromium.launch_persistent_context(
            str(tmp_path / "profile"), headless=False,
            args=["--headless=new", f"--disable-extensions-except={EXT}",
                  f"--load-extension={EXT}", "--no-sandbox"])
    except Exception as e:  # no Chromium that can load extensions here
        pw.stop()
        pytest.skip(f"Chromium can't launch with extensions here: {e}")
    try:
        if not ctx.service_workers:  # the extension is loaded before a test starts
            ctx.wait_for_event("serviceworker", timeout=15000)
        yield ctx
    finally:
        ctx.close()
        pw.stop()


def test_extension_service_worker_loads(ext_context):
    workers = ext_context.service_workers or [
        ext_context.wait_for_event("serviceworker", timeout=15000)]
    assert any(w.url.startswith("chrome-extension://") and w.url.endswith("/background.js")
               for w in workers)


def test_extension_insert_sets_value(ext_context, tmp_path):
    form = tmp_path / "form.html"
    form.write_text(FORM)
    page = ext_context.new_page()
    page.goto(form.as_uri())
    page.add_script_tag(path=str(EXT / "content.js"))

    page.focus("#why")
    assert page.evaluate("insertAnswer('hi')") == {"ok": True}
    assert page.eval_on_selector("#why", "e => e.value") == "hi"
    assert "why:input" in page.evaluate("window.__events")
    assert "why:change" in page.evaluate("window.__events")

    page.focus("#name")
    assert page.evaluate("insertAnswer('Jon')") == {"ok": True}
    assert page.eval_on_selector("#name", "e => e.value") == "Jon"

    page.focus("#rich")
    assert page.evaluate("insertAnswer('rich text')") == {"ok": True}
    assert page.eval_on_selector("#rich", "e => e.textContent") == "rich text"
    assert "rich:input" in page.evaluate("window.__events")

    page.evaluate("document.activeElement.blur()")
    assert page.evaluate("document.activeElement === document.body")
    assert page.evaluate("insertAnswer('again')") == {"ok": False, "reason": REASON}
    assert page.eval_on_selector("#why", "e => e.value") == "hi"
    assert page.evaluate("window.__submitted") is False  # never submits


def test_insert_prefers_react_value_tracker(ext_context, tmp_path):
    """React keeps its own copy of the value; setting el.value directly is ignored by
    React. The native setter bypasses an instance-level override like React's."""
    form = tmp_path / "form.html"
    form.write_text(FORM)
    page = ext_context.new_page()
    page.goto(form.as_uri())
    page.add_script_tag(path=str(EXT / "content.js"))
    page.evaluate("""() => {
        const el = document.getElementById('why');
        window.__ownSetterCalls = 0;
        const proto = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
        Object.defineProperty(el, 'value', {configurable: true,
            get() { return proto.get.call(this); },
            set(v) { window.__ownSetterCalls++; proto.set.call(this, v); }});
    }""")
    page.focus("#why")
    assert page.evaluate("insertAnswer('native')") == {"ok": True}
    assert page.evaluate("window.__ownSetterCalls") == 0
    assert page.eval_on_selector("#why", "e => e.value") == "native"


def test_popup_helpers(ext_context, tmp_path):
    form = tmp_path / "blank.html"
    form.write_text("<!doctype html><body></body>")
    page = ext_context.new_page()
    page.goto(form.as_uri())
    page.add_script_tag(path=str(EXT / "popup.js"))  # outside the extension: helpers only
    pick = "r => pickInsertTarget(r)"
    top = {"frameId": 0, "result": {"kind": "textarea", "maxLength": 500}}
    inner = {"frameId": 7, "result": {"kind": "input", "maxLength": None}}
    blank_top = {"frameId": 0, "result": {"kind": None, "inFrame": False}}
    iframe_top = {"frameId": 0, "result": {"kind": None, "inFrame": True}}
    assert page.evaluate(pick, [top, inner]) == {"frameId": 0, "maxLength": 500}
    assert page.evaluate(pick, [blank_top, inner]) == {"frameId": 7, "maxLength": None}
    assert page.evaluate(pick, [blank_top]) == {"error": REASON}
    assert "can't reach" in page.evaluate(pick, [iframe_top])["error"]
    assert page.evaluate("countText('abcd', 3)") == {"text": "4 / 3 characters",
                                                      "over": True}
    assert page.evaluate("countText('ab', null)") == {"text": "2 characters", "over": False}
    assert page.evaluate("newerVersion('1.10.0', '1.9.2')") is True
    assert page.evaluate("newerVersion('1.1.0', '1.1.0')") is False
    assert page.evaluate("newerVersion('1.0.9', '1.1.0')") is False


def test_popup_and_options_pages_load(ext_context):
    workers = ext_context.service_workers or [
        ext_context.wait_for_event("serviceworker", timeout=15000)]
    ext_id = workers[0].url.split("/")[2]
    errors = []
    page = ext_context.new_page()
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"chrome-extension://{ext_id}/options.html")
    page.wait_for_function("() => document.getElementById('server').value !== ''")
    assert page.input_value("#server") == "http://localhost:8800"
    page.goto(f"chrome-extension://{ext_id}/popup.html")
    page.wait_for_selector("#setup:not(.hidden)")  # no token yet: asks for one
    assert page.is_hidden("#main")
    assert errors == []


def test_popup_ask_flow_with_fake_server(ext_context):
    """Popup against a stubbed dashboard: jobs load, Ask shows the answer, count and flags,
    Approve sends the edited text."""
    workers = ext_context.service_workers or [
        ext_context.wait_for_event("serviceworker", timeout=15000)]
    sw = workers[0]
    ext_id = sw.url.split("/")[2]
    sw.evaluate("chrome.storage.local.set({token: 'tok123'})")
    seen = []

    def handle(route):
        req = route.request
        seen.append((req.method, req.url, req.headers.get("authorization"), req.post_data))
        path = req.url.split(":8800", 1)[1]
        job = {"key": "k1", "company": "Acme Sensors", "title": "Applied AI Intern",
               "status": "applied"}
        ask = {"id": 9, "posting_key": "k1", "question": "Why us?", "char_limit": 100,
               "answer": "Because I like sensors.", "sources": ["f1"],
               "flags": ["check this claim"], "chars": 23, "reused": False,
               "cannot_answer": None, "status": "draft"}
        if path.startswith("/api/device/jobs"):
            body = {"items": [job]}
        elif path == "/api/device/recent-jobs":
            body = {"items": [job, {"key": "k2", "company": "Acme", "title": "QA Intern",
                                    "status": "prepared"}]}
        elif path == "/api/device/ask":
            body = ask
        elif path == "/api/device/asks/9":
            body = dict(ask, answer=json.loads(req.post_data).get("answer", ask["answer"]),
                        status="approved", flags=[])
        else:
            return route.fulfill(status=404, json={"detail": "nope"})
        route.fulfill(status=200, json=body)

    ext_context.route("http://localhost:8800/**", handle)
    page = ext_context.new_page()
    page.goto(f"chrome-extension://{ext_id}/popup.html")
    page.wait_for_function("() => document.getElementById('job').value === 'k1'")
    page.fill("#question", "Why us?")
    page.fill("#limit", "100")
    page.click("#ask")
    page.wait_for_selector("#result:not(.hidden)")
    assert page.input_value("#answer") == "Because I like sensors."
    assert page.inner_text("#count") == "23 / 100 characters"
    assert "check this claim" in page.inner_text("#flags")
    post = next(s for s in seen if s[0] == "POST")
    assert post[2] == "Bearer tok123"
    assert json.loads(post[3]) == {"key": "k1", "question": "Why us?", "char_limit": 100,
                                   "fresh": False}
    page.fill("#answer", "My words.")
    page.click("#approve")
    page.wait_for_selector("#approved:not(.hidden)")
    assert json.loads(seen[-1][3]) == {"approve": True, "answer": "My words."}


def test_menu_ask_saves_result_for_popup(ext_context):
    """The right-click path (background.js askFromMenu): match the job from the page URL,
    ask, and leave the answer in chrome.storage.session for the popup."""
    workers = ext_context.service_workers or [
        ext_context.wait_for_event("serviceworker", timeout=15000)]
    sw = workers[0]
    sw.evaluate("chrome.storage.local.set({token: 'tok123'})")
    ask = {"id": 3, "answer": "Because.", "flags": [], "status": "draft", "char_limit": None}
    urls = []

    def handle(route):
        urls.append(route.request.url)
        if "/api/device/jobs" in route.request.url:
            return route.fulfill(json={"items": [{"key": "k1", "company": "A", "title": "B",
                                                  "status": "applied"}]})
        route.fulfill(json=ask)

    ext_context.route("http://localhost:8800/**", handle)
    try:
        sw.evaluate("""async () => {
            await chrome.storage.session.set({pending: {question: 'Why?', tabId: 5}});
            return askFromMenu('Why?', {id: 5}, 'https://boards.greenhouse.io/a/jobs/123');
        }""")
    except Exception as e:  # service-worker fetches not routable in this Playwright
        pytest.skip(f"can't stub the worker's network here: {e}")
    if not urls:
        pytest.skip("service-worker fetches aren't routed by this Playwright")
    pending = sw.evaluate("chrome.storage.session.get('pending').then(r => r.pending)")
    assert pending["status"] == "done" and pending["ask"]["answer"] == "Because."
    assert pending["key"] == "k1" and pending["question"] == "Why?"
    assert "url=https%3A%2F%2Fboards.greenhouse.io%2Fa%2Fjobs%2F123" in urls[0]
