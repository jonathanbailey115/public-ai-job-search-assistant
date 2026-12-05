# AI Job Search Assistant

A self-hosted job and internship finder. Twice a day it collects new postings from public job
boards, filters them with plain rules, scores the rest against your profile with Claude, and
writes a one-page resume (and, when asked for, a cover letter) for the best matches. Every
resume bullet is **fact-checked against your own profile**, so nothing is invented. You review
everything on a private dashboard and apply yourself: nothing is ever submitted for you.

![Today page of the dashboard](docs/screenshots/today.png)

## Features

- **Collects** from company boards (Greenhouse, Lever and Ashby public APIs, Workday and iCIMS
  career sites), the SimplifyJobs internship lists, and optional free search APIs (Adzuna,
  JSearch, USAJOBS). New company boards are learned automatically from the lists.
- **Filters** with rules you can read: job type, role family, commute time from your home
  city, remote/hybrid, relocation, pay floor, seniority, posting age, and an optional
  internship-for-credit check that rates each posting *likely*, *check* or *no*.
- **Scores** the survivors 1-5 with Claude Haiku, reading your plain-English preferences. With
  no API key it falls back to a free keyword score.
- **Tailors** a one-page resume for the best matches with Claude Sonnet, using only facts from
  `data/profile.yaml`, and renders a PDF with RenderCV (Typst), or a built-in template.
- **Fact-checks** every bullet and cover-letter paragraph (see below).
- **Keyword check** shows which of the posting's keywords the resume covers, honestly: missing
  skills are listed, not added.
- **Dashboard** (FastAPI + React) to review each job, preview the exact resume, approve, skip,
  regenerate, write a cover letter, track application status, and change settings.
- **Discord summary** after each run with the PDFs attached, plus API-key expiry reminders.
- **Budget limits** per run and per month, enforced by the program itself.

| Matches | Review page |
| --- | --- |
| ![Matches](docs/screenshots/matches.png) | ![Review with resume preview](docs/screenshots/review.png) |

![Keyword coverage tab](docs/screenshots/keywords.png)

*Screenshots use a demo database with fictional postings and the fictional "Alex Example"
profile.*

## How it works

```mermaid
flowchart LR
    A[Job boards<br/>Greenhouse, Lever, Ashby,<br/>Workday, iCIMS] --> C[Collect]
    B[SimplifyJobs lists<br/>Adzuna, JSearch, USAJOBS] --> C
    C --> F[Rule filters<br/>role, commute, pay,<br/>seniority, credit check]
    F --> E[Fill in thin listings]
    E --> S[Score 1-5<br/>Claude Haiku]
    S -->|4-5| T[Tailor resume<br/>Claude Sonnet]
    P[(profile.yaml<br/>facts with IDs)] --> T
    T --> K[Fact check<br/>rules + Claude pass]
    K --> R[Render PDF]
    R --> D[(SQLite)]
    D --> W[Dashboard]
    R --> N[Discord summary]
```

A systemd timer starts one run in Docker twice a day. The dashboard is a second container
that only listens on your Tailscale IP or on localhost. More detail:
[docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md).

## How truthfulness is enforced

- `data/profile.yaml` is the only source of facts, and every fact has an ID.
- Claude must cite fact IDs for every bullet. `factcheck.py` rejects a bullet that cites an
  unknown or unapproved fact; adds a number, month or year that isn't in the cited facts; names
  a tool that isn't in the profile, or another employer; uses a stronger claim (*led*,
  *managed*, *expert*, *improved*) than the facts; turns a target into an achievement; or is
  much longer than its sources.
- A rejected bullet falls back to the original fact text. A second, cheap Claude pass flags
  softer overstatement, and those bullets are reverted too.
- Job titles, employers and dates always come from the profile, never from Claude.
- Facts marked `draft_needs_approval` and skills marked `needs_confirmation` are never used.
- Every resume comes with a `.notes.txt` listing what the checker changed.

## Quick start

Full instructions: **[docs/SETUP.md](docs/SETUP.md)**. Prefer to be walked through it? Paste
**[docs/AI_SETUP_PROMPT.md](docs/AI_SETUP_PROMPT.md)** (or `AI_SETUP_PROMPT.txt`) into an AI
assistant such as Claude Code and it will interview you and set everything up.

1. Install Docker with the Compose plugin on a Linux server that's always on.
2. Clone the repo:
   `git clone https://github.com/jonathanbailey115/public-ai-job-search-assistant.git ~/job-search-assistant`
3. `cd ~/job-search-assistant && cp .env.example .env && chmod 600 .env`
4. Get a Claude API key and put it in `.env` with `nano .env` (also set its expiry date).
5. `cp data/profile.example.yaml data/profile.yaml` and replace the example with your own
   facts.
6. Edit `data/locations.yaml` and `data/searches.yaml` for your home city, and
   `data/boards.yaml` for employers you care about.
7. `docker compose build && docker compose run --rm jobassist profile-check`
8. Try it offline, then live without Claude, then with Claude:
   `docker compose run --rm jobassist run --dry-run --fixtures tests/fixtures --no-ai`,
   `run --dry-run --no-ai`, `run --dry-run`.
9. Turn on the twice-a-day timer (`deploy/systemd/`).
10. Set a dashboard password and start it: `docker compose up -d dashboard`.

## Costs

The program has no running costs of its own. Claude API use is usually a few cents per run
(Haiku for scoring, Sonnet only for the few postings that get a resume), so a twice-daily
schedule typically costs a few dollars a month. `RUN_BUDGET_USD` and `MONTHLY_BUDGET_USD` cap
it; also set a spend limit in the Anthropic Console. The optional search APIs have free tiers.

## Tech stack

Python 3.12, httpx, Pydantic, SQLite, Anthropic SDK, RenderCV / Typst, FastAPI, React +
TypeScript + Vite, Docker Compose, systemd, Tailscale (optional), Discord webhooks.

## Development

```bash
pip install -e ".[dev]"
pytest                    # no network or API key needed: sample feeds and a fake Claude client
ruff check src tests
cd web && npm ci && npm run typecheck && npm run build
```

## About this project

Built with AI-assisted development (Claude Code): designed, directed, tested and deployed by
the repo owner.

## License

[MIT](LICENSE)
