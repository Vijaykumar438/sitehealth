"""Background audit pipeline: crawl -> checks -> score -> summary."""
import os
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import ai, store
from .checks import run_checks
from .crawler import crawl
from .findings import CONTENT, F
from .psi import run_psi
from .scoring import score_and_rank

_executor = ThreadPoolExecutor(max_workers=int(os.environ.get("MAX_CONCURRENT_AUDITS", "2")))
_psi_pool = ThreadPoolExecutor(max_workers=2)


def submit(audit_id: str, url: str, update=None):
    _executor.submit(_run, audit_id, url, update or store.update)


def run_inline(audit_id: str, url: str, update=None):
    """Run within the request on Vercel; detached threads may be frozen after returning."""
    _run(audit_id, url, update or store.update)


def _run(audit_id: str, url: str, update):
    started = time.time()
    try:
        update(audit_id, status="running", stage="Starting", progress=3)
        psi_future = _psi_pool.submit(run_psi, url, os.environ.get("PSI_API_KEY") or None)
        max_pages = int(os.environ.get("MAX_PAGES", "25"))

        def on_progress(done, total):
            update(audit_id, stage=f"Crawling pages ({done}/{total})", progress=10 + int(60 * done / total))

        update(audit_id, stage="Crawling pages", progress=10)
        crawled = crawl(url, max_pages=max_pages, progress=on_progress)

        update(audit_id, stage="Running checks and Lighthouse", progress=75)
        try:
            psi = psi_future.result(timeout=80)
        except Exception:
            psi = {"error": "PageSpeed data timed out."}
        findings, metrics = run_checks(crawled, psi)

        update(audit_id, stage="AI content review", progress=82)
        home = crawled["pages"][0]
        eeat = ai.eeat_review(urlparse(crawled["origin"]).hostname, crawled["home_text"], {
            "trust_pages_linked": metrics.get("trust_pages"), "schema_types": home.get("schema_types"),
            "has_organization_entity": bool(home.get("entities"))})
        if eeat and eeat["overall"] < 50:
            findings.append(F("eeat-weak", CONTENT, "info", "AI review: homepage shows weak E-E-A-T signals",
                              "; ".join(eeat["gaps"]) or f"Overall E-E-A-T estimate {eeat['overall']}/100.",
                              "Quality raters and AI engines favour content showing experience, expertise and trust.",
                              "Add author bios and credentials, first-hand examples or case studies, and cite sources.",
                              confidence="Hypothesis", effort="high", urls=[home["url"]]))

        update(audit_id, stage="Scoring and writing summary", progress=90)
        scored = score_and_rank(findings, metrics["pages_crawled"])
        host = urlparse(crawled["origin"]).hostname
        summary = ai.ai_summary(host, scored)

        pages = [{k: p.get(k) for k in ("url", "status", "title", "word_count", "ttfb_ms", "depth", "noindex",
                                        "incoming", "internal_link_count")}
                 for p in crawled["pages"]]
        result = {
            "site": crawled["origin"], "host": host, "overall": scored["overall"], "band": scored["band"],
            "categories": scored["categories"], "confidence": scored["confidence"],
            "findings": scored["findings"], "summary": summary, "eeat": eeat, "metrics": metrics, "pages": pages,
            "crawl": {"pages": len(pages), "truncated": crawled["truncated"],
                      "blocked_by_robots": crawled["blocked_by_robots"], "seconds": round(time.time() - started)},
        }
        update(audit_id, status="done", stage="Complete", progress=100, result=result,
                     score=result["overall"])
    except Exception as e:  # report a clean failure, never leave an audit hanging
        message = str(e) if isinstance(e, RuntimeError) else "The audit failed unexpectedly."
        update(audit_id, status="failed", stage="Failed", error=message[:300])
