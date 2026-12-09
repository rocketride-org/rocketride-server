# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Shared Google Workspace credential and request machinery — the ONE copy.

Every Google Workspace tool service (gmail, sheets, docs, calendar, drive)
declares a :class:`GoogleService` profile and calls through these functions.
This file owns everything that guards credentials and requests:

- credential construction (service-account and user OAuth) with a validated
  ``token_uri`` (Google hosts only) and a validated broker refresh URL
  (https + trusted broker hosts, plus the server's ``RR_OAUTH_BROKER_URL``
  host for self-hosted, handed to the task as ``--oauth-broker``);
- the broker-backed ``refresh()`` that fails loud on HTTP rejection,
  connection errors, malformed bodies, and 200s without an access token,
  and clears a stale expiry so a fresh token is never re-refreshed per call;
- scope diagnostics (:func:`token_scope_report`) shared by ``validateConfig``,
  ``check_connection``, and ``build_service`` so the three checks cannot drift;
- request execution with exponential backoff on 429/5xx and on rate-limit
  403s (parsed from the structured error body), plus the same backoff for
  status-less transport faults on reads only, all on a per-thread transport
  (httplib2 is not thread safe under parallel agent tool calls); permission
  403s, non-transport errors, and lost mutations fail fast with an
  agent-readable message.

Per-service subpackages keep only their tool functions and response cleaners,
and bind these functions via ``functools.partial`` (see e.g. ``sheets/client.py``).
"""

from __future__ import annotations

import base64
import binascii
import functools
import json
import threading
import time as _time
import urllib.request
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from http.client import HTTPException as _HTTPException
from typing import Any
from urllib.parse import urlparse

from hosting import oauth_broker_url

_G = 'https://www.googleapis.com/auth'


@dataclass(frozen=True)
class GoogleService:
    """Profile of one Google Workspace service consuming the shared machinery.

    ``superset_scopes``: granted scopes that implicitly satisfy any request for
    this service (e.g. a Sheets write grant covers a readonly node); a literal
    membership check would otherwise false-error when a broader grant exists.
    """

    product: str  # human label used in error messages, e.g. 'Google Sheets'
    api: str  # discovery service name, e.g. 'sheets'
    version: str  # discovery service version, e.g. 'v4'
    superset_scopes: frozenset[str] = field(default_factory=frozenset)


# Hosts the token-refresh POST may target. The token payload is untrusted (it
# rides in saved pipes and broker responses); a token-supplied refresh URL is
# honored only if it is https and its host is one of these, so a tampered token
# can never redirect the refresh_token to an attacker host. A self-hosted
# deployment adds its own broker host with the server's RR_OAUTH_BROKER_URL,
# which the task receives on its command line (hosting.oauth_broker_url).
_BROKER_HOSTS = frozenset({'oauth2.rocketride.ai', 'oauth.rocketride.ai'})

# Google's OAuth2 token endpoints. token_uri rides in the saved token (untrusted);
# the standard-credentials refresh POSTs the refresh_token there, so only Google's
# own hosts are accepted — a tampered token can't redirect credentials elsewhere.
_GOOGLE_TOKEN_HOSTS = frozenset({'oauth2.googleapis.com', 'accounts.google.com'})

# HTTP status codes worth retrying (rate-limit + transient server errors).
_RETRY_STATUSES = {429, 500, 502, 503, 504}


def resolve_refresh_url(svc: GoogleService, token_url: object) -> str | None:
    """Validate a token-supplied refresh URL against the trusted broker hosts.

    Returns the URL when it is https and its host is a known broker host
    (built-in or the server's RR_OAUTH_BROKER_URL host). Returns None when the token
    carries no URL. Raises ValueError for any other value so a tampered token
    fails loud instead of silently posting credentials elsewhere.
    """
    if not token_url:
        return None
    if not isinstance(token_url, str):
        raise ValueError(f'{svc.product} token oauth_server_url must be a string')

    allowed = set(_BROKER_HOSTS)
    broker = oauth_broker_url()
    if broker:
        broker_host = urlparse(broker).hostname
        if not broker_host:
            # A schemeless value ("broker.example.com") parses with no hostname;
            # treat it as a bare host instead of silently dropping the allowlist entry.
            broker_host = urlparse('//' + broker).hostname
        if broker_host:
            allowed.add(broker_host.lower())

    parsed = urlparse(token_url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.hostname.lower() not in allowed:
        raise ValueError(
            f'{svc.product} token refresh URL {token_url!r} is not a trusted OAuth broker '
            '(expected https and one of: ' + ', '.join(sorted(allowed)) + '). '
            'Reconnect your Google account; for a self-hosted broker, the operator sets RR_OAUTH_BROKER_URL '
            'on the RocketRide server.'
        )
    return token_url


def resolve_token_uri(svc: GoogleService, token_uri: object) -> str:
    """Return a trusted Google token endpoint, or raise for a tampered value.

    Defaults to Google's standard endpoint when absent. Any present value must be
    https with a Google token host, else ValueError (fail loud, never silently POST
    the refresh_token to an attacker host).
    """
    default = 'https://oauth2.googleapis.com/token'
    if not token_uri:
        return default
    if not isinstance(token_uri, str):
        raise ValueError(f'{svc.product} token_uri must be a string')
    parsed = urlparse(token_uri)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.hostname.lower() not in _GOOGLE_TOKEN_HOSTS:
        raise ValueError(
            f'{svc.product} token_uri {token_uri!r} is not a trusted Google OAuth endpoint '
            '(expected https and one of: ' + ', '.join(sorted(_GOOGLE_TOKEN_HOSTS)) + '). '
            'Reconnect your Google account.'
        )
    return token_uri


def _parsed_error_body(exc: Exception) -> dict:
    """Return the JSON error body's ``error`` object, or ``{}`` if absent/malformed."""
    content = getattr(exc, 'content', b'') or b''
    if isinstance(content, bytes):
        content = content.decode('utf-8', 'replace')
    try:
        error = json.loads(content).get('error')
        return error if isinstance(error, dict) else {}
    except (ValueError, AttributeError, TypeError):
        return {}


def _structured_errors(exc: Exception) -> list[dict]:
    """Parse the JSON error body's reason-carrying entries, in either Google error shape.

    Legacy Discovery-style APIs (Gmail, Drive) carry ``error.errors[]``, each item
    already holding a ``reason`` (e.g. ``accessNotConfigured``). One Platform APIs
    (Sheets, Docs) carry no ``errors[]`` at all — the reason instead lives in a
    ``google.rpc.ErrorInfo`` entry inside ``error.details[]`` (e.g. ``reason:
    'SERVICE_DISABLED'``). Returns whichever shape is present, or ``[]`` if the
    body has neither (or is absent/malformed).
    """
    error = _parsed_error_body(exc)
    legacy = [e for e in (error.get('errors') or []) if isinstance(e, dict)]
    if legacy:
        return legacy
    return [
        d
        for d in (error.get('details') or [])
        if isinstance(d, dict) and d.get('@type') == 'type.googleapis.com/google.rpc.ErrorInfo'
    ]


def _error_reason_code(exc: Exception) -> str | None:
    """The first structured reason code verbatim (e.g. 'accessNotConfigured'), if present.

    Google distinguishes ``accessNotConfigured`` (API disabled on the project),
    ``forbidden`` (permission), and ``rateLimitExceeded``/``quotaExceeded`` under the
    same HTTP 403 — the reason code is what actually names the fix. Legacy APIs
    carry it in ``error.errors[].reason``; One Platform APIs carry it in an
    ``error.details[]`` ErrorInfo's ``reason`` (SCREAMING_SNAKE_CASE, e.g.
    ``SERVICE_DISABLED``), and when even that detail is absent this falls back to
    the coarser gRPC ``error.status`` (e.g. ``PERMISSION_DENIED``).
    """
    for e in _structured_errors(exc):
        if e.get('reason'):
            return str(e['reason'])
    status = _parsed_error_body(exc).get('status')
    return str(status) if status else None


def _is_rate_limit_403(exc: Exception) -> bool:
    """True when a 403 is a transient rate/quota limit (safe to retry) vs a permission error."""
    status = getattr(getattr(exc, 'resp', None), 'status', None)
    if not status or int(status) != 403:
        return False
    rate_reasons = {'ratelimitexceeded', 'userratelimitexceeded', 'quotaexceeded'}
    structured = _structured_errors(exc)
    # Prefer the structured error body over substring matching. Normalize away
    # underscores so One Platform's SCREAMING_SNAKE_CASE ErrorInfo reasons (e.g.
    # 'RATE_LIMIT_EXCEEDED') match the legacy camelCase set above.
    if structured:
        reasons = {str(e.get('reason', '')).lower().replace('_', '') for e in structured}
        return bool(reasons & rate_reasons)
    # Fallback for non-JSON bodies, transport-level wrappers, and any reason
    # taxonomy _structured_errors doesn't recognize (e.g. a details[] entry
    # whose @type isn't ErrorInfo) — keep this even as the parser above grows,
    # since it is the only path a shape neither branch above covers still hits.
    content = getattr(exc, 'content', b'') or b''
    if isinstance(content, bytes):
        content = content.decode('utf-8', 'replace')
    blob = (str(getattr(exc, 'reason', '') or '') + ' ' + content).lower()
    return any(reason in blob for reason in rate_reasons)


def _decode_blob(value: str) -> str:
    """Return text from a raw string or a base64 ``data:`` URL (serviceKey/userAuth fields)."""
    if not value:
        raise ValueError('missing credential value')
    if value.startswith('data:'):
        _, _, payload = value.partition(',')
        try:
            return base64.b64decode(payload).decode('utf-8')
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f'could not decode data-url credential: {exc}') from exc
    return value


def access_spec(spec_name: str):
    """Return the ``nodes.core.google_access`` AccessSpec named ``spec_name`` (deferred: engine-path import)."""
    from nodes.core import google_access

    return getattr(google_access, spec_name)


def _missing_scopes(svc: GoogleService, granted: set[str], required: list[str]) -> list[str]:
    """Required scopes not covered by the granted set (superset-aware).

    Two layers of implication: the service's own superset scopes (e.g. the
    full-mailbox or full-drive scope covers every tier), then the shared
    ``google_access.missing_scopes`` rules (gmail.modify covers
    gmail.readonly, a writable scope covers its ``.readonly`` counterpart —
    the #1548 upgrade, applied here so all five services get it).
    """
    if granted & svc.superset_scopes:
        return []
    from nodes.core.google_access import missing_scopes

    return missing_scopes(granted, required)


def token_scope_report(svc: GoogleService, cfg: dict, required: list[str]) -> tuple[set[str], bool, list[str]]:
    """Decode the config's userAuth token and report (granted, covered, missing) for ``required``.

    The single source of truth for scope diagnostics: ``IGlobal.validateConfig``,
    ``IInstance.check_connection``, and ``build_service`` all judge scopes through
    this function so the three checks cannot drift. An absent token or a token
    without a scope field yields (granted, True, []) — nothing to judge. Raises
    ValueError when the token payload is malformed.
    """
    token_str = str(cfg.get('userAuth') or '').strip()
    if not token_str:
        return set(), True, []
    info = json.loads(_decode_blob(token_str))
    granted = {s for s in (info.get('scope') or '').split() if s}
    if not granted:
        return granted, True, []
    missing = _missing_scopes(svc, granted, required)
    return granted, not missing, missing


class _BrokerCredentials:  # real base class is google.oauth2.credentials.Credentials
    """User credentials whose refresh goes through the RocketRide OAuth broker.

    Broker-issued tokens carry no client_id/client_secret (those belong to the
    broker's Google app), so google-auth's own refresh cannot work; refresh()
    POSTs the refresh_token to the validated broker URL instead. Defined at
    module scope (mixed into the real Credentials class in build_service) so
    the refresh logic is unit-testable independently of credential building.
    """

    _broker_url: 'str | None' = None
    _product: str = ''
    # The opener the refresh POSTs through (``_broker_opener``), built once with the credentials
    _opener: Any = None

    def refresh(self, request: object) -> None:  # type: ignore[override]
        import datetime as _dt
        import urllib.error as _uerr
        import urllib.request as _req

        import google.auth.exceptions as _gae

        if not self._broker_url or not self.refresh_token:
            raise _gae.RefreshError(
                f'{self._product} access token has expired. Please reconnect your Google account in the node settings.'
            )
        body = json.dumps({'refresh_token': self.refresh_token}).encode()
        req = _req.Request(
            self._broker_url,
            data=body,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            # The refresh token goes through the credentials' own opener, never a proxy the
            # environment names
            with self._opener.open(req, timeout=10) as resp:
                raw = resp.read().decode()
            data = json.loads(raw)
        except _uerr.HTTPError as exc:
            # HTTPError subclasses URLError: catch it first so a broker
            # rejection (401/500/...) is not misreported as unreachable.
            raise _gae.RefreshError(
                f'{self._product} token refresh was rejected by the broker (HTTP {exc.code}). '
                'Please reconnect your Google account.'
            ) from exc
        except _uerr.URLError as exc:
            raise _gae.RefreshError(
                f'{self._product} token refresh failed (broker unreachable: {exc}). '
                'Please reconnect your Google account.'
            ) from exc
        except OSError as exc:
            # e.g. a socket timeout raised from resp.read(); URLError is
            # a subclass of OSError so this branch must follow it.
            raise _gae.RefreshError(
                f'{self._product} token refresh failed (connection error during broker request: {exc}). '
                'Please reconnect your Google account.'
            ) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise _gae.RefreshError(
                f'{self._product} token refresh returned a malformed response. Please reconnect your Google account.'
            ) from exc
        token = data.get('access_token') if isinstance(data, dict) else None
        if not token:
            # A 200 without an access token is a broker contract violation;
            # keeping the stale token would just fail again downstream.
            raise _gae.RefreshError(
                f'{self._product} token refresh returned no access token. Please reconnect your Google account.'
            )
        # Validate the expiry BEFORE committing the token: a garbage
        # expiry_date must surface as RefreshError, not leave the credentials
        # half-updated (new token, stale expiry) via TypeError/OverflowError.
        ms = data.get('expiry_date')
        expiry = None
        if ms:
            try:
                expiry = _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc).replace(tzinfo=None)
            except (TypeError, ValueError, OverflowError, OSError) as exc:
                raise _gae.RefreshError(
                    f'{self._product} token refresh returned an invalid expiry_date ({ms!r}). '
                    'Please reconnect your Google account.'
                ) from exc
        self.token = token
        # A missing expiry must clear the old (past) value, or the fresh token
        # would look expired and re-POST to the broker on every call; None
        # means "not expiring" to google-auth.
        self.expiry = expiry


def _make_broker_credentials(svc: GoogleService, broker_url: 'str | None', **kwargs: Any):
    """Build a Credentials subclass instance whose refresh() uses the broker."""
    from google.oauth2.credentials import Credentials

    cls = type('BrokerCredentials', (_BrokerCredentials, Credentials), {})
    creds = cls(**kwargs)
    creds._broker_url = broker_url
    creds._product = svc.product
    if broker_url:
        creds._opener = _broker_opener()
    return creds


def _broker_opener() -> Any:
    """The opener a broker refresh POSTs through: no proxy from the environment, the system's trust store.

    ``urllib.request.urlopen`` would build one that follows HTTP_PROXY and
    HTTPS_PROXY, and the refresh token is a credential: it goes to the broker
    and nowhere else. The broker can be an installation's own (the server's
    RR_OAUTH_BROKER_URL), behind a CA only the system trusts, so the opener
    keeps the system's trust store, as ``urlopen`` did. Built once per
    credentials; urllib keeps no connection open between requests, so there
    is nothing to close.
    """
    import urllib.request as _req

    from ai.common.utils.outbound import requests_kwargs, ssl_context

    # The system's store, as before, with the operator's outbound CA beside it. ProxyHandler({}) keeps the
    # environment's proxies out; the operator's outbound proxy, when the install names one, is the only one added
    context = ssl_context(system_store=True)
    opener = _req.build_opener(_req.ProxyHandler({}), _req.HTTPSHandler(context=context))
    proxies = requests_kwargs().get('proxies')
    if not proxies:
        return opener
    if any(url.lower().startswith('https://') for url in proxies.values()):
        # urllib opens no TLS to a proxy: it would send the CONNECT, and the proxy's credentials, in clear
        # to a proxy that expects TLS. The refresh goes direct instead, and says so once
        _warn_once(
            'tool_google_workspace: the outbound proxy is an https:// proxy, which the token refresh (urllib) '
            'cannot reach without sending its credentials in clear; the refresh goes direct'
        )
        return opener
    opener.add_handler(_OperatorProxyHandler(proxies))
    return opener


class _OperatorProxyHandler(urllib.request.ProxyHandler):
    """
    The operator's outbound proxy for every request, whatever the environment's NO_PROXY names.

    urllib's own handler skips the proxy for a host its environment lists in NO_PROXY (``proxy_bypass``);
    a node reads nothing from the environment, so this one never does. Otherwise it is urllib's.
    """

    def proxy_open(self, req: Any, proxy: str, type: str) -> Any:  # noqa: A002 (urllib's own name)
        """Send through the proxy, as urllib does, with no NO_PROXY check."""
        import base64
        from urllib.parse import unquote

        orig_type = req.type
        proxy_type, user, password, hostport = urllib.request._parse_proxy(proxy)
        if proxy_type is None:
            proxy_type = orig_type
        if user and password:
            creds = base64.b64encode(f'{unquote(user)}:{unquote(password)}'.encode()).decode('ascii')
            req.add_header('Proxy-authorization', 'Basic ' + creds)
        req.set_proxy(unquote(hostport), proxy_type)
        if orig_type == proxy_type or orig_type == 'https':
            return None
        return self.parent.open(req, timeout=req.timeout)


def build_service(svc: GoogleService, auth_type: str, cfg: dict, scopes: list[str]) -> Any:
    """Build a discovery service for ``svc`` from node config, scoped to ``scopes``.

    ``auth_type`` selects service-account (serviceKey + optional adminEmail for
    domain-wide delegation) or user OAuth (userAuth token JSON).
    """
    from googleapiclient.discovery import build

    if auth_type == 'user':
        import datetime as _dt

        from google.oauth2.credentials import Credentials

        info = json.loads(_decode_blob(cfg.get('userAuth') or ''))
        access_token = info.get('access_token') or info.get('token') or ''
        refresh_token = info.get('refresh_token')
        client_id = info.get('client_id')
        client_secret = info.get('client_secret')
        token_uri = resolve_token_uri(svc, info.get('token_uri'))
        # Untrusted input: reject any refresh URL not pointing at a known broker.
        oauth_server_url = resolve_refresh_url(svc, info.get('oauth_server_url'))
        expiry_date_ms = info.get('expiry_date')

        expiry: '_dt.datetime | None' = None
        if expiry_date_ms:
            expiry = _dt.datetime.fromtimestamp(expiry_date_ms / 1000, tz=_dt.timezone.utc).replace(tzinfo=None)

        _granted, scopes_covered, missing = token_scope_report(svc, cfg, scopes)
        if not scopes_covered:
            raise ValueError(
                f'{svc.product}: your Google account authorization is missing required scopes '
                'for the selected access tier. Please disconnect and reconnect your '
                f'Google account. Missing: {", ".join(missing)}'
            )

        if client_id and client_secret:
            # Standard Google OAuth2 credentials: the library handles refresh automatically.
            creds = Credentials(
                token=access_token,
                refresh_token=refresh_token,
                token_uri=token_uri,
                client_id=client_id,
                client_secret=client_secret,
                scopes=scopes,
            )
            if expiry is not None:
                creds.expiry = expiry
        else:
            # Fail fast: if the token is already expired and there is no refresh path
            # (no broker URL and no client credentials), the first API call would fail
            # with a cryptic RefreshError. Surface a clear message now.
            now = _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
            if expiry is not None and expiry < now and not oauth_server_url:
                raise ValueError(
                    f'{svc.product} access token has expired. '
                    'Please reconnect your Google account in the node settings.'
                )
            # Broker-issued token: client_id/client_secret belong to the broker's Google app
            # and are never embedded in the token. refresh() goes to the broker instead
            # of Google directly (see _BrokerCredentials at module scope).
            creds = _make_broker_credentials(
                svc,
                oauth_server_url,
                token=access_token,
                refresh_token=refresh_token,
                token_uri=token_uri,
                client_id=None,
                client_secret=None,
                scopes=scopes,
            )
            if expiry is not None:
                creds.expiry = expiry
    else:
        from google.oauth2 import service_account

        info = json.loads(_decode_blob(cfg.get('serviceKey') or ''))
        creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
        admin_email = (cfg.get('adminEmail') or '').strip()
        if admin_email:
            # Domain-wide delegation: act as the named user.
            creds = creds.with_subject(admin_email)

    # The service's own transport, built here rather than by build(credentials=...), whose
    # transport would follow the environment's proxy and trust-root variables. It carries
    # the timeout and redirect handling googleapiclient's build_http() gives one.
    import socket

    import google_auth_httplib2

    timeout = socket.getdefaulttimeout()
    http = _new_http(timeout if timeout is not None else _DEFAULT_HTTP_TIMEOUT_SEC)
    try:
        # 308 is a resumable upload's "Resume Incomplete", not a redirect to follow
        http.redirect_codes = http.redirect_codes - {308}
    except AttributeError:
        pass
    authorized = google_auth_httplib2.AuthorizedHttp(creds, http=http)
    return build(svc.api, svc.version, http=authorized, cache_discovery=False)


# A worker thread's cache is bounded rather than open ended: an unbounded map
# would pin an AuthorizedHttp, and the sockets it holds, for every credential the
# thread had ever seen. Weak keys would not bound it either, because the cached
# AuthorizedHttp keeps a strong reference to its own credentials, so a weakly
# held key can never be collected while its entry is stored. One caller's
# credentials are one per access tier, so the bound is rarely reached.
_TRANSPORT_CACHE_MAX = 8

# googleapiclient's build_http() gives the service transport a timeout (its own
# DEFAULT_HTTP_TIMEOUT_SEC, or the global socket timeout when one is set). A bare
# httplib2.Http() defaults to timeout=None, so rebuilding the transport without
# carrying that over would let a hung connection block its worker thread forever
# — and a read that never returns never raises, so the retry below never fires.
_DEFAULT_HTTP_TIMEOUT_SEC = 60


def _close_transport(http: Any) -> None:
    """Release the sockets an evicted transport still holds, best effort."""
    inner = getattr(http, 'http', None)
    close = getattr(inner, 'close', None)
    if close is None:
        return
    try:
        close()
    except Exception:  # noqa: BLE001 - eviction must never fail a live request
        pass


def _ca_certs() -> str:
    """The trust roots a Google API transport is built with: certifi's, else httplib2's own, never HTTPLIB2_CA_CERTS.

    These transports reach Google's own public hosts only (the APIs and
    Google's token endpoints), so certifi's roots are enough, and they are
    the ones httplib2 itself picks when the environment names none. The
    broker refresh, which can reach an installation's own server, keeps the
    system's trust store instead (``_broker_opener``).
    """
    try:
        import certifi

        return certifi.where()
    except ImportError:
        from httplib2 import certs

        return certs.BUILTIN_CA_CERTS


@functools.lru_cache(maxsize=None)
def _warn_once(message: str) -> None:
    """Say a warning once per process, however many transports (one per thread and credential) run into it.

    Memoised on the message, a fixed sentence that carries nothing of a caller's.
    """
    from rocketlib import warning

    warning(message)


def _proxy_info() -> Any:
    """
    The operator's outbound proxy as httplib2 takes one, or None.

    httplib2 speaks to an http:// proxy only, through PySocks (in the node's requirements). It cannot
    open TLS to the proxy itself, so an https:// proxy is not applied to this transport, nor any proxy
    where PySocks is missing; it then goes direct, as before, and a warning says so once per process.
    """
    from urllib.parse import unquote, urlsplit

    import httplib2
    from ai.common.utils.outbound import current

    outbound = current()
    if outbound is None or not outbound.proxy:
        return None
    parts = urlsplit(outbound.proxy)
    if parts.scheme != 'http':
        _warn_once(
            'tool_google_workspace: the outbound proxy is an https:// proxy, which the Google API transport '
            '(httplib2) cannot reach; its requests go direct'
        )
        return None
    if getattr(httplib2, 'socks', None) is None:
        _warn_once(
            'tool_google_workspace: the Google API transport (httplib2) takes a proxy only through PySocks, '
            'which is not installed; its requests go direct'
        )
        return None
    user, _, password = outbound.proxy_auth.partition(':')
    return httplib2.ProxyInfo(
        httplib2.socks.PROXY_TYPE_HTTP,
        parts.hostname,
        parts.port or 80,
        proxy_user=unquote(user) or None,
        proxy_pass=unquote(password) or None,
    )


def _new_http(timeout: float) -> Any:
    """An httplib2 transport that reads nothing from the environment: the operator's proxy and CA, or none."""
    import httplib2

    from ai.common.utils.outbound import requests_kwargs

    # certifi's roots, as before, or a bundle of them with the operator's outbound CA
    ca_certs = requests_kwargs().get('verify') or _ca_certs()
    return httplib2.Http(timeout=timeout, proxy_info=_proxy_info(), ca_certs=ca_certs)


class ThreadTransports:
    """One caller's request transports: one per worker thread and credential, all closed when the caller ends.

    googleapiclient services carry one httplib2 transport and every request
    built from a service inherits it. httplib2 is not thread safe: concurrent
    ``execute()`` calls on the same handle can interleave on one TLS
    connection, which surfaces as ``[SSL] record layer failure`` when an agent
    executor runs a wave of tool calls in parallel threads. So each worker
    thread gets its own authorized transport, built once and reused.

    The IGlobal owns one of these, beside the services it builds, and adopts
    each service into it (``adopt``); ``execute`` finds it through the
    request's transport. Nothing of a caller's is kept at module scope, and
    ``close`` releases every transport this caller's threads still hold.
    """

    def __init__(self) -> None:
        """Start with no transports; each thread builds its own on its first request."""
        self._local = threading.local()
        self._lock = threading.Lock()
        # Every transport still cached by a thread. Weak, so a transport whose
        # thread has ended goes with that thread's cache instead of piling up here.
        self._live: 'weakref.WeakSet[Any]' = weakref.WeakSet()

    def adopt(self, service: Any) -> Any:
        """Route the requests built on ``service`` through this caller's per-thread transports.

        Args:
            service: A discovery service ``build_service`` returned.

        Returns:
            The same service.

        Raises:
            TypeError: The service carries no transport to mark. Its requests would
                then all share one httplib2 transport across threads, so it fails
                here rather than run without the per-thread transports.
        """
        shared = getattr(service, '_http', None)
        if shared is None:
            raise TypeError(
                'a Google discovery service without its own transport (_http) cannot use per-thread transports'
            )
        shared.thread_transports = self
        return service

    def for_request(self, shared: Any) -> Any:
        """This thread's transport for requests on the service transport ``shared``, built on first use.

        The transport carries the service transport's timeout, so it cannot
        silently fall back to httplib2's indefinite default, and reads nothing
        from the environment: no proxy and no trust roots it names.

        Entries are keyed by ``id(creds)``, which is safe precisely because the
        cached transport keeps that credential object alive: no stored key can be
        recycled onto a different credential. Past ``_TRANSPORT_CACHE_MAX`` the
        least recently used entry is dropped and its connections closed.

        Args:
            shared: The service's own transport (``request.http``).

        Returns:
            The transport, or None (keep the request's own) when there is nothing to build from.
        """
        creds = getattr(shared, 'credentials', None)
        if creds is None:
            return None
        timeout = getattr(getattr(shared, 'http', None), 'timeout', None) or _DEFAULT_HTTP_TIMEOUT_SEC
        try:
            import google_auth_httplib2
            import httplib2  # noqa: F401 - checked here, used by _new_http
        except ImportError:
            return None
        cache = getattr(self._local, 'by_creds', None)
        if cache is None:
            cache = OrderedDict()
            self._local.by_creds = cache
        key = id(creds)
        http = cache.get(key)
        if http is not None:
            cache.move_to_end(key)
            return http
        http = google_auth_httplib2.AuthorizedHttp(creds, http=_new_http(timeout))
        cache[key] = http
        with self._lock:
            self._live.add(http)
        while len(cache) > _TRANSPORT_CACHE_MAX:
            _evicted_key, evicted = cache.popitem(last=False)
            with self._lock:
                self._live.discard(evicted)
            _close_transport(evicted)
        return http

    def close(self) -> None:
        """Close every transport this caller's threads still hold."""
        with self._lock:
            live, self._live = list(self._live), weakref.WeakSet()
        for http in live:
            _close_transport(http)


def _request_http(request: Any):
    """The calling thread's transport for a request, from the caller's ``ThreadTransports``.

    Returns None (keep the request's own transport) for a request whose
    service no caller adopted.
    """
    shared = getattr(request, 'http', None)
    transports = getattr(shared, 'thread_transports', None)
    if not isinstance(transports, ThreadTransports):
        return None
    return transports.for_request(shared)


@lru_cache(maxsize=1)
def _transport_error_types() -> tuple[type[BaseException], ...]:
    """Exception types meaning the request never produced a usable response.

    ``OSError`` covers connection resets, timeouts and ``ssl.SSLError``;
    ``HTTPException`` covers truncated or blank replies. httplib2 and
    google-auth wrap some faults in types that derive from neither, so include
    those when the optional dependencies are importable.

    Resolved on first failure rather than at import, so a module imported before
    its optional dependencies are in place still picks them up; caching keeps it
    to one resolution per process. Tests reset it with ``cache_clear()``.
    """
    types: list[type[BaseException]] = [OSError, _HTTPException]
    try:
        import httplib2

        types.append(httplib2.HttpLib2Error)
    except ImportError:
        pass
    try:
        from google.auth.exceptions import TransportError

        types.append(TransportError)
    except ImportError:
        pass
    return tuple(types)


def _is_read_request(request: Any, original_method: str | None) -> bool:
    """Whether a lost response can be replayed without repeating a side effect.

    ``HttpRequest.execute()`` rewrites ``method`` from GET to POST in place when
    the URI passes googleapiclient's 2048-character limit, moving the query
    string into the body under an ``x-http-method-override: GET`` header.
    Reading ``request.method`` after a failed attempt would therefore misread
    long reads — Sheets ``values.batchGet`` over many ranges, long Drive/Gmail
    ``q`` searches — as mutations and deny them their retry. Classifying from
    the method captured before the first attempt is what avoids that; the
    override header is a fallback for a request that arrives already executed,
    whose ``method`` has therefore already been rewritten.
    """
    if original_method == 'GET':
        return True
    headers = getattr(request, 'headers', None) or {}
    items = getattr(headers, 'items', None)
    if items is None:
        return False
    return any(str(name).lower() == 'x-http-method-override' and value == 'GET' for name, value in items())


def execute(svc: GoogleService, request: Any, *, binary: bool = False) -> Any:
    """Run an API request with exponential backoff on 429/5xx and rate-limit 403s.

    Transport faults carrying no HTTP status (connection reset, TLS fault,
    timeout) are retried with the same backoff for reads only. A mutation whose
    response was lost may still have landed on Google's side, so it fails fast
    and leaves the re-check to the caller rather than risking a duplicated side
    effect. Errors that are not transport faults — a programming error raised
    anywhere under the call — fail on the first attempt rather than sleeping
    through four. Requests run on a per-thread transport (see ``_request_http``).

    ``binary=True`` returns the raw response (bytes from get_media/export_media);
    otherwise the JSON dict (or {} when the API returns no body). With 4 attempts
    the sleeps are 1s, 2s, 4s — worst case ~7s before the final raise.
    """
    base_delay = 1.0
    http = _request_http(request)
    # Captured up front: the first execute() may rewrite method in place.
    is_read = _is_read_request(request, getattr(request, 'method', None))
    for attempt in range(4):
        try:
            result = request.execute(http=http) if http is not None else request.execute()
            return result if binary else (result or {})
        except Exception as exc:  # googleapiclient.errors.HttpError and transport errors
            status = getattr(getattr(exc, 'resp', None), 'status', None)
            if status and (int(status) in _RETRY_STATUSES or _is_rate_limit_403(exc)) and attempt < 3:
                _time.sleep(base_delay * (2**attempt))
                continue
            if status is None and attempt < 3 and is_read and isinstance(exc, _transport_error_types()):
                _time.sleep(base_delay * (2**attempt))
                continue
            detail = getattr(exc, 'reason', None) or str(exc)
            reason_code = _error_reason_code(exc)
            status_int = int(status) if status else None
            if status_int == 403:
                err = ValueError(
                    f'{svc.product} API 403 ({reason_code or "forbidden"}): {detail}. If this is a scope '
                    'error, disconnect and reconnect your Google account with the required access tier. '
                    'If it is a sharing/ownership error, the account may lack permission on that resource. '
                    'If it is accessNotConfigured or SERVICE_DISABLED, the Google Cloud project behind '
                    'this credential has not enabled this API.'
                )
            else:
                prefix = f'{svc.product} API {status}: ' if status else f'{svc.product} request failed: '
                err = ValueError(f'{prefix}{detail}')
            err.status = status_int
            err.reason_code = reason_code
            raise err from exc
    raise RuntimeError('execute: retry loop exhausted unexpectedly')  # unreachable
