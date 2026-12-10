# Applying and email tracking

Three ways to apply, shown on each job's **Apply** tab (best first), plus two helpers for
the questions a form asks, and email tracking. Nothing is ever submitted without you.

| Mode | Where it works | What happens |
|---|---|---|
| **Copy and paste** (Apply kit) | Every job | The kit lists the form's questions in order with your answers, copy buttons and your resume/cover letter. You open the form and paste. |
| **Fill in my browser** | Greenhouse, Lever, Ashby and most company sites (not Workday, iCIMS, LinkedIn, Indeed or Handshake) | `jobassist-fill KEY` on your Windows PC opens the form, fills it and stops. You check it and click Submit. |
| **Auto-submit** (off by default) | Greenhouse, Lever and Ashby forms **without a CAPTCHA** | The server fills the form and shows screenshots. Only after you press *Approve & submit* (within 30 minutes) does it submit, once. |

Every job that scores 4 or 5 gets a cover letter along with its tailored resume when Claude
is set up (without an API key, a template letter is made only when the posting asks for one).

## The Apply kit

Built automatically for every new resume during the scheduled runs, or with **Build apply
kit** on the Apply tab.

- **Ready** (green): filled from your profile and standard answers (name, email, phone,
  links, school, work authorization, sponsorship, start date, pay, how you heard).
- **Review** (yellow): Claude drafted it from your profile facts (fact-checked; problems are
  listed under the answer), or it's conditional (relocation only with housing help). Edit
  if needed and press **Approve**. Approved answers are remembered and offered next time
  (still for your approval).
- **Your answer** (yellow): only you can answer: legal agreements, consents, "have you
  interviewed here before", in-person or experience requirements, puzzles.
- Demographic (EEO) questions are always answered "decline to self-identify".

If a posting's apply link is on a host that looks like a test or demo site (for example
`something-test2025.applytojob.com`), the job page warns you to check that the job is on the
company's own careers page before you send personal details.

## Ask about this job

On the Apply tab, paste any question from the application form (and its character limit,
if it has one) and press **Ask**. Claude answers in a few seconds from your profile facts,
the resume and cover letter made for this job, and up to 10 of your approved answers (so it
sounds like you). The answer is fact-checked with the same rules as kit drafts: numbers and
tools must be in your profile or the posting, and no other company's name may appear.
Warnings are listed under the answer.

**Copy** it, **Approve & save** it (it joins your answer library and shows up in the Apply tab's
**Your answers** group), or **Write a new one**. Reused answers from another job are
offered first and checked the same way. Asking needs a Claude API key; it's rate limited
and counts toward your monthly budget.

## Add a job by hand

Found a job the collectors missed (Handshake, a careers page, a friend's tip)? **Matches →
Add a job**: paste the link, company, title, location and the posting text (needed for
sign-in sites the server can't open). It's scored in the background in about a minute (if a
run is going, press **Score it** on the job page afterwards) and then works like any match:
resume, cover letter, apply kit and email tracking. Tick *I've already applied* so emails get
matched to it.

## Fill in my browser (Windows PC, one-time setup)

1. Install **Python 3.12** from python.org (tick *Add python.exe to PATH*) and **Git for
   Windows** if you don't have it.
2. In PowerShell:
   ```powershell
   py -m pip install --user "git+https://github.com/jonathanbailey115/public-ai-job-search-assistant#subdirectory=tools/fill_local"
   ```
   (If you forked the repo, use your fork's address.)
3. Optional: `py -m playwright install chromium`. Not needed if Microsoft Edge is installed
   (it is on Windows 10/11); the filler uses Edge.
4. Dashboard → **Settings → Devices → Add device**. Copy the token (shown once).
5. `jobassist-fill --login`, type your dashboard address (for example
   `http://YOUR-SERVER:8800`; the default is `http://localhost:8800`), and paste the token.
   The server must be reachable from this PC (same network, VPN or Tailscale). You can also
   set the address with the `JOBASSIST_SERVER` environment variable.

Use: copy the command from the job's Apply tab, e.g. `jobassist-fill 0e34e539e8c58ab86dfa`.
The browser opens, fills what it can and highlights in yellow what's left. If a CAPTCHA
shows up, solve it yourself. Click Submit, close the browser, and answer `y` so the
dashboard marks it applied. `jobassist-fill --list` shows your kits.

If the `jobassist-fill` command isn't found, use `py -m jobassist_fill.cli` instead.

## Browser helper (Chrome and other Chromium browsers)

For the questions the kit doesn't have: ask right from the application form and get the same
fact-checked answer as **Ask about this job** on the Apply tab. The helper only answers when
you ask and only types into a box when you press **Insert**. It never clicks buttons or
submits anything.

Install (once):

1. Get the repo onto your PC with Git (that makes updates one command), into a folder of
   your choice:
   `git clone https://github.com/<you>/<your-repo> <folder>`
   (for example this repo or your fork of it). Keep the folder where it is afterwards (the
   browser loads it from there). Downloading the ZIP works too, but then updating means
   downloading it again.
2. Open the extensions page: `chrome://extensions` in Chrome (Edge: `edge://extensions`;
   other Chromium browsers have a similar page).
3. Turn on **Developer mode** (top right).
4. **Load unpacked** → choose `<folder>/tools/browser_helper` (the folder with
   `manifest.json` in it).
5. Pin it: click the puzzle-piece icon in the toolbar and pin **Job Search Assistant helper**.

Setup (once): the helper's **Options** page opens by itself (or right-click its icon →
**Options**). Dashboard → **Settings → Devices → Add device** (name it after this browser),
copy the token and paste it into **Device token**. Set **Dashboard address** to your server
(for example `http://YOUR-SERVER:8800`; it starts as `http://localhost:8800`), then press
**Test connection**. For any address other than localhost the browser asks once for
permission to reach that one address; the helper can't reach any other site. The server must
be reachable from this computer (same network, VPN or Tailscale).

Updating: when the server has a newer helper, the pop-up shows **Update available**. Run
`git pull` in the folder you cloned into, then open the browser's extensions page and click
**↻** (reload) on the helper's card. (Browsers never auto-update an unpacked extension.)

Use:

1. On the application form, select the question's text, right-click → **Ask Job Search
   about "…"**. Or click the toolbar icon and paste the question.
2. The helper finds the job from the page's address (pick another in the **Job** list if
   it's wrong). If the icon shows a **1**, the answer is ready.
3. Click into the form's answer box, then click the toolbar icon. The character limit is
   filled in from the box when the form sets one.
4. Check the answer (fact-check warnings are listed in amber), then **Insert** (fills the
   box you clicked) or **Copy**. **Approve & save** keeps it for next time; **Write a new
   one** asks again.
5. Check the form and submit it yourself.

If Insert says it can't reach the box (some forms sit inside an embedded frame), use
**Copy**, click the box and press Ctrl+V.

## Auto-submit (optional)

Good to know first: when this was built (Dec 2026), the hosted forms of all three
supported systems loaded CAPTCHA protection (Greenhouse and Ashby use reCAPTCHA, Lever uses
hCaptcha). Auto-submit never runs on a page with a CAPTCHA, so most jobs will fall back to
*Fill in my browser*. It's there for the forms that don't have one.

To turn it on, on the server:

```bash
cd ~/job-search-assistant
docker compose build --build-arg INSTALL_BROWSER=1
# in .env:
APPLY_AUTOSUBMIT=1
docker compose up -d dashboard
```

Then on a job with a **Ready** kit: **Dry run** → **Review screenshots** → **Approve &
submit**. Limits: one every 5 minutes, `APPLY_MAX_PER_DAY` (10) a day, never the same job
twice, never retried. You get a Discord message either way.

## Email tracking

The server reads your job-search Gmail **read-only** (it can't send, delete, move or mark
anything) and only keeps job emails: sender name, subject, date, a 500-character snippet
(deleted after 180 days) and what it decided.

Setup (once):

1. Google Account → **Security** → **2-Step Verification** → **App passwords** (or go to
   myaccount.google.com/apppasswords while signed in to the Gmail you use for job
   searching). 2-Step Verification must be on.
2. Create one named after your server (e.g. "Job Search server"). Copy the 16-letter
   password.
3. On the server, edit `~/job-search-assistant/.env` yourself:
   ```
   GMAIL_IMAP_USER=you@gmail.com
   GMAIL_IMAP_APP_PASSWORD=the16letterpassword
   ```
4. `docker compose up -d dashboard`, then **Inbox → Check now** (or wait for the next run).

What it does with each job email:

- Confident (85%+) and clearly matched to an application: updates the status (received →
  applied, interview, assessment, offer, rejected). Statuses only move forward; an offer is
  never changed to rejected.
- Not sure: goes to **Inbox → Check these** for you to confirm, link or dismiss.
- Interviews, assessments and offers also send a one-line Discord message (no email text).
- No reply after 14 days (Settings): a short follow-up email draft appears in the Inbox. It's
  never sent for you: copy it or open it in your email app.

To stop it: remove the two lines from `.env` (or set `MAIL_ENABLED=false`) and revoke the app
password in your Google Account.
