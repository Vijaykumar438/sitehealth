"""Polite same-site crawler that produces one evidence record per page and a link graph."""
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse, urldefrag
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from . import safe_http
from .vendor import duplicate_content as dup
from .vendor import entity_checker as ent
from .vendor import parse_html as ph
from .vendor import readability as rd
from .vendor import validate_schema as vs

SKIP_EXT = re.compile(
    r"\.(?:jpe?g|png|gif|webp|svg|ico|pdf|zip|gz|rar|mp3|mp4|avi|mov|css|js|json|xml|"
    r"woff2?|ttf|eot|docx?|xlsx?|pptx?)$", re.I)
WORKERS = 4
MAX_DEPTH = 4
MAX_SHINGLES = 1000


def host_key(host: str) -> str:
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def same_site(url: str, root_host: str) -> bool:
    return host_key(urlparse(url).hostname) == root_host


def _clean(url: str) -> str:
    return urldefrag(url)[0]


def norm(url: str) -> str:
    return _clean(url).rstrip("/")


def _schema_types(items: list) -> list:
    types = []

    def walk(obj):
        if isinstance(obj, dict):
            t = obj.get("@type")
            if isinstance(t, str):
                types.append(t)
            elif isinstance(t, list):
                types.extend(str(x) for x in t)
            for v in obj.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(obj, list):
            for v in obj:
                walk(v)

    for item in items:
        walk(item.get("raw"))
    return sorted(set(types))


def analyze_page(fetched: dict, depth: int = 0, found_on: str = None) -> dict:
    """Extract SEO evidence from a fetch() result. Raw HTML is not kept.

    Keys starting with '_' are private working data and are never persisted.
    """
    page = {
        "url": fetched["url"], "final_url": fetched["final_url"], "status": fetched["status"],
        "ttfb_ms": fetched["ttfb_ms"], "size": fetched["size"], "depth": depth,
        "found_on": found_on, "redirect_hops": len(fetched["redirect_chain"]),
        "error": fetched["error"], "is_html": False,
    }
    html = fetched.get("text")
    if not html or "html" not in fetched["content_type"]:
        return page
    page["is_html"] = True
    try:
        parsed = ph.parse_html(html, fetched["final_url"])
    except Exception:  # malformed markup must never kill an audit
        page["parse_error"] = True
        return page
    soup = BeautifulSoup(html, "html.parser")
    html_tag = soup.find("html")
    viewport = soup.find("meta", attrs={"name": re.compile("^viewport$", re.I)})
    robots_meta = (parsed.get("meta_robots") or "").lower()
    x_robots = fetched["headers"].get("x-robots-tag", "").lower()
    images = parsed["images"]
    page.update({
        "title": parsed["title"],
        "meta_description": parsed["meta_description"],
        "h1": parsed["h1"][:3],
        "h1_count": len(parsed["h1"]),
        "h2_count": len(parsed["h2"]),
        "canonical": parsed["canonical"],
        "meta_robots": parsed["meta_robots"],
        "noindex": "noindex" in robots_meta or "noindex" in x_robots,
        "word_count": parsed["word_count"],
        "images_total": len(images),
        "images_missing_alt": sum(1 for i in images if i["alt"] is None),
        "lang": html_tag.get("lang") if html_tag else None,
        "viewport": bool(viewport),
        "mixed_content": len(re.findall(r'<(?:img|script|iframe|source|video|audio)\b[^>]*\bsrc=["\']?http://',
                                        html[:500000], re.I))
        if fetched["final_url"].startswith("https://") else 0,
        "schema_types": _schema_types(parsed["schema"]),
        "schema_invalid": sum(1 for s in parsed["schema"] if s.get("error")),
        "schema_deprecated": [s["@type"] for s in parsed["schema"] if s.get("status") == "deprecated"],
        "og": parsed["open_graph"],
        "twitter": parsed["twitter_card"],
    })

    # Deep schema validation (placeholders, missing @context, deprecated/restricted types)
    try:
        errors = vs.validate_jsonld(html)
    except Exception:
        errors = []
    if "@graph" in html:
        errors = [e for e in errors if "Missing @type" not in e]
    page["schema_errors"] = errors[:10]

    # hreflang tags (validated later by hreflang_checker)
    tags = []
    for h in parsed["hreflang"]:
        lang, href = (h["lang"] or "").strip(), (h["href"] or "").strip()
        if lang and href:
            tags.append({"lang": lang.lower() if lang != "x-default" else "x-default", "raw_lang": lang,
                         "url": urljoin(fetched["final_url"], href), "raw_url": href})
    page["hreflang"] = tags[:60]

    # Content fingerprint for duplicate detection
    if page["word_count"] >= 50:
        try:
            text = dup.extract_text(html)
            if text:
                page["_hash"] = dup.exact_hash(text)
                shingles = sorted(dup.shingle(" ".join(text.split()[:3000])))[:MAX_SHINGLES]
                page["_sig"] = dup.minhash_signature(set(shingles))
        except Exception:
            pass

    if depth == 0:
        try:
            page["entities"] = ent.extract_entities_from_schema(soup)[:5]
        except Exception:
            page["entities"] = []

    page["_links"] = [{"href": l["href"], "text": l["text"], "nofollow": "nofollow" in (l["rel"] or [])}
                      for l in parsed["links"]["internal"] + parsed["links"]["external"]]
    return page


def _parse_sitemap(text: str, limit: int = 200) -> list:
    return re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", text or "", re.I)[:limit]


def _build_link_graph(pages: dict, root_host: str) -> None:
    """Fill _internal/_external and incoming/internal_link_count on every page."""
    incoming = defaultdict(set)
    for page in pages.values():
        internal, external = [], []
        for l in page.pop("_links", []):
            href = _clean(l["href"])
            if urlparse(href).scheme not in ("http", "https"):
                continue
            if same_site(href, root_host):
                internal.append({"href": href, "text": l["text"], "nofollow": l["nofollow"]})
            else:
                external.append(href)
        page["_internal"] = internal[:500]
        page["_external"] = list(dict.fromkeys(external))[:60]
        me = {norm(page["url"]), norm(page["final_url"])}
        for target in {norm(i["href"]) for i in internal} - me:
            incoming[target].add(norm(page["url"]))
    for page in pages.values():
        me = {norm(page["url"]), norm(page["final_url"])}
        sources = set().union(*(incoming.get(m, set()) for m in me)) - me
        page["incoming"] = len(sources)
        page["internal_link_count"] = len(page.get("_internal", []))


def crawl(start_url: str, max_pages: int = 25, progress=None, deadline_s: int = 90) -> dict:
    t0 = time.time()
    home = safe_http.fetch(start_url, timeout=15)
    if home["error"] or home["status"] is None:
        raise RuntimeError(home["error"] or "The site did not respond.")

    root = urlparse(home["final_url"])
    root_host = host_key(root.hostname)
    origin = f"{root.scheme}://{root.netloc}"

    robots_res = safe_http.fetch(origin + "/robots.txt", timeout=10)
    rp = RobotFileParser()
    robots_ok = robots_res["status"] == 200 and robots_res["text"]
    rp.parse(robots_res["text"].splitlines() if robots_ok else [])

    sitemap_urls_declared = [l.split(":", 1)[1].strip() for l in (robots_res["text"] or "").splitlines()
                             if l.lower().startswith("sitemap:")] if robots_ok else []
    sitemap_url = sitemap_urls_declared[0] if sitemap_urls_declared else origin + "/sitemap.xml"
    sm_res = safe_http.fetch(sitemap_url, timeout=10) if same_site(sitemap_url, root_host) else \
        {"status": None, "text": None, "error": "off-site sitemap"}
    sitemap_locs = _parse_sitemap(sm_res.get("text")) if sm_res.get("status") == 200 else []

    home_page = analyze_page(home, depth=0)
    home_text = rd.extract_text(home["text"]) if home.get("text") and home_page["is_html"] else ""

    pages = {_clean(home["final_url"]): home_page}
    referrers = {}
    queue = []

    def enqueue(links, depth, source):
        for l in links:
            u = _clean(l["href"])
            p = urlparse(u)
            if p.scheme not in ("http", "https") or not same_site(u, root_host):
                continue
            if SKIP_EXT.search(p.path) or u in pages or u in referrers:
                continue
            referrers[u] = source
            queue.append((u, depth))

    enqueue(home_page.get("_links", []), 1, home["final_url"])
    enqueue([{"href": u} for u in sitemap_locs if not u.lower().endswith(".xml")], 1, "sitemap")

    blocked_by_robots = 0
    with ThreadPoolExecutor(WORKERS) as pool:
        while queue and len(pages) < max_pages and time.time() - t0 < deadline_s:
            room = max_pages - len(pages)
            batch, queue = queue[:min(WORKERS * 2, room)], queue[min(WORKERS * 2, room):]
            allowed = []
            for u, d in batch:
                if rp.can_fetch(safe_http.BOT_TOKEN, u):
                    allowed.append((u, d))
                else:
                    blocked_by_robots += 1
            fetched = list(pool.map(lambda ud: (ud, safe_http.fetch(ud[0], timeout=12)), allowed))
            for (u, d), res in fetched:
                page = analyze_page(res, depth=d, found_on=referrers.get(u))
                pages[u] = page
                if d < MAX_DEPTH and page["is_html"] and page["status"] == 200:
                    enqueue(page.get("_links", []), d + 1, u)
            if progress:
                progress(len(pages), max_pages)

    _build_link_graph(pages, root_host)

    return {
        "origin": origin, "root_host": root_host, "home": home, "home_text": home_text,
        "pages": list(pages.values()),
        "robots": {"status": robots_res["status"], "text": robots_res["text"] if robots_ok else None},
        "sitemap": {"url": sitemap_url, "status": sm_res.get("status"), "url_count": len(sitemap_locs)},
        "sitemap_urls": sitemap_locs,
        "blocked_by_robots": blocked_by_robots,
        "truncated": bool(queue),
    }
