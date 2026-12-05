"""Turn a checked TailoredResume into a one-page PDF.

Primary path: RenderCV (YAML -> Typst -> PDF). RenderCV downloads its Typst template package
the first time it runs, so it needs internet access once (fine on a home server).
Fallback: a small built-in Typst template compiled with the `typst` Python package and the
fonts that ship with rendercv-fonts. It needs no network, so a resume is always produced.
"""

from __future__ import annotations

import logging
import re
import subprocess
from datetime import date
from pathlib import Path

import yaml

from .models import TailoredResume
from .profile import Profile

log = logging.getLogger("jobassist.render")

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def slugify(text: str, limit: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")
    return (s[:limit].rstrip("-") or "resume")


def _ym(value) -> str:
    """profile dates are YYYY-MM (YAML may load them as str or int pieces)."""
    return str(value)


def _pretty(value) -> str:
    v = str(value)
    if v == "present":
        return "Present"
    m = re.match(r"(\d{4})-(\d{2})", v)
    return f"{MONTHS[int(m.group(2)) - 1]} {m.group(1)}" if m else v


def _education_facts(resume: TailoredResume, entry) -> list[str]:
    """The education lines this resume shows: the chosen ids, else GPA + general coursework."""
    usable = {f.id: f for f in entry.facts if f.usable}
    ids = [i for i in resume.education_fact_ids if i in usable]
    if not ids:
        ids = [i for i in usable if i.endswith(("gpa", ".coursework"))]
    return [usable[i].text for i in ids]


ACCENT = (0, 79, 144)  # dark blue: name and section headings
SKILLS_MARKER = "RCVSKILLSGRID"  # replaced with a two-column Typst grid after RenderCV runs
SKILL_COL_CHARS = 52  # "Label: items" up to this long fits half the page width


def skill_rows(resume: TailoredResume, profile: Profile) -> list[tuple[str, str]]:
    """(label, items) rows for the skills block, grouped by category in resume order, then a
    Certifications row (in-progress ones say so) when the resume shows any."""
    cats: dict[str, list[str]] = {}
    for sid in resume.skill_ids:
        s = profile.skills.get(sid)
        if s is not None:
            cats.setdefault(s.category, []).append(s.name)
    rows = [(k, ", ".join(v)) for k, v in cats.items()]
    certs = [profile.certifications[c].display for c in resume.certification_ids
             if c in profile.certifications]
    if certs:
        rows.append(("Certifications", "; ".join(certs)))
    return rows


def skill_layout(rows: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """Lines of the skills block: two short groups share a line (two columns); a long group
    gets a line of its own. Order is kept."""
    lines: list[list[tuple[str, str]]] = []
    pending: tuple[str, str] | None = None
    for row in rows:
        short = len(f"{row[0]}: {row[1]}") <= SKILL_COL_CHARS
        if short and pending is None:
            pending = row
        elif short:
            lines.append([pending, row])
            pending = None
        else:
            if pending is not None:
                lines.append([pending])
                pending = None
            lines.append([row])
    if pending is not None:
        lines.append([pending])
    return lines


def skills_grid_typst(rows: list[tuple[str, str]]) -> str:
    """Typst for the skills block: a two-column grid, long groups spanning both columns."""
    cells = []
    for line in skill_layout(rows):
        if len(line) == 2:
            cells += [f"[#strong({_t(lab + ':')}) #{_t(txt)}]" for lab, txt in line]
        else:
            lab, txt = line[0]
            cells.append(f"grid.cell(colspan: 2)[#strong({_t(lab + ':')}) #{_t(txt)}]")
    return ("#grid(columns: (1fr, 1fr), column-gutter: 1.2em, row-gutter: 0.42em, "
            + ", ".join(cells) + ")")


def build_rendercv_dict(resume: TailoredResume, profile: Profile,
                        skills_marker: bool = False) -> dict:
    """RenderCV input. With skills_marker, the skills section is a placeholder that
    render_resume() swaps for a two-column grid; without it, plain one-line entries (the
    human-readable copy saved next to the PDF)."""
    c = profile.contact
    cv: dict = {"name": c["name"], "location": c.get("location"), "email": c.get("email"),
                "phone": c.get("phone"), "social_networks": []}
    if c.get("linkedin"):
        cv["social_networks"].append({"network": "LinkedIn", "username": c["linkedin"]})
    if c.get("github"):
        cv["social_networks"].append({"network": "GitHub", "username": c["github"]})

    sections: dict = {}
    if resume.objective:
        sections["objective"] = [resume.objective]
    edu = []
    for e in profile.entries_of("education"):
        d = e.data
        edu.append({
            "institution": d["institution"], "area": d["area"], "degree": d.get("degree"),
            "location": d.get("location"), "date": f"Expected {_pretty(d.get('end_date'))}",
            "highlights": _education_facts(resume, e),
        })
    sections["education"] = edu

    rows = skill_rows(resume, profile)
    if rows:
        sections["technical_skills"] = ([SKILLS_MARKER] if skills_marker else
                                        [{"label": k, "details": v} for k, v in rows])

    if resume.projects:
        projects = []
        for te in resume.projects:
            d = profile.entries[te.entry_id].data
            tech = ", ".join(map(str, d.get("technologies") or []))
            name = f"[{d['name']}]({d['url']})" if d.get("url") else d["name"]
            projects.append({"name": name, "summary": tech or None,
                             "highlights": [b.text for b in te.bullets]})
        sections["projects"] = projects

    if resume.support:
        sections["technical_support_experience"] = [
            {"name": profile.entries[te.entry_id].data.get("name")
             or profile.entries[te.entry_id].label,
             "location": profile.entries[te.entry_id].data.get("location"),
             "highlights": [b.text for b in te.bullets]}
            for te in resume.support]

    if resume.experience:
        exp = []
        for te in resume.experience:
            d = profile.entries[te.entry_id].data
            exp.append({"company": d["company"], "position": d["position"],
                        "location": d.get("location"), "start_date": _ym(d["start_date"]),
                        "end_date": _ym(d["end_date"]),
                        "highlights": [b.text for b in te.bullets]})
        sections["experience"] = exp

    cv["sections"] = sections
    return {
        "cv": cv,
        "design": {
            "theme": "classic",
            # single column, subtle dark-blue accent on the name and section headings
            "colors": {"name": f"rgb{ACCENT}", "section_titles": f"rgb{ACCENT}",
                       "links": f"rgb{ACCENT}", "connections": "rgb(55, 55, 55)"},
            "page": {"size": "us-letter", "top_margin": "0.5in", "bottom_margin": "0.5in",
                     "left_margin": "0.55in", "right_margin": "0.55in", "show_footer": False,
                     "show_top_note": False},
            # no "2 years 2 months" lines under jobs: dates are enough
            "sections": {"show_time_spans_in": [],
                         "space_between_regular_entries": "0.75em"},
            # tighter than RenderCV's airy defaults so a full student resume fits one
            # page without dropping the objective or the support section (body stays 10pt)
            "typography": {"line_spacing": "0.5em", "alignment": "left",
                           "font_size": {"name": "26pt", "connections": "9pt",
                                         "section_titles": "1.25em"}},
            "header": {"connections": {"space_between_connections": "0.35cm"},
                       "space_below_name": "0.35cm", "space_below_headline": "0.3cm",
                       "space_below_connections": "0.35cm"},
            "section_titles": {"space_above": "0.3cm", "space_below": "0.15cm"},
            # bullets use the full page width instead of stopping at the date column
            "entries": {"date_and_location_width": "4.2cm", "side_space": "0.1cm",
                        "short_second_row": False},
        },
    }


# ------------------------------------------------------------------- fallback
def _t(text: str) -> str:
    """A Typst string literal (safe for any characters)."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _strip_md_link(text: str) -> str:
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)


def builtin_typst(resume: TailoredResume, profile: Profile) -> str:
    c = profile.contact
    contact = " | ".join(x for x in [
        c.get("location"), c.get("phone"), c.get("email"),
        f"linkedin.com/in/{c['linkedin']}" if c.get("linkedin") else None,
        f"github.com/{c['github']}" if c.get("github") else None] if x)
    out = [
        '#set page(paper: "us-letter", margin: (x: 0.55in, y: 0.5in))',
        '#set text(font: "Source Sans 3", size: 10pt)',
        "#set par(justify: false, leading: 0.45em, spacing: 0.55em)",
        "#set list(spacing: 0.4em, indent: 4pt)",
        "#let sec(t) = { v(6pt); text(size: 11.5pt, weight: \"bold\", fill: rgb(0, 79, 144), "
        "upper(t)); v(-6pt); line(length: 100%, stroke: 0.5pt + rgb(0, 79, 144)); v(1pt) }",
        "#let row(l, r) = grid(columns: (1fr, auto), l, align(right, r))",
        f"#align(center, text(size: 22pt, weight: \"bold\", fill: rgb{ACCENT}, "
        f"{_t(c['name'])}))",
        f"#align(center, text(size: 9.5pt, {_t(contact)}))",
    ]
    if resume.objective:
        out.append(f"#sec({_t('Objective')})")
        out.append(f"#{_t(resume.objective)}")
    out.append(f"#sec({_t('Education')})")
    for e in profile.entries_of("education"):
        d = e.data
        out.append(f"#row(strong({_t(d['institution'])}), {_t(d.get('location', ''))})")
        out.append(f"#row(emph({_t(str(d.get('degree', '')) + ' in ' + d['area'])}), "
                   f"{_t('Expected ' + _pretty(d.get('end_date')))})")
        for text in _education_facts(resume, e):
            out.append(f"- #({_t(text)})")
    rows = skill_rows(resume, profile)
    if rows:
        out.append(f"#sec({_t('Technical Skills')})")
        out.append(skills_grid_typst(rows))
    if resume.projects:
        out.append(f"#sec({_t('Projects')})")
        for te in resume.projects:
            d = profile.entries[te.entry_id].data
            tech = ", ".join(map(str, d.get("technologies") or []))
            out.append(f"#row(strong({_t(_strip_md_link(d['name']))}), emph({_t(tech)}))")
            out.extend(f"- #({_t(b.text)})" for b in te.bullets)
    if resume.support:
        out.append(f"#sec({_t('Technical Support Experience')})")
        for te in resume.support:
            d = profile.entries[te.entry_id].data
            out.append(f"#row(strong({_t(d.get('name') or te.entry_id)}), "
                       f"{_t(d.get('location', '') or '')})")
            out.extend(f"- #({_t(b.text)})" for b in te.bullets)
    if resume.experience:
        out.append(f"#sec({_t('Experience')})")
        for te in resume.experience:
            d = profile.entries[te.entry_id].data
            dates = f"{_pretty(d['start_date'])} - {_pretty(d['end_date'])}"
            out.append(f"#row(strong({_t(d['company'])}), {_t(d.get('location', ''))})")
            out.append(f"#row(emph({_t(d['position'])}), {_t(dates)})")
            out.extend(f"- #({_t(b.text)})" for b in te.bullets)
    return "\n".join(out) + "\n"


def _font_dir() -> str | None:
    try:
        import rendercv_fonts

        return str(Path(rendercv_fonts.__file__).parent)
    except ImportError:
        return None


def render_builtin(resume: TailoredResume, profile: Profile, pdf_path: Path) -> Path:
    import typst

    src = pdf_path.with_suffix(".typ")
    src.write_text(builtin_typst(resume, profile), encoding="utf-8")
    fonts = _font_dir()
    pdf_path.write_bytes(typst.compile(str(src), font_paths=[fonts] if fonts else []))
    return pdf_path


def render_with_rendercv(resume: TailoredResume, profile: Profile, out_dir: Path, name: str,
                         pdf_path: Path) -> None:
    """RenderCV writes the Typst source; the skills placeholder is swapped for a two-column
    grid; then Typst compiles it. Raises RuntimeError on any failure (caller falls back)."""
    work = out_dir / f".rendercv_{name}"
    work.mkdir(parents=True, exist_ok=True)
    src_yaml = work / "input.yaml"
    typ_path = work / f"{name}.typ"
    data = build_rendercv_dict(resume, profile, skills_marker=True)
    src_yaml.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                        encoding="utf-8")
    proc = subprocess.run(
        ["rendercv", "render", src_yaml.name, "--typst-path", typ_path.name,
         "--dont-generate-pdf", "--dont-generate-markdown", "--dont-generate-html",
         "--dont-generate-png", "--quiet"],
        cwd=work, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not typ_path.exists():
        raise RuntimeError((proc.stderr or proc.stdout or "rendercv failed").strip()[-300:])
    typ = typ_path.read_text(encoding="utf-8")
    rows = skill_rows(resume, profile)
    if rows:
        if SKILLS_MARKER not in typ:
            raise RuntimeError("skills placeholder missing from RenderCV output")
        typ = "\n".join(skills_grid_typst(rows) if line.strip() == SKILLS_MARKER else line
                         for line in typ.split("\n"))
        typ_path.write_text(typ, encoding="utf-8")
    try:
        import typst

        fonts = _font_dir()
        pdf_path.write_bytes(typst.compile(str(typ_path),
                                           font_paths=[fonts] if fonts else []))
    except Exception as e:  # compile errors, missing packages offline, ...
        raise RuntimeError(f"typst: {type(e).__name__}: {str(e)[:250]}") from e


def render_resume(resume: TailoredResume, profile: Profile, out_dir: Path, name: str,
                  use_rendercv: bool = True) -> dict:
    """Write <name>.yaml and <name>.pdf into out_dir. Returns paths and which engine worked."""
    out_dir.mkdir(parents=True, exist_ok=True)
    yaml_path = out_dir / f"{name}.yaml"
    pdf_path = out_dir / f"{name}.pdf"
    data = build_rendercv_dict(resume, profile)
    yaml_path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                         encoding="utf-8")
    result = {"yaml": str(yaml_path), "pdf": None, "engine": None, "error": None}
    if use_rendercv:
        try:
            render_with_rendercv(resume, profile, out_dir, name, pdf_path)
            result.update(pdf=str(pdf_path), engine="rendercv")
            return result
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as e:
            result["error"] = f"{type(e).__name__}: {e}"[-400:]
            log.warning("RenderCV failed, using built-in template: %s", result["error"])
    try:
        render_builtin(resume, profile, pdf_path)
        result.update(pdf=str(pdf_path), engine="builtin")
    except Exception as e:  # keep the YAML even if PDF fails
        result["error"] = f"{result['error'] or ''} | builtin: {type(e).__name__}: {e}"
        log.error("PDF rendering failed: %s", e)
    return result


def pdf_page_count(path: str | Path) -> int:
    data = Path(path).read_bytes()
    return len(re.findall(rb"/Type\s*/Page(?!s)", data))


def trim_once(resume: TailoredResume) -> bool:
    """Remove one thing to save space, least relevant first. Projects and jobs are ordered
    most relevant first, so cuts start from the end. Returns False when nothing sensible is
    left to cut. Order (see data/resume_guide.md):
      1. extra bullets on lower-ranked projects (down to 2 each; the top project keeps 3)
      2. second bullets on older jobs (the current job keeps 2)
      3. the informal support entry down to 1 bullet
      4. skills beyond 16
      5. a 4th project
      6. the top project down to 2 bullets, then the current job down to 1
      7. skills beyond 14
      8. the objective (only present when it helps this posting, so it goes late)
      9. the informal support entry
     10. a 3rd project, skills beyond 12
    """
    def cut(entries, floor_first: int, floor_rest: int, start: int = 0) -> bool:
        for idx in range(len(entries) - 1, start - 1, -1):
            floor = floor_first if idx == 0 else floor_rest
            if len(entries[idx].bullets) > floor:
                entries[idx].bullets.pop()
                return True
        return False

    if cut(resume.projects, 3, 2):
        return True
    if cut(resume.experience, 2, 1, start=1):
        return True
    if cut(resume.support, 1, 1):
        return True
    if len(resume.skill_ids) > 16:
        del resume.skill_ids[16:]
        return True
    if len(resume.projects) > 3:
        resume.projects.pop()
        return True
    if resume.projects and len(resume.projects[0].bullets) > 2:
        resume.projects[0].bullets.pop()
        return True
    if resume.experience and len(resume.experience[0].bullets) > 1:
        resume.experience[0].bullets.pop()
        return True
    if len(resume.skill_ids) > 14:
        del resume.skill_ids[14:]
        return True
    if resume.objective:
        resume.objective = None
        resume.objective_sources = []
        return True
    if resume.support:
        resume.support.pop()
        return True
    if len(resume.projects) > 2:
        resume.projects.pop()
        return True
    if len(resume.skill_ids) > 12:
        del resume.skill_ids[12:]
        return True
    return False


def render_one_page(resume: TailoredResume, profile: Profile, out_dir: Path, name: str,
                    use_rendercv: bool = True, max_tries: int = 14) -> dict:
    """Render, and while the PDF runs past one page, trim a bullet and render again."""
    result = render_resume(resume, profile, out_dir, name, use_rendercv)
    tries = 0
    while result.get("pdf") and pdf_page_count(result["pdf"]) > 1 and tries < max_tries:
        if not trim_once(resume):
            break
        tries += 1
        # once RenderCV has failed, don't keep retrying it on every trim
        result = render_resume(resume, profile, out_dir, name,
                               use_rendercv and result.get("engine") == "rendercv")
    result["pages"] = pdf_page_count(result["pdf"]) if result.get("pdf") else 0
    result["trimmed"] = tries
    return result


def output_dir_for(base: Path, day: date | None = None) -> Path:
    return base / (day or date.today()).isoformat()
