"""Turn crawl evidence into findings (Finding / Evidence / Impact / Fix / Confidence).

Follows WEbanalytics/resources/references/llm-audit-rubric.md.
"""
import secrets
from collections import defaultdict
from urllib.parse import urlparse

from . import deep_checks, safe_http
from .findings import AI, CATEGORIES, CONTENT, LINKS, ONPAGE, PERF, SEC, TECH, F, P  # noqa: F401
from .findings import examples as _examples
from .vendor import llms_txt_checker as llms
from .vendor import readability as rd
from .vendor import robots_checker as rbt
from .vendor.security_headers import SECURITY_HEADERS


def _dupes(pages, key):
    groups = defaultdict(list)
    for p in pages:
        v = (p.get(key) or "").strip().lower()
        if v:
            groups[v].append(p["url"])
    return {k: v for k, v in groups.items() if len(v) > 1}


def run_checks(crawl: dict, psi: dict = None):
    findings, metrics = [], {}
    all_pages = crawl["pages"]
    html = [p for p in all_pages if p["is_html"] and p["status"] == 200]
    home = crawl["home"]
    home_page = all_pages[0]
    origin = crawl["origin"]
    n = max(len(html), 1)

    # ---------- Technical ----------
    if origin.startswith("https://"):
        findings.append(P("https", TECH, "Site is served over HTTPS", origin))
        http_probe = safe_http.fetch("http://" + urlparse(origin).netloc + "/", timeout=8, want_body=False)
        if http_probe["status"] and not http_probe["final_url"].startswith("https://"):
            findings.append(F("http-no-redirect", TECH, "warning", "HTTP version does not redirect to HTTPS",
                              f"http://{urlparse(origin).netloc}/ answered {http_probe['status']} without redirecting.",
                              "Visitors and crawlers can reach an insecure duplicate of every page.",
                              "Add a site-wide 301 redirect from http:// to https://."))
    else:
        findings.append(F("no-https", TECH, "critical", "Site is not served over HTTPS", origin,
                          "Browsers flag the site as 'Not secure'; HTTPS is a ranking signal and trust requirement.",
                          "Install a TLS certificate and 301-redirect all HTTP traffic to HTTPS.", effort="medium"))

    robots = crawl["robots"]
    if not robots["text"]:
        findings.append(F("no-robots", TECH, "warning", "robots.txt not found",
                          f"{origin}/robots.txt returned HTTP {robots['status']}.",
                          "Crawlers get no guidance on what to skip or where the sitemap is.",
                          "Publish /robots.txt that references your sitemap."))
    else:
        parsed = {"user_agents": {}, "sitemaps": [], "crawl_delays": {}, "ai_crawler_status": {}, "issues": []}
        rbt._parse_robots(robots["text"], parsed)
        wildcard = parsed["user_agents"].get("*", {"disallow": []})
        if "/" in wildcard["disallow"]:
            findings.append(F("robots-blocks-all", TECH, "critical", "robots.txt blocks all crawlers",
                              "User-agent: * has 'Disallow: /'.",
                              "Search engines cannot crawl the site, so pages will not be indexed.",
                              "Remove 'Disallow: /' for production sites (keep it only on staging)."))
        else:
            findings.append(P("robots-ok", TECH, "robots.txt is present and allows crawling"))
        blocked_ai = [k for k, v in parsed["ai_crawler_status"].items() if "blocked" in v]
        if blocked_ai:
            findings.append(F("ai-bots-blocked", AI, "info", "AI crawlers are blocked in robots.txt",
                              "Blocked: " + ", ".join(blocked_ai),
                              "Content may not be cited by AI assistants. Fine if intentional.",
                              "Allow the bots you want citations from (e.g. GPTBot, ClaudeBot, PerplexityBot).",
                              confidence="Confirmed", effort="low"))
        else:
            findings.append(P("ai-bots-ok", AI, "AI crawlers are not blocked"))

    sm = crawl["sitemap"]
    if sm["status"] == 200 and sm["url_count"]:
        findings.append(P("sitemap-ok", TECH, "XML sitemap found", f"{sm['url']} lists {sm['url_count']}+ URLs."))
    else:
        findings.append(F("no-sitemap", TECH, "warning", "XML sitemap not found",
                          f"{sm['url']} returned HTTP {sm['status']}.",
                          "Slower discovery of new and deep pages.",
                          "Generate /sitemap.xml and reference it in robots.txt and Search Console."))

    probe = safe_http.fetch(f"{origin}/sitehealth-probe-{secrets.token_hex(4)}", timeout=8, want_body=False)
    if probe["status"] == 200:
        findings.append(F("soft-404", TECH, "warning", "Missing pages return 200 instead of 404",
                          "A random non-existent URL answered HTTP 200.",
                          "Search engines may index junk URLs (soft 404s) and waste crawl budget.",
                          "Return a real 404 status for unknown URLs.", effort="medium"))
    elif probe["status"] == 404:
        findings.append(P("404-ok", TECH, "Missing pages correctly return 404"))

    broken = [p for p in all_pages if (p["status"] or 0) >= 400 or p["error"]]
    if broken:
        has_5xx = any((p["status"] or 0) >= 500 for p in broken)
        ev = [f"{p['url']} -> {p['status'] or p['error']}" + (f" (linked from {p['found_on']})" if p["found_on"] else "")
              for p in broken]
        findings.append(F("broken-pages", TECH, "critical" if has_5xx or len(broken) / n > 0.2 else "warning",
                          f"{len(broken)} internal page(s) return errors", _examples(ev),
                          "Broken pages waste crawl budget and frustrate visitors.",
                          "Fix or redirect the URLs, or update the links pointing to them.",
                          urls=[p["url"] for p in broken]))
    else:
        findings.append(P("no-broken", TECH, "No broken internal pages in the crawl"))

    noindex = [p["url"] for p in html if p["noindex"]]
    if noindex:
        sev = "critical" if home_page.get("noindex") else "warning"
        findings.append(F("noindex", TECH, sev, f"{len(noindex)} page(s) are set to noindex",
                          _examples(noindex), "Noindexed pages are removed from search results.",
                          "Remove noindex from pages that should rank.", urls=noindex,
                          confidence="Confirmed" if home_page.get("noindex") else "Likely"))

    no_canon = [p["url"] for p in html if not p["canonical"]]
    if no_canon:
        findings.append(F("no-canonical", TECH, "info", f"{len(no_canon)} page(s) have no canonical tag",
                          _examples(no_canon), "Duplicate URL variants can compete with each other.",
                          'Add <link rel="canonical" href="..."> to every indexable page.', urls=no_canon))

    chains = [p["url"] for p in all_pages if p["redirect_hops"] > 1]
    if chains:
        findings.append(F("redirect-chains", TECH, "info", f"{len(chains)} URL(s) use redirect chains",
                          _examples(chains), "Each extra hop slows the page and dilutes link signals.",
                          "Redirect straight to the final URL.", urls=chains))

    mixed = [p["url"] for p in html if p.get("mixed_content")]
    if mixed:
        findings.append(F("mixed-content", SEC, "warning", f"{len(mixed)} HTTPS page(s) reference http:// resources",
                          _examples(mixed), "Browsers may block these resources and show security warnings.",
                          "Change http:// resource URLs to https://.", urls=mixed))

    no_viewport = [p["url"] for p in html if not p["viewport"]]
    if no_viewport:
        findings.append(F("no-viewport", TECH, "warning", f"{len(no_viewport)} page(s) lack a viewport meta tag",
                          _examples(no_viewport), "Pages render poorly on mobile; Google uses mobile-first indexing.",
                          'Add <meta name="viewport" content="width=device-width, initial-scale=1">.',
                          urls=no_viewport))
    no_lang = [p["url"] for p in html if not p["lang"]]
    if no_lang:
        findings.append(F("no-lang", TECH, "info", f"{len(no_lang)} page(s) have no lang attribute",
                          _examples(no_lang), "Weakens language targeting and accessibility.",
                          'Set <html lang="en"> (or your language).', urls=no_lang))

    # ---------- On-page ----------
    def title_issue(p):
        t = p.get("title")
        return (not t) or len(t) < 30 or len(t) > 60

    missing_title = [p["url"] for p in html if not p.get("title")]
    if missing_title:
        findings.append(F("no-title", ONPAGE, "critical", f"{len(missing_title)} page(s) have no title tag",
                          _examples(missing_title), "The title is the main ranking and click-through element.",
                          "Write a unique 30-60 character title for each page.", urls=missing_title))
    bad_len = [p for p in html if p.get("title") and title_issue(p)]
    if bad_len:
        ev = [f"{p['url']} ({len(p['title'])} chars)" for p in bad_len]
        findings.append(F("title-length", ONPAGE, "warning", f"{len(bad_len)} title(s) are too short or too long",
                          _examples(ev), "Long titles are truncated in results; short ones waste keyword space.",
                          "Aim for 30-60 characters.", urls=[p["url"] for p in bad_len]))
    if not missing_title and not bad_len and html:
        findings.append(P("titles-ok", ONPAGE, "Title tags are present and well-sized"))
    dup_t = _dupes(html, "title")
    if dup_t:
        urls = [u for g in dup_t.values() for u in g]
        findings.append(F("dup-titles", ONPAGE, "warning", f"{len(dup_t)} title(s) are used on multiple pages",
                          _examples([f"'{k[:50]}' x{len(v)}" for k, v in dup_t.items()]),
                          "Duplicate titles make pages indistinguishable to search engines.",
                          "Give every page a unique, descriptive title.", urls=urls))

    missing_md = [p["url"] for p in html if not p.get("meta_description")]
    if missing_md:
        findings.append(F("no-meta-desc", ONPAGE, "warning", f"{len(missing_md)} page(s) have no meta description",
                          _examples(missing_md), "Google will auto-generate snippets, usually with lower CTR.",
                          "Write a 70-160 character description per page.", urls=missing_md))
    bad_md = [p for p in html if p.get("meta_description") and not 70 <= len(p["meta_description"]) <= 160]
    if bad_md:
        ev = [f"{p['url']} ({len(p['meta_description'])} chars)" for p in bad_md]
        findings.append(F("meta-desc-length", ONPAGE, "info", f"{len(bad_md)} meta description(s) have a non-ideal length",
                          _examples(ev), "Over-long descriptions are cut off in results.",
                          "Keep descriptions between 70 and 160 characters.", urls=[p["url"] for p in bad_md]))
    dup_md = _dupes(html, "meta_description")
    if dup_md:
        findings.append(F("dup-meta-desc", ONPAGE, "info", f"{len(dup_md)} meta description(s) are duplicated",
                          _examples([f"'{k[:40]}...' x{len(v)}" for k, v in dup_md.items()]),
                          "Identical snippets reduce click-through.", "Write unique descriptions.",
                          urls=[u for g in dup_md.values() for u in g]))

    no_h1 = [p["url"] for p in html if p["h1_count"] == 0]
    multi_h1 = [p["url"] for p in html if p["h1_count"] > 1]
    if no_h1:
        findings.append(F("no-h1", ONPAGE, "warning", f"{len(no_h1)} page(s) have no H1", _examples(no_h1),
                          "The H1 tells users and crawlers what the page is about.",
                          "Add exactly one descriptive H1 per page.", urls=no_h1))
    if multi_h1:
        findings.append(F("multi-h1", ONPAGE, "info", f"{len(multi_h1)} page(s) have multiple H1s",
                          _examples(multi_h1), "Muddies the main topic signal.",
                          "Keep one H1; use H2/H3 for sub-sections.", urls=multi_h1))

    no_alt = [p for p in html if p["images_missing_alt"]]
    if no_alt:
        total = sum(p["images_missing_alt"] for p in no_alt)
        findings.append(F("img-alt", ONPAGE, "warning", f"{total} image(s) are missing alt text on {len(no_alt)} page(s)",
                          _examples([f"{p['url']} ({p['images_missing_alt']}/{p['images_total']})" for p in no_alt]),
                          "Hurts accessibility and image search visibility.",
                          'Add descriptive alt="" text (empty alt for decorative images).',
                          urls=[p["url"] for p in no_alt]))

    # ---------- Content ----------
    thin = [p for p in html if p["word_count"] < 300]
    if thin:
        findings.append(F("thin-content", CONTENT, "warning" if len(thin) / n > 0.3 else "info",
                          f"{len(thin)} page(s) have under 300 words",
                          _examples([f"{p['url']} ({p['word_count']} words)" for p in thin]),
                          "Thin pages rarely rank or satisfy search intent.",
                          "Expand with useful, original content or consolidate/noindex low-value pages.",
                          confidence="Likely", effort="high", urls=[p["url"] for p in thin]))
    elif html:
        findings.append(P("content-depth", CONTENT, "Pages have substantial content"))

    text = crawl.get("home_text") or ""
    if len(text.split()) >= 50:
        r = rd.analyze_readability(text)
        metrics["readability"] = {"flesch": r["flesch_reading_ease"], "grade": r["flesch_kincaid_grade"],
                                  "level": r["reading_level"], "avg_sentence": r["avg_sentence_length"]}
        if r["flesch_reading_ease"] < 40 or r["avg_sentence_length"] > 25:
            findings.append(F("readability", CONTENT, "info", "Homepage copy is hard to read",
                              f"Flesch score {r['flesch_reading_ease']} ({r['reading_level']}); "
                              f"average sentence {r['avg_sentence_length']} words.",
                              "Dense copy lowers engagement and AI-answer extractability.",
                              "Use shorter sentences (15-20 words) and simpler wording.",
                              confidence="Likely", effort="medium", urls=[home_page["url"]]))

    # ---------- Performance ----------
    ttfbs = [p["ttfb_ms"] for p in html if p["ttfb_ms"] is not None]
    if ttfbs:
        avg = round(sum(ttfbs) / len(ttfbs))
        metrics["avg_ttfb_ms"] = avg
        if avg > 800:
            slow = sorted(html, key=lambda p: p["ttfb_ms"] or 0, reverse=True)[:3]
            findings.append(F("slow-server", PERF, "critical" if avg > 1800 else "warning",
                              "Slow server response times",
                              f"Average response {avg} ms across {len(ttfbs)} pages; slowest: "
                              + _examples([f"{p['url']} ({p['ttfb_ms']} ms)" for p in slow]),
                              "Slow servers delay every metric, including LCP.",
                              "Add caching/CDN, optimize backend queries, upgrade hosting.",
                              confidence="Likely", effort="medium", urls=[p["url"] for p in slow]))
        else:
            findings.append(P("server-fast", PERF, "Server responds quickly", f"Average {avg} ms"))

    enc = home["headers"].get("content-encoding", "")
    if home["size"] > 10_000 and not enc:
        findings.append(F("no-compression", PERF, "warning", "Homepage is not compressed",
                          f"{home['size'] // 1024} KB HTML sent without gzip/brotli.",
                          "Larger transfers slow first paint, especially on mobile.",
                          "Enable gzip or brotli compression on the server/CDN.", urls=[home_page["url"]]))
    elif enc:
        findings.append(P("compression-ok", PERF, "Compression enabled", enc))

    if psi and not psi.get("error"):
        metrics["psi"] = psi
        score = psi["performance_score"]
        if score is not None:
            sev = "warning" if score < 50 else "info" if score < 90 else "pass"
            findings.append(F("psi-score", PERF, sev, f"PageSpeed performance score: {score}/100",
                              f"Google Lighthouse (mobile), data source: {psi['source']}.",
                              "Slow pages lose visitors and rankings.", "See the opportunities below.",
                              effort="medium", affected=0 if sev == "pass" else None, urls=[home_page["url"]]))
        weak = [f"{m['label']} {m['value']}{m['unit']} ({m['rating']})"
                for m in psi["metrics"].values() if m["rating"] != "good"]
        if weak:
            findings.append(F("cwv", PERF, "warning", "Core Web Vitals need improvement", "; ".join(weak),
                              "Core Web Vitals are a Google page-experience signal.",
                              "Optimize images, defer render-blocking JS/CSS, reserve space for dynamic content.",
                              effort="medium", urls=[home_page["url"]]))
        if psi["opportunities"]:
            findings.append(F("speed-opps", PERF, "info", "Speed opportunities identified by Lighthouse",
                              _examples([f"{o['title']} (~{o['savings_ms']} ms)" for o in psi["opportunities"]], 6),
                              "Each item is an estimated load-time saving.", "Work through the list top-down.",
                              confidence="Likely", effort="medium", urls=[home_page["url"]]))
    elif psi:
        metrics["psi_error"] = psi.get("error")

    # ---------- Security ----------
    if origin.startswith("https://"):
        present = [k for k in SECURITY_HEADERS if k in home["headers"]]
        missing = [SECURITY_HEADERS[k]["label"] for k in SECURITY_HEADERS if k not in present]
        if missing:
            key_missing = {"strict-transport-security", "content-security-policy"} - set(present)
            findings.append(F("sec-headers", SEC, "warning" if key_missing else "info",
                              f"{len(missing)} security header(s) missing", "Missing: " + ", ".join(missing),
                              "Weaker protection against XSS, clickjacking and downgrade attacks; trust signal.",
                              "; ".join(SECURITY_HEADERS[k]["recommendation"] for k in SECURITY_HEADERS
                                        if k not in present)[:600], urls=[home_page["url"]]))
        else:
            findings.append(P("sec-headers-ok", SEC, "All key security headers present"))

    # ---------- AI & Social ----------
    llm_res = safe_http.fetch(origin + "/llms.txt", timeout=8)
    if llm_res["status"] == 200 and llm_res["text"] and "html" not in llm_res["content_type"]:
        r = {"parsed": {"title": None, "description": None, "sections": [], "links": []},
             "quality": {"score": 0, "issues": [], "suggestions": []}, "content": llm_res["text"]}
        llms._parse_llms_txt(llm_res["text"], r)
        llms._score_quality(r)
        findings.append(P("llms-ok", AI, "llms.txt found", f"Quality score {r['quality']['score']}/100"))
    else:
        findings.append(F("no-llms", AI, "info", "No llms.txt file",
                          f"{origin}/llms.txt returned HTTP {llm_res['status']}.",
                          "An emerging convention that helps AI assistants understand your site.",
                          "Add /llms.txt with a title, summary and links to key pages.", confidence="Confirmed"))

    og = home_page.get("og") or {}
    missing_og = [k for k in ("og:title", "og:description", "og:image") if not og.get(k)]
    if missing_og:
        findings.append(F("og-missing", AI, "warning", "Open Graph tags incomplete on homepage",
                          "Missing: " + ", ".join(missing_og), "Shared links look plain on social networks and chat apps.",
                          "Add og:title, og:description and a 1200x630 og:image.", urls=[home_page["url"]]))
    else:
        findings.append(P("og-ok", AI, "Open Graph tags present"))
    if not (home_page.get("twitter") or {}).get("twitter:card"):
        findings.append(F("tw-missing", AI, "info", "No Twitter/X card tag on homepage", "twitter:card not found.",
                          "Links shared on X lack rich previews.", 'Add <meta name="twitter:card" content="summary_large_image">.',
                          urls=[home_page["url"]]))

    if not home_page.get("schema_types"):
        findings.append(F("no-schema", AI, "warning", "No structured data (JSON-LD) on homepage",
                          "No application/ld+json blocks found.",
                          "Misses rich results and weakens entity understanding for search and AI engines.",
                          "Add Organization/WebSite JSON-LD, and Article/Product/FAQ where relevant.",
                          effort="medium", urls=[home_page["url"]]))
    else:
        findings.append(P("schema-ok", AI, "Structured data found", ", ".join(home_page["schema_types"][:6])))
    bad_schema = [p for p in html if p["schema_invalid"] or p["schema_deprecated"] or p.get("schema_errors")]
    if bad_schema:
        ev = [f"{p['url']}: {(p.get('schema_errors') or ['invalid or deprecated type'])[0]}" for p in bad_schema]
        findings.append(F("schema-invalid", AI, "warning", f"{len(bad_schema)} page(s) have schema problems",
                          _examples(ev), "Invalid JSON-LD is ignored; deprecated types no longer earn rich results; "
                          "placeholder text looks unprofessional.",
                          "Validate with Google's Rich Results Test, replace deprecated types and remove placeholders.",
                          urls=[p["url"] for p in bad_schema]))

    deep_findings, deep_metrics = deep_checks.run(crawl, html)
    findings.extend(deep_findings)
    metrics.update(deep_metrics)

    metrics["pages_crawled"] = len(all_pages)
    return findings, metrics
