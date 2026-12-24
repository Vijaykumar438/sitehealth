import os
import json
import tempfile
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

os.environ.setdefault('SITEHEALTH_DB', os.path.join(tempfile.mkdtemp(), 'test.db'))
import app as web
from sitehealth import accounts, google, store


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(store, 'DB_PATH', str(tmp_path / 'test.db'))
    store.init()
    monkeypatch.setattr(accounts, 'identity', lambda token: {'uid': token, 'email': token + '@example.org'})
    monkeypatch.setattr(accounts, 'configured', lambda: True)
    monkeypatch.setattr(accounts, 'ready', lambda: True)
    monkeypatch.setattr(web.jobs, 'submit', Mock())
    monkeypatch.setattr(web, '_hits', web.defaultdict(web.deque))
    for key in ('GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'GOOGLE_REDIRECT_URI', 'FIREBASE_LOGIN_URI', 'FIREBASE_WEB_API_KEY'):
        monkeypatch.setenv(key, 'test')
    return web.app.test_client()


def sign_in(client, uid):
    with client.session_transaction() as session:
        session['firebase'] = uid


def test_login_separate_from_analytics_and_logout(client, monkeypatch):
    monkeypatch.setattr(accounts, 'sign_in', lambda code: 'alice')
    assert client.get('/auth/login/callback?state=wrong').status_code == 400
    query = parse_qs(urlparse(client.get('/auth/login').location).query)
    assert query['scope'] == ['openid email profile']
    callback = '/auth/login/callback?code=sample&state=' + query['state'][0]
    assert client.get(callback).location == '/account'
    assert client.get(callback).status_code == 400
    assert b'My audits' in client.get('/').data
    assert client.post('/auth/logout').status_code == 400
    assert client.post('/auth/logout', headers={'X-SiteHealth': '1'}).status_code == 200
    assert b'My audits' not in client.get('/').data


def test_firebase_exchange_uses_verified_uid(client, monkeypatch):
    responses = [Mock(), Mock()]
    responses[0].json.return_value = {'id_token': 'provider'}
    responses[1].json.return_value = {'idToken': 'firebase'}
    monkeypatch.setattr(accounts.requests, 'post', Mock(side_effect=responses))
    verify = Mock(return_value={'uid': 'alice', 'email': 'a@example.org', 'email_verified': True,
                                'firebase': {'sign_in_provider': 'google.com'}})
    monkeypatch.setattr(accounts.auth, 'verify_id_token', verify)
    monkeypatch.setattr(accounts.auth, 'create_session_cookie', Mock(return_value='cookie'))
    profile = Mock()
    monkeypatch.setattr(accounts, 'user', profile)
    assert accounts.sign_in('code') == 'cookie'
    verify.assert_called_once_with('firebase', check_revoked=True)
    profile.assert_called_once_with('alice')


def test_private_audit_isolation_and_history(client, monkeypatch):
    docs = {}
    def audits(uid):
        return docs.setdefault(uid, Mock())
    monkeypatch.setattr(accounts, 'audits', audits)
    monkeypatch.setattr(accounts, 'history', lambda uid, url: [{'score': 88}])
    url = 'https://example.org/'
    store.create(url)
    sign_in(client, 'alice')
    response = client.post('/api/audits', json={'url': url, 'private': True})
    key = response.json['id']
    assert response.status_code == 202 and accounts.private(key) and not store.get(key)
    assert web.jobs.submit.call_args.args[2].args == ('alice',)
    doc = audits('alice').document(key)
    row = doc.create.call_args.args[0]
    doc.get.return_value.to_dict.return_value = row
    doc.get.return_value.get.side_effect = row.get
    db = Mock()
    monkeypatch.setattr(accounts.firestore, 'client', lambda: db)
    batch = db.batch.return_value
    batch.update.side_effect = lambda ref, fields: row.update(fields)
    accounts.update('alice', key, result={'overall': 88}, status='done', score=88)
    batch.commit.assert_called_once()
    data = batch.set.call_args_list[0].args[1]['data']
    doc.collection.return_value.document.return_value.get.return_value.get.return_value = data
    path = '/api/audits/' + key
    assert client.get(path).json['result']['overall'] == 88
    assert client.get(path).json['history'] == [{'score': 88}]
    sign_in(client, 'bob')
    audits('bob').document(key).get.return_value.to_dict.return_value = None
    assert client.get(path).status_code == 404
    assert web.app.test_client().get(path).status_code == 404
    assert web.app.test_client().post('/api/audits', json={'url': url, 'private': True}).status_code == 401


def test_expired_session_does_not_create_guest_audit(client, monkeypatch):
    sign_in(client, 'alice')
    monkeypatch.setattr(accounts, 'identity', Mock(side_effect=ValueError()))
    assert client.post('/api/audits', json={'url': 'example.org'}).status_code == 401
    web.jobs.submit.assert_not_called()


def test_vercel_blocks_guest_audits_with_actionable_message(client, monkeypatch):
    monkeypatch.setenv('VERCEL', '1')
    response = client.post('/api/audits', json={'url': 'https://example.org/'})
    assert response.status_code == 401
    assert 'Sign in before starting an audit' in response.json['error']
    web.jobs.submit.assert_not_called()


def test_vercel_streams_signed_in_audit_progress(client, monkeypatch):
    monkeypatch.setenv('VERCEL', '1')
    sign_in(client, 'alice')
    audit_id = 'p_' + 'a' * 24
    monkeypatch.setattr(accounts, 'create', Mock(return_value=audit_id))
    monkeypatch.setattr(accounts, 'update', Mock())
    def inline(key, url, update):
        update(key, status='running', stage='Crawling pages (2/5)', progress=34)
        update(key, status='done', stage='Complete', progress=100)
    monkeypatch.setattr(web.jobs, 'run_inline', inline)
    response = client.post('/api/audits', json={'url': 'https://example.org/', 'private': True}, buffered=True)
    assert response.status_code == 200
    assert response.mimetype == 'application/x-ndjson'
    events = [json.loads(line) for line in response.get_data(as_text=True).splitlines()]
    assert events[0] == {'type': 'started', 'id': audit_id}
    assert {'type': 'progress', 'stage': 'Crawling pages (2/5)', 'progress': 34} in events
    assert {'type': 'finished', 'id': audit_id} in events
    web.jobs.submit.assert_not_called()


def test_vercel_explains_missing_guest_report(client, monkeypatch):
    monkeypatch.setenv('VERCEL', '1')
    response = client.get('/api/audits/guest-report-id')
    assert response.status_code == 404
    assert 'temporary Vercel storage' in response.json['error']


def test_account_google_property(client, monkeypatch):
    sign_in(client, 'alice')
    ref = Mock()
    monkeypatch.setattr(accounts, 'connection', lambda uid: ref if uid == 'alice' else None)
    row = {'refresh_enc': google._fernet().encrypt(b'test').decode(), 'scopes': google.SCOPE_GA, 'email': 'a@example.org'}
    ref.get.return_value.to_dict.return_value = row
    ref.update.side_effect = row.update
    monkeypatch.setattr(google, 'list_ga_properties', lambda sid: [{'id': '123'}])
    monkeypatch.setattr(accounts, 'recent', lambda uid: [])
    assert b'Connected' in client.get('/account').data
    headers = {'X-SiteHealth': '1'}
    path = '/api/google/default'
    assert client.post(path, json={'ga4': '123'}).status_code == 400
    assert client.post(path, headers=headers, json={'ga4': '555'}).status_code == 403
    assert client.post(path, headers=headers, json={'ga4': '123'}).status_code == 200
    assert client.get('/api/google/properties').json['default_ga4'] == '123'