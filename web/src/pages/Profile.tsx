import { Fragment } from "react";
import { Loading } from "../components/ui";
import { useData } from "../hooks";

interface ProfileData {
  contact: Record<string, string>;
  entries: {
    id: string; kind: string; label: string; usable: boolean; position: string | null; location: string | null;
    start: string; end: string; technologies: string[]; url: string | null;
    facts: { id: string; text: string; tags: string[]; usable: boolean }[];
  }[];
  skills: Record<string, { name: string; usable: boolean }[]>;
  answers: Record<string, unknown>;
  certifications: { id: string; display: string; status: string }[];
}

const KIND: Record<string, string> = { education: "Education", experience: "Experience", project: "Projects", support: "Technical Support Experience" };

export default function Profile() {
  const { data, error } = useData<ProfileData>("/api/profile");
  if (error) return <p className="error">{error}</p>;
  if (!data) return <Loading />;
  return (
    <>
      <header className="page-head">
        <h1>Profile</h1>
        <span className="sub">the only facts resumes and cover letters may use · edit <code>data/profile.yaml</code> on the server to change</span>
      </header>
      <section className="panel">
        <div className="panel-head"><h2>{data.contact.name}</h2>
          <span className="hint">{[data.contact.location, data.contact.email, data.contact.phone].filter(Boolean).join(" · ")}</span></div>
      </section>
      {(["experience", "project", "support", "education"] as const).map((kind) => (
        <div key={kind} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <h2 className="overline">{KIND[kind]}</h2>
          <div className="profile-grid">
            {data.entries.filter((e) => e.kind === kind).map((e) => (
              <section key={e.id} className="panel">
                <div className="panel-head">
                  <h3>{e.position ? `${e.position} · ${e.label}` : e.label}</h3>
                  {!e.usable && <div className="right"><span className="badge warn">held back</span></div>}
                </div>
                <div className="panel-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <p className="muted small">{[e.location, e.start && `${e.start} – ${e.end}`, e.technologies.join(", ")].filter(Boolean).join(" · ")}</p>
                  <ul className="notes" style={{ color: "var(--text)" }}>
                    {e.facts.map((f) => <li key={f.id} className={f.usable ? "" : "faint"}>{f.text} <span className="faint small mono">[{f.id}]</span></li>)}
                  </ul>
                </div>
              </section>
            ))}
          </div>
        </div>
      ))}
      <div className="cols">
        <section className="panel">
          <div className="panel-head"><h2>Skills</h2></div>
          <div className="panel-body">
          {Object.entries(data.skills).map(([cat, list]) => (
            <p key={cat} style={{ marginBottom: 6 }}><span className="muted">{cat}:</span> {list.map((s) => s.name).join(", ")}</p>
          ))}
          <p style={{ marginBottom: 6 }}><span className="muted">Certifications:</span>{" "}
            {data.certifications?.length ? data.certifications.map((c) => c.display).join(", ") : "none"}</p>
          </div>
        </section>
        <section className="panel">
          <div className="panel-head"><h2>Standard answers</h2></div>
          <dl className="kv panel-body" style={{ gridTemplateColumns: "180px minmax(0, 1fr)" }}>
            {Object.entries(data.answers).map(([k, v]) => (
              <Fragment key={k}><dt>{k.replace(/_/g, " ")}</dt><dd>{String(v)}</dd></Fragment>
            ))}
          </dl>
        </section>
      </div>
    </>
  );
}
