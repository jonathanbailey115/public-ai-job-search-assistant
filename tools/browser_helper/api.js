// Shared by the popup, options page and background worker: settings and server calls.
// The token stays in chrome.storage.local on this computer; it is only sent to the server.

// Change it in the helper's Options to your server, e.g. http://YOUR-SERVER:8800.
var DEFAULT_SERVER = "http://localhost:8800";

async function getSettings() {
  const s = await chrome.storage.local.get({ server: DEFAULT_SERVER, token: "" });
  return { server: normServer(s.server) || DEFAULT_SERVER, token: (s.token || "").trim() };
}

function normServer(value) {
  let v = String(value || "").trim().replace(/\/+$/, "");
  if (!v) return "";
  if (!/^https?:\/\//i.test(v)) v = "http://" + v;
  try {
    const u = new URL(v);
    return u.origin;
  } catch (e) {
    return "";
  }
}

// fetch a /api/device/* path; resolves to the JSON body or throws an Error with a
// message the user can act on.
async function api(path, { method = "GET", body, settings } = {}) {
  const s = settings || (await getSettings());
  if (!s.token) throw new Error("No device token yet. Open the helper's Options and paste one.");
  let r;
  try {
    r = await fetch(s.server + path, {
      method,
      headers: Object.assign({ Authorization: "Bearer " + s.token },
        body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    throw new Error("Can't reach the dashboard at " + s.server + ". Is the server on and reachable from this computer (VPN or Tailscale connected)?");
  }
  let data = null;
  try {
    data = await r.json();
  } catch (e) {
    data = null;
  }
  if (!r.ok) {
    if (r.status === 401) throw new Error("The dashboard didn't accept the device token. Paste a new one in Options.");
    const detail = data && typeof data.detail === "string" ? data.detail : "HTTP " + r.status;
    throw new Error(detail);
  }
  return data;
}

function jobLabel(j) {
  return [j.company, j.title].filter(Boolean).join(" · ");
}
