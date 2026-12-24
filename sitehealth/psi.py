"""Google PageSpeed Insights (Lighthouse lab + CrUX field data)."""
import requests

PSI_API = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

CWV = {
    "LCP": {"good": 2500, "poor": 4000, "unit": "ms", "label": "Largest Contentful Paint"},
    "INP": {"good": 200, "poor": 500, "unit": "ms", "label": "Interaction to Next Paint"},
    "CLS": {"good": 0.1, "poor": 0.25, "unit": "", "label": "Cumulative Layout Shift"},
    "FCP": {"good": 1800, "poor": 3000, "unit": "ms", "label": "First Contentful Paint"},
    "TTFB": {"good": 800, "poor": 1800, "unit": "ms", "label": "Time to First Byte"},
}
FIELD_MAP = {
    "LARGEST_CONTENTFUL_PAINT_MS": "LCP",
    "INTERACTION_TO_NEXT_PAINT": "INP",
    "CUMULATIVE_LAYOUT_SHIFT_SCORE": "CLS",
    "FIRST_CONTENTFUL_PAINT_MS": "FCP",
    "EXPERIMENTAL_TIME_TO_FIRST_BYTE": "TTFB",
}
LAB_MAP = {
    "largest-contentful-paint": "LCP",
    "interaction-to-next-paint": "INP",
    "cumulative-layout-shift": "CLS",
    "first-contentful-paint": "FCP",
    "server-response-time": "TTFB",
}
FIELD_RATING = {"FAST": "good", "AVERAGE": "needs-improvement", "SLOW": "poor"}


def _rate(label: str, value: float) -> str:
    t = CWV[label]
    return "good" if value <= t["good"] else "needs-improvement" if value <= t["poor"] else "poor"


def run_psi(url: str, api_key: str = None, strategy: str = "mobile") -> dict:
    out = {"strategy": strategy, "performance_score": None, "metrics": {}, "opportunities": [],
           "source": None, "error": None}
    params = {"url": url, "strategy": strategy, "category": "performance"}
    if api_key:
        params["key"] = api_key
    try:
        resp = requests.get(PSI_API, params=params, timeout=75)
        if resp.status_code == 429:
            out["error"] = "PageSpeed API rate limit reached. Set PSI_API_KEY for reliable results."
            return out
        if resp.status_code != 200:
            out["error"] = f"PageSpeed API returned HTTP {resp.status_code}."
            return out
        data = resp.json()
    except (requests.RequestException, ValueError):
        out["error"] = "PageSpeed data could not be retrieved."
        return out

    lh = data.get("lighthouseResult", {})
    score = lh.get("categories", {}).get("performance", {}).get("score")
    out["performance_score"] = round(score * 100) if score is not None else None

    field = data.get("loadingExperience", {}).get("metrics", {})
    for api_name, label in FIELD_MAP.items():
        m = field.get(api_name)
        if m and m.get("percentile") is not None:
            value = m["percentile"] / 100 if label == "CLS" else m["percentile"]
            out["metrics"][label] = {"value": value, "unit": CWV[label]["unit"], "label": CWV[label]["label"],
                                     "rating": FIELD_RATING.get(m.get("category"), _rate(label, value))}
    if out["metrics"]:
        out["source"] = "field (real Chrome users)"
    else:
        audits = lh.get("audits", {})
        for audit_id, label in LAB_MAP.items():
            v = audits.get(audit_id, {}).get("numericValue")
            if v is not None:
                v = round(v, 3) if label == "CLS" else round(v)
                out["metrics"][label] = {"value": v, "unit": CWV[label]["unit"], "label": CWV[label]["label"],
                                         "rating": _rate(label, v)}
        out["source"] = "lab (simulated mobile load)"

    for audit in lh.get("audits", {}).values():
        details = audit.get("details", {})
        savings = details.get("overallSavingsMs") if details.get("type") == "opportunity" else None
        if savings and savings > 150:
            out["opportunities"].append({"title": audit.get("title", ""), "savings_ms": round(savings)})
    out["opportunities"].sort(key=lambda o: o["savings_ms"], reverse=True)
    out["opportunities"] = out["opportunities"][:6]
    return out
