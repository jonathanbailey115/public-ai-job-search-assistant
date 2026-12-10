// Options: dashboard address and device token, kept in chrome.storage.local.
// A non-default address needs that site's permission, asked for here (it's a click).

const $ = (id) => document.getElementById(id);

function setStatus(text, kind) {
  const el = $("status");
  el.textContent = text || "";
  el.className = "status" + (kind ? " " + kind : "");
  el.classList.toggle("hidden", !text);
}

async function load() {
  const s = await getSettings();
  $("server").value = s.server;
  $("token").value = s.token;
}

// Save the form; returns the saved settings, or null if something is wrong.
async function save() {
  const server = normServer($("server").value) || (!$("server").value.trim() ? DEFAULT_SERVER : "");
  if (!server) {
    setStatus("That address doesn't look right. Example: http://YOUR-SERVER:8800", "error");
    return null;
  }
  if (server !== DEFAULT_SERVER) {
    // Must run straight from the click (no await before it) for the browser to ask.
    const granted = await chrome.permissions.request({ origins: [server + "/*"] });
    if (!granted) {
      setStatus("The helper needs permission to reach " + server + ". Click Save again and allow it.", "error");
      return null;
    }
  }
  const token = $("token").value.trim();
  await chrome.storage.local.set({ server, token });
  $("server").value = server;
  return { server, token };
}

$("save").addEventListener("click", async () => {
  const s = await save();
  if (s) setStatus(s.token ? "Saved." : "Saved. Paste a device token to start.", "ok");
});

$("test").addEventListener("click", async () => {
  const s = await save();
  if (!s) return;
  setStatus("Testing…");
  try {
    const data = await api("/api/device/recent-jobs", { settings: s });
    const n = (data.items || []).length;
    setStatus(`Connected. ${n} recent job${n === 1 ? "" : "s"} found.`, "ok");
  } catch (e) {
    setStatus(e.message, "error");
  }
});

load();
