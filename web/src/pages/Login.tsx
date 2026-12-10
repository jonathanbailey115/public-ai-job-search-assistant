import { useState } from "react";
import { Briefcase } from "lucide-react";
import { api, setCsrf } from "../api";

export default function Login({ configured, onLogin }: { configured: boolean; onLogin: () => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <div className="login">
      <form
        className="panel"
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError(null);
          try {
            const r = await api.post<{ csrf: string }>("/api/login", { password });
            setCsrf(r.csrf);
            onLogin();
          } catch (err) {
            setError((err as Error).message);
          } finally {
            setBusy(false);
          }
        }}
      >
        <div className="brand">
          <div className="brand-mark"><Briefcase size={18} /></div>
          <div><b>Job Search Assistant</b><span>Self-hosted</span></div>
        </div>
        {!configured ? (
          <p className="error">
            No dashboard password is set. On the server run <code>docker compose run --rm jobassist dashboard-hash</code>,
            put the line it prints in <code>.env</code>, then restart the dashboard.
          </p>
        ) : (
          <>
            <label className="field">
              Password
              <input type="password" autoFocus autoComplete="current-password" value={password}
                onChange={(e) => setPassword(e.target.value)} />
            </label>
            {error && <p className="error">{error}</p>}
            <button className="btn primary" style={{ width: "100%" }} disabled={busy || !password}>Log in</button>
          </>
        )}
      </form>
    </div>
  );
}
