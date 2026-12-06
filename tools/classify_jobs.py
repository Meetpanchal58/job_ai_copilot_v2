"""
Description-first job classifier & candidate skill scorer.

Removes all hardcoded keyword regexes and role/skill constants:
  - Reads target_roles, candidate_profile, and thresholds from config/settings.json.
  - Classifies strictly from the job description content (not title keywords).
  - Primary mode: Gemini API (via GEMINI_API_KEY env var) for factual semantic
    classification and skill extraction from the JD.
  - Fallback mode: Zero-dependency TF-IDF cosine similarity against the
    configured role descriptions and candidate profile when no API key is set.
"""
import argparse
import csv
import json
import math
import os
import re
from collections import Counter

import requests

DEFAULT_CONFIG_PATH = "config/settings.json"
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#./-]*")


def load_config(path=DEFAULT_CONFIG_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def tokenize(text):
    return TOKEN_RE.findall((text or "").lower())


def tfidf_vectors(docs):
    tokenized = [tokenize(d) for d in docs]
    df = Counter()
    for tokens in tokenized:
        df.update(set(tokens))
    n_docs = len(docs)
    vectors = []
    for tokens in tokenized:
        tf = Counter(tokens)
        total = len(tokens) or 1
        vec = {}
        for tok, count in tf.items():
            idf = math.log((1 + n_docs) / (1 + df[tok])) + 1.0
            vec[tok] = (count / total) * idf
        vectors.append(vec)
    return vectors


def cosine_sim(v1, v2):
    if not v1 or not v2:
        return 0.0
    dot = sum(val * v2.get(k, 0.0) for k, val in v1.items())
    norm1 = math.sqrt(sum(v * v for v in v1.values()))
    norm2 = math.sqrt(sum(v * v for v in v2.values()))
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    return dot / (norm1 * norm2)


def classify_with_tfidf(rows, target_roles, candidate_profile, min_score=0.16):
    role_docs = [f"{r['name']} {r['description']}" for r in target_roles]
    profile_doc = f"{candidate_profile['summary']} {' '.join(candidate_profile['skills'])}"
    jd_docs = [(r.get("description") or "").strip() or r.get("job_title", "") for r in rows]

    all_docs = role_docs + [profile_doc] + jd_docs
    vecs = tfidf_vectors(all_docs)
    role_vecs = vecs[:len(role_docs)]
    profile_vec = vecs[len(role_docs)]
    jd_vecs = vecs[len(role_docs) + 1:]

    skills = candidate_profile.get("skills", [])
    kept = []
    for row, jd_vec, jd_text in zip(rows, jd_vecs, jd_docs):
        if not (row.get("description") or "").strip():
            # Without a JD, semantic JD classification cannot be verified factually
            continue
        sims = [(target_roles[i]["name"], cosine_sim(jd_vec, role_vecs[i])) for i in range(len(target_roles))]
        best_role, best_sim = max(sims, key=lambda x: x[1])
        if best_sim < min_score:
            continue

        jd_tokens = set(tokenize(jd_text))
        jd_lower = jd_text.lower()
        matched = []
        for skill in skills:
            s_low = skill.lower()
            if " " in s_low or "/" in s_low or "-" in s_low:
                if s_low in jd_lower:
                    matched.append(skill)
            elif s_low in jd_tokens:
                matched.append(skill)

        prof_sim = cosine_sim(jd_vec, profile_vec)
        skill_ratio = min(1.0, len(matched) / max(1, min(6, len(skills))))
        score = min(100, round(100 * (0.65 * skill_ratio + 0.35 * min(1.0, prof_sim / 0.35))))

        out = dict(row)
        out["job_title_analysed"] = best_role
        out["match_score"] = score
        out["matched_skills"] = "; ".join(sorted(set(matched)))
        out["classification_reason"] = f"TF-IDF JD similarity={best_sim:.2f}"
        kept.append(out)
    return kept


def classify_with_gemini(rows, target_roles, candidate_profile, api_key, model="gemini-2.5-flash"):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    roles_spec = "\n".join(f"- {r['name']}: {r['description']}" for r in target_roles)
    skills_list = ", ".join(candidate_profile.get("skills", []))

    kept = []
    for row in rows:
        desc = (row.get("description") or "").strip()
        if not desc:
            continue
        prompt = (
            "You are a factual job-description classifier. Classify the job STRICTLY based on the "
            "actual responsibilities and requirements in the Job Description below (do NOT rely on "
            "job title keywords alone).\n\n"
            f"Target Roles:\n{roles_spec}\n- Out of Scope: Anything whose actual JD responsibilities do not match the target roles.\n\n"
            f"Candidate Skills Vocabulary:\n{skills_list}\n\n"
            f"Job Title (context only): {row.get('job_title', '')}\n"
            f"Job Description:\n{desc}\n\n"
            "Return ONLY valid JSON with keys:\n"
            '  "role": one of [' + ", ".join(f'"{r["name"]}"' for r in target_roles) + ', "Out of Scope"],\n'
            '  "matched_skills": list of skills from the Candidate Skills Vocabulary explicitly required or used in the JD,\n'
            '  "match_score": integer 0-100 reflecting overall fit between JD and candidate skills,\n'
            '  "reason": short 1-sentence factual justification from the JD.'
        )
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
        }
        r = requests.post(url, json=payload, timeout=30)
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
        role = parsed.get("role", "Out of Scope")
        valid_roles = {rt["name"] for rt in target_roles}
        if role not in valid_roles:
            continue
        out = dict(row)
        out["job_title_analysed"] = role
        out["match_score"] = max(0, min(100, int(parsed.get("match_score") or 0)))
        out["matched_skills"] = "; ".join(sorted(set(parsed.get("matched_skills") or [])))
        out["classification_reason"] = parsed.get("reason", "")
        kept.append(out)
    return kept


def main():
    parser = argparse.ArgumentParser(description="Description-first job classifier")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to settings.json")
    parser.add_argument("--mode", choices=["auto", "gemini", "tfidf"], default="auto")
    args = parser.parse_args()

    cfg = load_config(args.config)
    paths = cfg["paths"]
    clf_cfg = cfg["classifier"]
    target_roles = cfg["target_roles"]
    candidate_profile = cfg["candidate_profile"]

    with open(paths["raw_csv"], encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    print(f"Loaded {len(rows)} raw rows from {paths['raw_csv']}")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    use_gemini = args.mode == "gemini" or (args.mode == "auto" and bool(api_key))

    if use_gemini:
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY environment variable is required for --mode gemini")
        print(f"Classifying by JD content using Gemini ({clf_cfg.get('gemini_model', 'gemini-2.5-flash')})...")
        kept = classify_with_gemini(
            rows,
            target_roles,
            candidate_profile,
            api_key=api_key,
            model=clf_cfg.get("gemini_model", "gemini-2.5-flash"),
        )
    else:
        print("Classifying by JD content using local TF-IDF semantic similarity (no hardcoded keywords)...")
        kept = classify_with_tfidf(
            rows,
            target_roles,
            candidate_profile,
            min_score=clf_cfg.get("min_semantic_score", 0.16),
        )

    by_cat = {}
    for r in kept:
        by_cat[r["job_title_analysed"]] = by_cat.get(r["job_title_analysed"], 0) + 1
    print(f"Kept {len(kept)} in-scope rows, dropped {len(rows) - len(kept)} rows")
    print("By category:", by_cat)

    fieldnames = [
        "company",
        "job_title",
        "job_title_analysed",
        "location",
        "posted_date",
        "match_score",
        "matched_skills",
        "source",
        "description",
        "apply_link",
        "classification_reason",
    ]
    os.makedirs(os.path.dirname(paths["final_csv"]), exist_ok=True)
    with open(paths["final_csv"], "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in kept:
            w.writerow({k: r.get(k, "") for k in fieldnames})
    print(f"Wrote {paths['final_csv']} with {len(kept)} classified rows")


if __name__ == "__main__":
    main()
