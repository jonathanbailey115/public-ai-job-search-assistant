# How it works

One run is a pipeline in `src/jobassist/run.py`. A systemd timer starts it in Docker (twice a
day by default); the dashboard's **Run now** button starts the same thing. `state/run.lock`
makes sure only one run happens at a time.

## 1. Collect

`src/jobassist/collectors/` has one module per source:

| Source | What it covers | Key | Config |
| --- | --- | --- | --- |
| Greenhouse, Lever, Ashby | Companies' own boards, full lists, public JSON APIs | none | `data/boards.yaml` + learned |
| SimplifyJobs | Summer and off-season tech internship lists on GitHub | none | built in |
| Workday | Large employers' career sites (CXS search API) | none | `data/workday.yaml` + learned |
| iCIMS | Career portals (search pages) | none | `data/icims.yaml` + learned |
| Adzuna | Keyword + location search | free | `data/searches.yaml` |
| JSearch | Google for Jobs data | free | `data/searches.yaml` |
| USAJOBS | Federal student and Pathways jobs | free | `data/searches.yaml` |

- Any Greenhouse, Lever, Ashby, Workday or iCIMS link found in the SimplifyJobs lists is saved
  as a **learned board** and checked on later runs. A learned board that returns 404 three runs
  in a row is paused and retried weekly.
- Requests are spaced `HTTP_DELAY_SECONDS` apart. Workday and iCIMS get longer gaps; a host
  that answers HTTP 429 twice is skipped for the rest of the run and goes first next time.
  Learned Workday/iCIMS sites are searched `MAX_LEARNED_ATS_BOARDS` per run, oldest first.
- The same job from two sources (same company, title and location) is kept once: company
  boards win over search APIs, which win over SimplifyJobs.

## 2. Filter

`filters.py` and `locations.py` apply plain rules and record a reason for every drop:

- **Role family:** IT support/sysadmin, networking/security, QA/testing and AI-industry roles,
  with junior software development at lower priority. The title decides; "IT", "QA" and "ML"
  only count in capitals. Senior titles, "N+ years" requirements and graduate-only roles are
  dropped.
- **Job type:** internships, co-ops, part-time and entry-level roles.
- **Location:** remote is always fine. On-site or hybrid within `max_commute_minutes` of your
  home city is *commutable*; up to `long_commute_max_minutes` is a *long commute* (hybrid
  only); farther internships are a *summer move*, ranked by housing help and nearby states.
  Town names only match when the posting also names your state.
- **Pay:** below `pay_floor_hourly` (or unpaid) is dropped; between the floor and
  `pay_preferred_min_hourly` is kept but flagged.
- **Remote detection:** a job counts as remote from the location line, a title such as
  "Remote QA Intern", or clear wording near the start of the description ("fully remote",
  "remote or hybrid"). Negations ("not a remote position", "remote work is unavailable")
  veto the description, and "hybrid cloud" or "hybrid infrastructure" don't count as a
  hybrid work option.
- **Posting age:** older than `MAX_POSTING_AGE_DAYS` is dropped.
- **Suspicious links:** an apply link on a host that looks like a test or demo site gets a
  warning to check the company's own careers page first.
- **Internship credit check** (optional `co_op` block in the profile): each posting is rated
  *likely* (field-related, starts in your start window, long enough for the hours), *check*
  (not enough information, a late start, too few hours) or *no* (wrong term, not
  field-related, permanent full-time).

### Verify

`verify.py` gives every kept posting a level before it is scored:

- **real:** the link goes to the company's own hiring system (Greenhouse, Lever, Ashby,
  Workday, iCIMS and similar), or the job was found on the company's own job board.
- **check:** nothing proves it fake, but nothing confirms it either; the reasons say what to
  look at.
- **fake:** a strong scam sign: a blocked pay-to-apply, scam or repost site, an application
  fee, a check or equipment-purchase scheme, an interview over a chat app, or a company
  website registered only a few months ago (looked up with RDAP).

Likely fakes are dropped with the reasons recorded, and older listings that were never
checked are verified a few per run (`verify_backfill_per_run`) and skipped if fake. Network
lookups (company boards, domain age) are capped per run (`verify_max_lookups`) and cached.
The level shows on match cards and the job page, where **Check again** re-runs the check.
A job you add by hand is verified too but never hidden. No check can prove a job is real:
"real" means the usual scam signs are absent and the job sits where the company posts jobs.

## 3. Fill in thin listings

SimplifyJobs rows, Workday and iCIMS search results and Adzuna snippets have little or no
description. Before scoring, `enrich.py` gets the full text: from the same job on its company
board, from the database, from the ATS's single-posting API, or from the application page
itself. At most `ENRICH_MAX_PER_RUN` pages are fetched per run. Each posting is then filtered
again on the full text.

## 4. Score

`scoring.py` sends each remaining posting to Claude Haiku with your `search.preferences` text
and a summary of your profile. Claude returns a 1-5 score, a short summary, strengths, gaps and the
internship-credit rating. The role family comes from the rule filters. The profile part of the prompt is cached, so each extra posting costs little. Without
a key, or after an auth failure, a keyword score is used instead.

Scores are saved with `RULES_VERSION`. Postings beyond `MAX_SCORED_PER_RUN` wait for the next
run; keyword-only scores are upgraded once a key works; bumping `RULES_VERSION` reconsiders
every open posting.

## 5. Tailor

For postings at or above `SCORE_CUTOFF` (at most `MAX_TAILORED_PER_RUN` per run), `tailor.py`
asks Claude Sonnet to pick and lightly reword facts for a one-page resume, following
`data/resume_guide.md` and the matching example in `data/examples/`. Claude returns structured
JSON: each bullet's text plus the fact IDs it came from, the skills, the coursework line and
an optional objective. Titles, employers and dates are filled in by the program.

## 6. Fact check

`factcheck.py` checks every bullet against the facts it cites. A bullet is rejected if it:

- cites no fact, an unknown fact, an unapproved draft, or a fact from a different entry;
- adds a number, quantity, month or year not in the cited facts;
- names a tool or technology that isn't in the profile, or matches a `never_claim` rule;
- mentions another employer;
- uses a stronger claim word (*led*, *managed*, *expert*, *improved*, *exceeded*) than its
  facts, or presents a target as an achievement;
- says an in-progress certification is held;
- is much longer than its sources.

A rejected bullet is replaced by the original fact text. If `LLM_FACTCHECK=true`, a second
Haiku pass flags softer overstatement and those bullets are reverted too. Every change is
listed in the resume's `.notes.txt`.

Cover letters (`coverletter.py`) work the same way, paragraph by paragraph: Claude writes the
opening and body, citing fact IDs; failing paragraphs are removed; the closing (start date,
credit requirement) is written by the program from `standard_answers`.

## 7. Keywords

`keywords.py` extracts the posting's important keywords and shows which ones the resume
already covers, which ones it covers in different words, and which ones aren't in your
profile at all. Missing
skills are shown to you, never added to the resume.

## 8. Render and notify

`render.py` builds a RenderCV (Typst) PDF, falling back to a built-in template if RenderCV
isn't available. Files go to `output/<date>/<company>-<role>-<id>.pdf`, with the `.yaml`
source and `.notes.txt` next to them.

`notify.py` posts a Discord summary: new resumes with PDFs attached, a few "worth a look"
postings, per-source counts and failures, cost, and API-key expiry reminders (`keyexpiry.py`).

## 9. Apply kit

For every new resume, `applykit.py` builds an apply kit (`build_kit_for` in `run.py`):

1. Detect the applicant tracking system from the posting URL.
2. Read the form's questions where a public, read-only source exists (the Greenhouse job
   board API, Lever's hosted form page, Ashby's hosted-page API). Other sites get the usual
   fields.
3. Answer each question from a source: your contact and education (profile); knockout
   answers such as work authorization, sponsorship, start date, relocation, pay and how you
   heard (`standard_answers` only); the resume and cover-letter PDFs; "decline to
   self-identify" for demographic questions; Claude drafts for free-text questions, checked
   with the cover-letter rules and waiting for your approval; and *your answer* for legal
   agreements, consents and anything else only you can decide.

Approved answers are remembered by question and offered again (still for approval) on later
kits. The kit is what the dashboard's Apply tab shows, what the Windows filler
(`tools/fill_local`, `jobassist-fill`) types into your browser, and what the optional
auto-submit (`autosubmit.py`) uses. Auto-submit is off unless `APPLY_AUTOSUBMIT=1`; it does a
dry run with screenshots first, submits only after you approve it within 30 minutes, and
stops on any CAPTCHA, login wall, email code or unknown required field. It is never used on
LinkedIn, Indeed or Handshake.

Jobs that score 4-5 get a cover letter along with the resume when Claude is available.

## 10. Ask about this job

`ask.py` answers one pasted application question for one job, in the request itself (so it
works while a run is going). Claude gets the posting, your profile facts, the resume bullets
and cover letter made for this job, and up to 10 of your approved answers. The answer is
fact-checked like kit drafts; text you edit, and answers reused from another job, get the
same no-Claude check (numbers and technologies must be in your profile or the posting, and
no other company's name). Every ask is stored; approving one adds it to your answer library.
Asks are rate limited and count toward the budget.

The browser helper extension (`tools/browser_helper`, Manifest V3) calls the same code with
a device token. It matches the form page's address to your jobs (ATS job IDs, then site),
asks, and inserts the answer into the box you clicked only when you press Insert. It never
clicks or submits. The server reports the latest helper version, and the pop-up shows
**Update available** when yours is older.

## 11. Email

`mail.py` runs after each run (and from **Inbox → Check now**) when `GMAIL_IMAP_USER` and
`GMAIL_IMAP_APP_PASSWORD` are set. It opens the mailbox read-only (IMAP `EXAMINE` and
`BODY.PEEK`, so nothing is marked read, moved or deleted; there is no code that sends mail)
and only looks at messages newer than the last one it saw. Each message goes through a free
prefilter, is matched to an application, and is classified by Claude Haiku (or keyword rules
without a key). Confident (85%+) and matched messages move the application's status forward
(never backward, and an offer is never changed to rejected); others go to the Inbox to
check. Only job emails are stored: sender name, subject, date and a 500-character snippet,
removed after 180 days. After `FOLLOW_UP_DAYS` without a reply, a follow-up draft appears in
the Inbox for you to send yourself.

## 12. Store

`state/jobassist.db` (SQLite, `db.py`) holds every posting seen, scores and reasons,
applications and their status history, apply kits and approved answers, asked questions,
job emails and follow-ups, devices, auto-submit attempts, runs, learned boards, dashboard
settings and Claude usage. `llm.py` records the cost of every call and enforces `RUN_BUDGET_USD` and
`MONTHLY_BUDGET_USD`.

## Dashboard

`src/jobassist/web/` is a FastAPI app (`app.py`, `auth.py`, `tasks.py`) that serves the React
+ TypeScript app built from `web/`. It runs as its own container and listens only on
`DASHBOARD_BIND`. Long jobs (Run now, Regenerate, cover letters, apply kits, scoring an
added job, auto-submit dry runs) run in the background and share the run lock with the timer.
Ask about this job answers in the request.

The pages are Today, Matches (with **Add a job**), Applications, Inbox, Profile and Settings,
and a job page with Why it matched and Resume, Keywords, Cover letter and Apply tabs. The
design uses Inter and JetBrains Mono (bundled with `@fontsource`, no external requests) and
Lucide icons, and has a bottom bar on phones.

`/api/device/*` endpoints serve the form filler and browser helper. They take a device token
(Settings → Devices, stored hashed, revocable) instead of the login session, and can only
read kits and files, ask questions, and record that you filled or submitted a form.

## Tests

`tests/` uses saved sample feeds and application forms in `tests/fixtures/`, a fake Claude
client and a fake IMAP server, so the suite needs no network and no API key. The filler and
browser-extension tests run in Playwright's Chromium when it's installed and skip
otherwise. The fictional profile in `data/profile.example.yaml` is the
test profile.
