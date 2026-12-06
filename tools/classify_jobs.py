"""
Classifies raw collected openings (data/job_listings_data_raw.csv) into the
user's three target domains -- Data Analyst, Business Analyst, Data Scientist --
using title + job description keyword rules, and drops everything else as
out-of-scope. Also scores each kept opening against Meet Panchal's resume
skills for a simple, transparent "match score".

Usage: python tools/classify_jobs.py   (run from the repository root)
Reads : data/job_listings_data_raw.csv  (raw, from collector/mcp_collector.py)
Writes: data/job_listings_data.csv      (final feed: job_title_analysed,
        match_score and matched_skills columns added, out-of-scope rows removed)
"""
import csv
import re

RAW_CSV = "data/job_listings_data_raw.csv"
FINAL_CSV = "data/job_listings_data.csv"

# ---- domain classification -------------------------------------------------

DATA_SCIENTIST_RE = re.compile(
    r"\b(data scientist|machine learning engineer|ml engineer|applied scientist|"
    r"research scientist|ai engineer|deep learning|nlp engineer|computer vision|"
    r"mlops)\b", re.I)

BUSINESS_ANALYST_RE = re.compile(
    r"\b(business analyst|business systems analyst|business process analyst|"
    r"functional analyst|requirements analyst|techno[- ]?functional analyst|"
    r"product analyst|business consultant analyst)\b", re.I)

DATA_ANALYST_TITLE_RE = re.compile(
    r"\b(data analyst|analytics analyst|reporting analyst|bi analyst|"
    r"business intelligence analyst|insights analyst|mis analyst|"
    r"marketing analyst|pricing analyst|revenue analyst|growth analyst|"
    r"e-?commerce analyst|operations analyst|supply chain analyst|"
    r"product analytics|data analytics)\b", re.I)

GENERIC_ANALYST_RE = re.compile(r"\banalyst\b", re.I)

# Titles that contain the word "Analyst" but are clearly outside the data/BI/DS
# domain -- keep everything else that says "Analyst", since in practice most
# corporate "<X> Analyst" roles are reporting/analytics-flavoured even when the
# JD text doesn't literally say "SQL" or "Tableau".
NON_DATA_ANALYST_EXCLUDE_RE = re.compile(
    r"\b(materials management|cyber ?security|incident response|network security|"
    r"information security|physical security|legal|procurement|vendor management|"
    r"treasury|compliance(?! analytics)|accounts? payable|accounts? receivable|"
    r"payroll|facilities|logistics operations|warehouse|inventory control|"
    r"quality assurance|qa (?:tester|testing)|recruitment|talent acquisition|"
    r"learning (?:and|&) development|credit (?:underwriting|operations|analyst)|"
    r"collections?\b|kyc|due diligence|trade processing|markets support|"
    r"shared services|product control(?:ler)?|tax analyst|equity research|"
    r"fixed income)", re.I)

DATA_TOOLING_RE = re.compile(
    r"\b(sql|python|tableau|power ?bi|excel|vba|dashboards?|analytics|"
    r"reporting|statistics|visuali[sz]ation|etl|data pipelines?|insights?|"
    r"looker|r programming|spark|hadoop|big ?query|redshift|snowflake|"
    r"kpis?|metrics|mis report)\b", re.I)

DS_SIGNAL_RE = re.compile(
    r"\b(machine learning|predictive model|deep learning|neural network|"
    r"nlp|natural language processing|computer vision|regression|classification model|"
    r"clustering|xgboost|pytorch|tensorflow|scikit)\b", re.I)

EXCLUDE_TITLE_RE = re.compile(
    r"\b(sales (?:manager|executive|officer)|relationship manager|branch manager|"
    r"software (?:engineer|developer)|machine shop|machinist|technician|driver|"
    r"security guard|housekeeping|chef|electrician|plumber|field (?:sales|officer)|"
    r"credit card sales|collections officer|teller|cashier|loan officer|"
    r"store manager|retail associate)\b", re.I)


def classify(title, description):
    text = f"{title} {description}"
    if EXCLUDE_TITLE_RE.search(title):
        return None
    if DATA_SCIENTIST_RE.search(title):
        return "Data Scientist"
    if DS_SIGNAL_RE.search(title):
        return "Data Scientist"
    if BUSINESS_ANALYST_RE.search(title):
        return "Business Analyst"
    if DATA_ANALYST_TITLE_RE.search(title):
        return "Data Analyst"
    if GENERIC_ANALYST_RE.search(title):
        if NON_DATA_ANALYST_EXCLUDE_RE.search(title):
            return None
        if DS_SIGNAL_RE.search(text):
            return "Data Scientist"
        return "Data Analyst"
    return None


# ---- resume match scoring ---------------------------------------------------

SKILL_TOKENS = [
    "sql", "python", "pandas", "numpy", "scikit-learn", "scikit learn", "pytorch",
    "duckdb", "git", "a/b testing", "ab testing", "hypothesis testing",
    "causal", "statistics", "pricing analysis", "funnel", "cohort",
    "tableau", "data visualisation", "data visualization", "adobe analytics",
    "appsflyer", "excel", "xgboost", "lightgbm", "logistic regression",
    "k-means", "churn", "recommender", "feature engineering", "llm", "rag",
    "langchain", "langgraph", "openai", "pinecone", "faiss", "embeddings",
    "aws", "redshift", "fargate", "etl", "docker", "fastapi", "power bi",
    "looker", "machine learning", "segmentation", "dashboards", "reporting",
    "forecasting", "regression", "classification", "clustering",
]


def match_score(text):
    text_low = text.lower()
    hits = {tok for tok in SKILL_TOKENS if tok in text_low}
    # A handful of overlapping resume skills in one JD is already a strong signal,
    # so scale against a realistic denominator (6 hits = 100%) rather than the
    # full ~50-token resume vocabulary, which no single posting would ever match.
    score = min(100, round(100 * len(hits) / 6))
    return score, sorted(hits)


def main():
    rows = list(csv.DictReader(open(RAW_CSV, encoding="utf-8")))
    print(f"Loaded {len(rows)} raw rows")

    kept = []
    dropped_titles = []
    for r in rows:
        title = r.get("job_title", "")
        desc = r.get("description", "")
        category = classify(title, desc)
        if category is None:
            dropped_titles.append(title)
            continue
        score, hits = match_score(f"{title} {desc}")
        r["job_title_analysed"] = category
        r["match_score"] = score
        r["matched_skills"] = "; ".join(hits)
        kept.append(r)

    print(f"Kept {len(kept)} in-scope rows, dropped {len(dropped_titles)} out-of-scope rows")
    by_cat = {}
    for r in kept:
        by_cat[r["job_title_analysed"]] = by_cat.get(r["job_title_analysed"], 0) + 1
    print("By category:", by_cat)

    fieldnames = ["company", "job_title", "job_title_analysed", "location",
                  "posted_date", "match_score", "matched_skills", "source",
                  "description", "apply_link"]
    with open(FINAL_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in kept:
            w.writerow({k: r.get(k, "") for k in fieldnames})
    print(f"\nWrote {FINAL_CSV} with {len(kept)} classified rows")


if __name__ == "__main__":
    main()
