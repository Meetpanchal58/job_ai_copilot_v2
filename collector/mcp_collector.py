"""
Mumbai Data/Business Analyst & Data Scientist job collector.

Primary source : Job Seek MCP (https://jseek.co/mcp)  -- company + keyword search over
                 its own catalogue of career-page postings.
Fallback source: freehire.me public, keyless REST API (https://freehire.me/api/v1)
                 -- used whenever Job Seek has no catalogue match / no qualifying
                 postings for a company (freehire.me is the hosted product behind the
                 open-source "freehire" repo the user calls "jobhire").

For each Mumbai-tagged company in data/company_scores.csv:
  1. Ask Job Seek whether the company exists in its catalogue and try search_jobs
     scoped to that company name + Mumbai location.
  2. If that yields nothing useful, fall back to freehire's company lookup +
     /jobs/search?company_slug=...&cities=Mumbai.
  3. Keep postings first seen / posted within the last N days (default 7).

Output: data/job_listings_data_raw.csv (one row per opening) plus a run log in data/.
Run tools/classify_jobs.py afterwards to produce the final, categorised feed at
data/job_listings_data.csv, then tools/build_artifact.py to refresh the page at
web/artifact/index.html. Run all three from the repository root.
"""
import csv
import html
import json
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

COMPANY_CSV = "data/company_scores.csv"
OUT_CSV = "data/job_listings_data_raw.csv"
LOG_PATH = "data/job_listings_collector_run.log"

DAYS_WINDOW = 7
JSEEK_BASE = "https://jseek.co/mcp"
FREEHIRE_BASE = "https://freehire.me/api/v1"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JobCollector/1.0"


def log(msg):
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def strip_html(raw):
    if not raw:
        return ""
    text = BeautifulSoup(html.unescape(raw), "html.parser").get_text(separator=" ")
    return re.sub(r"\s+", " ", text).strip()


def name_aliases(name):
    """Expand a company_scores.csv name like 'Zomato & Blinkit (Eternal)' or
    'Kotak Mahindra Bank (incl. Kotak Securities)' into one or more plain
    brand names to look up, since freehire/jseek catalogue companies by their
    own brand name, not the CSV's descriptive label."""
    base = re.sub(r"\(.*?\)", "", name).strip()
    aliases = [name, base] if base != name else [name]
    if " & " in base:
        aliases += [p.strip() for p in base.split(" & ") if len(p.strip()) > 2]
    seen, out = set(), []
    for a in aliases:
        if a and a.lower() not in seen:
            seen.add(a.lower())
            out.append(a)
    return out


def load_mumbai_companies():
    rows = list(csv.DictReader(open(COMPANY_CSV, encoding="utf-8")))
    out = []
    for r in rows:
        blob = f"{r['primary_city']} {r['cities']}".lower()
        if "mumbai" in blob:
            out.append(r)
    return out


# ------------------------------------------------------------------ Job Seek MCP ----

class JobSeek:
    def __init__(self):
        self.session = requests.Session()
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": UA,
        }
        self._id = 0
        self._ready = False

    @staticmethod
    def _parse(text):
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[len("data:"):].strip()
                if payload:
                    return json.loads(payload)
        return json.loads(text)

    def _rpc(self, method, params=None):
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            body["params"] = params
        r = self.session.post(JSEEK_BASE, headers=self.headers, json=body, timeout=30)
        r.raise_for_status()
        return self._parse(r.text)

    def ensure_ready(self):
        if self._ready:
            return
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "mumbai-job-collector", "version": "1.0"},
        })
        notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.session.post(JSEEK_BASE, headers=self.headers, json=notif, timeout=30)
        self._ready = True

    def call_tool(self, name, arguments):
        self.ensure_ready()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in result:
            return None, result["error"]
        content = result.get("result", {}).get("content", [])
        text_blocks = [c.get("text", "") for c in content if c.get("type") == "text"]
        joined = "\n".join(text_blocks)
        try:
            return json.loads(joined), None
        except Exception:
            return joined, None

    def resolve_mumbai_slug(self):
        data, err = self.call_tool("resolve_slugs", {"q": "Mumbai", "type": "locations"})
        if err or not data:
            return "mumbai"
        candidates = data.get("matches") or []
        for c in candidates:
            if (c.get("name") or "").lower() == "mumbai":
                return c.get("slug")
        return candidates[0].get("slug") if candidates else "mumbai"

    def search_company(self, name):
        data, err = self.call_tool("search_companies", {"q": name})
        if err or not data:
            return None
        matches = data.get("companies") or data.get("results") or []
        name_low = name.lower()
        for m in matches:
            if m.get("name", "").lower() == name_low:
                return m
        for m in matches:
            if name_low in m.get("name", "").lower() or m.get("name", "").lower() in name_low:
                return m
        return None

    def jobs_for_company(self, name, loc_slug):
        data, err = self.call_tool("search_jobs", {"q": name, "loc": loc_slug or ""})
        if err or not data:
            return []
        companies = data.get("companies") or []
        out = []
        name_low = name.lower()
        for c in companies:
            cname = c.get("name") or c.get("company") or ""
            if name_low not in cname.lower() and cname.lower() not in name_low:
                continue
            for p in c.get("topPostings") or c.get("postings") or []:
                out.append((cname, p))
        return out

    def job_detail(self, job_id):
        data, err = self.call_tool("get_job_detail", {"id": job_id})
        if err:
            return None
        return data


# ------------------------------------------------------------------- freehire.me ----

class Freehire:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Accept": "application/json"})

    def find_company_slugs(self, name, limit=3, min_score=2):
        r = self.session.get(f"{FREEHIRE_BASE}/companies", params={"q": name, "limit": 10}, timeout=20)
        if r.status_code != 200:
            return []
        data = r.json().get("data", [])
        name_low = name.lower()
        scored = []
        for c in data:
            cname = (c.get("name") or "").lower()
            if cname == name_low:
                score = 3
            elif " " in cname and (name_low in cname or cname in name_low):
                # Require the candidate name to have more than one word: a bare
                # generic brand token (e.g. "Hdfc") is a substring of every
                # "Hdfc <Business>" alias and would otherwise misattribute one
                # company's postings to every sibling in the group.
                score = 2
            else:
                continue
            scored.append((score, c))
        scored.sort(key=lambda x: (-x[0], -(x[1].get("job_count") or 0)))
        return [c for s, c in scored[:limit] if s >= min_score]

    def jobs_for_slug(self, slug, cities="Mumbai", limit=100):
        r = self.session.get(
            f"{FREEHIRE_BASE}/jobs/search",
            params={"company_slug": slug, "cities": cities, "limit": limit},
            timeout=20,
        )
        if r.status_code != 200:
            return []
        payload = r.json()
        jobs = payload.get("data", [])
        meta = payload.get("meta", {})
        total = meta.get("total", len(jobs))
        offset = limit
        while offset < total and offset < 400:
            r2 = self.session.get(
                f"{FREEHIRE_BASE}/jobs/search",
                params={"company_slug": slug, "cities": cities, "limit": limit, "offset": offset},
                timeout=20,
            )
            time.sleep(0.5)
            if r2.status_code != 200:
                break
            jobs.extend(r2.json().get("data", []))
            offset += limit
        return jobs


# ------------------------------------------------------------------------- main -----

def within_window(iso_str, cutoff):
    if not iso_str:
        return False
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except Exception:
        return False
    return dt >= cutoff


def main():
    cutoff = datetime.now(timezone.utc) - timedelta(days=DAYS_WINDOW)
    companies = load_mumbai_companies()
    log(f"Loaded {len(companies)} Mumbai-tagged companies from {COMPANY_CSV}")

    jseek = JobSeek()
    freehire = Freehire()

    mumbai_slug = None
    try:
        mumbai_slug = jseek.resolve_mumbai_slug()
        log(f"Job Seek Mumbai location slug: {mumbai_slug}")
    except Exception as e:
        log(f"Job Seek resolve_slugs failed: {e}")

    rows = []
    stats = {"jseek": 0, "freehire": 0, "none": 0}
    seen_apply_links = set()  # global guard: never attribute the same posting to two companies

    for idx, company in enumerate(companies, 1):
        cname = company["company"]
        aliases = name_aliases(cname)
        log(f"[{idx}/{len(companies)}] {cname} (aliases: {aliases})")
        got_rows = []

        # 1) Job Seek primary
        try:
            for alias in aliases:
                match = jseek.search_company(alias)
                if not match:
                    continue
                postings = jseek.jobs_for_company(alias, mumbai_slug)
                for src_name, p in postings:
                    job_id = p.get("id")
                    loc = p.get("location") or ""
                    if "mumbai" not in loc.lower():
                        continue
                    detail = jseek.job_detail(job_id) if job_id else None
                    first_seen = (detail or {}).get("firstSeenAt") or p.get("firstSeenAt")
                    if not within_window(first_seen, cutoff):
                        continue
                    url = (detail or {}).get("url") or p.get("url") or ""
                    got_rows.append({
                        "company": cname,
                        "job_title": p.get("title") or (detail or {}).get("title") or "",
                        "location": loc or "Mumbai",
                        "posted_date": (first_seen or "")[:10],
                        "description": "",
                        "apply_link": url,
                        "source": "jseek",
                    })
                    time.sleep(0.15)
        except Exception as e:
            log(f"  jseek error for {cname}: {e}")

        if got_rows:
            stats["jseek"] += 1

        # 2) freehire fallback (also used to enrich/augment when jseek gave 0)
        if not got_rows:
            try:
                seen_slugs = []
                for alias in aliases:
                    for c in freehire.find_company_slugs(alias):
                        slug = c["slug"]
                        if slug in seen_slugs:
                            continue
                        seen_slugs.append(slug)
                        jobs = freehire.jobs_for_slug(slug)
                        for j in jobs:
                            posted = j.get("posted_at") or j.get("created_at")
                            if not within_window(posted, cutoff):
                                continue
                            got_rows.append({
                                "company": cname,
                                "job_title": j.get("title") or "",
                                "location": j.get("location") or ", ".join(j.get("cities") or []) or "Mumbai",
                                "posted_date": (posted or "")[:10],
                                "description": strip_html(j.get("description"))[:4000],
                                "apply_link": j.get("apply_url") or j.get("url") or "",
                                "source": "freehire",
                            })
                        time.sleep(0.5)
            except Exception as e:
                log(f"  freehire error for {cname}: {e}")

        if got_rows:
            if got_rows[0]["source"] == "freehire":
                stats["freehire"] += 1
            log(f"  -> {len(got_rows)} opening(s) in last {DAYS_WINDOW}d")
        else:
            stats["none"] += 1
            log("  -> no openings found in window")

        # Drop any posting already attributed to an earlier company in this run
        # (guards against a shared/ambiguous company-name match pulling the same
        # listing under two different employers).
        deduped = []
        for r in got_rows:
            link = r.get("apply_link")
            if link and link in seen_apply_links:
                continue
            if link:
                seen_apply_links.add(link)
            deduped.append(r)
        rows.extend(deduped)

    log(f"Done. jseek-sourced companies={stats['jseek']} freehire-sourced={stats['freehire']} no-data={stats['none']}")
    log(f"Total raw rows collected: {len(rows)}")

    with open(OUT_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["company", "job_title", "location", "posted_date", "description", "apply_link", "source"])
        w.writeheader()
        for r in rows:
            w.writerow(r)
    log(f"Wrote {len(rows)} rows to {OUT_CSV}")


if __name__ == "__main__":
    main()
