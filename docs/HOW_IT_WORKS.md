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
- **Posting age:** older than `MAX_POSTING_AGE_DAYS` is dropped.
- **Internship credit check** (optional `co_op` block in the profile): each posting is rated
  *likely* (field-related, starts in your start window, long enough for the hours), *check*
  (not enough information, a late start, too few hours) or *no* (wrong term, not
  field-related, permanent full-time).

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

## 9. Store

`state/jobassist.db` (SQLite, `db.py`) holds every posting seen, scores and reasons,
applications and their status history, runs, learned boards, dashboard settings and Claude
usage. `llm.py` records the cost of every call and enforces `RUN_BUDGET_USD` and
`MONTHLY_BUDGET_USD`.

## Dashboard

`src/jobassist/web/` is a FastAPI app (`app.py`, `auth.py`, `tasks.py`) that serves the React
+ TypeScript app built from `web/`. It runs as its own container and listens only on
`DASHBOARD_BIND`. Long jobs (Run now, Regenerate, cover letters) run in the background and
share the run lock with the timer.

## Tests

`tests/` uses saved sample feeds in `tests/fixtures/` and a fake Claude client, so the suite
needs no network and no API key. The fictional profile in `data/profile.example.yaml` is the
test profile.
