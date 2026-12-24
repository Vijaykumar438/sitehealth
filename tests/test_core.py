import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sitehealth import safe_http  # noqa: E402
from sitehealth.checks import run_checks  # noqa: E402
from sitehealth.crawler import analyze_page  # noqa: E402
from sitehealth.scoring import score_and_rank  # noqa: E402


@pytest.mark.parametrize("raw", [
    "http://127.0.0.1", "localhost", "http://192.168.1.10/admin", "http://169.254.169.254/latest/meta-data",
    "ftp://example.com", "https://user:pw@example.com", "http://example.com:8080", "http://[::1]/", "",
    "http://0x7f000001", "http://10.0.0.1"])
def test_rejects_unsafe_urls(raw):
    with pytest.raises(safe_http.UnsafeURL):
        safe_http.normalize_url(raw)


def test_accepts_public_url(monkeypatch):
    monkeypatch.setattr(safe_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))])
    assert safe_http.normalize_url("Example.com") == "https://example.com/"


def test_rejects_host_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(safe_http.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("10.1.2.3", 0))])
    with pytest.raises(safe_http.UnsafeURL):
        safe_http.normalize_url("https://internal.example.com")


def _fetched(html, url="https://example.com/"):
    return {"url": url, "final_url": url, "status": 200, "ttfb_ms": 120, "size": len(html),
            "redirect_chain": [], "error": None, "content_type": "text/html", "text": html,
            "headers": {"content-encoding": "gzip"}}


def test_analyze_page_extracts_seo_fields():
    html = ("<html lang='en'><head><title>Hi</title><meta name='viewport' content='x'>"
            "<script type='application/ld+json'>[{\"@type\":[\"Organization\"]}]</script></head>"
            "<body><h1>A</h1><h1>B</h1><img src='a.png'><a href='/x'>x</a></body></html>")
    p = analyze_page(_fetched(html))
    assert p["title"] == "Hi" and p["h1_count"] == 2 and p["images_missing_alt"] == 1
    assert p["lang"] == "en" and p["viewport"] and "Organization" in p["schema_types"]


def test_checks_and_scoring_end_to_end(monkeypatch):
    monkeypatch.setattr("sitehealth.checks.safe_http.fetch",
                        lambda *a, **k: {"status": 404, "text": "", "content_type": "text/html", "error": None,
                                         "final_url": a[0], "headers": {}})
    page = analyze_page(_fetched("<html><head></head><body><p>short</p></body></html>"))
    page.pop("_links", None)
    crawl = {"origin": "https://example.com", "pages": [page], "home": _fetched("<html></html>"),
             "home_text": "", "robots": {"status": 404, "text": None},
             "sitemap": {"url": "https://example.com/sitemap.xml", "status": 404, "url_count": 0}}
    findings, metrics = run_checks(crawl)
    ids = {f["id"] for f in findings}
    assert {"no-title", "no-meta-desc", "no-h1", "no-sitemap", "no-robots", "no-schema", "no-llms"} <= ids
    scored = score_and_rank(findings, metrics["pages_crawled"])
    assert 0 <= scored["overall"] < 90
    assert scored["findings"][0]["severity"] == "critical"


# ---------- deep checks (WEbanalytics-backed) ----------
from sitehealth import crawler, deep_checks  # noqa: E402

LOREM = " ".join(f"word{i % 37} sentence{i % 11} topic{i % 5}" for i in range(120))


def _page(url, body, depth=1, head=""):
    html = f"<html lang='en'><head><title>T</title>{head}</head><body><p>{body}</p></body></html>"
    return crawler.analyze_page(_fetched(html, url), depth=depth)


def test_duplicate_and_near_duplicate_detection():
    a = _page("https://e.com/a", LOREM)
    b = _page("https://e.com/b", LOREM)
    c = _page("https://e.com/c", LOREM + " one extra closing sentence here")
    d = _page("https://e.com/d", " ".join(f"alpha{i} beta{i * 3} gamma{i * 7}" for i in range(150)))
    ids = {f["id"] for f in deep_checks.check_duplicates([a, b, c, d])}
    assert "dup-content" in ids
    assert "dup-content" not in {f["id"] for f in deep_checks.check_duplicates([a, d])}


def test_link_graph_orphans_and_generic_anchors():
    home = _page("https://e.com/", "x " * 60, depth=0)
    linked = _page("https://e.com/linked", "x " * 60)
    orphan = _page("https://e.com/orphan", "x " * 60)
    home["_links"] = [{"href": "https://e.com/linked", "text": "read more", "nofollow": True},
                      {"href": "https://other.org/x", "text": "ext", "nofollow": False}]
    linked["_links"], orphan["_links"] = [], []
    pages = {p["url"]: p for p in (home, linked, orphan)}
    crawler._build_link_graph(pages, "e.com")
    assert linked["incoming"] == 1 and orphan["incoming"] == 0
    assert home["_external"] == ["https://other.org/x"]
    crawl = {"home": home, "pages": [home, linked, orphan], "sitemap_urls": ["https://e.com/orphan"], "truncated": False}
    findings, _ = deep_checks.check_links(crawl, [home, linked, orphan])
    ids = {f["id"] for f in findings}
    assert "orphan-pages" in ids and "nofollow-internal" in ids


def test_hreflang_and_trust_pages():
    head = ("<link rel='alternate' hreflang='eng' href='http://e.com/en'>"
            "<link rel='alternate' hreflang='fr-UK' href='https://e.com/fr'>")
    p = _page("https://e.com/", "x " * 60, depth=0, head=head)
    assert any(f["id"] == "hreflang" and f["severity"] == "warning" for f in deep_checks.check_hreflang([p]))
    p["_internal"] = [{"href": "https://e.com/contact", "text": "Contact", "nofollow": False},
                      {"href": "https://e.com/privacy-policy", "text": "Privacy", "nofollow": False}]
    findings, present = deep_checks.check_trust_pages([p])
    assert present["contact"] and present["privacy"] and not present["about"]
    assert findings[0]["severity"] == "info"


def test_schema_validation_catches_placeholders_but_not_false_positives():
    bad = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",'
           '"name":"[Business Name]"}</script>')
    good = ('<script type="application/ld+json">{"@context":"https://schema.org/","@type":["Organization"],'
            '"description":"We replace worn tires"}</script>')
    assert any("placeholder" in e for e in _page("https://e.com/1", "x " * 60, head=bad)["schema_errors"])
    assert _page("https://e.com/2", "x " * 60, head=good)["schema_errors"] == []


def test_entities_sameas():
    head = ('<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",'
            '"name":"Acme","sameAs":["https://www.linkedin.com/company/acme","https://box.com/acme"]}</script>')
    p = _page("https://e.com/", "x " * 60, depth=0, head=head)
    f = deep_checks.check_entities(p)[0]
    assert f["id"] == "sameas-gaps" and "Wikidata" in f["evidence"] and "LinkedIn" not in f["evidence"].split("Not linked")[1]


def test_llm_config_comes_only_from_env(monkeypatch):
    from sitehealth import ai
    for k in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert ai.llm_config() is None
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_BASE_URL", "https://llm.example/v1/")
    assert ai.llm_config() is None  # model missing -> disabled, no hidden default
    monkeypatch.setenv("LLM_MODEL", "m")
    assert ai.llm_config() == ("k", "https://llm.example/v1", "m")
