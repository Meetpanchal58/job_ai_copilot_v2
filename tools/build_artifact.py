"""
Builds the self-contained artifact page from the configured classified CSV.
"""
import argparse
import csv
import json
import os
from datetime import datetime, timezone

DEFAULT_CONFIG_PATH = "config/settings.json"
REFRESH_WIDGET_PATH = "web/artifact/refresh_widget.js"


def load_config(path=DEFAULT_CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="Build static HTML job radar artifact")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to settings.json")
    args = parser.parse_args()

    cfg = load_config(args.config)
    paths = cfg["paths"]

    with open(paths["final_csv"], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["match_score"] = int(r.get("match_score") or 0)

    payload = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "cities": list(dict.fromkeys(cfg.get("city_aliases", {}).get(c, c) for c in cfg.get("target_cities", []))),
        "daysWindow": cfg.get("days_window", 7),
        "jobs": rows,
    }
    data_json = json.dumps(payload, ensure_ascii=False).replace("</script", "<\\/script")

    with open(paths["template_html"], encoding="utf-8") as f:
        template = f.read()
    html = template.replace("__JOBS_JSON__", data_json)

    if os.path.exists(REFRESH_WIDGET_PATH) and "jobradar-refresh-bar" not in html:
        with open(REFRESH_WIDGET_PATH, encoding="utf-8") as wf:
            widget_js = wf.read().replace("</script", "<\\/script")
        widget_tag = f"<script>\n{widget_js}\n</script>\n</body>"
        if "</body>" in html:
            html = html.replace("</body>", widget_tag, 1)
        else:
            html += f"\n<script>\n{widget_js}\n</script>\n"

    os.makedirs(os.path.dirname(paths["output_html"]), exist_ok=True)
    with open(paths["output_html"], "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Built {paths['output_html']} with {len(rows)} jobs ({os.path.getsize(paths['output_html']) / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
