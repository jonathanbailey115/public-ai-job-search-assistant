// Toolbar popup: pick the job, ask, then Copy / Insert / Approve & save / Write a new one.
// State that should survive closing the popup (question, job, answer) lives in
// chrome.storage.session under "pending", shared with the right-click menu (background.js).

const NO_FIELD = "Click the answer box on the form first";
const IN_FRAME = "The answer box is inside an embedded form the helper can't reach. " +
  "Use Copy, click the box and paste (Ctrl+V).";

// ---- pure helpers (also loaded by tests on a plain page) --------------------------------

// From per-frame focusedFieldInfo() results ([{frameId, result}]), the one frame to fill:
// the top frame when its focused element is a field, else the single embedded frame whose
// focused element is one. Returns {frameId} or {error}.
function pickInsertTarget(results) {
  const frames = (results || []).filter((r) => r && r.result);
  const top = frames.find((r) => r.frameId === 0);
  if (top && top.result.kind) return { frameId: 0, maxLength: top.result.maxLength };
  const inner = frames.filter((r) => r.frameId !== 0 && r.result.kind);
  if (inner.length) return { frameId: inner[0].frameId, maxLength: inner[0].result.maxLength };
  if (top && top.result.inFrame) return { error: IN_FRAME };
  return { error: NO_FIELD };
}

function countText(answer, limit) {
  const n = (answer || "").length;
  return { text: limit ? `${n} / ${limit} characters` : `${n} characters`,
    over: !!limit && n > limit };
}

// ---- popup ---------------------------------------------------------------------------------

const $ = (id) => document.getElementById(id);
let tab = null;
let current = null; // the ask being shown (server view)
let busy = false;

function show(el, on) { el.classList.toggle("hidden", !on); }

function setStatus(text, kind) {
  const el = $("status");
  el.textContent = text || "";
  el.className = "status" + (kind ? " " + kind : "");
  show(el, !!text);
}

async function savePending(update) {
  const { pending } = await chrome.storage.session.get("pending");
  const base = pending && pending.tabId === (tab && tab.id) ? pending : { tabId: tab && tab.id };
  await chrome.storage.session.set({ pending: Object.assign({}, base, update) });
}

function limitValue() {
  const v = parseInt($("limit").value, 10);
  return Number.isFinite(v) && v > 0 ? v : null;
}

function updateCount() {
  const lim = current ? current.char_limit || limitValue() : limitValue();
  const c = countText($("answer").value, lim);
  $("count").textContent = c.text;
  $("count").classList.toggle("over", c.over);
}

function renderAsk(ask) {
  current = ask;
  show($("result"), !!ask);
  if (!ask) return;
  $("answer").value = ask.answer || "";
  show($("reused"), !!ask.reused);
  show($("approved"), ask.status === "approved");
  show($("cannot"), !!ask.cannot_answer);
  $("cannot").textContent = ask.cannot_answer ? "Couldn't answer: " + ask.cannot_answer : "";
  const flags = ask.flags || [];
  $("flags").replaceChildren(...flags.map((f) => {
    const li = document.createElement("li");
    li.textContent = f;
    return li;
  }));
  show($("flags"), flags.length > 0);
  updateCount();
  setButtons();
}

function setButtons() {
  const hasText = !!$("answer").value.trim();
  $("ask").disabled = busy;
  $("insert").disabled = busy || !hasText;
  $("copy").disabled = busy || !hasText;
  $("approve").disabled = busy || !hasText || !current;
  $("fresh").disabled = busy || !current;
}

async function loadJobs(selectedKey) {
  const sel = $("job");
  let matched = [];
  let recent = [];
  try {
    const url = tab && tab.url ? tab.url : "";
    [matched, recent] = await Promise.all([
      api("/api/device/jobs?url=" + encodeURIComponent(url)).then((d) => d.items || []),
      api("/api/device/recent-jobs").then((d) => d.items || []),
    ]);
  } catch (e) {
    sel.replaceChildren(new Option("Couldn't load jobs", ""));
    setStatus(e.message, "error");
    return;
  }
  const groups = [];
  const seen = new Set();
  const group = (label, items) => {
    const g = document.createElement("optgroup");
    g.label = label;
    for (const j of items) {
      if (seen.has(j.key)) continue;
      seen.add(j.key);
      g.appendChild(new Option(jobLabel(j) + (j.status ? ` (${j.status})` : ""), j.key));
    }
    if (g.children.length) groups.push(g);
  };
  group("Matches this page", matched);
  group("Recent jobs", recent);
  if (!groups.length) {
    sel.replaceChildren(new Option("No prepared jobs yet", ""));
  } else {
    sel.replaceChildren(new Option("Pick the job…", ""), ...groups);
  }
  const key = selectedKey && seen.has(selectedKey) ? selectedKey
    : matched.length ? matched[0].key : "";
  sel.value = key;
  $("job-note").textContent = matched.length ? ""
    : "This page doesn't match a job you prepared. Pick it in the list.";
}

// The focused field on the page: its frame (for Insert) and maxlength (for the limit).
async function focusedTarget() {
  if (!tab) return { error: NO_FIELD };
  try {
    await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true },
      files: ["content.js"] });
    const results = await chrome.scripting.executeScript({
      target: { tabId: tab.id, allFrames: true }, func: () => focusedFieldInfo() });
    return pickInsertTarget(results);
  } catch (e) {
    return { error: "The helper can't work on this page (" + (e.message || e) + ")." };
  }
}

async function ask(fresh) {
  const key = $("job").value;
  const question = $("question").value.trim();
  if (!key) return setStatus("Pick the job first.", "error");
  if (!question) return setStatus("Paste or select a question first.", "error");
  busy = true;
  setButtons();
  setStatus("Writing an answer…");
  const char_limit = limitValue();
  await savePending({ question, key, limit: char_limit, status: "asking", ask: null, error: null });
  try {
    const result = await api("/api/device/ask", { method: "POST",
      body: { key, question, char_limit, fresh: !!fresh } });
    renderAsk(result);
    setStatus("");
    await savePending({ status: "done", ask: result });
  } catch (e) {
    setStatus(e.message, "error");
    await savePending({ status: "error", error: e.message });
  } finally {
    busy = false;
    setButtons();
  }
}

async function approve() {
  if (!current) return;
  busy = true;
  setButtons();
  const text = $("answer").value;
  const body = { approve: true };
  if (text !== (current.answer || "")) body.answer = text;
  try {
    const result = await api("/api/device/asks/" + current.id, { method: "POST", body });
    renderAsk(result);
    setStatus("Saved to your answers. It will be reused next time.", "ok");
    await savePending({ ask: result });
  } catch (e) {
    setStatus(e.message, "error");
  } finally {
    busy = false;
    setButtons();
  }
}

async function copy() {
  const text = $("answer").value;
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = $("answer");
    ta.focus();
    ta.select();
    if (!document.execCommand("copy")) return setStatus("Copy failed: select the answer and press Ctrl+C.", "error");
  }
  setStatus("Copied. Click the answer box on the form and paste (Ctrl+V).", "ok");
}

async function insert() {
  const text = $("answer").value;
  const target = await focusedTarget();
  if (target.error) return setStatus(target.error, "error");
  try {
    const [res] = await chrome.scripting.executeScript({
      target: { tabId: tab.id, frameIds: [target.frameId] },
      func: (t) => insertAnswer(t), args: [text] });
    const r = res && res.result;
    if (r && r.ok) setStatus("Inserted. Check it on the form, then submit yourself.", "ok");
    else setStatus((r && r.reason) || NO_FIELD, "error");
  } catch (e) {
    setStatus("Couldn't insert here (" + (e.message || e) + "). Use Copy instead.", "error");
  }
}

function renderPending(p) {
  if (!p) return;
  if (p.question && !$("question").value) $("question").value = p.question;
  if (p.limit && !$("limit").value) $("limit").value = p.limit;
  if (p.key && [...$("job").options].some((o) => o.value === p.key)) $("job").value = p.key;
  if (p.status === "asking") {
    busy = true;
    setStatus("Writing an answer…");
  } else {
    busy = false;
    if (p.status === "error" || p.status === "needs_job") setStatus(p.error, "error");
    else setStatus("");
    if (p.ask) {
      renderAsk(p.ask);
      chrome.action.setBadgeText({ text: "" });
    }
  }
  setButtons();
}

/** "1.10.0" > "1.9.2": compare dotted versions numerically. */
function newerVersion(server, mine) {
  const a = String(server || "").split(".").map(Number);
  const b = String(mine || "").split(".").map(Number);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const x = a[i] || 0, y = b[i] || 0;
    if (x !== y) return x > y;
  }
  return false;
}

/** Show the update notice when the server has a newer helper than this one. */
async function checkVersion(settings) {
  try {
    const r = await api("/api/device/version", { settings });
    const mine = chrome.runtime.getManifest().version;
    if (newerVersion(r.extension, mine)) {
      $("update-ver").textContent = `(${mine} → ${r.extension})`;
      show($("update"), true);
    }
  } catch { /* older server or offline: say nothing */ }
}

async function init() {
  $("options").addEventListener("click", (e) => { e.preventDefault(); chrome.runtime.openOptionsPage(); });
  $("open-options").addEventListener("click", () => chrome.runtime.openOptionsPage());
  chrome.action.setBadgeText({ text: "" });

  const settings = await getSettings();
  if (!settings.token) {
    show($("setup"), true);
    show($("main"), false);
    return;
  }
  checkVersion(settings);
  [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const { pending } = await chrome.storage.session.get("pending");
  const mine = pending && pending.tabId === (tab && tab.id) ? pending : null;

  $("ask").addEventListener("click", () => ask(false));
  $("fresh").addEventListener("click", () => ask(true));
  $("approve").addEventListener("click", approve);
  $("copy").addEventListener("click", copy);
  $("insert").addEventListener("click", insert);
  $("answer").addEventListener("input", () => { updateCount(); setButtons(); });
  $("limit").addEventListener("input", updateCount);
  $("question").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) ask(false);
  });
  $("job").addEventListener("change", () => savePending({ key: $("job").value }));

  if (mine && mine.question) $("question").value = mine.question;
  setButtons();
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "session" || !changes.pending) return;
    const p = changes.pending.newValue;
    if (p && p.tabId === (tab && tab.id) && p.status !== "asking" && busy) renderPending(p);
  });
  const [, target] = await Promise.all([loadJobs(mine && mine.key), focusedTarget()]);
  if (target.maxLength && !$("limit").value && !(mine && mine.limit)) {
    $("limit").value = target.maxLength;
    $("limit-note").textContent = "from the form";
  }
  // re-read: the right-click ask may have finished while the jobs were loading
  const latest = (await chrome.storage.session.get("pending")).pending;
  renderPending(latest && latest.tabId === (tab && tab.id) ? latest : mine);
  if (!mine || !mine.question) $("question").focus();
}

if (typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id) {
  document.addEventListener("DOMContentLoaded", init);
}
