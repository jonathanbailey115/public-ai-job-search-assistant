// Background worker: the right-click menu. Selecting a question and choosing
// "Ask Job Search about “…”" asks right away (job matched from the page URL), then opens
// the popup; where the browser can't open it from here (some Chromium-based browsers), the toolbar icon gets
// a "1" badge and the answer is waiting when the user clicks it.
// Nothing here touches the page: inserting happens only from the popup's Insert button.

importScripts("api.js");

const MENU_ID = "ask-job-search";

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: MENU_ID,
      title: "Ask Job Search about “%s”",
      contexts: ["selection"],
    });
  });
  chrome.storage.local.get({ token: "" }).then((s) => {
    if (!s.token) chrome.runtime.openOptionsPage();
  });
});

async function savePending(update) {
  const { pending } = await chrome.storage.session.get("pending");
  const next = Object.assign({}, pending || {}, update);
  await chrome.storage.session.set({ pending: next });
  return next;
}

// Ask about the selected question for the best-matching job. Every step is written to
// chrome.storage.session ("pending") so an open popup can show progress.
async function askFromMenu(question, tab, pageUrl) {
  let pending;
  try {
    const settings = await getSettings();
    const matched = await api("/api/device/jobs?url=" + encodeURIComponent(pageUrl || ""),
      { settings });
    const jobs = (matched && matched.items) || [];
    if (!jobs.length) {
      return await savePending({ status: "needs_job", jobs: [],
        error: "This page doesn't match a job you prepared. Pick the job in the list, then Ask." });
    }
    await savePending({ jobs, key: jobs[0].key });
    const ask = await api("/api/device/ask", { method: "POST", settings,
      body: { key: jobs[0].key, question } });
    pending = await savePending({ status: "done", ask, error: null });
  } catch (e) {
    pending = await savePending({ status: "error", error: e.message || String(e) });
  }
  return pending;
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId !== MENU_ID) return;
  const question = String(info.selectionText || "").trim().slice(0, 2000);
  if (!question) return;
  const pageUrl = info.frameUrl || info.pageUrl || (tab && tab.url) || "";
  // Written before the popup opens so it shows the question at once.
  const started = chrome.storage.session.set({ pending: {
    question, tabId: tab ? tab.id : null, pageUrl, status: "asking", created: Date.now(),
    jobs: [], key: null, ask: null, error: null } });
  chrome.action.setBadgeText({ text: "" });

  try {
    if (chrome.action.openPopup) chrome.action.openPopup().catch(() => {});
  } catch (e) {
    // not supported here (older Chrome, some Chromium-based browsers): the badge below tells the user
  }

  started.then(() => askFromMenu(question, tab, pageUrl)).then(async () => {
    if (!(await popupIsOpen())) {
      chrome.action.setBadgeBackgroundColor({ color: "#4c9aff" });
      chrome.action.setBadgeText({ text: "1" });
    }
  });
});

async function popupIsOpen() {
  try {
    if (chrome.runtime.getContexts) {
      const views = await chrome.runtime.getContexts({ contextTypes: ["POPUP"] });
      return views.length > 0;
    }
  } catch (e) {
    // fall through
  }
  return false;
}
