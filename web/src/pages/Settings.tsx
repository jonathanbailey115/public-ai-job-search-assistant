import { useEffect, useState } from "react";
import { api } from "../api";
import { Loading } from "../components/ui";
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
      <div className="page-head">
        <h1>Settings</h1>
        <span className="sub">these override <code>.env</code> on the server for every run</span>
      </div>
      <div className="panel">
        <table>
          <thead><tr><th>Setting</th><th>Value</th><th>.env default</th><th></th></tr></thead>
          <tbody>
            {data.items.map((i) => (
              <tr key={i.name}>
                <td>{i.label}<div className="faint small">{i.name}</div></td>
                <td><input type="number" step="any" min={i.min} max={i.max} style={{ width: 110 }} value={values[i.name] ?? ""}
                  onChange={(e) => setValues({ ...values, [i.name]: e.target.value })} /></td>
                <td className="muted">{i.default ?? "–"}</td>
                <td>{i.overridden && <button className="btn small ghost" onClick={() => save({ [i.name]: null })}>Reset</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="actions" style={{ marginTop: 14 }}>
          <button className="btn primary" onClick={() => {
            const changed: Record<string, string> = {};
            data.items.forEach((i) => {
              const v = values[i.name];
              if (v !== "" && String(i.value ?? "") !== v) changed[i.name] = v;
            });
            if (Object.keys(changed).length) save(changed); else toast("Nothing changed.");
          }}>Save changes</button>
        </div>
      </div>
      <p className="muted small section-gap">
        The API key, Discord webhook and dashboard password stay in <code>.env</code> on the server, never in the browser.
      </p>
    </>
  );
}
