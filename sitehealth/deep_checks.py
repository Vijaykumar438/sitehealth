"""Advanced checks built on WEbanalytics tools: duplicate content, link graph, hreflang,
entity/sameAs, social meta quality, trust pages, host canonicalisation, external links."""
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import safe_http
from .crawler import norm
from .findings import AI, CONTENT, LINKS, TECH, F, P, examples
from .vendor import duplicate_content as dup
from .vendor import entity_checker as ent
from .vendor import hreflang_checker as hl
from .vendor import social_meta as sm

NEAR_DUP_THRESHOLD = 0.85
GENERIC_ANCHORS = {"click here", "here", "read more", "learn more", "more", "this", "link", "click",
                   "details", "continue", "view more", "see more", "more info"}
TRUST_KEYWORDS = {"about": {"about", "company", "story", "team"}, "contact": {"contact", "support"},
                  "privacy": {"privacy"}, "terms": {"terms", "conditions", "tos"}}
EXTERNAL_SAMPLE = 25


def check_duplicates(html):
    cand = [p for p in html if p.get("_sig") and p["word_count"] >= 100]
    if len(cand) < 2:
        return []
    out = []
    groups = defaultdict(list)
    for p in cand:
        groups[p["_hash"]].append(p["url"])
    exact = [g for g in groups.values() if len(g) > 1]
    if exact:
        out.append(F("dup-content", CONTENT, "warning", f"{len(exact)} group(s) of pages have identical content",
                     examples([" = ".join(g[:3]) for g in exact]),
                     "Search engines pick one version arbitrarily and may drop the others.",
                     "Consolidate into one page and 301-redirect (or canonical) the duplicates.",
                     effort="medium", urls=[u for g in exact for u in g]))
    near = []
    for i in range(len(cand)):
        for j in range(i + 1, len(cand)):
            a, b = cand[i], cand[j]
            if a["_hash"] == b["_hash"]:
                continue
            sim = dup.jaccard_from_minhash(a["_sig"], b["_sig"])
            if sim >= NEAR_DUP_THRESHOLD:
                near.append((sim, a["url"], b["url"]))
    if near:
        near.sort(reverse=True)
        out.append(F("near-dup", CONTENT, "warning" if len(near) >= 3 else "info",
                     f"{len(near)} pair(s) of pages are near-duplicates",
                     examples([f"{a} ~ {b} ({s:.0%})" for s, a, b in near], 2),
                     "Near-identical pages compete with each other and dilute rankings.",
                     "Differentiate the content, or canonicalise / noindex one of each pair.",
                     confidence="Likely", effort="high", urls=sorted({u for _, a, b in near for u in (a, b)})))
    if not exact and not near:
        out.append(P("no-dup", CONTENT, "No duplicate content found among crawled pages"))
    return out


def check_links(crawl, html):
    out, metrics = [], {}
    if not html:
        return out, metrics
    home_key = norm(crawl["home"]["final_url"])
    inner = [p for p in html if norm(p["final_url"]) != home_key and norm(p["url"]) != home_key]
    counts = [p.get("internal_link_count", 0) for p in html]
    metrics["avg_internal_links"] = round(sum(counts) / len(counts), 1)
    healthy = True

    sm_urls = {norm(u) for u in crawl.get("sitemap_urls", [])}
    orphans = [p["url"] for p in inner
               if p.get("incoming", 1) == 0 and (norm(p["url"]) in sm_urls or norm(p["final_url"]) in sm_urls)]
    if orphans:
        healthy = False
        out.append(F("orphan-pages", LINKS, "warning", f"{len(orphans)} orphan page(s): in the sitemap but not linked",
                     examples(orphans), "Pages with no internal links get little crawl attention and no link equity.",
                     "Link to these pages from relevant hub pages, navigation or related-content blocks.",
                     confidence="Likely" if crawl.get("truncated") else "Confirmed", urls=orphans))

    dead_ends = [p["url"] for p in inner if p.get("internal_link_count", 0) < 3]
    if dead_ends:
        healthy = False
        out.append(F("few-links", LINKS, "info", f"{len(dead_ends)} page(s) have fewer than 3 internal links",
                     examples(dead_ends), "Dead-end pages don't pass users or authority onward.",
                     "Add contextual links to related pages and a clear next step.", urls=dead_ends))
    heavy = [p["url"] for p in html if p.get("internal_link_count", 0) > 100]
    if heavy:
        healthy = False
        out.append(F("too-many-links", LINKS, "info", f"{len(heavy)} page(s) have over 100 internal links",
                     examples(heavy), "Link equity is spread thin and the page is harder to use.",
                     "Trim mega-menus and footers; prioritise important destinations.", urls=heavy))

    nofollow = [(p["url"], i["href"]) for p in html for i in p.get("_internal", []) if i["nofollow"]]
    if nofollow:
        healthy = False
        pages = list(dict.fromkeys(u for u, _ in nofollow))
        out.append(F("nofollow-internal", LINKS, "info", f"{len(nofollow)} internal link(s) use rel=nofollow",
                     examples([f"{u} -> {t}" for u, t in nofollow]),
                     "nofollow on your own pages wastes link equity.",
                     "Remove rel=nofollow from internal links (keep it for untrusted/user-generated links).",
                     urls=pages))

    anchors = Counter()
    generic_pages = []
    for p in html:
        found = [i["text"].strip().lower() for i in p.get("_internal", [])
                 if i["text"].strip().lower() in GENERIC_ANCHORS]
        anchors.update(found)
        if found:
            generic_pages.append(p["url"])
    total_generic = sum(anchors.values())
    if total_generic >= 5:
        healthy = False
        out.append(F("generic-anchors", LINKS, "info", f"{total_generic} internal link(s) use generic anchor text",
                     ", ".join(f"'{a}' x{c}" for a, c in anchors.most_common(4)),
                     "Anchor text tells search engines what the target page is about.",
                     "Replace 'click here' / 'read more' with descriptive anchors.", effort="medium",
                     urls=generic_pages))

    deep = [p["url"] for p in html if p["depth"] >= 4]
    if deep:
        healthy = False
        out.append(F("deep-pages", LINKS, "info", f"{len(deep)} page(s) are 4+ clicks from the homepage",
                     examples(deep), "Deep pages are crawled less often and rank worse.",
                     "Flatten the structure or add links from higher-level pages.", urls=deep))
    if healthy:
        out.append(P("links-ok", LINKS, "Internal linking looks healthy",
                     f"Average {metrics['avg_internal_links']} internal links per page."))
    return out, metrics


def check_hreflang(html):
    pages = [p for p in html if p.get("hreflang")][:5]
    if not pages:
        return []
    issues = []
    for p in pages:
        tags = p["hreflang"]
        for r in (hl.check_self_reference(tags, p["final_url"]), hl.check_x_default(tags),
                  hl.check_protocol_consistency(tags)):
            if not r["passed"]:
                issues.append(f"{p['url']}: {r['finding']}")
        issues += [f"{p['url']}: {i['finding']}" for i in hl.check_lang_codes(tags)]
    if issues:
        return [F("hreflang", TECH, "warning", f"hreflang problems on {len({i.split(': ')[0] for i in issues})} page(s)",
                  examples(issues, 4), "Wrong hreflang shows users the wrong language version or is ignored entirely.",
                  "Add a self-reference and x-default, use valid ISO language/region codes, keep protocols consistent.",
                  effort="medium", urls=[p["url"] for p in pages])]
    return [P("hreflang-ok", TECH, "hreflang annotations look valid", f"{len(pages)} page(s) checked")]


def check_entities(home_page):
    ents = home_page.get("entities") or []
    if not ents:
        if home_page.get("schema_types"):
            return [F("no-entity", AI, "info", "No Organization/Person entity in structured data",
                      "JSON-LD found, but none of type Organization, Person or LocalBusiness.",
                      "AI and search engines can't tie your brand to a Knowledge Graph entity.",
                      "Add Organization JSON-LD with name, url, logo and sameAs.", urls=[home_page["url"]])]
        return []
    e = ents[0]
    same = e.get("sameAs") or []
    same = [same] if isinstance(same, str) else [s for s in same if isinstance(s, str)]
    domains = [urlparse(s).netloc.lower().replace("www.", "") for s in same]
    found = sorted({info["name"] for d in domains for k, info in ent.SAMEAS_PLATFORMS.items()
                    if d == k or d.endswith("." + k)})
    if not same:
        return [F("no-sameas", AI, "warning", f"{e['type']} schema has no sameAs links",
                  f"Entity '{e.get('name') or 'unnamed'}' declares no sameAs profiles.",
                  "sameAs links are how search and AI engines confirm who you are.",
                  "Add sameAs links to LinkedIn, X, Wikipedia/Wikidata, GitHub, YouTube, Crunchbase as applicable.",
                  urls=[home_page["url"]])]
    missing = [n for n in ("LinkedIn", "Wikidata") if n not in found]
    if missing:
        return [F("sameas-gaps", AI, "info", "Entity sameAs links could be stronger",
                  f"Linked: {', '.join(found) or 'other sites'}. Not linked: {', '.join(missing)}.",
                  "More authoritative profiles strengthen entity recognition.",
                  "Link the missing profiles in sameAs where you have them.", urls=[home_page["url"]])]
    return [P("sameas-ok", AI, "Entity is linked to authoritative profiles", ", ".join(found))]


def check_social(home_page):
    og, tw, issues = home_page.get("og") or {}, home_page.get("twitter") or {}, []
    for tag, rules in sm.OG_REQUIREMENTS.items():
        v = og.get(tag)
        if not v:
            continue
        if "max_length" in rules and len(v) > rules["max_length"]:
            issues.append(f"{tag} is {len(v)} chars (max {rules['max_length']})")
        if "min_length" in rules and len(v) < rules["min_length"]:
            issues.append(f"{tag} is only {len(v)} chars (min {rules['min_length']})")
        if tag in ("og:image", "og:url") and not v.startswith(("http://", "https://")):
            issues.append(f"{tag} should be an absolute URL")
    valid = sm.TWITTER_REQUIREMENTS["twitter:card"]["valid_values"]
    if tw.get("twitter:card") and tw["twitter:card"] not in valid:
        issues.append(f"twitter:card '{tw['twitter:card']}' is not one of {', '.join(valid)}")
    if issues:
        return [F("social-quality", AI, "info", "Social preview tags need tuning", examples(issues, 4),
                  "Titles/descriptions get truncated and bad image URLs break previews.",
                  "Keep og:title under 60 and og:description 50-200 chars; use absolute image URLs.",
                  urls=[home_page["url"]])]
    return []


def check_trust_pages(html):
    tokens = set()
    for p in html:
        tokens.update(re.split(r"[^a-z]+", urlparse(p["url"]).path.lower()))
        for i in p.get("_internal", []):
            tokens.update(re.split(r"[^a-z]+", urlparse(i["href"]).path.lower() + " " + i["text"].lower()))
    present = {name: bool(tokens & kws) for name, kws in TRUST_KEYWORDS.items()}
    missing = [n for n, ok in present.items() if not ok]
    if not missing:
        return [P("trust-pages", CONTENT, "About, contact, privacy and terms pages are linked")], present
    key_missing = {"contact", "privacy"} & set(missing)
    return [F("trust-pages", CONTENT, "warning" if key_missing else "info",
              f"Trust pages not found: {', '.join(missing)}",
              "No matching links or URLs in the crawled pages.",
              "Visible company, contact and policy pages are core E-E-A-T and trust signals.",
              "Publish and link (e.g. in the footer) an About, Contact, Privacy Policy and Terms page.",
              confidence="Likely", effort="medium")], present


def check_host_variant(crawl):
    root = urlparse(crawl["origin"])
    if root.port or not root.hostname:
        return []
    host = root.hostname
    alt = host[4:] if host.startswith("www.") else "www." + host
    res = safe_http.fetch(f"{root.scheme}://{alt}/", timeout=8, want_body=False)
    if res["error"] or not res["status"]:
        return []
    final_host = urlparse(res["final_url"]).hostname
    if res["status"] == 200 and final_host == alt:
        return [F("host-variants", TECH, "warning", "Both www and non-www versions serve content",
                  f"{alt} answers 200 without redirecting to {host}.",
                  "Two live copies of the site split links and can be indexed as duplicates.",
                  f"301-redirect {alt} to {host} (or vice versa) and set canonicals.")]
    if final_host == host:
        return [P("host-ok", TECH, "www / non-www versions redirect to one canonical host")]
    return []


def check_external_links(html):
    first = {}
    for p in html:
        for u in p.get("_external", []):
            first.setdefault(u, p["url"])
    urls = list(first)[:EXTERNAL_SAMPLE]
    if not urls:
        return []
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(lambda u: (u, safe_http.fetch(u, timeout=6, want_body=False)), urls))
    bad = [(u, r["status"]) for u, r in results
           if r["status"] in (404, 410) or (r["status"] and 500 <= r["status"] < 600)]
    if bad:
        return [F("broken-external", LINKS, "warning", f"{len(bad)} outbound link(s) are broken",
                  examples([f"{u} -> {s} (on {first[u]})" for u, s in bad]),
                  "Broken outbound links hurt user trust and signal a neglected site.",
                  "Update or remove the dead links.",
                  confidence="Confirmed" if len(first) <= EXTERNAL_SAMPLE else "Likely",
                  urls=list(dict.fromkeys(first[u] for u, _ in bad)))]
    return [P("external-ok", LINKS, "No broken outbound links in sample", f"{len(urls)} link(s) checked")]


def run(crawl, html):
    findings, metrics = [], {}
    home_page = crawl["pages"][0]
    findings += check_duplicates(html)
    link_findings, link_metrics = check_links(crawl, html)
    findings += link_findings
    metrics.update(link_metrics)
    findings += check_hreflang(html)
    findings += check_entities(home_page)
    findings += check_social(home_page)
    trust, present = check_trust_pages(html)
    findings += trust
    metrics["trust_pages"] = present
    findings += check_host_variant(crawl)
    findings += check_external_links(html)
    return findings, metrics
