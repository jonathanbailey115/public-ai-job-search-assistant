# Setup and usage

This guide takes you from a fresh server to a twice-daily schedule with a private dashboard.
Allow an hour or two, most of it for writing your profile.

> **Want help?** Paste [AI_SETUP_PROMPT.md](AI_SETUP_PROMPT.md) into an AI assistant (ideally
> Claude Code running on your server). It interviews you, helps write your profile, and runs
> these steps with you.

Contents: [Requirements](#requirements) · [Install](#1-install-docker-and-clone) ·
[.env](#2-create-env) · [Profile](#3-write-your-profile) ·
[Search settings](#4-customize-the-search) · [Test](#5-build-and-test) ·
[Schedule](#6-turn-on-the-schedule) · [Dashboard](#7-dashboard) ·
[Applying and email](#8-applying-email-tracking-and-the-helpers-optional) · [Discord](#discord) ·
[Optional search APIs](#optional-search-apis) · [Updating](#updating) · [Costs](#costs) ·
[Rotating the API key](#rotating-the-claude-api-key) · [Troubleshooting](#troubleshooting)

## Requirements

- A Linux machine that's on most of the time (a home server, a small VPS, a spare PC). Debian
  and Ubuntu are tested. macOS or Windows with WSL work for trying it out.
- Docker Engine with the Compose plugin.
- A Claude API key from https://platform.claude.com (pay as you go; see [Costs](#costs)). It
  also runs without one, using keyword scoring and your facts word for word.
- Optional: Tailscale, to open the dashboard from your phone; a Discord server for
  notifications; free keys for Adzuna, JSearch and USAJOBS; a Gmail account you use for job
  searching (email tracking, with an app password); a Windows PC with Python 3.12 (form
  filler) and a Chromium-based browser such as Chrome or Edge (browser helper).

## 1. Install Docker and clone

Follow Docker's official guide for your distribution
(https://docs.docker.com/engine/install/), installing `docker-ce`, `docker-ce-cli`,
`containerd.io` and `docker-compose-plugin`. Then:

```bash
sudo usermod -aG docker "$USER"     # log out and back in afterwards
docker compose version

git clone https://github.com/jonathanbailey115/public-ai-job-search-assistant.git ~/job-search-assistant
cd ~/job-search-assistant
mkdir -p state output
```

## 2. Create `.env`

```bash
cp .env.example .env && chmod 600 .env && nano .env
```

Every setting is explained in the file. The ones to fill in now:

| Setting | Where to get it |
| --- | --- |
| `ANTHROPIC_API_KEY` | https://platform.claude.com/settings/keys. Also set a monthly spend limit in the Console. |
| `ANTHROPIC_KEY_EXPIRES` | The key's expiry date, `YYYY-MM-DD`. Runs remind you 7, 3 and 1 days before. |
| `DISCORD_WEBHOOK_URL` | Optional; see [Discord](#discord). |
| `RUN_BUDGET_USD`, `MONTHLY_BUDGET_USD` | Spending caps the program enforces (defaults $1 and $15). |

The rest (score cutoff, resumes per run, posting age, request delay) have sensible defaults.
Never commit `.env`; it's in `.gitignore`.

## 3. Write your profile

```bash
cp data/profile.example.yaml data/profile.yaml
nano data/profile.yaml
```

The example belongs to a fictional student, "Alex Example". Its comments explain every
field. Replace all of it with your own information. `data/profile.yaml` is in `.gitignore`.

How facts work:

- Every bullet you might want on a resume is one **fact** with a stable **ID**, for example:

  ```yaml
  experience:
    - id: exp.cafe
      company: Corner Cafe
      position: Barista
      location: Springfield, ST
      start_date: 2025-06
      end_date: present
      tags: [customer-service, teamwork]
      facts:
        - id: exp.cafe.b1
          text: Trained four new baristas on drink recipes and opening procedures.
          tags: [teamwork, customer-service]
  ```

- Claude can pick, shorten and reword facts, but every bullet must cite the fact IDs it came
  from, and the checker rejects any new number, tool, employer, date or stronger claim. So
  **put real numbers and tools in the facts** if you want them on your resume.
- Tags (`it-support`, `networking`, `qa`, `customer-service`, ...) help choose facts for each
  kind of role. Use the tags from the example.
- A fact you're not sure about gets `status: draft_needs_approval`; it's never used until you
  change it to `approved`. A skill you're unsure of gets `needs_confirmation: true`.
- Targets are not achievements: write "against a store target of 98% accuracy" only if that's
  what it was. The checker won't let a resume say you met it.
- `never_claim` rules stop resumes from overstating something (the example uses Node.js).
- Certifications you're working on get `status: in_progress` and show as "in progress".
- `co_op` holds internship-for-credit rules (hours, term dates). Delete the block if you don't
  need credit.
- `search.preferences` is plain English that Claude reads when scoring: who you are, what you
  want, where you can work, pay floor, start date. Write it in the third person.
- `standard_answers` holds work authorization, pay floor, start date and "how did you hear"
  answers used on the dashboard and in cover-letter closings.

Check it as you go:

```bash
docker compose run --rm jobassist profile-check
```

It lists errors, unapproved drafts, unconfirmed skills and empty standard answers.

`data/examples/*.yaml` are three reference resumes (IT support/networking, AI industry, QA)
built from fact IDs; Claude uses the matching one as a model. Update their fact IDs to match
your profile, or delete the ones that don't fit your field. `data/resume_guide.md` is the
house style for layout.

## 4. Customize the search

All of these ship with fictional "Springfield, ST" values.

- **`data/locations.yaml`:** your home city and state, nearby states for summer moves, the
  commute limits (`max_commute_minutes`, `long_commute_max_minutes`) and towns with rough
  drive times. Remote jobs are always allowed.
- **`data/boards.yaml`:** Greenhouse, Lever and Ashby boards checked every run. The slug is in
  the careers URL (`boards.greenhouse.io/<slug>`, `jobs.lever.co/<slug>`,
  `jobs.ashbyhq.com/<slug>`). Add local employers here. New boards are also learned from the
  SimplifyJobs lists.
- **`data/workday.yaml`:** Workday career sites. `https://acme.wd5.myworkdayjobs.com/en-US/Careers`
  becomes `{slug: acme.wd5/Careers, company: Acme}` (keep the capitals).
- **`data/icims.yaml`:** iCIMS portals. `https://careers-acme.icims.com/jobs/...` becomes
  `{slug: careers-acme}`.
- **`data/searches.yaml`:** keyword and location queries for the optional search APIs. Keep
  them short; they run on every scheduled run.
- **Role families** (IT support/sysadmin, networking/security, QA/testing, AI-industry roles,
  with junior software development as a lower priority) are built into
  `src/jobassist/filters.py`. Your `search.preferences` text decides how Claude ranks within
  them.
- **Time zone:** the timer and the container use `America/New_York`. Change `OnCalendar` in
  `deploy/systemd/jobassist.timer` and `TZ` in the `Dockerfile` if you're elsewhere.

`data/` is mounted into the container, so edits here take effect on the next run without a
rebuild.

## 5. Build and test

```bash
docker compose build
docker compose run --rm jobassist profile-check     # what's usable / still to do
docker compose run --rm jobassist render-test       # output/render-test/sample-resume.pdf
docker compose run --rm jobassist run --dry-run --fixtures tests/fixtures --no-ai   # offline demo
docker compose run --rm jobassist run --dry-run --no-ai     # live boards, keyword scoring, free
docker compose run --rm jobassist run --dry-run             # live boards + Claude (a few cents)
docker compose run --rm jobassist run                       # real run: saves, posts to Discord
```

- `--dry-run` saves no postings or scores and doesn't post to Discord. It still writes resume
  files to `output/`, and Claude spend is still recorded, so the monthly cap counts dry runs.
- Look at the **Sources** line (postings and failures per source) and the filter counts. If
  your kind of role rarely appears, add boards and searches, or reword `search.preferences`.
- Open a tailored resume and its `.notes.txt`. Every bullet should be true. Many rejected
  bullets usually mean the profile needs more detailed facts.
- The first real run sees every open posting as new, so it takes a while. Postings Claude
  doesn't get to are scored in later runs.

## 6. Turn on the schedule

Edit `deploy/systemd/jobassist.service`: replace `YOUR_USER` with your username and check
`WorkingDirectory`. Set your run times in `jobassist.timer`. Then:

```bash
sudo cp deploy/systemd/jobassist.service deploy/systemd/jobassist.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now jobassist.timer
systemctl list-timers jobassist.timer        # next runs
sudo systemctl start jobassist.service       # run one now
journalctl -u jobassist.service -n 100       # logs
```

## 7. Dashboard

The dashboard is a second container that stays up. It only listens where `DASHBOARD_BIND`
says, so it is never on the public internet unless you put it there. Don't.

1. Make a password hash (10+ characters; you'll be asked twice):

   ```bash
   docker compose run --rm jobassist dashboard-hash
   ```

   Paste the whole printed `DASHBOARD_PASSWORD_HASH=b64:...` line into `.env`.
2. Choose where it listens, in `.env`:
   - **Tailscale:** `DASHBOARD_BIND=YOUR_TAILSCALE_IP` (from `tailscale ip -4`) and
     `DASHBOARD_URL=http://YOUR_TAILSCALE_IP:8800`.
   - **This machine only:** leave `DASHBOARD_BIND` empty (it uses `127.0.0.1`) and set
     `DASHBOARD_URL=http://localhost:8800`. To reach it from your tailnet anyway:
     `sudo tailscale serve --bg --http=8800 http://127.0.0.1:8800`.
3. Start it:

   ```bash
   docker compose up -d dashboard
   docker compose logs -f dashboard     # Ctrl+C to stop watching
   ```

4. Open the URL and log in.

If the dashboard isn't reachable after a reboot, Tailscale probably came up after Docker; run
`docker compose up -d dashboard` again.

Security: one password (argon2 hash), a signed session cookie (14 days), a CSRF token on
every change, and a 15-minute lockout after 5 wrong passwords. Delete
`state/dashboard_secret` to log out every device.

| Page or button | What it does |
| --- | --- |
| Today | Resumes ready for review, postings worth a look, sources and issues from the last run, and recent runs. **Run now** starts a run in the background (only one runs at a time). |
| Matches | Every scored posting in a table, searchable and filterable by score, field, credit check, location type and status. **Add a job** adds one you found yourself; it's scored in about a minute. |
| Job page | The posting and **Why it matched**, with tabs: **Resume** (exact preview), **Keywords**, **Cover letter** (edit it and the PDF is rebuilt) and **Apply**. **Approve & apply**, **Rebuild**, **Skip job**. |
| Apply tab | The apply kit (every form question with your answer, copy buttons, your files), **Ask about this job**, the `jobassist-fill` command for your PC, and the optional auto-submit (**Dry run** → screenshots → **Approve & submit**). **I submitted it** marks it applied. |
| Applications | Status tracking: prepared, applied, assessment, interviewing, offer, rejected, skipped. |
| Inbox | Job emails read from your Gmail: status changes it made, ones to **Check these** (confirm, link to a job or dismiss), and follow-up drafts. **Check now** reads new mail. |
| Profile | What the program knows about you, and which facts are usable. |
| Settings | Score cutoff, resumes per run, commute limit, pay floor, budgets, follow-up days. Saved values override `.env`; **Reset** goes back. **Devices**: tokens for the form filler and browser helper (shown once; **Revoke** any time). |

## 8. Applying, email tracking and the helpers (optional)

Everything here is optional and documented step by step in [APPLYING.md](APPLYING.md):

- **Apply kits** are built automatically for every new resume. Each kit lists the job's
  application form questions with your answers: from `standard_answers` in your profile, or
  drafted by Claude from your facts and fact-checked, waiting for your **Approve**. Fill in
  `standard_answers` (work authorization, sponsorship, start date, pay, how you heard) so
  most fields are ready.
- **Three ways to apply:** copy and paste from the kit; **fill in my browser** with
  `jobassist-fill` on a Windows PC (fills the form in your own browser and stops; you click
  Submit); or **auto-submit** from the server, off by default (`APPLY_AUTOSUBMIT=1` and an
  image built with `--build-arg INSTALL_BROWSER=1`), which only submits after you approve a
  dry run's screenshots and never on a form with a CAPTCHA.
- **Ask about this job** on the Apply tab answers any pasted form question in a few seconds
  from your profile, the job's resume and cover letter, and your approved answers.
- **Browser helper extension** (`tools/browser_helper`): load it unpacked in Chrome, Edge or
  another Chromium browser, set your dashboard address (for example
  `http://YOUR-SERVER:8800`) and a device token in its Options, then right-click a
  question on any application form to ask. It only inserts an answer when you press
  **Insert** and never clicks or submits.
- **Email tracking:** create a Gmail app password (2-Step Verification must be on) and add
  to `.env`:

  ```
  GMAIL_IMAP_USER=you@gmail.com
  GMAIL_IMAP_APP_PASSWORD=your16letterapppassword
  ```

  Then `docker compose up -d dashboard` and **Inbox → Check now**. The mailbox is opened
  read-only; only job emails are kept (a short snippet, deleted after 180 days).

The form filler and browser helper reach the dashboard with a **device token** from
**Settings → Devices**, so the dashboard must be reachable from that computer (same network,
VPN or Tailscale).

## Discord

Optional. In Discord, open a private channel: **Edit Channel → Integrations → Webhooks → New
Webhook → Copy Webhook URL**, and paste it into `DISCORD_WEBHOOK_URL` in `.env`. After each
real run you get a summary with the PDFs attached, per-source counts, a few "worth a look"
postings, links into the dashboard, and API-key expiry reminders. Treat the webhook URL like a
password.

## Optional search APIs

Each is skipped until its key is set in `.env`. After adding one, run
`docker compose run --rm jobassist run --dry-run` and check the Sources line.

- **Adzuna:** sign up at https://developer.adzuna.com/ and create an app. Set `ADZUNA_APP_ID`
  and `ADZUNA_APP_KEY`.
- **JSearch:** a key from OpenWeb Ninja (https://www.openwebninja.com/) or from RapidAPI (then
  also set `JSEARCH_PROVIDER=rapidapi`). Set `JSEARCH_API_KEY`. The free tier is about 200
  requests a month; the program makes at most `max_per_run` per run and stops at
  `JSEARCH_MONTHLY_REQUESTS`.
- **USAJOBS:** request a key at https://developer.usajobs.gov/. Set `USAJOBS_API_KEY` and
  `USAJOBS_EMAIL` (the email you registered with).

## Updating

```bash
cd ~/job-search-assistant && git pull && docker compose build && docker compose up -d dashboard
```

If you use the browser helper, the pop-up shows **Update available** when the server has a
newer version: run `git pull` in the folder on your PC that you loaded it from, then click
reload on its card in the browser's extensions page. Update the form filler with the same
`pip install --user --upgrade "git+..."` command you installed it with.

## Costs

- Claude: scoring uses Haiku (fractions of a cent per posting) and tailoring uses Sonnet only
  for postings at or above `SCORE_CUTOFF`, at most `MAX_TAILORED_PER_RUN`. Expect a few cents
  per run, a few dollars a month on a twice-daily schedule. The run summary shows the cost.
- The program stops calling Claude when a run reaches `RUN_BUDGET_USD` or the month reaches
  `MONTHLY_BUDGET_USD`; the rest of the run carries on without it, and the summary says so.
- Search APIs: free tiers. Everything else is free and open source.

## Rotating the Claude API key

Each run compares `ANTHROPIC_KEY_EXPIRES` with today's date and reminds you on Discord 7, 3
and 1 days before, then on every run after it passes. If Claude rejects the key, the run falls
back to keyword scoring and sends an alert.

1. Create a new key at https://platform.claude.com/settings/keys.
2. `nano .env`: replace `ANTHROPIC_API_KEY` and set the new `ANTHROPIC_KEY_EXPIRES`.
3. The next run picks it up (no rebuild needed), or run now with
   `sudo systemctl start jobassist.service`.
4. Delete the old key in the Console.

## Troubleshooting

| Problem | What to try |
| --- | --- |
| `HTTP 429` from a board or API | It's rate-limiting. Raise `HTTP_DELAY_SECONDS`, shorten `searches.yaml`, lower `MAX_LEARNED_ATS_BOARDS`. A host that answers 429 twice is skipped for that run and tried first next time. |
| Timeouts | Usually a slow Workday or iCIMS site. Remove it or lower `MAX_LEARNED_ATS_BOARDS`. |
| A source shows 0 postings | Check its key is set, the slug is right (`workday/<slug> (HTTP 404)` means a wrong slug), and the company still uses that board. |
| RenderCV fails | It downloads its Typst template on first use, so it needs internet once. Otherwise the built-in template is used automatically; `render-test --no-rendercv` tests that path. |
| Many bullets rejected | The profile facts are too thin. Add detail (real numbers, tools) to the facts; don't loosen the checker. |
| "Budget reached" | The run or month hit its cap. Check the costs in the run summary before raising it. |
| "API key invalid or expired" | Rotate the key (above). |
| Dashboard unreachable | `docker compose ps`, `docker compose logs dashboard`; check `DASHBOARD_BIND` is this machine's Tailscale IP and Tailscale is up. |
| A run seems stuck | `state/run.lock` keeps one run at a time; `journalctl -u jobassist.service` shows where it is. |
