"""
Config-driven multi-city job collector.

Primary source : Job Seek MCP (Streamable HTTP JSON-RPC)
Second source  : freehire.me public REST API

Key fixes over v1:
  - Reads cities, days_window, endpoints, and paths from config/settings.json
    (no hardcoded "Mumbai" or magic constants).
  - Supports multiple target cities (e.g. Mumbai, Gurugram, Bengaluru, Pune).
  - Merges Job Seek MCP and freehire.me instead of skipping freehire when
    Job Seek returns >= 1 row.
  - Populates full `description` from Job Seek's get_job_detail so downstream
    description-based classification has factual JD text.
  - Increases freehire pagination cap and stops early once postings fall
    outside the configured days_window.
"""
import argparse
import csv
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from bs4 import BeautifulSoup

DEFAULT_CONFIG_PATH = "config/settings.json"
UA = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"


def load_config(path=DEFAULT_CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def log(msg, log_path):
    line = f"[{datetime.now().isoformat(timespec='seconds')}] {msg}"
    print(line, flush=True)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def strip_html(raw):
    if not raw:
        return ""
    text = BeautifulSoup(html.unescape(raw), "html.parser").get_text(separator=" ")
    return re.sub(r"\s+", " ", text).strip()


def name_aliases(name):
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


def normalize_city(loc_str, target_cities, city_aliases):
    low = (loc_str or "").lower()
    for city in target_cities:
        if city.lower() in low:
            return city_aliases.get(city, city)
    return loc_str or ""


def matches_target_city(text, target_cities):
    if not target_cities:
        return True
    low = (text or "").lower()
    return any(city.lower() in low for city in target_cities)


def load_target_companies(company_csv, target_cities):
    with open(company_csv, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not target_cities:
        return rows
    out = []
    for r in rows:
        blob = f"{r.get('primary_city', '')} {r.get('cities', '')}"
        if matches_target_city(blob, target_cities):
            out.append(r)
    return out


class JobSeek:
    def __init__(self, base_url, timeout=30):
        self.base_url = base_url
        self.timeout = timeout
        self.session = requests.Session()
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": UA,
        }
        self._id = 0
        self._ready = False
        self.rate_limited = False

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
        r = self.session.post(self.base_url, headers=self.headers, json=body, timeout=self.timeout)
        r.raise_for_status()
        return self._parse(r.text)

    def ensure_ready(self):
        if self._ready:
            return
        self._rpc("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "job-ai-copilot-collector", "version": "2.0"},
        })
        notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        self.session.post(self.base_url, headers=self.headers, json=notif, timeout=self.timeout)
        self._ready = True

    def call_tool(self, name, arguments):
        if self.rate_limited:
            return None, "rate_limited"
        self.ensure_ready()
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})
        if "error" in result:
            return None, result["error"]
        content = result.get("result", {}).get("content", [])
        text_blocks = [c.get("text", "") for c in content if c.get("type") == "text"]
        joined = "\n".join(text_blocks)
        if "429" in joined or "Too many requests" in joined:
            self.rate_limited = True
            return None, joined
        try:
            return json.loads(joined), None
        except Exception:
            return joined, None

    def resolve_city_slugs(self, cities):
        slugs = {}
        for city in cities:
            data, err = self.call_tool("resolve_slugs", {"q": city, "type": "locations"})
            if err or not isinstance(data, dict):
                slugs[city] = city.lower()
                continue
            candidates = data.get("matches") or []
            exact = next((c.get("slug") for c in candidates if (c.get("name") or "").lower() == city.lower()), None)
            slugs[city] = exact or (candidates[0].get("slug") if candidates else city.lower())
        return slugs

    def search_company(self, name):
        data, err = self.call_tool("search_companies", {"q": name})
        if err or not isinstance(data, dict):
            return None
        matches = data.get("companies") or data.get("results") or []
        name_low = name.lower()
        for m in matches:
            if m.get("name", "").lower() == name_low:
                return m
        for m in matches:
            mname = m.get("name", "").lower()
            if name_low in mname or mname in name_low:
                return m
        return None

    def jobs_for_company(self, name, loc_slug=""):
        data, err = self.call_tool("search_jobs", {"q": name, "loc": loc_slug or ""})
        if err or not isinstance(data, dict):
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
        if err or not isinstance(data, dict):
            return None
        return data

    @staticmethod
    def extract_description(detail, posting, max_chars=6000):
        for src in (detail or {}, posting or {}):
            for key in ("description", "descriptionText", "descriptionHtml", "summary", "body", "responsibilities"):
                val = src.get(key)
                if val:
                    return strip_html(val)[:max_chars]
        return ""


class Freehire:
    def __init__(self, base_url, timeout=20):
        self.base_url = base_url
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Accept": "application/json"})

    def find_company_slugs(self, name, limit=3, min_score=2):
        r = self.session.get(f"{self.base_url}/companies", params={"q": name, "limit": 10}, timeout=self.timeout)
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
                score = 2
            else:
                continue
            scored.append((score, c))
        scored.sort(key=lambda x: (-x[0], -(x[1].get("job_count") or 0)))
        return [c for s, c in scored[:limit] if s >= min_score]

    def jobs_for_slug(self, slug, cities_param, cutoff, limit=100, max_offset=1000):
        jobs = []
        offset = 0
        while offset < max_offset:
            params = {"company_slug": slug, "limit": limit, "offset": offset}
            if cities_param:
                params["cities"] = cities_param
            r = self.session.get(f"{self.base_url}/jobs/search", params=params, timeout=self.timeout)
            if r.status_code != 200:
                break
            payload = r.json()
            batch = payload.get("data", [])
            if not batch:
                break
            jobs.extend(batch)
            total = payload.get("meta", {}).get("total", len(jobs))
            offset += limit
            if offset >= total:
                break
            # Early exit if all items in the current page are older than cutoff
            if all(not within_window(j.get("posted_at") or j.get("created_at"), cutoff) for j in batch):
                break
            time.sleep(0.5)
        return jobs


def within_window(iso_str, cutoff):
    if not iso_str:
        return False
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except Exception:
        return False
    return dt >= cutoff


def dedup_key(row):
    link = (row.get("apply_link") or "").strip().lower()
    if link:
        return f"url:{link}"
    return f"meta:{row.get('company', '').lower()}|{row.get('job_title', '').lower()}|{row.get('location', '').lower()}"


def main():
    parser = argparse.ArgumentParser(description="Config-driven multi-city job collector")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to settings.json")
    parser.add_argument("--days", type=int, default=None, help="Override days_window")
    args = parser.parse_args()

    cfg = load_config(args.config)
    paths = cfg["paths"]
    collector_cfg = cfg["collector"]
    target_cities = cfg.get("target_cities", [])
    city_aliases = cfg.get("city_aliases", {})
    canonical_cities = list(dict.fromkeys(city_aliases.get(c, c) for c in target_cities))
    days_window = args.days if args.days is not None else cfg.get("days_window", 7)
    max_desc_chars = cfg.get("classifier", {}).get("max_description_chars", 6000)

    cutoff = datetime.now(timezone.utc) - timedelta(days=days_window)
    companies = load_target_companies(paths["company_csv"], target_cities)
    log(f"Loaded {len(companies)} companies matching cities {canonical_cities} from {paths['company_csv']}", paths["log_path"])

    jseek = JobSeek(collector_cfg["jseek_url"], timeout=collector_cfg.get("request_timeout_sec", 30))
    freehire = Freehire(collector_cfg["freehire_url"], timeout=collector_cfg.get("request_timeout_sec", 20))

    city_slugs = {}
    try:
        city_slugs = jseek.resolve_city_slugs(canonical_cities)
        log(f"Job Seek city slugs: {city_slugs}", paths["log_path"])
    except Exception as e:
        log(f"Job Seek resolve_city_slugs failed: {e}", paths["log_path"])

    merge_sources = collector_cfg.get("merge_sources", True)
    freehire_cities_param = ",".join(canonical_cities)
    rows_by_key = {}
    stats = {"jseek": 0, "freehire": 0, "both": 0, "none": 0}

    for idx, company in enumerate(companies, 1):
        cname = company["company"]
        aliases = name_aliases(cname)
        log(f"[{idx}/{len(companies)}] {cname} (aliases: {aliases})", paths["log_path"])
        company_rows = []
        got_jseek = False
        got_freehire = False

        # 1) Job Seek MCP
        try:
            for alias in aliases:
                match = jseek.search_company(alias)
                if not match:
                    continue
                for city, slug in (city_slugs.items() if city_slugs else [("", "")]):
                    postings = jseek.jobs_for_company(alias, slug)
                    for _, p in postings:
                        loc = p.get("location") or ""
                        if not matches_target_city(loc, target_cities):
                            continue
                        job_id = p.get("id")
                        detail = jseek.job_detail(job_id) if job_id else None
                        first_seen = (detail or {}).get("firstSeenAt") or p.get("firstSeenAt")
                        if not within_window(first_seen, cutoff):
                            continue
                        desc = jseek.extract_description(detail, p, max_chars=max_desc_chars)
                        url = (detail or {}).get("url") or p.get("url") or ""
                        company_rows.append({
                            "company": cname,
                            "job_title": p.get("title") or (detail or {}).get("title") or "",
                            "location": normalize_city(loc, target_cities, city_aliases) or city,
                            "posted_date": (first_seen or "")[:10],
                            "description": desc,
                            "apply_link": url,
                            "source": "jseek",
                        })
                        got_jseek = True
                    time.sleep(0.15)
        except Exception as e:
            log(f"  jseek error for {cname}: {e}", paths["log_path"])

        # 2) freehire.me REST API (always run when merge_sources=True, or as fallback)
        if merge_sources or not got_jseek:
            try:
                seen_slugs = set()
                for alias in aliases:
                    for c in freehire.find_company_slugs(alias):
                        slug = c["slug"]
                        if slug in seen_slugs:
                            continue
                        seen_slugs.add(slug)
                        jobs = freehire.jobs_for_slug(
                            slug,
                            cities_param=freehire_cities_param,
                            cutoff=cutoff,
                            limit=collector_cfg.get("freehire_page_limit", 100),
                            max_offset=collector_cfg.get("freehire_max_offset", 1000),
                        )
                        for j in jobs:
                            posted = j.get("posted_at") or j.get("created_at")
                            if not within_window(posted, cutoff):
                                continue
                            raw_loc = j.get("location") or ", ".join(j.get("cities") or [])
                            if not matches_target_city(raw_loc, target_cities):
                                continue
                            company_rows.append({
                                "company": cname,
                                "job_title": j.get("title") or "",
                                "location": normalize_city(raw_loc, target_cities, city_aliases),
                                "posted_date": (posted or "")[:10],
                                "description": strip_html(j.get("description"))[:max_desc_chars],
                                "apply_link": j.get("apply_url") or j.get("url") or "",
                                "source": "freehire",
                            })
                            got_freehire = True
                        time.sleep(0.2)
            except Exception as e:
                log(f"  freehire error for {cname}: {e}", paths["log_path"])

        if got_jseek and got_freehire:
            stats["both"] += 1
        elif got_jseek:
            stats["jseek"] += 1
        elif got_freehire:
            stats["freehire"] += 1
        else:
            stats["none"] += 1

        # Deduplicate globally; prefer row with richer description if duplicate key appears
        added = 0
        for r in company_rows:
            k = dedup_key(r)
            existing = rows_by_key.get(k)
            if existing is None:
                rows_by_key[k] = r
                added += 1
            elif len(r.get("description", "")) > len(existing.get("description", "")):
                rows_by_key[k] = r

        log(f"  -> {added} new opening(s) in last {days_window}d", paths["log_path"])

    rows = list(rows_by_key.values())
    log(
        f"Done. jseek_only={stats['jseek']} freehire_only={stats['freehire']} "
        f"both={stats['both']} no_data={stats['none']} total_raw={len(rows)}",
        paths["log_path"],
    )

    os.makedirs(os.path.dirname(paths["raw_csv"]), exist_ok=True)
    with open(paths["raw_csv"], "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["company", "job_title", "location", "posted_date", "description", "apply_link", "source"],
        )
        w.writeheader()
        w.writerows(rows)
    log(f"Wrote {len(rows)} rows to {paths['raw_csv']}", paths["log_path"])


if __name__ == "__main__":
    main()
