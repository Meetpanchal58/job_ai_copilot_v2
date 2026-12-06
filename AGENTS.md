# AGENTS.md — context for AI coding agents working on this repo

This file is written for an LLM/coding agent picking up this repository cold, with no
prior conversation history. Read this before making changes. It covers **why** the
project exists, **how** it is built, **where** things live, and **how** to extend it
safely.

## 1. Why this project exists

This is **Meet Panchal's personal job-search tool**, not a general product. Meet is a
Data Analyst with 2.5 years at Tata CLiQ (e-commerce, Mumbai), looking to move into
**Data Analyst / Business Analyst / Data Scientist** roles, based in Mumbai. The whole
point of the repo is: *surface every fresh, relevant opening across a curated list of
~80 Mumbai-based target employers, in one page, without manually checking every
careers site.*

This repo is a deliberately small, standalone spin-off of a larger project,
[JOB_AI_Copilot](https://github.com/Meetpanchal58/JOB_AI_Copilot), which also contains
a much heavier system: a collector that scrapes each target company's own careers
portal directly (Workday/Greenhouse/Lever/etc.), feeding a local FastAPI app with a
resume-tailoring + Auto Apply workflow (Playwright-driven browser automation that
fills application forms but never submits without explicit human approval). **None of
that lives here.** This repo contains only the lighter-weight pipeline described below:
sourcing job data from two third-party **MCP / public API** job-search services and
rendering it as a single self-contained, publicly shareable HTML page — conceptually
like a Claude/ChatGPT "artifact". Keep it that way — don't pull the Auto Apply/backend
system into this repo; it belongs in JOB_AI_Copilot.

## 2. Repo-wide ground rules

- No personal data (resume PDFs/JSON, credentials, browser profiles) belongs in this
  repo at all — it's public, and intentionally contains nothing more sensitive than a
  target-company list and scraped public job postings.
- Commit messages/PRs should include the `Co-authored-by: Copilot
  <223556219+Copilot@users.noreply.github.com>` trailer, per existing convention.
- Keep `README.md` in sync with any behavioural change described here.

## 3. Codebase idea

Three independent, sequential Python scripts, each a thin pipeline stage, run from
the **repository root**, reading/writing only `data/*.csv` between stages:

```
collector/mcp_collector.py  →  data/job_listings_data_raw.csv
         │
tools/classify_jobs.py      →  data/job_listings_data.csv   (adds job_title_analysed,
         │                                                    match_score, matched_skills;
         │                                                    drops out-of-scope rows)
tools/build_artifact.py     →  web/artifact/index.html       (embeds the CSV as JSON into
                                                               web/artifact/template.html)
```

Run all three in order (`pip install -r requirements-mcp-collector.txt` first):
```
python collector/mcp_collector.py
python tools/classify_jobs.py
python tools/build_artifact.py
```

### 3.1 `collector/mcp_collector.py` — data collection

- Reads `data/company_scores.csv` (columns: `company, decision, total, ...,
  primary_city, cities, segment, source`) and filters to rows whose
  `primary_city` or `cities` mentions "Mumbai" (`load_mumbai_companies()`).
  **This is the only place that decides which companies are in scope** — edit
  that CSV (or the filter) to change the target list or target city.
- For each company, tries two sources, in order:
  1. **Job Seek** (`https://jseek.co/mcp`) — a real MCP server (Streamable HTTP
     transport: POST JSON-RPC with `Accept: application/json, text/event-stream`,
     parse the single SSE `data:` line). The `JobSeek` class hand-rolls the MCP
     handshake (`initialize` → `notifications/initialized` → `tools/call`)
     instead of using an MCP SDK, to keep the dependency footprint to
     `requests` + `beautifulsoup4` only. Its tools: `search_companies`,
     `search_jobs`, `get_job_detail`, `resolve_slugs` (see
     `jseek.co/mcp`'s own `tools/list` for the full schema if you need a tool
     not already wired up). **Known limitation, discovered empirically and
     left documented here**: `search_jobs` has no company-slug or date
     filter, only freetext `q` + taxonomy slugs, so it is unreliable for
     "give me this one company's Mumbai openings" — it mostly returns
     nothing per company for Indian enterprise employers. It is kept as the
     literal "primary source" per the project's original design intent, but
     in practice freehire supplies nearly all rows.
  2. **freehire.me** (`https://freehire.me/api/v1`) — fallback. Its own MCP
     endpoint (`/api/v1/mcp`) requires a signed-in OAuth connection we don't
     have; instead the code calls its **keyless public REST API** directly
     (`GET /companies?q=...` to resolve a company slug, `GET
     /jobs/search?company_slug=...&cities=Mumbai`), which the project's own
     docs confirm is free/unauthenticated for personal use. This is where
     `title`, full HTML `description`, `posted_at`, and `apply_url` come from.
- `name_aliases()` expands CSV labels like `"Zomato & Blinkit (Eternal)"` or
  `"Kotak Mahindra Bank (incl. Kotak Securities)"` into plain brand names
  before lookup, since catalogues key companies by their own brand name.
- `Freehire.find_company_slugs()` scoring is deliberately strict: exact name
  match, or substring containment **only when the candidate name has more
  than one word**. This was fixed after a real bug where a generic one-word
  catalogue entry ("Hdfc") substring-matched every "Hdfc X" sibling and a
  single "Tata Consultancy Services" posting got attributed to four different
  Tata group companies. If you touch this matching logic, re-verify with a
  handful of conglomerate names (Tata, HDFC, Kotak, Bajaj, Reliance, ICICI)
  that one posting is never duplicated across siblings — there's also a
  belt-and-suspenders global `seen_apply_links` guard in `main()` that drops
  a posting if it was already attributed to an earlier company in the same
  run; keep that if you refactor.
- `DAYS_WINDOW = 7` (module constant) controls the "last 7 days" cutoff,
  compared against `posted_at`/`created_at` (freehire) or `firstSeenAt`
  (Job Seek).
- Output columns: `company, job_title, location, posted_date, description,
  apply_link, source`. Writes `data/job_listings_data_raw.csv` (kept
  checked in, deliberately, as an audit trail of what was actually fetched
  before classification) and a log to `data/job_listings_collector_run.log`
  (gitignored via the repo-wide `*.log` rule).
- Rate limiting: freehire's guest tier is generous (300 req/min) but imposes
  2 req/s on calls carrying `offset` or `company_slug`; the code already
  sleeps between calls — don't remove those sleeps without reading
  `freehire.me/docs/api`'s rate-limit section first.

### 3.2 `tools/classify_jobs.py` — domain classification + scoring

- Pure regex/keyword classifier (`classify(title, description)` in the same
  file), no ML/LLM call — deliberately simple and auditable. Order of checks:
  explicit exclude list → Data Scientist title/signal patterns → Business
  Analyst title patterns → Data Analyst title patterns → generic `"Analyst"`
  in title (included **by default** unless it hits
  `NON_DATA_ANALYST_EXCLUDE_RE`, e.g. "materials management", "KYC", "equity
  research", "tax analyst" — this list was tuned empirically against real
  postings; if you see a false include/exclude, add/remove a term here rather
  than redesigning the whole function).
- `SKILL_TOKENS` is Meet's resume skill vocabulary, hardcoded (not read from
  a file) — if Meet's resume changes meaningfully, update this list by hand.
  `match_score()` scales "number of overlapping skills found in title+JD"
  against a denominator of **6** (6+ overlapping skills = 100%), not against
  the full vocabulary size — this was a deliberate fix after an early version
  divided by the ~50-token vocabulary and produced meaninglessly low scores
  (2–7%) for every posting. Keep that framing if you touch scoring.
- Output adds `job_title_analysed`, `match_score`, `matched_skills` columns
  and **drops** any row classify() returns `None` for. Final column order is
  fixed in `fieldnames` in `main()` — the artifact page's JS expects exactly
  these column names, so keep them in sync if you rename anything (see 3.3).

### 3.3 `tools/build_artifact.py` + `web/artifact/` — the page itself

- `web/artifact/template.html` is the real source: a single static HTML file
  with inline `<style>`/`<script>`, no build tooling, no external JS
  framework (Manrope/IBM Plex fonts from Google Fonts CDN are the only
  external dependency). It has one placeholder token, `__JOBS_JSON__`, inside
  `<script type="application/json" id="jobs-data">`.
- `build_artifact.py` reads `data/job_listings_data.csv`, wraps it as
  `{"generatedAt": ..., "jobs": [...]}`, JSON-encodes it, escapes `</script`
  so it can't break out of the script tag, substitutes it into the template,
  and writes `web/artifact/index.html`. **`index.html` is a generated,
  checked-in build artifact** — don't hand-edit it; edit `template.html` and
  rerun `python tools/build_artifact.py`.
- Because the data is embedded inline (not fetched via `fetch()` at runtime),
  `index.html` is genuinely self-contained: it works opened directly as a
  local file, pasted into a Claude/ChatGPT canvas, or hosted anywhere static.
  If you ever want live/auto-refreshing data instead of a build step, you'd
  change this to `fetch('./jobs.json')` and ship a sibling JSON file — that
  is a deliberate trade-off the current design chose against, for artifact
  portability.
- Frontend behaviour (all in `template.html`'s inline `<script>`): client-side
  filtering/sorting over the embedded `JOBS` array (company / role-type /
  location / source multi-selects, free-text search, min-match-score slider,
  date-window select, sort-by), a JD expand/collapse per card, and an
  "application tracking" status dropdown per job persisted to
  `localStorage` under key `jobradar.track.v1` (keyed by array index `_id`,
  **not** a stable job ID — if you change `build_artifact.py` to reorder or
  filter jobs differently between builds, previously-saved tracking statuses
  in a user's browser can silently point at the wrong job; consider keying
  by `apply_link` instead if this becomes a real problem). Theme preference
  persists under `jobradar.theme.v1`.
- Visual design: CSS custom properties for light/dark (`:root` vs
  `:root[data-theme="dark"]` vs `prefers-color-scheme`), card-grid layout
  (`grid-template-columns:repeat(auto-fill,minmax(320px,1fr))`), colour-coded
  category badges (`--da`/`--ba`/`--ds`). Keep using CSS variables rather
  than hardcoded colours if you extend the palette, so theming keeps working.

## 4. Common extension requests — where to make the change

| Request | Where |
|---|---|
| Add/remove a target company | `data/company_scores.csv` (and/or the Mumbai filter in `load_mumbai_companies()` if targeting a different city) |
| Change the "how recent" window | `DAYS_WINDOW` in `collector/mcp_collector.py` |
| Fix a mis-classified job title | regexes in `tools/classify_jobs.py` (`classify()`, `NON_DATA_ANALYST_EXCLUDE_RE`, etc.) |
| Update resume skills used for scoring | `SKILL_TOKENS` in `tools/classify_jobs.py` |
| Change the match-score formula/denominator | `match_score()` in `tools/classify_jobs.py` |
| Change the page's look/filters/cards | `web/artifact/template.html`, then `python tools/build_artifact.py` to regenerate `index.html` |
| Add a new job-search source alongside Job Seek/freehire | new class in `collector/mcp_collector.py` mirroring `JobSeek`/`Freehire`, wired into the per-company loop in `main()` with the same dedup guard |
| Change hosting | `.github/workflows/pages.yml` (GitHub Pages) — see §5 |
| Resume tailoring, Auto Apply, per-company ATS scraping, the local FastAPI app | out of scope for this repo — that lives in [JOB_AI_Copilot](https://github.com/Meetpanchal58/JOB_AI_Copilot) |

## 5. Deployment

- **Public GitHub Pages**, serving `web/artifact/`.
  `.github/workflows/pages.yml` uploads `web/artifact/` as the Pages artifact
  and deploys via `actions/deploy-pages` on every push touching that folder,
  or on manual `workflow_dispatch`.
- Live URL: `https://meetpanchal58.github.io/job_ai_copilot_v2/`.
- To redeploy after a data refresh: rerun the three pipeline scripts (§3),
  commit the changed `data/*.csv` and `web/artifact/index.html`, push to
  `main` — the workflow picks it up automatically.

## 6. Known gaps / honest caveats (don't "fix" these by inventing data)

- Job Seek's India/Mumbai coverage is thin for large enterprise employers;
  most rows come from freehire. This is a genuine data-source limitation,
  not a bug to paper over.
- A handful of kept "Analyst" titles are finance-domain-adjacent (e.g.
  "Business Finance Senior Analyst", "Senior FI Risk Analyst") rather than
  textbook BI/analytics roles — the classifier intentionally errs inclusive
  for generic "Analyst" titles; tune `NON_DATA_ANALYST_EXCLUDE_RE` rather
  than assuming every kept row is a perfect fit.
- One upstream freehire posting (Barclays "Counterparty Credit Risk Analyst")
  literally contains the mangled text "Job De ion" (should read "Job
  Description") in its source HTML — verified to be a freehire-side data
  quality issue via direct API inspection, not something introduced by this
  pipeline. Don't "fix" it by rewriting fetched description text.
