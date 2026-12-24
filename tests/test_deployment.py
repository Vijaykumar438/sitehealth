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