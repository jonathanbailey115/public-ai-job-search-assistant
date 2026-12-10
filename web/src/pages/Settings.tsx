import { useEffect, useState } from "react";
import { api } from "../api";
import { Plus } from "lucide-react";
import { CopyButton, Loading } from "../components/ui";
import { useData } from "../hooks";
import type { SettingItem } from "../types";

export default function Settings({ toast }: { toast: (m: string, bad?: boolean) => void }) {
  const { data, error, reload } = useData<{ items: SettingItem[] }>("/api/settings");
  const [values, setValues] = useState<Record<string, string>>({});
  useEffect(() => {
    if (data) setValues(Object.fromEntries(data.items.map((i) => [i.name, i.value == null ? "" : String(i.value)])));
  }, [data]);
  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  const save = async (body: Record<string, string | null>) => {
    try {
      await api.put("/api/settings", body);
      reload();
      toast("Saved. The next run uses the new settings.");
    } catch (e) { toast((e as Error).message, true); }
  };
  return (
    <>
      <header className="page-head">
        <h1>Settings</h1>
        <span className="sub">these override <code>.env</code> on the server for every run</span>
      </header>
      <section className="panel">
        <div className="panel-head"><h2>Search and budget</h2></div>
        <div className="tbox"><table>
          <thead><tr><th>Setting</th><th>Value</th><th className="hide-phone">.env default</th><th></th></tr></thead>
          <tbody>
            {data.items.map((i) => (
              <tr key={i.name}>
                <td>{i.label}<div className="faint small">{i.name}</div></td>
                <td><input type="number" step="any" min={i.min} max={i.max} style={{ width: 110 }} value={values[i.name] ?? ""}
                  onChange={(e) => setValues({ ...values, [i.name]: e.target.value })} /></td>
                <td className="muted num hide-phone">{i.default ?? "–"}</td>
                <td>{i.overridden && <button className="btn small ghost" onClick={() => save({ [i.name]: null })}>Reset</button>}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
        <div className="actions" style={{ padding: 16, borderTop: "1px solid var(--border)" }}>
          <button className="btn primary" onClick={() => {
            const changed: Record<string, string> = {};
            data.items.forEach((i) => {
              const v = values[i.name];
              if (v !== "" && String(i.value ?? "") !== v) changed[i.name] = v;
            });
            if (Object.keys(changed).length) save(changed); else toast("Nothing changed.");
          }}>Save changes</button>
        </div>
      </section>
      <Devices toast={toast} />
      <p className="muted small">
        The API key, Discord webhook and dashboard password stay in <code>.env</code> on the server, never in the browser.
      </p>
    </>
  );
}

interface Device { id: number; name: string; created: string; last_used: string | null; revoked: string | null }

function Devices({ toast }: { toast: (m: string, bad?: boolean) => void }) {
  const { data, reload } = useData<{ items: Device[] }>("/api/devices");
  const [name, setName] = useState("Windows PC");
  const [token, setToken] = useState<string | null>(null);
  return (
    <section className="panel">
      <div className="panel-head"><h2>Devices</h2></div>
      <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <p className="muted small">
        A device token lets the form filler on your PC read your apply kits and files over your network (or Tailscale).
        It can only read kits and record that you filled or submitted a form. Revoke it any time.
      </p>
      {data?.items.length ? (
        <table><tbody>{data.items.map((d) => (
          <tr key={d.id}>
            <td>{d.name}</td>
            <td className="muted small" style={{ padding: "8px 0" }}>added {d.created?.slice(0, 10)}{d.last_used ? ` · last used ${d.last_used.slice(0, 10)}` : " · never used"}</td>
            <td>{d.revoked ? <span className="badge">revoked</span> : (
              <button className="btn small danger" onClick={async () => {
                try { await api.del(`/api/devices/${d.id}`); reload(); toast("Device revoked."); }
                catch (e) { toast((e as Error).message, true); }
              }}>Revoke</button>
            )}</td>
          </tr>
        ))}</tbody></table>
      ) : <p className="muted">No devices yet.</p>}
      {token ? (
        <div className="token-box">
          <p><strong>Copy this token now.</strong> It won't be shown again. On your PC run <code>py -m jobassist_fill.cli --login</code> and paste it.</p>
          <div className="cmd"><code>{token}</code><CopyButton text={token} /></div>
          <button className="btn small" onClick={() => setToken(null)}>Done</button>
        </div>
      ) : (
        <div className="actions">
          <input value={name} onChange={(e) => setName(e.target.value)} aria-label="Device name" />
          <button className="btn primary small" onClick={async () => {
            try { const r = await api.post<{ token: string }>("/api/devices", { name }); setToken(r.token); reload(); }
            catch (e) { toast((e as Error).message, true); }
          }}><Plus size={14} />Add device</button>
        </div>
      )}
      </div>
    </section>
  );
}
