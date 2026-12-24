"""Google OAuth (read-only) plus Search Console and GA4 clients.

Credentials come from the environment only: GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, GOOGLE_REDIRECT_URI.
Refresh tokens are encrypted and keyed by Firebase UID or guest browser session.
Google data itself is fetched live and never written to the audit report.
"""
import base64
import hashlib
import json
import os
import threading
import time
from collections import defaultdict
from datetime import date, timedelta
from urllib.parse import quote, urlencode, urlparse

import requests
from cryptography.fernet import Fernet, InvalidToken

from . import store

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GSC_BASE = "https://www.googleapis.com/webmasters/v3"
GA_ADMIN = "https://analyticsadmin.googleapis.com/v1beta"
GA_DATA = "https://analyticsdata.googleapis.com/v1beta"
SCOPE_GSC = "https://www.googleapis.com/auth/webmasters.readonly"
SCOPE_GA = "https://www.googleapis.com/auth/analytics.readonly"
SCOPES = ["openid", "email", SCOPE_GSC, SCOPE_GA]
# Rough organic CTR by position, used only to flag snippets that under-perform.
EXPECTED_CTR = {1: .28, 2: .15, 3: .10, 4: .07, 5: .05, 6: .04, 7: .03, 8: .025, 9: .02, 10: .018}

_secret = ""
_tokens = {}
_tok_lock = threading.Lock()


class GoogleError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


def set_secret(secret: str):
    global _secret
    _secret = secret


def config():
    cfg = tuple(os.environ.get(k, "").strip() for k in
                ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REDIRECT_URI"))
    return cfg if all(cfg) else None


def _fernet() -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(("sitehealth-google-tokens:" + _secret).encode()).digest())
    return Fernet(key)


# ---------------- OAuth ----------------
def auth_url(state: str) -> str:
    client_id, _, redirect = config()
    return AUTH_URL + "?" + urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
        "access_type": "offline", "prompt": "select_account consent", "state": state})


def _email_from_id_token(id_token: str) -> str:
    try:  # display only; the token came straight from Google's token endpoint over TLS
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email", "")
    except (IndexError, ValueError):
        return ""


def connect(sid: str, code: str) -> dict:
    """Exchange the authorisation code and store the (encrypted) refresh token for this session."""
    client_id, client_secret, redirect = config()
    try:
        resp = requests.post(TOKEN_URL, timeout=15, data={
            "code": code, "client_id": client_id, "client_secret": client_secret,
            "redirect_uri": redirect, "grant_type": "authorization_code"})
        data = resp.json()
    except (requests.RequestException, ValueError):
        raise GoogleError("Could not reach Google to finish signing in.")
    if resp.status_code != 200 or "refresh_token" not in data:
        raise GoogleError("Google did not complete the sign-in. Try connecting again.", 400)
    store.save_google(sid, _email_from_id_token(data.get("id_token", "")), data.get("scope", ""),
                      _fernet().encrypt(data["refresh_token"].encode()).decode())
    with _tok_lock:
        _tokens[sid] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)) - 60)
    return {"email": _email_from_id_token(data.get("id_token", ""))}


def _refresh_token(conn: dict) -> str:
    try:
        return _fernet().decrypt(conn["refresh_enc"].encode()).decode()
    except InvalidToken:
        return ""


def access_token(sid: str) -> str:
    with _tok_lock:
        cached = _tokens.get(sid)
        if cached and cached[1] > time.time():
            return cached[0]
    conn = store.get_google(sid)
    refresh = _refresh_token(conn) if conn else ""
    if not refresh:
        store.delete_google(sid)
        raise GoogleError("Google is not connected.", 401)
    client_id, client_secret, _ = config()
    try:
        resp = requests.post(TOKEN_URL, timeout=15, data={
            "client_id": client_id, "client_secret": client_secret, "refresh_token": refresh,
            "grant_type": "refresh_token"})
        data = resp.json()
    except (requests.RequestException, ValueError):
        raise GoogleError("Could not reach Google.")
    if resp.status_code != 200:
        if data.get("error") == "invalid_grant":  # revoked, or expired (test-mode apps expire after 7 days)
            store.delete_google(sid)
            raise GoogleError("Google access expired. Please reconnect.", 401)
        raise GoogleError("Google refused to refresh access.")
    with _tok_lock:
        _tokens[sid] = (data["access_token"], time.time() + int(data.get("expires_in", 3600)) - 60)
    return data["access_token"]


def status(sid):
    conn = store.get_google(sid) if sid else None
    if not conn or not _refresh_token(conn):
        return {"connected": False}
    scopes = conn["scopes"] or ""
    return {"connected": True, "email": conn["email"],
            "services": {"gsc": SCOPE_GSC in scopes, "ga4": SCOPE_GA in scopes}}


def disconnect(sid: str):
    conn = store.get_google(sid)
    if conn:
        token = _refresh_token(conn)
        if token:
            try:
                requests.post(REVOKE_URL, data={"token": token}, timeout=10)
            except requests.RequestException:
                pass
    store.delete_google(sid)
    with _tok_lock:
        _tokens.pop(sid, None)


# ---------------- API plumbing ----------------
def _api(sid, method, url, **kw):
    headers = {"Authorization": f"Bearer {access_token(sid)}"}
    try:
        resp = requests.request(method, url, headers=headers, timeout=40, **kw)
    except requests.RequestException:
        raise GoogleError("Could not reach Google.")
    if resp.status_code == 200:
        return resp.json()
    try:
        msg = resp.json().get("error", {}).get("message", "")
    except ValueError:
        msg = ""
    if resp.status_code == 403:
        raise GoogleError("Access denied: " + (msg[:200] or "the API is not enabled or permission was not granted."), 403)
    if resp.status_code == 401:
        raise GoogleError("Google access expired. Please reconnect.", 401)
    raise GoogleError(f"Google returned an error ({resp.status_code}). {msg[:160]}")


def host_key(host):
    host = (host or "").lower()
    return host[4:] if host.startswith("www.") else host


def match_gsc_site(sites: list, host: str):
    want = host_key(host)
    best = None
    for s in sites:
        u = s["siteUrl"]
        if u.startswith("sc-domain:"):
            domain = u[len("sc-domain:"):].lower()
            if want == domain or want.endswith("." + domain):
                return u
        elif host_key(urlparse(u).hostname) == want:
            best = best or u
    return best


def list_gsc_sites(sid):
    data = _api(sid, "GET", f"{GSC_BASE}/sites")
    return [{"siteUrl": e["siteUrl"], "permission": e.get("permissionLevel", "")}
            for e in data.get("siteEntry", []) if e.get("permissionLevel") != "siteUnverifiedUser"]


def list_ga_properties(sid):
    data = _api(sid, "GET", f"{GA_ADMIN}/accountSummaries", params={"pageSize": 200})
    out = []
    for acc in data.get("accountSummaries", []):
        for p in acc.get("propertySummaries", []):
            out.append({"id": p["property"].split("/")[-1], "name": p.get("displayName", ""),
                        "account": acc.get("displayName", "")})
    return out


# ---------------- Search Console ----------------
def _gsc_query(sid, site, body):
    url = f"{GSC_BASE}/sites/{quote(site, safe='')}/searchAnalytics/query"
    return _api(sid, "POST", url, json=body).get("rows", [])


def fetch_gsc(sid, site: str, days: int) -> dict:
    end = date.today() - timedelta(days=3)  # Search Console data lags by ~2-3 days
    start = end - timedelta(days=days - 1)
    base = {"startDate": start.isoformat(), "endDate": end.isoformat()}
    by_date = _gsc_query(sid, site, {**base, "dimensions": ["date"], "rowLimit": 500})
    by_page = _gsc_query(sid, site, {**base, "dimensions": ["page"], "rowLimit": 100})
    by_qp = _gsc_query(sid, site, {**base, "dimensions": ["query", "page"], "rowLimit": 1000})
    return summarise_gsc(site, base, by_date, by_page, by_qp)


def summarise_gsc(site, base, by_date, by_page, by_qp) -> dict:
    clicks = sum(r["clicks"] for r in by_date)
    impr = sum(r["impressions"] for r in by_date)
    position = (sum(r["position"] * r["impressions"] for r in by_date) / impr) if impr else 0

    queries = {}
    for r in by_qp:
        q, page = r["keys"]
        e = queries.setdefault(q, {"query": q, "clicks": 0, "impressions": 0, "pos_w": 0.0, "page": page, "page_impr": 0})
        e["clicks"] += r["clicks"]
        e["impressions"] += r["impressions"]
        e["pos_w"] += r["position"] * r["impressions"]
        if r["impressions"] > e["page_impr"]:
            e["page"], e["page_impr"] = page, r["impressions"]
    qlist = []
    for e in queries.values():
        pos = e["pos_w"] / e["impressions"] if e["impressions"] else 0
        qlist.append({"query": e["query"], "clicks": e["clicks"], "impressions": e["impressions"],
                      "ctr": e["clicks"] / e["impressions"] if e["impressions"] else 0,
                      "position": round(pos, 1), "page": e["page"]})

    min_impr = max(20, int(impr * 0.0005))
    striking = sorted((q for q in qlist if 8 <= q["position"] <= 20 and q["impressions"] >= min_impr),
                      key=lambda q: q["impressions"], reverse=True)[:10]
    low_ctr = []
    for q in qlist:
        pos = round(q["position"])
        exp = EXPECTED_CTR.get(pos)
        if exp and q["impressions"] >= max(50, min_impr) and q["ctr"] < exp * 0.6:
            low_ctr.append({**q, "expected_ctr": exp})
    low_ctr.sort(key=lambda q: q["impressions"] * (q["expected_ctr"] - q["ctr"]), reverse=True)

    return {
        "site": site, "start": base["startDate"], "end": base["endDate"],
        "totals": {"clicks": clicks, "impressions": impr, "ctr": clicks / impr if impr else 0,
                   "position": round(position, 1)},
        "series": [{"date": r["keys"][0], "clicks": r["clicks"], "impressions": r["impressions"]} for r in by_date],
        "queries": sorted(qlist, key=lambda q: q["clicks"], reverse=True)[:15],
        "pages": [{"url": r["keys"][0], "clicks": r["clicks"], "impressions": r["impressions"],
                   "ctr": r["ctr"], "position": round(r["position"], 1)} for r in by_page],
        "opportunities": {"striking": striking, "low_ctr": low_ctr[:10]},
    }


# ---------------- GA4 ----------------
def _ga_report(sid, prop, body):
    return _api(sid, "POST", f"{GA_DATA}/properties/{prop}:runReport", json=body)


def fetch_ga4(sid, prop: str, days: int) -> dict:
    rng = [{"startDate": f"{days}daysAgo", "endDate": "yesterday"}]
    series = _ga_report(sid, prop, {"dateRanges": rng, "dimensions": [{"name": "date"}],
                                    "metrics": [{"name": "sessions"}, {"name": "totalUsers"}],
                                    "orderBys": [{"dimension": {"dimensionName": "date"}}], "limit": 500})
    channels = _ga_report(sid, prop, {"dateRanges": rng, "dimensions": [{"name": "sessionDefaultChannelGroup"}],
                                      "metrics": [{"name": "sessions"}, {"name": "totalUsers"}, {"name": "engagementRate"}],
                                      "metricAggregations": ["TOTAL"], "limit": 10,
                                      "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}]})
    landing = _ga_report(sid, prop, {"dateRanges": rng, "dimensions": [{"name": "landingPage"}],
                                     "metrics": [{"name": "sessions"}, {"name": "engagementRate"}],
                                     "limit": 50, "orderBys": [{"metric": {"metricName": "sessions"}, "desc": True}]})
    return summarise_ga4(prop, series, channels, landing)


def _num(row, i):
    try:
        return float(row["metricValues"][i]["value"])
    except (KeyError, IndexError, ValueError):
        return 0.0


def summarise_ga4(prop, series, channels, landing) -> dict:
    totals = (channels.get("totals") or [{}])[0]
    return {
        "property": prop,
        "totals": {"sessions": _num(totals, 0), "users": _num(totals, 1), "engagement": _num(totals, 2)},
        "series": [{"date": f"{r['dimensionValues'][0]['value'][:4]}-{r['dimensionValues'][0]['value'][4:6]}-"
                            f"{r['dimensionValues'][0]['value'][6:8]}", "sessions": _num(r, 0), "users": _num(r, 1)}
                   for r in series.get("rows", [])],
        "channels": [{"channel": r["dimensionValues"][0]["value"], "sessions": _num(r, 0), "users": _num(r, 1)}
                     for r in channels.get("rows", [])],
        "landing": [{"path": r["dimensionValues"][0]["value"], "sessions": _num(r, 0), "engagement": _num(r, 1)}
                    for r in landing.get("rows", [])],
    }


# ---------------- Cross-reference with the audit ----------------
def path_key(url: str) -> str:
    return (urlparse(url).path or "/").rstrip("/") or "/"


def crossref(audit: dict, gsc: dict = None, ga4: dict = None, limit: int = 15) -> list:
    """Pages that get search/analytics traffic, with the audit issues that affect them."""
    issues = defaultdict(list)
    for f in audit.get("findings", []):
        if f["severity"] in ("critical", "warning"):
            for u in f.get("urls", []):
                issues[path_key(u)].append({"id": f["id"], "title": f["title"], "severity": f["severity"]})
    crawled = {path_key(p["url"]) for p in audit.get("pages", [])}
    rows = {}
    for p in (gsc or {}).get("pages", []):
        rows.setdefault(path_key(p["url"]), {})
        rows[path_key(p["url"])].update(clicks=p["clicks"], impressions=p["impressions"], position=p["position"])
    for p in (ga4 or {}).get("landing", []):
        k = path_key(p["path"])
        rows.setdefault(k, {})
        rows[k]["sessions"] = rows[k].get("sessions", 0) + p["sessions"]
        rows[k]["engagement"] = p["engagement"]
    out = [{"path": k, "clicks": v.get("clicks", 0), "impressions": v.get("impressions", 0),
            "position": v.get("position"), "sessions": v.get("sessions", 0), "engagement": v.get("engagement"),
            "crawled": k in crawled, "issues": issues.get(k, [])} for k, v in rows.items()]
    out.sort(key=lambda r: (r["clicks"], r["sessions"]), reverse=True)
    return out[:limit]
