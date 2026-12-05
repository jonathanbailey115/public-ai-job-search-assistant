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
      <div className="page-head">
        <h1>Profile</h1>
        <span className="sub">the only facts resumes and cover letters may use · edit <code>data/profile.yaml</code> on the server to change</span>
      </div>
      <div className="panel">
        <h2>{data.contact.name}</h2>
        <p className="muted">{[data.contact.location, data.contact.email, data.contact.phone].filter(Boolean).join(" · ")}</p>
      </div>
      {(["experience", "project", "support", "education"] as const).map((kind) => (
        <div key={kind} className="section-gap">
          <h2 style={{ marginBottom: 10 }}>{KIND[kind]}</h2>
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(380px, 1fr))" }}>
            {data.entries.filter((e) => e.kind === kind).map((e) => (
              <div key={e.id} className="panel" style={{ marginTop: 0 }}>
                <div className="panel-head">
                  <h3>{e.position ? `${e.position} · ${e.label}` : e.label}</h3>
                  {!e.usable && <span className="badge warn right">held back</span>}
                </div>
                <p className="muted small">{[e.location, e.start && `${e.start} – ${e.end}`, e.technologies.join(", ")].filter(Boolean).join(" · ")}</p>
                <ul className="notes" style={{ marginTop: 8, color: "var(--text)" }}>
                  {e.facts.map((f) => <li key={f.id} className={f.usable ? "" : "faint"}>{f.text} <span className="faint small">[{f.id}]</span></li>)}
                </ul>
              </div>
            ))}
          </div>
        </div>
      ))}
      <div className="two-col section-gap">
        <div className="panel">
          <h2 style={{ marginBottom: 10 }}>Skills</h2>
          {Object.entries(data.skills).map(([cat, list]) => (
            <p key={cat} style={{ marginBottom: 6 }}><span className="muted">{cat}:</span> {list.map((s) => s.name).join(", ")}</p>
          ))}
          <p style={{ marginBottom: 6 }}><span className="muted">Certifications:</span>{" "}
            {data.certifications?.length ? data.certifications.map((c) => c.display).join(", ") : "none"}</p>
        </div>
        <div className="panel">
          <h2 style={{ marginBottom: 10 }}>Standard answers</h2>
          <dl className="kv">
            {Object.entries(data.answers).map(([k, v]) => (
              <Fragment key={k}><dt>{k.replace(/_/g, " ")}</dt><dd>{String(v)}</dd></Fragment>
            ))}
          </dl>
        </div>
      </div>
    </>
  );
}
