# Job AI Copilot v2 — Mumbai Analytics Job Radar

A personal job-search radar for **Meet Panchal** (Data Analyst, 2.5 years at Tata CLiQ,
Mumbai) looking for **Data Analyst / Business Analyst / Data Scientist** roles. It pulls
fresh openings (last 7 days) from a curated list of ~80 Mumbai-based target employers,
classifies each one into Meet's target domains, scores it against his resume, and
publishes the result as a single, self-contained, publicly shareable web page — styled
like a Claude/ChatGPT "artifact".

**Live page:** https://meetpanchal58.github.io/job_ai_copilot_v2/

This is a standalone spin-off of the MCP-based job radar originally built inside
[JOB_AI_Copilot](https://github.com/Meetpanchal58/JOB_AI_Copilot) (which remains the home
of a separate, heavier system: per-company careers-portal scraping plus a local
resume-tailoring / Auto Apply app). This repo intentionally contains **only** the
job radar: no resume PDFs, no browser-automation, no backend.

## How it works

Three Python scripts, run in order from the repo root, each reading/writing only
`data/*.csv` between stages:

```
collector/mcp_collector.py  →  data/job_listings_data_raw.csv   (raw postings)
tools/classify_jobs.py      →  data/job_listings_data.csv       (classified + scored)
tools/build_artifact.py     →  web/artifact/index.html          (the page itself)
```

```
pip install -r requirements-mcp-collector.txt
python collector/mcp_collector.py
python tools/classify_jobs.py
python tools/build_artifact.py
```

1. **Collect** — `collector/mcp_collector.py` reads the Mumbai-tagged rows of
   `data/company_scores.csv` and, per company, asks
   [Job Seek](https://jseek.co/mcp) (MCP, tried first) and falls back to
   [freehire.me](https://freehire.me/api/v1)'s keyless public REST API whenever
   Job Seek has no catalogue match. Keeps only postings from the last 7 days
   and guards against the same posting being attributed to two companies.
2. **Classify** — `tools/classify_jobs.py` buckets each opening's title/JD into
   `Data Analyst`, `Business Analyst` or `Data Scientist` (or drops it as out
   of scope), and scores it against Meet's resume skills (`match_score`).
3. **Build** — `tools/build_artifact.py` embeds the classified CSV as JSON into
   `web/artifact/template.html`, producing the self-contained
   `web/artifact/index.html` — multi-select filters (company, role type,
   location, source), a minimum-match-score slider, search, sorting, a JD
   viewer, dark/light themes, and browser-local application tracking. Being
   self-contained (data embedded, not fetched), it also works if saved and
   reopened locally, or pasted into Claude/ChatGPT as a canvas.

See **[AGENTS.md](AGENTS.md)** for the full design rationale, known gotchas, and a
"want to change X → edit file Y" table — read that first if you're an AI agent (or a
human) picking this repo up for the first time.

## Deployment

Static GitHub Pages, serving `web/artifact/` via `.github/workflows/pages.yml`
(`actions/upload-pages-artifact` + `actions/deploy-pages`), redeployed automatically on
every push that touches that folder. Enable once per repo under
**Settings → Pages → Source: GitHub Actions**.

## Updating the data

Rerun the three commands above, then commit and push the changed `data/*.csv` and
`web/artifact/index.html` — the workflow redeploys automatically.
