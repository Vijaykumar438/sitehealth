import os
import tempfile

from sitehealth import store


def test_vercel_default_database_uses_writable_tmp(monkeypatch):
    monkeypatch.setenv('VERCEL', '1')
    monkeypatch.setenv('VERCEL_PROJECT_ID', 'sitehealth-test')
    monkeypatch.delenv('SITEHEALTH_DB', raising=False)
    path = store._default_db_path()
    assert path == os.path.join(tempfile.gettempdir(), 'sitehealth-test-sitehealth.db')
    assert os.path.commonpath((path, tempfile.gettempdir())) == tempfile.gettempdir()


def test_explicit_database_path_overrides_vercel(monkeypatch, tmp_path):
    explicit = str(tmp_path / 'configured.db')
    monkeypatch.setenv('VERCEL', '1')
    monkeypatch.setenv('SITEHEALTH_DB', explicit)
    assert store._default_db_path() == explicit

def test_project_id_comes_from_service_account_json(monkeypatch):
    import json
    from sitehealth import accounts
    for key in ('FIREBASE_WEB_API_KEY', 'FIREBASE_LOGIN_URI', 'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'SECRET_KEY'):
        monkeypatch.setenv(key, 'x')
    monkeypatch.delenv('FIREBASE_PROJECT_ID', raising=False)
    monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT_JSON', json.dumps({'project_id': 'demo-project', 'private_key': 'k'}))
    assert accounts.project_id() == 'demo-project' and accounts.configured()
    assert accounts.server_credentials_configured()
    monkeypatch.setenv('FIREBASE_PROJECT_ID', 'explicit-project')
    assert accounts.project_id() == 'explicit-project'


def test_malformed_service_account_json_is_ignored(monkeypatch):
    from sitehealth import accounts
    monkeypatch.delenv('FIREBASE_PROJECT_ID', raising=False)
    monkeypatch.setenv('VERCEL', '1')
    monkeypatch.delenv('GOOGLE_APPLICATION_CREDENTIALS', raising=False)
    monkeypatch.setenv('FIREBASE_SERVICE_ACCOUNT_JSON', '{not json')
    assert accounts.project_id() == '' and not accounts.server_credentials_configured()
