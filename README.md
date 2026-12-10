# AI Job Search Assistant

A self-hosted job and internship finder. Twice a day it collects new postings from public job
boards, filters them with plain rules, scores the rest against your profile with Claude, and
writes a one-page resume and a cover letter for the best matches. Every resume bullet,
cover-letter paragraph and drafted application answer is **fact-checked against your own
profile**, so nothing is invented. You review everything on a private dashboard, apply with an
apply kit that has every form question already answered, and track replies from your email.
Nothing is ever submitted without your approval.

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
- **Tailors** a one-page resume for every 4-5 match with Claude Sonnet, using only facts from
  `data/profile.yaml`, plus a cover letter, and renders PDFs with RenderCV (Typst), or a
  built-in template.
- **Verify** checks that each job is real before it costs you time or Claude money: links to
  the company's own hiring system or board count as real; fees, check or equipment schemes,
  chat-app interviews, blocked scam/repost sites and newly registered websites mark a job
  as likely fake, and it's hidden with the reasons.
- **Detects remote jobs** from the title and the description ("fully remote", "remote or
  hybrid"), not just the location line, and ignores negations and "hybrid cloud".
- **Fact-checks** every bullet and cover-letter paragraph (see below).
- **Keyword check** shows which of the posting's keywords the resume covers, honestly: missing
  skills are listed, not added.
- **Apply kit**: for each match, the application form's questions in order with your answers
  (from your profile and standard answers, or drafted by Claude and fact-checked for your
  approval), copy buttons and your files. Three ways to apply: copy and paste, **fill in my
  browser** (a small Windows tool, `jobassist-fill`, fills the form in your own browser and
  stops before Submit), or an optional server **auto-submit** that is off by default and only
  runs after you approve a dry run's screenshots.
- **Ask about this job**: paste any question from an application form and get a
  fact-checked answer in seconds, written from your profile, this job's resume and cover
  letter, and your earlier approved answers. A **browser helper extension** does the same
  right from the form page and can insert the answer into the box (it never clicks or
  submits).
- **Email tracking**: reads your job-search Gmail read-only with an app password, moves
  application statuses forward (applied, interview, assessment, offer, rejected), sends a
  Discord note for interviews and offers, and drafts follow-ups after 14 days of silence.
- **Add a job** by hand (from Handshake, a careers page or a tip): it's scored and gets a
  resume, cover letter and apply kit like any other match.
- **Dashboard** (FastAPI + React) with Today, Matches, Applications and Inbox pages; a job
  page with Why it matched and Resume (exact preview), Keywords, Cover letter and Apply tabs;
  device tokens for the helpers; and settings. Dark design with Inter / JetBrains Mono and
  Lucide icons; works on a phone.
- **Discord summary** after each run with the PDFs attached, plus API-key expiry reminders.
- **Budget limits** per run and per month, enforced by the program itself.

| Matches | Job page |
| --- | --- |
| ![Matches](docs/screenshots/matches.png) | ![Job page with resume preview](docs/screenshots/review.png) |

| Apply tab with Ask about this job | Inbox |
| --- | --- |
| ![Apply tab](docs/screenshots/apply.png) | ![Inbox](docs/screenshots/inbox.png) |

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
    R --> AK[Apply kit<br/>form questions + answers]
    AK --> D[(SQLite)]
    M[Gmail, read-only] --> D
    D --> W[Dashboard]
    W --> AP[You apply: copy & paste,<br/>fill in my browser,<br/>or approved auto-submit]
    R --> N[Discord summary]
```

A systemd timer starts one run in Docker twice a day. The dashboard is a second container
that only listens on your Tailscale IP or on localhost. More detail:
[docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md). Applying, the helpers and email tracking:
[docs/APPLYING.md](docs/APPLYING.md).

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
- Application answers (kit drafts, Ask about this job, the browser helper) go through the
  same checks: numbers and tools must be in your profile or the posting, no other company's
  name, and nothing is used until you approve it.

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
11. Optional: email tracking (a Gmail app password in `.env`), the Windows form filler and
    the browser helper extension: see [docs/APPLYING.md](docs/APPLYING.md).

## Costs

The program has no running costs of its own. Claude API use is usually a few cents per run
(Haiku for scoring and email sorting, Sonnet only for the few postings that get a resume and
cover letter), so a twice-daily
schedule typically costs a few dollars a month. `RUN_BUDGET_USD` and `MONTHLY_BUDGET_USD` cap
it; also set a spend limit in the Anthropic Console. The optional search APIs have free tiers.

## Tech stack

Python 3.12, httpx, Pydantic, SQLite, Anthropic SDK, RenderCV / Typst, FastAPI, React +
TypeScript + Vite (Lucide icons, Inter and JetBrains Mono fonts), Playwright (form filler,
optional auto-submit), IMAP (read-only email), a Manifest V3 browser extension, Docker
Compose, systemd, Tailscale (optional), Discord webhooks.

## Development

```bash
pip install -e ".[dev]"
pytest                    # no network or API key needed: sample feeds and a fake Claude client
                          # (the filler and extension tests use Playwright's Chromium if
                          #  installed: `playwright install chromium`; otherwise they skip)
ruff check src tests
cd web && npm ci && npm run typecheck && npm run build
```

## About this project

Built with AI-assisted development (Claude Code): designed, directed, tested and deployed by
the repo owner.

## License

[MIT](LICENSE)
