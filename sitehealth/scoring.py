"""Scoring and prioritisation (directional, not absolute truth)."""
from .checks import CATEGORIES

PENALTY = {"critical": 20, "warning": 8, "info": 2, "pass": 0}
SEV_RANK = {"critical": 0, "warning": 1, "info": 2, "pass": 3}
WEIGHTS = {"Technical SEO": 0.22, "On-Page SEO": 0.16, "Content": 0.14, "Links & Structure": 0.10,
           "Performance": 0.18, "Security": 0.10, "AI & Social": 0.10}
EFFORT_COST = {"low": 1, "medium": 2, "high": 4}


def band(score: int) -> str:
    return "Excellent" if score >= 90 else "Good" if score >= 75 else "Needs work" if score >= 50 else "Poor"


def score_and_rank(findings: list, pages_crawled: int) -> dict:
    n = max(pages_crawled, 1)
    penalties = {c: 0.0 for c in CATEGORIES}
    present = set()
    for f in findings:
        present.add(f["category"])
        pen = PENALTY[f["severity"]]
        if f["affected"] and pen:
            pen *= 0.4 + 0.6 * min(1.0, f["affected"] / n)
        penalties[f["category"]] += pen
        f["priority"] = round(
            (4 - SEV_RANK[f["severity"]]) * (1 + min(1.0, f["affected"] / n)) / EFFORT_COST[f["effort"]], 2) \
            if f["severity"] != "pass" else 0
        if f["severity"] in ("critical", "warning"):
            f["action_class"] = "Quick win" if f["effort"] == "low" else "Strategic"
        else:
            f["action_class"] = "Maintenance" if f["severity"] == "info" else "Pass"

    categories = {c: max(0, round(100 - penalties[c])) for c in CATEGORIES if c in present}
    total_w = sum(WEIGHTS[c] for c in categories) or 1
    overall = round(sum(categories[c] * WEIGHTS[c] for c in categories) / total_w)
    confidence = "Low" if pages_crawled < 5 else "Medium" if pages_crawled < 15 else "High"

    findings.sort(key=lambda f: (SEV_RANK[f["severity"]], -f["priority"]))
    return {"overall": overall, "band": band(overall), "categories": categories,
            "confidence": confidence, "findings": findings}
