"""SiteHealth - AI-assisted website health checker."""
import os
import queue
import re
import secrets
import threading
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from datetime import datetime, timezone

from flask import Flask, Response, g, jsonify, redirect, render_template, request, session, stream_with_context
from google.api_core.exceptions import GoogleAPICallError

BASE = os.path.dirname(os.path.abspath(__file__))


def _load_env(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if v.strip():
                    os.environ.setdefault(k.strip(), v.strip())


_load_env(os.path.join(BASE, ".env"))

from sitehealth import accounts, google, jobs, safe_http, store  # noqa: E402  (after env is loaded)

app = Flask(__name__)
app.config['REQUIRE_SIGN_IN'] = os.environ.get('VERCEL') == '1'
app.config["MAX_CONTENT_LENGTH"] = 4096
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
if not os.environ.get("SECRET_KEY"):
    print("WARNING: SECRET_KEY is not set; sessions and Google connections reset on every restart.")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1" or os.environ.get("VERCEL") == "1",
                  PERMANENT_SESSION_LIFETIME=60 * 60 * 24 * 30)
google.set_secret(app.secret_key)
store.init()

_hits = defaultdict(deque)
_hits_lock = threading.Lock()
_google_cache = {}
_google_pool = ThreadPoolExecutor(max_workers=4)
RETURN_RE = re.compile(r"^/report/[A-Za-z0-9_-]{1,40}$")


def _rate_limited(key: str, limit: int) -> bool:
    now = time.time()
    with _hits_lock:
        q = _hits[key]
        while q and now - q[0] > 3600:
            q.popleft()
        if len(q) >= limit:
            return True
        q.append(now)
        return False


@app.after_request
def security_headers(resp):
    if request.endpoint != 'static':
        resp.headers['Cache-Control'] = 'private, no-store'
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    return resp


@app.before_request
def identify():
    g.uid = None
    if request.endpoint in ('static', 'logout') or 'firebase' not in session:
        return
    try:
        claims = accounts.identity(session['firebase'])
    except (accounts.auth.InvalidSessionCookieError, accounts.auth.UserDisabledError,
            accounts.auth.UserNotFoundError, ValueError):
        session.clear()
        if request.path.startswith('/api/'):
            return jsonify(error='Session expired. Sign in again.'), 401
        return redirect('/account?login=expired')
    except Exception:
        return unavailable()
    g.uid = claims['uid']
    g.email = claims.get('email', '')


@app.errorhandler(GoogleAPICallError)
def unavailable(error=None):
    message = 'Account services are unavailable. Please try again later.'
    if request.path.startswith('/api/'):
        return jsonify(error=message), 503
    return message, 503


@app.get('/auth/login')
def login():
    if not accounts.ready() or g.uid:
        return redirect('/account')
    session['login_state'] = secrets.token_urlsafe(32)
    return redirect(accounts.login_url(session['login_state']))


@app.get('/auth/login/callback')
def login_callback():
    state = session.pop('login_state', None)
    if not state or not secrets.compare_digest(state, request.args.get('state', '')):
        return 'Invalid sign-in session. Please start over.', 400
    if not request.args.get('code') or not accounts.ready():
        return redirect('/account?login=cancelled')
    try:
        cookie = accounts.sign_in(request.args['code'])
    except Exception as exc:
        app.logger.warning('Firebase sign-in failed: %s', type(exc).__name__)
        return redirect('/account?login=failed')
    session.clear()
    session['firebase'] = cookie
    session.permanent = True
    return redirect('/account')


@app.post('/auth/logout')
def logout():
    if request.headers.get('X-SiteHealth') != '1':
        return jsonify(error='Bad request.'), 400
    session.clear()
    return jsonify(ok=True)


@app.get('/account')
def account():
    records = accounts.recent(g.uid) if g.uid else []
    for row in records:
        row['date'] = datetime.fromtimestamp(row['created_at'], timezone.utc).strftime('%d %b %Y, %H:%M UTC')
    return render_template('account.html', enabled=accounts.ready(), firebase_settings=accounts.configured(),
                           server_store=accounts.server_credentials_configured(), records=records,
                           analytics=google.status(_sid()), available=bool(google.config()))


def _audit(key):
    return accounts.get(g.uid, key) if accounts.private(key) else store.get(key)


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/report/<audit_id>")
def report(audit_id):
    if accounts.private(audit_id) and not g.uid:
        return redirect('/account')
    return render_template("report.html", audit_id=audit_id)


@app.post("/api/audits")
def create_audit():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify(error='Invalid request.'), 400
    if os.environ.get("VERCEL") == "1" and not g.uid:
        return jsonify(error="Sign in before starting an audit. Guest reports use temporary Vercel storage and can disappear before loading."), 401
    if body.get('private') and not g.uid:
        return jsonify(error='Sign in again to save a private audit.'), 401
    try:
        url = safe_http.normalize_url(str(body.get("url", "")))
    except safe_http.UnsafeURL as e:
        return jsonify(error=str(e)), 400
    existing = None if g.uid else store.recent_for_url(url)
    if existing:
        return jsonify(id=existing, cached=True)
    if _rate_limited("ip:" + (request.remote_addr or "unknown"), int(os.environ.get("AUDITS_PER_HOUR", "10"))):
        return jsonify(error="Too many audits from your address. Please try again later."), 429
    if g.uid:
        audit_id = accounts.create(g.uid, url)
        if os.environ.get("VERCEL") == "1":
            events = queue.Queue()
            update_record = partial(accounts.update, g.uid)

            def progress_update(key, **fields):
                update_record(key, **fields)
                if 'progress' in fields or 'stage' in fields:
                    events.put({"type": "progress", "progress": fields.get("progress"),
                                "stage": fields.get("stage")})

            def stream_audit():
                yield jsonify(type="started", id=audit_id).get_data(as_text=True)

                def run():
                    try:
                        jobs.run_inline(audit_id, url, progress_update)
                    except Exception:
                        events.put({"type": "error", "message": "The audit could not be saved. Check Firebase Firestore permissions and try again."})
                    finally:
                        events.put({"type": "finished", "id": audit_id})

                worker = threading.Thread(target=run, name="sitehealth-vercel-audit", daemon=True)
                worker.start()
                while worker.is_alive() or not events.empty():
                    try:
                        event = events.get(timeout=10)
                    except queue.Empty:
                        yield '{"type":"heartbeat"}\n'
                        continue
                    yield jsonify(event).get_data(as_text=True)

            return Response(stream_with_context(stream_audit()), mimetype="application/x-ndjson",
                            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})
        else:
            jobs.submit(audit_id, url, partial(accounts.update, g.uid))
    else:
        audit_id = store.create(url)
        jobs.submit(audit_id, url)
    return jsonify(id=audit_id), 202


@app.get("/api/audits/<audit_id>")
def get_audit(audit_id):
    audit = _audit(audit_id)
    if not audit:
        if os.environ.get("VERCEL") == "1" and not accounts.private(audit_id):
            return jsonify(error="This guest report was stored on temporary Vercel storage and is no longer available. Sign in before running audits to save them in your account."), 404
        return jsonify(error="Audit not found."), 404
    history = []
    if audit['result']:
        history = accounts.history(g.uid, audit['url']) if accounts.private(audit_id) else store.history(audit['url'])
    return jsonify(id=audit["id"], url=audit["url"], status=audit["status"], stage=audit["stage"],
                   progress=audit["progress"], error=audit["error"], result=audit["result"],
                   created_at=audit["created_at"], history=history)


# ---------------- Google connection (Search Console + GA4) ----------------
def _sid(create=False):
    if g.uid:
        return 'firebase:' + g.uid
    if create and "sid" not in session:
        session["sid"] = secrets.token_urlsafe(24)
        session.permanent = True
    return session.get("sid")


def _require_connection():
    sid = _sid()
    if not sid or not google.status(sid)["connected"]:
        return None
    return sid


@app.get("/auth/google/start")
def google_start():
    if not google.config():
        return "Google connection is not configured on this server.", 503
    ret = request.args.get("return", "")
    session["g_return"] = ret if ret == '/account' or RETURN_RE.fullmatch(ret) else "/"
    session["g_state"] = secrets.token_urlsafe(24)
    _sid(create=True)
    return redirect(google.auth_url(session["g_state"]))


@app.get("/auth/google/callback")
def google_callback():
    ret = session.pop("g_return", "/")
    state = session.pop("g_state", None)
    if not state or not secrets.compare_digest(state, request.args.get("state", "")):
        return "Sign-in session expired or invalid. Please try connecting again.", 400
    if request.args.get("error") or not request.args.get("code"):
        return redirect(ret + "?google=denied")
    try:
        google.connect(_sid(create=True), request.args["code"])
        session.pop('ga4', None)
    except google.GoogleError as e:
        return str(e), e.status
    return redirect(ret + "?google=connected")


@app.get("/api/google/status")
def google_status():
    if not google.config():
        return jsonify(configured=False, connected=False)
    return jsonify(configured=True, **google.status(_sid()))


@app.post("/api/google/disconnect")
def google_disconnect():
    if request.headers.get("X-SiteHealth") != "1":
        return jsonify(error="Bad request."), 400
    sid = _sid()
    if sid:
        google.disconnect(sid)
    session.pop('ga4', None)
    return jsonify(ok=True)


@app.post('/api/google/default')
def save_default():
    if request.headers.get('X-SiteHealth') != '1':
        return jsonify(error='Bad request.'), 400
    sid = _require_connection()
    if not sid or not google.status(sid)['services']['ga4']:
        return jsonify(error='Connect Analytics first.'), 401
    body = request.get_json(silent=True)
    prop = body.get('ga4') if isinstance(body, dict) else None
    if not isinstance(prop, str) or not re.fullmatch('[0-9]{0,30}', prop):
        return jsonify(error='Invalid property.'), 400
    try:
        if prop and not any(p['id'] == prop for p in google.list_ga_properties(sid)):
            return jsonify(error='Property is not available.'), 403
    except google.GoogleError as exc:
        return jsonify(error=str(exc)), exc.status
    if g.uid:
        accounts.connection(g.uid).update({'ga4': prop})
    else:
        session['ga4'] = prop
    return jsonify(ok=True)


@app.get("/api/google/properties")
def google_properties():
    sid = _require_connection()
    if not sid:
        return jsonify(error="Google is not connected."), 401
    st = google.status(sid)
    out = {"gsc": [], "ga4": [], "suggested_gsc": None, "errors": {}}
    jobs_ = {}
    if st["services"]["gsc"]:
        jobs_["gsc"] = _google_pool.submit(google.list_gsc_sites, sid)
    if st["services"]["ga4"]:
        jobs_["ga4"] = _google_pool.submit(google.list_ga_properties, sid)
    for name, fut in jobs_.items():
        try:
            out[name] = fut.result()
        except google.GoogleError as e:
            out["errors"][name] = str(e)
    out["suggested_gsc"] = google.match_gsc_site(out["gsc"], request.args.get("host", ""))
    selected = (store.get_google(sid) or {}).get('ga4') if g.uid else session.get('ga4')
    out['default_ga4'] = selected if any(p['id'] == selected for p in out['ga4']) else ''
    return jsonify(out)


@app.get("/api/google/report")
def google_report():
    sid = _require_connection()
    if not sid:
        return jsonify(error="Google is not connected."), 401
    if _rate_limited("g:" + sid, 60):
        return jsonify(error="Too many requests. Please try again later."), 429
    audit = _audit(request.args.get("audit", ""))
    if not audit or not audit["result"]:
        return jsonify(error="Audit not found."), 404
    try:
        days = int(request.args.get("days", "28"))
    except ValueError:
        days = 28
    days = days if days in (28, 90) else 28
    gsc_site = request.args.get("gsc", "")[:300]
    ga4_prop = request.args.get("ga4", "")
    if ga4_prop and not ga4_prop.isdigit():
        return jsonify(error="Invalid Analytics property."), 400
    connection = store.get_google(sid)
    if not connection:
        return jsonify(error='Google is not connected.'), 401
    key = (sid, connection['created_at'], audit["id"], gsc_site, ga4_prop, days)
    cached = _google_cache.get(key)
    if cached and time.time() - cached[0] < 300:
        return jsonify(cached[1])
    futures = {}
    if gsc_site:
        futures["gsc"] = _google_pool.submit(google.fetch_gsc, sid, gsc_site, days)
    if ga4_prop:
        futures["ga4"] = _google_pool.submit(google.fetch_ga4, sid, ga4_prop, days)
    out = {"gsc": None, "ga4": None, "errors": {}}
    for name, fut in futures.items():
        try:
            out[name] = fut.result()
        except google.GoogleError as e:
            out["errors"][name] = str(e)
    out["pages"] = google.crossref(audit["result"], out["gsc"], out["ga4"])
    if len(_google_cache) > 200:
        _google_cache.clear()
    _google_cache[key] = (time.time(), out)
    return jsonify(out)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5100"))
    host = os.environ.get("HOST", "127.0.0.1")
    try:
        from waitress import serve  # local production-style server (requirements-dev.txt)
    except ImportError:
        app.run(host=host, port=port, debug=False)
    else:
        serve(app, host=host, port=port, threads=8)
