"""Firebase Authentication and server-only Cloud Firestore records."""
import datetime
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from urllib.parse import urlencode

import firebase_admin
import requests
from firebase_admin import auth, credentials, firestore

from . import google


def _service_account():
    """Parsed service-account JSON from the environment, or None when absent or malformed."""
    raw = os.getenv('FIREBASE_SERVICE_ACCOUNT_JSON', '').strip()
    try:
        data = json.loads(raw) if raw else None
    except ValueError:
        return None
    ok = isinstance(data, dict) and data.get('private_key') and data.get('project_id')
    return data if ok else None


def project_id():
    """FIREBASE_PROJECT_ID, or the project the service-account JSON belongs to."""
    return os.getenv('FIREBASE_PROJECT_ID', '').strip() or (_service_account() or {}).get('project_id', '')


def configured():
    return bool(project_id()) and all(os.getenv(k, '').strip() for k in (
        'FIREBASE_WEB_API_KEY', 'FIREBASE_LOGIN_URI',
        'GOOGLE_CLIENT_ID', 'GOOGLE_CLIENT_SECRET', 'SECRET_KEY'))


def server_credentials_configured():
    if _service_account():
        return True
    path = os.getenv('GOOGLE_APPLICATION_CREDENTIALS', '').strip()
    if path and Path(path).is_file():
        return True
    if os.getenv('VERCEL') == '1':
        return False
    adc_file = (Path(os.getenv('APPDATA', str(Path.home()))) / 'gcloud' /
                'application_default_credentials.json') if os.name == 'nt' else (
                Path.home() / '.config/gcloud/application_default_credentials.json')
    return adc_file.is_file() or bool(os.getenv('K_SERVICE'))


def ready():
    return configured() and server_credentials_configured()


if ready():
    account_info = _service_account()
    credential = credentials.Certificate(account_info) if account_info else None
    firebase_admin.initialize_app(credential=credential, options={'projectId': project_id()})


def login_url(state):
    return google.AUTH_URL + '?' + urlencode({
        'client_id': os.environ['GOOGLE_CLIENT_ID'], 'redirect_uri': os.environ['FIREBASE_LOGIN_URI'],
        'response_type': 'code', 'scope': 'openid email profile', 'prompt': 'select_account', 'state': state})


def sign_in(code):
    uri = os.environ['FIREBASE_LOGIN_URI']
    response = requests.post(google.TOKEN_URL, timeout=15, data={
        'client_id': os.environ['GOOGLE_CLIENT_ID'], 'client_secret': os.environ['GOOGLE_CLIENT_SECRET'],
        'code': code, 'redirect_uri': uri, 'grant_type': 'authorization_code'})
    response.raise_for_status()
    response = requests.post('https://identitytoolkit.googleapis.com/v1/accounts:signInWithIdp',
        params={'key': os.environ['FIREBASE_WEB_API_KEY']}, timeout=15, json={
            'requestUri': uri, 'returnSecureToken': True,
            'postBody': urlencode({'providerId': 'google.com', 'id_token': response.json()['id_token']})})
    response.raise_for_status()
    token = response.json()['idToken']
    claims = auth.verify_id_token(token, check_revoked=True)
    if not claims.get('email_verified') or claims['firebase']['sign_in_provider'] != 'google.com':
        raise ValueError('Verified Google identity required')
    cookie = auth.create_session_cookie(token, expires_in=datetime.timedelta(days=5))
    user(claims['uid']).set({'email': claims['email'], 'name': claims.get('name', ''),
                             'last_login': firestore.SERVER_TIMESTAMP}, merge=True)
    return cookie


def identity(cookie):
    return auth.verify_session_cookie(cookie, check_revoked=True)


def user(uid):
    if not uid or '/' in uid:
        raise ValueError('Invalid user')
    return firestore.client().collection('users').document(uid)


def connection(uid):
    return user(uid).collection('connections').document('google')


def audits(uid):
    return user(uid).collection('audits')


def create(uid, url):
    key = 'p_' + secrets.token_urlsafe(18)
    audits(uid).document(key).create(dict(id=key, url=url, created_at=time.time(), status='queued',
                                          progress=0, stage='Queued', error=None, score=None))
    return key


def update(uid, key, **fields):
    doc = audits(uid).document(key)
    result = fields.pop('result', None)
    if result is None:
        doc.update(fields)
        return
    # Keep list queries lightweight and each Firestore document below 1 MiB.
    data = gzip.compress(json.dumps(result).encode())
    chunks = [data[i:i+800000] for i in range(0, len(data), 800000)]
    batch = firestore.client().batch()
    for i, chunk in enumerate(chunks):
        batch.set(doc.collection('report').document(str(i)), {'data': chunk})
    batch.update(doc, dict(fields, chunks=len(chunks)))
    source = doc.get()
    batch.set(user(uid).collection('sites').document(_site(source.get('url')))
              .collection('scores').document(key),
              {'id': key, 'created_at': source.get('created_at'), 'score': fields['score']})
    batch.commit()


def _site(url):
    return hashlib.sha256(url.encode()).hexdigest()


def _latest(collection, limit):
    return [doc.to_dict() for doc in collection.order_by('created_at', direction='DESCENDING').limit(limit).stream()]


def recent(uid):
    return _latest(audits(uid), 50)


def history(uid, url):
    return _latest(user(uid).collection('sites').document(_site(url)).collection('scores'), 12)[::-1]


def private(key):
    return bool(re.fullmatch(r'p_[A-Za-z0-9_-]{24}', key))


def get(uid, key):
    if not uid or not private(key):
        return None
    doc = audits(uid).document(key)
    row = doc.get().to_dict()
    if not row:
        return None
    row['result'] = None
    if row.get('chunks'):
        parts = doc.collection('report')
        data = b''.join(parts.document(str(i)).get().get('data') for i in range(row['chunks']))
        row['result'] = json.loads(gzip.decompress(data))
    elif row['status'] in ('running', 'queued') and time.time() - row['created_at'] > 3600:
        row.update(status='failed', error='Audit timed out. Please run another audit.')
    return row