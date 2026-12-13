"""Trusted Auth0 My Account API transport and user-bound account selection.

The host must obtain the My Account bearer for the same authenticated session
and supply an independent verifier for it. Never register this as an agent tool.
"""

import secrets
import sqlite3
import time
from contextlib import closing
from urllib.parse import quote, urlsplit

import requests


class ConnectedAccountsError(RuntimeError):
    """A sanitized connected-account failure."""

    def __init__(self, message, *, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class ConnectedAccounts:
    def __init__(self, issuer, api_validator, account_validator, redirect_uri, *, timeout=5, http=requests):
        parsed = urlsplit(issuer) if isinstance(issuer, str) else None
        if (
            not parsed
            or parsed.scheme != 'https'
            or not parsed.hostname
            or parsed.netloc != parsed.hostname
            or not parsed.hostname.endswith('.auth0.com')
            or parsed.path != '/'
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError('A valid Auth0 issuer is required.')
        redirect = urlsplit(redirect_uri) if isinstance(redirect_uri, str) else None
        if not redirect or redirect.scheme != 'https' or not redirect.hostname or redirect.fragment:
            raise ValueError('An HTTPS callback URL is required.')
        if not all(callable(getattr(v, 'verify', None)) for v in (api_validator, account_validator)):
            raise ValueError('Trusted token validators are required.')
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            raise ValueError('Invalid timeout.')
        self._issuer, self._api_validator, self._account_validator = issuer, api_validator, account_validator
        self._redirect, self._timeout = redirect_uri, timeout
        self._http = http

    def _identity(self, api_token, account_token):
        try:
            user = self._api_validator.verify(api_token)
            account_user = self._account_validator.verify(account_token)
            if (
                not isinstance(user.subject, str)
                or not user.subject
                or user.subject != account_user.subject
                or user.issuer != self._issuer
                or account_user.issuer != self._issuer
            ):
                raise ConnectedAccountsError('Account identity mismatch.')
            return user
        except ConnectedAccountsError:
            raise
        except Exception:
            raise ConnectedAccountsError('Account identity verification failed.') from None

    def _request(self, method, path, token, *, body=None, params=None, no_content=False, success_codes=(200,)):
        try:
            response = self._http.request(
                method,
                self._issuer + 'me/v1/connected-accounts/' + path,
                headers={'Authorization': 'Bearer ' + token},
                json=body,
                params=params,
                timeout=self._timeout,
                allow_redirects=False,
            )
            if no_content and response.status_code == 204:
                return None
            if response.status_code not in success_codes or no_content:
                delay = None
                if response.status_code == 429:
                    value = response.headers.get('Retry-After')
                    if isinstance(value, str):
                        delay = int(value) if value.isascii() and value.isdigit() and len(value) <= 6 else float('inf')
                raise ConnectedAccountsError(
                    'Connected Accounts request failed.', status=response.status_code, retry_after=delay
                )
            data = response.json()
            if not isinstance(data, dict):
                raise ConnectedAccountsError('Invalid Connected Accounts response.')
            return data
        except ConnectedAccountsError:
            raise
        except Exception:
            raise ConnectedAccountsError('Connected Accounts service unavailable.') from None

    def list_connections(self, api_token, account_token):
        """List the current user's connected provider connections."""
        self._identity(api_token, account_token)
        items = self._request('GET', 'connections', account_token).get('connections')
        if not isinstance(items, list) or len(items) > 1000:
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        clean = []
        for item in items:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get('name'), str)
                or not item['name'].strip()
                or not isinstance(item.get('strategy'), str)
                or not item['strategy'].strip()
                or not isinstance(item.get('scopes'), list)
                or any(not isinstance(scope, str) for scope in item['scopes'])
            ):
                raise ConnectedAccountsError('Invalid Connected Accounts response.')
            clean.append({key: item[key] for key in ('name', 'strategy', 'scopes')})
        if len({item['name'] for item in clean}) != len(clean):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        return clean

    def list_accounts(self, api_token, account_token, connection=None):
        """List the verified user's accounts, optionally restricted to one connection."""
        self._identity(api_token, account_token)
        if connection is not None:
            self._validate(connection)
        params = {'connection': connection} if connection is not None else None
        result = self._request('GET', 'accounts', account_token, params=params)
        accounts = result.get('accounts')
        if not isinstance(accounts, list) or len(accounts) > 1000 or result.get('next'):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        clean = []
        for item in accounts:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get('connection'), str)
                or not item['connection']
                or (connection is not None and item['connection'] != connection)
                or not isinstance(item.get('id'), str)
                or not item['id']
                or not isinstance(item.get('scopes'), list)
                or any(not isinstance(scope, str) for scope in item['scopes'])
            ):
                raise ConnectedAccountsError('Invalid Connected Accounts response.')
            clean.append({key: item[key] for key in ('id', 'connection', 'scopes')})
            if item.get('access_type') in ('online', 'offline'):
                clean[-1]['access_type'] = item['access_type']
        if len({item['id'] for item in clean}) != len(clean):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        return clean

    def delete_account(self, api_token, account_token, account_id):
        """Disconnect an account for the independently verified current user.

        The host must authorize the user's intent and discard any cached provider
        tokens even when the request outcome is uncertain.
        """
        self._identity(api_token, account_token)
        self._validate(account_id)
        if account_id in ('.', '..') or any(c in account_id for c in '/\\%') or any(ord(c) < 32 for c in account_id):
            raise ValueError('Invalid Connected Accounts input.')
        self._request('DELETE', 'accounts/' + quote(account_id, safe=''), account_token, no_content=True)

    def select_unique(self, api_token, account_token, connection, account_id, required_scopes=()):
        """Prove ownership and avoid ambiguous provider exchange selection.

        Auth0's exchange accepts a login_hint, but My Account's documented
        account response does not establish a trustworthy mapping to that hint.
        Thus exchange is safe only when exactly one account uses this connection.
        """
        self._validate(account_id)
        accounts = self.list_accounts(api_token, account_token, connection)
        if len(accounts) != 1 or accounts[0]['id'] != account_id:
            raise ConnectedAccountsError(
                'Account missing, unauthorized, or ambiguous; reconnect or select another connection.'
            )
        if not set(required_scopes).issubset(accounts[0]['scopes']):
            raise ConnectedAccountsError('Connection needs additional consent.')
        return accounts[0]

    def initiate(self, api_token, account_token, connection, scopes):
        """Return trusted session data for storage; expose only connect URL to user."""
        user = self._identity(api_token, account_token)
        self._validate(connection)
        if not isinstance(scopes, list) or not scopes or any(not isinstance(x, str) or not x for x in scopes):
            raise ValueError('Valid provider scopes are required.')
        state = secrets.token_urlsafe(32)
        data = self._request(
            'POST',
            'connect',
            account_token,
            body={
                'connection': connection,
                'redirect_uri': self._redirect,
                'state': state,
                'scopes': scopes,
            },
            success_codes=(200, 201),
        )
        connect_uri = data.get('connect_uri')
        if not isinstance(connect_uri, str):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        uri = urlsplit(connect_uri)
        params = data.get('connect_params')
        if (
            uri.scheme != 'https'
            or uri.netloc != urlsplit(self._issuer).netloc
            or uri.query
            or uri.fragment
            or not isinstance(params, dict)
            or not isinstance(params.get('ticket'), str)
            or not params['ticket']
            or not isinstance(data.get('auth_session'), str)
            or not data['auth_session']
            or type(data.get('expires_in')) is not int
            or not 0 < data['expires_in'] <= 3600
        ):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        return {
            'subject': user.subject,
            'state': state,
            'auth_session': data['auth_session'],
            'connect_uri': data['connect_uri'],
            'ticket': params['ticket'],
            'expires_in': data['expires_in'],
        }

    def complete(self, api_token, account_token, *, auth_session, connect_code):
        """Complete after the host atomically claims and checks stored state/expiry."""
        self._identity(api_token, account_token)
        self._validate(auth_session)
        self._validate(connect_code)
        result = self._request(
            'POST',
            'complete',
            account_token,
            body={
                'auth_session': auth_session,
                'connect_code': connect_code,
                'redirect_uri': self._redirect,
            },
            success_codes=(200, 201),
        )
        if not isinstance(result.get('id'), str) or not result['id'] or not isinstance(result.get('connection'), str):
            raise ConnectedAccountsError('Invalid Connected Accounts response.')
        return {'id': result['id'], 'connection': result['connection']}

    @staticmethod
    def _validate(value):
        if not isinstance(value, str) or not value.strip() or len(value) > 8192:
            raise ValueError('Invalid Connected Accounts input.')


class ConnectionWorkflow:
    """SQLite-backed single-use consent state for a trusted application host."""

    def __init__(self, client, database_path):
        self._client, self._path = client, str(database_path)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute(
                'CREATE TABLE IF NOT EXISTS auth0_connections ('
                'state TEXT PRIMARY KEY, subject TEXT NOT NULL, session TEXT NOT NULL, '
                'connection TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL)'
            )

    def initiate(self, api_token, account_token, connection, scopes):
        return self.begin(api_token, account_token, connection, scopes)[0]

    def begin(self, api_token, account_token, connection, scopes):
        """Return the consent URL and state so the host can route the callback."""
        from urllib.parse import urlencode

        started_at = time.time()
        result = self._client.initiate(api_token, account_token, connection, scopes)
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute(
                'INSERT INTO auth0_connections VALUES (?, ?, ?, ?, ?, ?)',
                (
                    result['state'],
                    result['subject'],
                    result['auth_session'],
                    connection,
                    started_at + result['expires_in'],
                    'pending',
                ),
            )
        return result['connect_uri'] + '?' + urlencode({'ticket': result['ticket']}), result['state']

    def complete(self, api_token, account_token, state, connect_code):
        self._client._validate(state)
        principal = self._client._identity(api_token, account_token)
        with closing(sqlite3.connect(self._path, timeout=10)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute(
                'SELECT subject, session, connection, expires, status FROM auth0_connections WHERE state=?', (state,)
            ).fetchone()
            if row is None or row[0] != principal.subject or row[3] <= time.time() or row[4] != 'pending':
                raise ConnectedAccountsError('Connection request invalid or expired.')
            db.execute("UPDATE auth0_connections SET status='claimed' WHERE state=?", (state,))
        try:
            result = self._client.complete(api_token, account_token, auth_session=row[1], connect_code=connect_code)
            if result['connection'] != row[2]:
                raise ConnectedAccountsError('Connected account did not match request.')
        except Exception:
            # A consumed one-time code or uncertain transport outcome must not be retried.
            raise ConnectedAccountsError('Connection completion failed; start a new request.') from None
        with closing(sqlite3.connect(self._path)) as db, db:
            db.execute("UPDATE auth0_connections SET status='completed' WHERE state=? AND status='claimed'", (state,))
        return result
