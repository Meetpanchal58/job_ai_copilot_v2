"""
Builds the self-contained artifact page from data/job_listings_data.csv.

Reads  : data/job_listings_data.csv (final, classified feed)
Template: web/artifact/template.html (has a __JOBS_JSON__ placeholder)
Writes : web/artifact/index.html (self-contained; data is embedded inline so
         the page also works if saved/opened standalone, e.g. pasted into
         Claude or ChatGPT as a canvas/artifact)

Run from the repository root: python tools/build_artifact.py
"""
import csv
import json
import os
from datetime import datetime, timezone

CSV_PATH = "data/job_listings_data.csv"
TEMPLATE_PATH = "web/artifact/template.html"
OUT_PATH = "web/artifact/index.html"


def main():
    rows = list(csv.DictReader(open(CSV_PATH, encoding="utf-8")))
    for r in rows:
        r["match_score"] = int(r.get("match_score") or 0)

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "jobs": rows,
    }
    data_json = json.dumps(payload, ensure_ascii=False)
    # Safe to embed inside a <script type="application/json"> block: escape
    # the one sequence that could prematurely close the tag.
    data_json_safe = data_json.replace("</script", "<\\/script")

    template = open(TEMPLATE_PATH, encoding="utf-8").read()
    html = template.replace("__JOBS_JSON__", data_json_safe)

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Built {OUT_PATH} with {len(rows)} jobs ({os.path.getsize(OUT_PATH)/1024:.1f} KB)")


if __name__ == "__main__":
    main()
