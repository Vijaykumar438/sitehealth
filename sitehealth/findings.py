"""Finding model shared by all check modules (Finding / Evidence / Impact / Fix / Confidence)."""

TECH, ONPAGE, CONTENT, LINKS, PERF, SEC, AI = (
    "Technical SEO", "On-Page SEO", "Content", "Links & Structure", "Performance", "Security", "AI & Social")
CATEGORIES = [TECH, ONPAGE, CONTENT, LINKS, PERF, SEC, AI]


def F(id, category, severity, title, evidence, impact="", fix="", confidence="Confirmed",
      effort="low", urls=None, affected=None):
    urls = urls or []
    return {"id": id, "category": category, "severity": severity, "title": title,
            "evidence": evidence, "impact": impact, "fix": fix, "confidence": confidence,
            "effort": effort, "urls": urls[:50], "affected": affected if affected is not None else len(urls)}


def P(id, category, title, evidence=""):
    return F(id, category, "pass", title, evidence, affected=0)


def examples(items, n=3):
    return "; ".join(items[:n]) + (f" (+{len(items) - n} more)" if len(items) > n else "")
