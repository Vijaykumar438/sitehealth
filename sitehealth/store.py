"""SQLite persistence for audits (shareable report links)."""
import json
import os
import re
import secrets
import sqlite3
import threading
import tempfile
import time


def _default_db_path():
    configured = os.environ.get("SITEHEALTH_DB")
    if configured:
        return configured
    if os.environ.get("VERCEL") == "1":
        # Vercel bundles are read-only; /tmp is writable but ephemeral per function instance.
        project = re.sub(r"[^A-Za-z0-9_-]", "_", os.environ.get("VERCEL_PROJECT_ID", "sitehealth"))
        return os.path.join(tempfile.gettempdir(), project + "-sitehealth.db")
    return os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "sitehealth.db")


DB_PATH = _default_db_path()
_lock = threading.Lock()


def _conn():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS audits (
            id TEXT PRIMARY KEY, url TEXT NOT NULL, status TEXT NOT NULL, stage TEXT,
            progress INTEGER DEFAULT 0, error TEXT, result TEXT, created_at REAL NOT NULL)""")
        c.execute("UPDATE audits SET status='failed', error='Server restarted during the audit.' "
                  "WHERE status IN ('queued','running')")
        if "score" not in {r["name"] for r in c.execute("PRAGMA table_info(audits)")}:
            c.execute("ALTER TABLE audits ADD COLUMN score INTEGER")
        c.execute("""CREATE TABLE IF NOT EXISTS google_conn (
            sid TEXT PRIMARY KEY, email TEXT, scopes TEXT, refresh_enc TEXT NOT NULL, created_at REAL NOT NULL)""")


def create(url: str) -> str:
    audit_id = secrets.token_urlsafe(8)
    with _lock, _conn() as c:
        c.execute("INSERT INTO audits (id, url, status, stage, created_at) VALUES (?,?,?,?,?)",
                  (audit_id, url, "queued", "Queued", time.time()))
    return audit_id


def update(audit_id: str, **fields):
    if "result" in fields and fields["result"] is not None:
        fields["result"] = json.dumps(fields["result"])
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock, _conn() as c:
        c.execute(f"UPDATE audits SET {cols} WHERE id=?", (*fields.values(), audit_id))


def get(audit_id: str):
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM audits WHERE id=?", (audit_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["result"] = json.loads(d["result"]) if d["result"] else None
    return d


def recent_for_url(url: str, max_age_s: int = 600):
    with _lock, _conn() as c:
        row = c.execute("SELECT id FROM audits WHERE url=? AND status IN ('queued','running','done') "
                        "AND created_at>? ORDER BY created_at DESC LIMIT 1",
                        (url, time.time() - max_age_s)).fetchone()
    return row["id"] if row else None


def history(url: str, limit: int = 12):
    """Completed audits of the same URL, oldest first, for the score trend."""
    with _lock, _conn() as c:
        rows = c.execute("SELECT id, created_at, score FROM audits WHERE url=? AND status='done' "
                         "AND score IS NOT NULL ORDER BY created_at DESC LIMIT ?", (url, limit)).fetchall()
    return [{"id": r["id"], "created_at": r["created_at"], "score": r["score"]} for r in reversed(rows)]


# Firebase keys use a colon, which cannot occur in a guest session ID.
def _cloud_connection(sid):
    from .accounts import connection
    return connection(sid.removeprefix('firebase:'))


def save_google(sid: str, email: str, scopes: str, refresh_enc: str):
    if sid.startswith('firebase:'):
        return _cloud_connection(sid).set(dict(email=email, scopes=scopes, refresh_enc=refresh_enc, created_at=time.time()))
    with _lock, _conn() as c:
        c.execute("INSERT OR REPLACE INTO google_conn (sid, email, scopes, refresh_enc, created_at) VALUES (?,?,?,?,?)",
                  (sid, email, scopes, refresh_enc, time.time()))


def get_google(sid: str):
    if sid.startswith('firebase:'):
        return _cloud_connection(sid).get().to_dict()
    with _lock, _conn() as c:
        row = c.execute("SELECT * FROM google_conn WHERE sid=?", (sid,)).fetchone()
    return dict(row) if row else None


def delete_google(sid: str):
    if sid.startswith('firebase:'):
        return _cloud_connection(sid).delete()
    with _lock, _conn() as c:
        c.execute("DELETE FROM google_conn WHERE sid=?", (sid,))
