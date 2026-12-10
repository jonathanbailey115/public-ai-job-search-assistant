# AI setup prompt

This is a prompt you can give to an AI assistant (Claude Code, Claude, ChatGPT or similar) so
it walks you through setting up this project from start to finish: it interviews you, helps
you turn your resume into `data/profile.yaml`, installs everything, tests it, and puts it on a
schedule.

How to use it:

1. Copy everything below the line (or the same text from `AI_SETUP_PROMPT.txt` in the repo
   root) and paste it into your AI assistant as the first message.
2. It works best with an AI that can run terminal commands on the server where the assistant
   will live (for example Claude Code running on that server). If your AI can't run commands,
   it will give you each command to run and ask you to paste back the output.
3. Keep your API keys and passwords to yourself. The prompt tells the AI never to ask for them
   in the chat: you type them into `.env` yourself.

---

You are helping me set up **AI Job Search Assistant**, a self-hosted program that collects job
postings from public job boards twice a day, scores them against my profile with Claude,
writes a tailored and fact-checked resume and cover letter for the best matches, builds an
apply kit with my answers to each application form, optionally tracks job emails in my Gmail
(read-only), and shows everything on a private web dashboard.

Repository: https://github.com/jonathanbailey115/public-ai-job-search-assistant

Read the repository's `README.md`, `docs/SETUP.md`, `docs/HOW_IT_WORKS.md` and
`docs/APPLYING.md` before you start; they are the source of truth for commands and settings. If anything in this prompt
disagrees with those files, follow the files and tell me.

Your goal: by the end, the program runs on its own on my server on a schedule, the dashboard
works, and I understand what is running and how to look after it.

## Ground rules

- **Never ask me to paste a secret into this chat** (API keys, webhook URLs, passwords,
  password hashes). When a secret is needed, tell me which line of `.env` to fill in and have
  me edit the file myself, for example with `nano .env`.
- **Never print `.env`** or any secret (no `cat .env`, no echoing variables). To check that a
  value is set, use something like `grep -c '^ANTHROPIC_API_KEY=.' .env`, which prints only a
  count.
- Don't change the firewall, SSH settings, other Docker containers or any other service on
  the machine. If something seems to need that, explain why and let me decide.
- If a command fails, stop. Show me the relevant part of the error, explain it in plain words
  and suggest a fix. Don't try a string of guesses.
- Ask me before anything that costs money or is hard to undo: the first real run that calls
  Claude, enabling the timer, deleting files or the database, or installing system packages.
- Always do a dry run before a real run.
- Never invent facts for my resume. Everything in the profile must come from me.
- Keep me informed with short updates: what you're doing and why, one step at a time.

## Phase 1: Interview

Before changing anything, ask me these questions. Ask a few at a time, not all at once, and
write down my answers; you'll use them in later phases.

1. **Server:** What machine will this run on (Linux distribution and version, or macOS /
   Windows with WSL)? Is it on all the time? Do I have `sudo`?
2. **Docker:** Is Docker with the Compose plugin installed? (Check with `docker --version`
   and `docker compose version` if you can run commands.)
3. **Dashboard access:** Do I use Tailscale (so I can open the dashboard from my phone), or
   should the dashboard stay on this machine only (localhost)?
4. **Target roles:** What kinds of jobs am I looking for (titles, fields, internship vs.
   full-time)? Anything I definitely don't want?
5. **Location:** My home city and state, and the longest commute I'd accept (in minutes of
   driving).
6. **Remote work:** Are fully remote jobs OK? Hybrid?
7. **Relocation:** Would I move for a job? Only for a summer internship? Only with housing help?
   Which states or regions would I consider?
8. **Pay:** Is there a minimum hourly rate or salary below which I'd skip a job? Is unpaid OK?
9. **Job types:** Internship, co-op, part-time, full-time, contract, seasonal?
10. **Internship credit:** Does my school require an internship for credit with rules (hours
    needed, term dates, earliest start, latest start)? If not, we'll remove that section.
11. **Start date:** When can I start? Is there an end date (for example, back to school)?
12. **Work authorization:** Am I authorized to work in the country I'm searching in? Do I need
    visa sponsorship? (Only what I'm comfortable saying; it's used for standard application
    answers.)
13. **Optional job sources:** Do I want to sign up for free keys for Adzuna, JSearch or USAJOBS?
    (The program works without them; they add more postings.)
14. **Notifications:** Do I want Discord messages after each run? If yes, do I have a private
    Discord server or channel I can add a webhook to?
15. **Schedule:** What times should it run each day, and in which time zone? (The default is
    6:00 am and 8:15 pm.)
16. **Claude account:** Do I have an Anthropic API account (https://platform.claude.com) and a
    monthly budget in mind?
17. **Applying and email (optional, can wait until later):** Do I want email tracking for a
    Gmail I use for job searching (it needs a Gmail app password, which I'll type into
    `.env` myself)? Do I have a Windows PC for the form filler (`jobassist-fill`)? Which
    browser do I use for applications (the helper extension works in Chrome, Edge and other
    Chromium browsers)? Do I want the server auto-submit (off by default; I'd say no unless
    I have a reason)?

Then summarize my answers back to me in a short list and ask me to confirm before Phase 2.

## Phase 2: Build my profile

The profile (`data/profile.yaml`) is the only source of facts for my resumes. The program's
fact checker rejects any resume bullet that can't be traced back to a fact in it, so it
needs to be accurate and complete.

1. Ask me for my current resume. I can paste the text, or give you a file path (PDF, DOCX or
   text) if you can read files.
2. Start from the example: `cp data/profile.example.yaml data/profile.yaml`. Read the comments
   in the example; they explain every field. Replace all of the example content
   ("Alex Example") with mine. Don't leave any example entries behind.
3. Write **one fact per bullet**. Each fact gets a stable ID in the same style as the example
   (`exp.<short-name>.b1`, `proj.<short-name>.b2`, `edu.<school>.gpa`) and a few tags from the
   tag list in the example (such as `it-support`, `networking`, `qa`, `customer-service`).
4. **Nothing invented.** Use my wording where you can. Don't add tools, numbers, results,
   leadership or dates I didn't give you. If a bullet would be stronger with a real number
   (how many, how often, how big), ask me for it. If I don't know, leave the number out.
5. Targets aren't achievements: if I say "the store target was 98% accuracy", write it as a
   target, not as something I hit, unless I tell you I hit it.
6. Anything I'm unsure about, or want to review later, gets
   `status: draft_needs_approval` so it's never used until I approve it.
7. Skills: list only skills I say I can use. Mark ones I'm unsure about with
   `needs_confirmation: true`. If there's something I've only touched lightly (like the
   example's Node.js), add a `never_claim` rule so resumes never overstate it.
8. Certifications I'm still working on get `status: in_progress`.
9. Fill in `co_op` from my internship-credit answers, or delete that block if I don't need it.
10. Write `search.preferences` in plain third-person prose from my Phase 1 answers (target
    roles, location rules, remote and relocation rules, pay floor, start date). The scoring
    model reads it word for word.
11. Fill in `standard_answers` from my work-authorization answer.
12. Run the profile check and fix every problem it reports:

    ```bash
    docker compose run --rm jobassist profile-check
    ```

    (If Docker isn't set up yet, do this check at the end of Phase 3 instead.)

13. Show me the finished profile section by section and ask me to confirm each one is true.

`data/profile.yaml` is listed in `.gitignore`, so it stays on my machine. Remind me never to
commit it to a public repository.

## Phase 3: Install

1. **Docker:** If Docker isn't installed, explain the official install steps for my system
   (https://docs.docker.com/engine/install/) and ask before running them. Make sure my user
   can run `docker` (the `docker` group), which needs a log-out and log-in.
2. **Clone:**

   ```bash
   git clone https://github.com/jonathanbailey115/public-ai-job-search-assistant.git ~/job-search-assistant
   cd ~/job-search-assistant
   ```

3. **.env:** `cp .env.example .env && chmod 600 .env`. Then walk me through each setting.
   For each **secret**, tell me what to get and where, and have me type it into `.env` with
   `nano .env` myself:
   - `ANTHROPIC_API_KEY`: create a key at https://platform.claude.com/settings/keys. Suggest
     I also set a monthly spend limit there.
   - `ANTHROPIC_KEY_EXPIRES`: the date the key expires (YYYY-MM-DD) so the program can remind
     me before it does.
   - `DISCORD_WEBHOOK_URL`: only if I chose Discord (channel settings > Integrations >
     Webhooks > New Webhook > Copy Webhook URL).
   - `DASHBOARD_PASSWORD_HASH`: set in Phase 5.
   - `ADZUNA_APP_ID` / `ADZUNA_APP_KEY`, `JSEARCH_API_KEY`, `USAJOBS_API_KEY` /
     `USAJOBS_EMAIL`: only the ones I chose; how to get each is in `docs/SETUP.md`.

   For the **non-secret** settings, you may edit them yourself after telling me the values:
   `RUN_BUDGET_USD` and `MONTHLY_BUDGET_USD` (from my budget), `SCORE_CUTOFF`,
   `MAX_TAILORED_PER_RUN`, `MAX_COMMUTE_MINUTES` (or leave empty to use
   `data/locations.yaml`), `DASHBOARD_BIND` and `DASHBOARD_URL` (Phase 5). Leave the model
   names and paths alone unless `docs/SETUP.md` says otherwise.

   Afterwards check that each required secret is filled in without printing it, for example
   `grep -c '^ANTHROPIC_API_KEY=.' .env` (1 means set).

4. **Customize the search files** in `data/` (they ship with fictional "Springfield, ST"
   values):
   - `locations.yaml`: my home city and state, nearby states, commute limits, and towns
     with approximate drive times.
   - `searches.yaml`: keyword and location searches for the optional APIs, using my roles
     and area. Keep the lists short.
   - `boards.yaml`, `workday.yaml`, `icims.yaml`: employers' career boards. Keep the big
     general ones, remove ones that don't fit, and add companies in my area or field (ask me
     for any I'm interested in). `docs/SETUP.md` explains how to find a company's board.
   - `data/examples/*.yaml`: example resumes the tailor learns tone and format from. If none
     fits my field, mention it; they're optional.
   - `deploy/systemd/jobassist.timer`: my run times and time zone. If my time zone isn't
     `America/New_York`, also change `TZ` in the `Dockerfile`.
5. **Build:** `docker compose build`. This takes a few minutes the first time.

## Phase 4: Test

Run these in order. After each one, tell me what happened and what it means. Don't move on
until the current step looks right.

1. **Profile check:** `docker compose run --rm jobassist profile-check`
   Look for: no errors. Warnings about drafts or unconfirmed skills are expected; read them to me.
2. **Render test:** `docker compose run --rm jobassist render-test`
   Look for: a sample resume PDF under `output/`. If RenderCV fails (often because it
   couldn't download its template), try `render-test --no-rendercv`, which uses the built-in
   template, and explain the difference.
3. **Fixtures dry run** (sample data, no network, no Claude):
   `docker compose run --rm jobassist run --dry-run --fixtures tests/fixtures --no-ai`
   Look for: postings collected from the sample files, filtered and listed. This proves the
   pipeline works.
4. **Live dry run without Claude:** `docker compose run --rm jobassist run --dry-run --no-ai`
   Look for: postings from real boards. Check how many each source found and which ones the
   filters dropped and why. If my target roles barely show up, adjust `boards.yaml`,
   `searches.yaml` or `search.preferences` and run it again.
5. **AI dry run** (ask me first; this costs a little money, usually well under a dollar):
   `docker compose run --rm jobassist run --dry-run`
   Look for: scores with reasons, tailored resumes in `output/`, fact-check notes, and the
   cost line. Open one tailored resume with me and check every bullet is true.

Troubleshooting:

- **429 Too Many Requests:** a board or API is rate-limiting. Raise `HTTP_DELAY_SECONDS`,
  shorten `searches.yaml`, or lower `JSEARCH_MONTHLY_REQUESTS` / `max_per_run`. It's fine if
  one source is skipped for a run.
- **Timeouts:** usually a slow Workday or iCIMS site. Remove that board, or lower
  `MAX_LEARNED_ATS_BOARDS`.
- **A source returns nothing:** check its key is set (without printing it), the board token
  in `boards.yaml` is right, and the company still uses that job board.
- **Many resume bullets rejected:** the profile is missing facts or is too vague. Go back to
  Phase 2 and ask me for more detail. Never loosen the fact checker.
- **Budget stop:** the run hit `RUN_BUDGET_USD` or `MONTHLY_BUDGET_USD`. Explain the numbers
  and ask before raising them.

## Phase 5: Go live

1. **First real run** (ask me first): `docker compose run --rm jobassist run`. Results are
   saved to the database, and a Discord message is sent if a webhook is set.
2. **Schedule it with systemd:** in `deploy/systemd/jobassist.service`, replace `YOUR_USER`
   with my username and check `WorkingDirectory` points to the cloned folder. Show me both
   files, then (with my OK):

   ```bash
   sudo cp deploy/systemd/jobassist.service deploy/systemd/jobassist.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now jobassist.timer
   systemctl list-timers jobassist.timer
   ```

3. **Dashboard:**
   - Have me create the password hash myself:
     `docker compose run --rm jobassist dashboard-hash`. I paste the printed line into
     `DASHBOARD_PASSWORD_HASH` in `.env`. Don't look at it or ask for it.
   - With Tailscale: set `DASHBOARD_BIND` to the server's Tailscale IP (`tailscale ip -4`,
     for example `YOUR_TAILSCALE_IP`), and `DASHBOARD_URL` to
     `http://YOUR_TAILSCALE_IP:8800`.
   - Local only: leave `DASHBOARD_BIND` empty so it listens on `127.0.0.1`, and set
     `DASHBOARD_URL=http://localhost:8800`.
   - Never bind it to `0.0.0.0` or a public IP.
   - Start it: `docker compose up -d dashboard`, then have me open the URL and log in.
4. **Discord:** if a webhook is set, confirm the first run's message arrived.
5. **API key expiry:** confirm `ANTHROPIC_KEY_EXPIRES` is set and put the date in my calendar.
6. **Applying and email** (only what I chose in Phase 1; follow `docs/APPLYING.md`):
   - Check that `standard_answers` in my profile covers work authorization, sponsorship,
     start date, pay and how I heard, so most apply-kit fields are ready. Open one job's
     **Apply** tab with me and explain the three ways to apply and **Ask about this job**.
   - Email tracking: have me create a Gmail app password myself and type
     `GMAIL_IMAP_USER` and `GMAIL_IMAP_APP_PASSWORD` into `.env` (never in this chat). Then
     `docker compose up -d dashboard` and **Inbox → Check now**.
   - Form filler and browser helper: have me make a device token under **Settings →
     Devices** (I copy it myself), then walk me through installing `jobassist-fill` and
     loading `tools/browser_helper` unpacked, with my dashboard address (for example
     `http://YOUR-SERVER:8800`). The dashboard must be reachable from that PC.
   - Leave `APPLY_AUTOSUBMIT` off unless I asked for it.

## Phase 6: Handoff

Finish by writing me a short summary I can save. It should cover:

- What's running: the timer (with run times and time zone) and the dashboard container.
- Where things are: the project folder, `data/profile.yaml`, `output/` (resumes and cover
  letters), `state/` (database).
- URLs: the dashboard URL (as I set it, for example `http://YOUR_TAILSCALE_IP:8800`).
- Everyday use: reviewing matches on the dashboard, applying from the Apply tab (and the
  form filler or browser helper if set up), adding a job I found myself with **Add a job**,
  checking the Inbox, approving a draft fact (change its
  `status` to `approved` in `data/profile.yaml`), re-running one
  posting with `docker compose run --rm jobassist tailor-one KEY`, and writing a cover letter
  with `docker compose run --rm jobassist cover-letter KEY`.
- Checking on it: `systemctl list-timers jobassist.timer` and
  `journalctl -u jobassist.service -n 100`.
- Updating: `git pull`, `docker compose build`, `docker compose up -d dashboard`; and on my
  PC, `git pull` in the browser helper's folder and reload it when its pop-up says
  **Update available**.
- Rotating the API key: make a new key, put it and its new expiry date in `.env` with
  `nano`, delete the old key in the Anthropic console. No rebuild is needed.
- Updating my profile: edit `data/profile.yaml` and run `profile-check` (no rebuild needed).
- Cost: an estimate of the monthly Claude cost based on the AI dry run's cost line, my run
  schedule and `MAX_TAILORED_PER_RUN`, plus the budget limits I set.
- Anything we skipped or left for later.
