import base64
import json
import os
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SITEHEALTH_DB", os.path.join(tempfile.mkdtemp(), "t.db"))

import app as webapp  # noqa: E402
from sitehealth import google, store  # noqa: E402


def _id_token(email):
    body = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


class FakeResp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data or {}

    def json(self):
        return self._data


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "DB_PATH", str(tmp_path / "g.db"))
    store.init()
    for k, v in {"GOOGLE_CLIENT_ID": "cid", "GOOGLE_CLIENT_SECRET": "csecret",
                 "GOOGLE_REDIRECT_URI": "http://127.0.0.1:5100/auth/google/callback"}.items():
        monkeypatch.setenv(k, v)
    calls = []

    def fake_post(url, **kw):
        calls.append((url, kw))
        if url == google.TOKEN_URL:
            return FakeResp(200, {"access_token": "at", "refresh_token": "rt-secret", "expires_in": 3600,
                                  "scope": f"openid email {google.SCOPE_GSC}", "id_token": _id_token("me@example.com")})
        return FakeResp(200, {})

    monkeypatch.setattr(google.requests, "post", fake_post)
    webapp.app.config["TESTING"] = True
    c = webapp.app.test_client()
    c.calls = calls
    return c


def _connect(client, ret="/report/abc123"):
    r = client.get("/auth/google/start", query_string={"return": ret})
    assert r.status_code == 302 and r.location.startswith(google.AUTH_URL)
    qs = parse_qs(urlparse(r.location).query)
    assert qs["access_type"] == ["offline"] and google.SCOPE_GSC in qs["scope"][0]
    return client.get("/auth/google/callback", query_string={"code": "c", "state": qs["state"][0]})


def test_oauth_flow_stores_encrypted_token_and_reports_status(client):
    r = _connect(client)
    assert r.status_code == 302 and r.location.endswith("/report/abc123?google=connected")
    st = client.get("/api/google/status").get_json()
    assert st["connected"] and st["email"] == "me@example.com"
    assert st["services"] == {"gsc": True, "ga4": False}  # analytics scope was not granted
    with client.session_transaction() as s:
        stored = store.get_google(s["sid"])
    assert "rt-secret" not in stored["refresh_enc"]


def test_callback_rejects_bad_state_and_open_redirects(client):
    assert client.get("/auth/google/callback", query_string={"code": "c", "state": "x"}).status_code == 400
    r = _connect(client, ret="https://evil.example/")
    assert r.location.endswith("/?google=connected") and "evil" not in r.location


def test_disconnect_requires_header_and_revokes(client):
    _connect(client)
    assert client.post("/api/google/disconnect").status_code == 400
    assert client.post("/api/google/disconnect", headers={"X-SiteHealth": "1"}).status_code == 200
    assert not client.get("/api/google/status").get_json()["connected"]
    assert any(u == google.REVOKE_URL for u, _ in client.calls)
    assert client.get("/api/google/properties").status_code == 401


def test_not_configured(client, monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID")
    assert client.get("/api/google/status").get_json()["configured"] is False
    assert client.get("/auth/google/start").status_code == 503


def test_summarise_gsc_finds_opportunities():
    base = {"startDate": "2026-01-01", "endDate": "2026-01-28"}
    by_date = [{"keys": ["2026-01-01"], "clicks": 10, "impressions": 1000, "ctr": .01, "position": 8.0},
               {"keys": ["2026-01-02"], "clicks": 20, "impressions": 3000, "ctr": .007, "position": 4.0}]
    by_qp = [{"keys": ["blue widgets", "https://e.com/widgets"], "clicks": 5, "impressions": 900, "ctr": .005, "position": 12.4},
             {"keys": ["red widgets", "https://e.com/red"], "clicks": 3, "impressions": 800, "ctr": .004, "position": 2.1},
             {"keys": ["tiny", "https://e.com/t"], "clicks": 0, "impressions": 3, "ctr": 0, "position": 15}]
    out = google.summarise_gsc("sc-domain:e.com", base, by_date, [], by_qp)
    assert out["totals"]["clicks"] == 30 and round(out["totals"]["position"], 1) == 5.0
    assert [q["query"] for q in out["opportunities"]["striking"]] == ["blue widgets"]
    assert [q["query"] for q in out["opportunities"]["low_ctr"]] == ["red widgets"]


def test_summarise_ga4_parses_rows():
    mv = lambda *v: [{"value": str(x)} for x in v]  # noqa: E731
    out = google.summarise_ga4(
        "123",
        {"rows": [{"dimensionValues": [{"value": "20260105"}], "metricValues": mv(40, 30)}]},
        {"totals": [{"metricValues": mv(100, 70, 0.61)}],
         "rows": [{"dimensionValues": [{"value": "Organic Search"}], "metricValues": mv(60, 50, 0.7)}]},
        {"rows": [{"dimensionValues": [{"value": "/pricing"}], "metricValues": mv(25, 0.3)}]})
    assert out["series"][0]["date"] == "2026-01-05" and out["totals"]["users"] == 70
    assert out["channels"][0]["channel"] == "Organic Search" and out["landing"][0]["engagement"] == 0.3


def test_match_gsc_site_and_crossref():
    sites = [{"siteUrl": "https://other.com/"}, {"siteUrl": "sc-domain:example.com"}]
    assert google.match_gsc_site(sites, "www.example.com") == "sc-domain:example.com"
    assert google.match_gsc_site([{"siteUrl": "https://www.example.com/"}], "example.com") == "https://www.example.com/"
    audit = {"findings": [{"id": "no-title", "title": "No title", "severity": "critical", "urls": ["https://example.com/pricing/"]},
                          {"id": "x", "title": "Note", "severity": "info", "urls": ["https://example.com/about"]}],
             "pages": [{"url": "https://example.com/pricing/"}, {"url": "https://example.com/about"}]}
    gsc = {"pages": [{"url": "https://www.example.com/pricing", "clicks": 50, "impressions": 900, "position": 6.0},
                     {"url": "https://www.example.com/about", "clicks": 5, "impressions": 100, "position": 9.0}]}
    rows = google.crossref(audit, gsc, {"landing": [{"path": "/pricing", "sessions": 80, "engagement": 0.4}]})
    assert rows[0]["path"] == "/pricing" and rows[0]["issues"][0]["id"] == "no-title" and rows[0]["sessions"] == 80
    assert rows[1]["issues"] == [] and rows[1]["crawled"] is True
