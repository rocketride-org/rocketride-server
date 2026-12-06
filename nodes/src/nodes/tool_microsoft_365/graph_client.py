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
Shared Microsoft Graph credential and request machinery — the ONE copy.

Every Microsoft 365 tool service (excel, word, onedrive, outlook mail,
outlook calendar) declares a :class:`GraphService` profile and calls through
these functions. This file owns everything that guards credentials and
requests:

- credential construction: broker-issued user OAuth with a validated
  ``token_uri`` (login.microsoftonline.com only) and a validated broker
  refresh URL (https + trusted broker hosts, plus the server's
  ``RR_OAUTH_BROKER_URL`` host for self-hosted, handed to the task as
  ``--oauth-broker``); and app-only through the node's Microsoft 365 users
  connection (:class:`ConnectionAuth`), where the egress proxy holds the
  app's tenant, client and secret and the node holds none of them;
- the broker-backed refresh that fails loud on HTTP rejection, connection
  errors, malformed bodies, and 200s without an access token, and clears a
  stale expiry so a fresh token is never re-refreshed per call;
- scope diagnostics (:func:`token_scope_report`) shared by ``validateConfig``,
  ``check_connection``, and ``build_auth`` so the three checks cannot drift;
- request execution with exponential backoff on 429/5xx, while permission
  401/403s and other errors fail fast with an agent-readable message.

Per-service subpackages keep only their tool functions and response cleaners,
and bind these functions via ``functools.partial`` (see e.g. ``excel/client.py``).
"""

from __future__ import annotations

import base64
import binascii
import json
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from hosting import oauth_broker_url
from nodes.core.microsoft_access import missing_scopes

GRAPH_BASE = 'https://graph.microsoft.com/v1.0'

# Graph's version path: a connection's proxy URL ends in it (the type's clientBase)
_CLIENT_BASE = urllib.parse.urlsplit(GRAPH_BASE).path

# Hosts the token-refresh POST may target. The token payload is untrusted (it
# rides in saved pipes and broker responses); a token-supplied refresh URL is
# honored only if it is https and its host is one of these, so a tampered token
# can never redirect the refresh_token to an attacker host. A self-hosted
# deployment adds its own broker host with the server's RR_OAUTH_BROKER_URL,
# which the task receives on its command line (hosting.oauth_broker_url).
_BROKER_HOSTS = frozenset({'oauth2.rocketride.ai', 'oauth.rocketride.ai'})

# Microsoft's Entra ID (Azure AD) OAuth2 token endpoints. token_uri rides in
# the saved token (untrusted); the broker's refresh POSTs the refresh_token
# there, so only Microsoft's own host is accepted — a tampered token can't
# redirect credentials elsewhere.
_MS_TOKEN_HOSTS = frozenset({'login.microsoftonline.com'})

# HTTP status codes worth retrying (rate-limit + transient server errors).
_RETRY_STATUSES = {429, 500, 502, 503, 504}
# 429 means Graph did not process the request, so it is safe to replay for any
# method. 5xx may have been applied before the error surfaced, so only methods
# whose replay is harmless are retried on 5xx (a replayed POST could send a
# message or create an event/drive item twice).
_IDEMPOTENT_METHODS = frozenset({'GET', 'HEAD', 'PUT', 'DELETE'})
# Upper bound on a server-supplied Retry-After (seconds). Graph can send large
# delta-seconds values under throttling; an unbounded sleep would pin the
# calling thread for minutes.
_MAX_RETRY_AFTER = 30.0
# Hosts an absolute URL passed to request() may target. Absolute URLs arrive
# from callers (e.g. a tool-supplied deltaLink) or from Graph payloads
# (nextLink); the bearer token is attached, so only Graph's own host is allowed.
_GRAPH_HOSTS = frozenset({'graph.microsoft.com'})


class _AuthStrippingRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Drop the Authorization header when a redirect leaves the original host.

    Graph answers ``/content`` downloads with a 302 to a pre-authorized
    download host (e.g. OneDrive CDN). urllib forwards the original headers,
    and those hosts reject requests that carry a foreign bearer token with
    401 Unauthenticated — found live on word_read_text. Same-host redirects
    keep the header.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            old_host = urllib.parse.urlparse(req.full_url).hostname
            new_host = urllib.parse.urlparse(newurl).hostname
            if old_host != new_host:
                # Request stores unredirected headers case-normalized
                new_req.remove_header('Authorization')
                new_req.remove_header('Authorization'.capitalize())
        return new_req


_opener = urllib.request.build_opener(_AuthStrippingRedirectHandler)


def _urlopen(req, timeout=30):
    """Seam for tests; all direct HTTP goes through here (redirects strip auth cross-host)."""
    return _opener.open(req, timeout=timeout)


def _origin_of(url: str) -> tuple[str, str, int] | None:
    """A URL's origin (scheme, host, port with the scheme's default filled in), or None when it has no host."""
    parts = urllib.parse.urlsplit(url)
    scheme = (parts.scheme or '').lower()
    try:
        port = parts.port or {'http': 80, 'https': 443}.get(scheme, 0)
    except ValueError:
        return None
    return (scheme, parts.hostname.lower(), port) if parts.hostname else None


class _ConnectionRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow a redirect on the egress proxy; fetch one off it as before the proxy, with none of its headers.

    The proxy relays Graph's redirects and does not follow them: a
    ``/content`` download answers 302 to a pre-authorized download host (the
    OneDrive/SharePoint CDN), which carries no key and is reached directly,
    as it was before the proxy. That hop goes through :func:`_urlopen` (the
    direct opener, the one it went through before), as a request built from
    this one less ``Authorization`` and the proxy's two headers (the
    connection's label and the engine's token), so neither ever reaches a
    host other than the proxy. A redirect that stays on the proxy's origin
    keeps them.
    """

    def __init__(self, proxy: tuple[str, str, int] | None, strip: tuple[str, ...]) -> None:
        super().__init__()
        self._proxy = proxy
        self._strip = ('Authorization', *strip)

    def http_error_302(self, req, fp, code, msg, headers):
        location = headers.get('location') or headers.get('uri')
        target = urllib.parse.urljoin(req.full_url, location) if location else None
        if target is None or (self._proxy is not None and _origin_of(target) == self._proxy):
            return super().http_error_302(req, fp, code, msg, headers)
        if urllib.parse.urlsplit(target).scheme.lower() not in ('http', 'https'):
            raise urllib.error.HTTPError(
                target, code, f'{msg} - Redirection to url {target!r} is not allowed', headers, fp
            )
        new_req = self.redirect_request(req, fp, code, msg, headers, target)
        if new_req is None:
            return None
        for name in self._strip:
            # Request stores headers case-normalized (str.capitalize)
            new_req.remove_header(name.capitalize())
        fp.read()
        fp.close()
        return _urlopen(new_req, timeout=req.timeout)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _connection_opener(credential: Any, strip: tuple[str, ...]) -> urllib.request.OpenerDirector:
    """The opener a connection's requests go to the proxy on: no environment proxy, the hop's TLS, redirects as above.

    ``ProxyHandler({})`` replaces the default one, which reads ``HTTPS_PROXY``:
    a request already addressed to the egress proxy is never tunnelled through
    whatever the environment names. TLS on the hop is the connection's own
    context (``credential.verify``).
    """
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=credential.verify),
        _ConnectionRedirectHandler(_origin_of(str(credential.url)), strip),
    )


@dataclass(frozen=True)
class GraphService:
    """Profile of one Microsoft 365 service consuming the shared machinery.

    ``superset_scopes``: granted scopes that implicitly satisfy any request for
    this service (e.g. a Files.ReadWrite grant covers a readonly node); a
    literal membership check would otherwise false-error when a broader grant
    exists.
    """

    product: str  # human label used in error messages, e.g. 'Excel'
    superset_scopes: frozenset[str] = field(default_factory=frozenset)


class GraphError(RuntimeError):
    """Agent-readable Graph request failure."""


def resolve_refresh_url(svc: GraphService, token_url: object) -> str | None:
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
        broker_host = urllib.parse.urlparse(broker).hostname
        if not broker_host:
            # A schemeless value ("broker.example.com") parses with no hostname;
            # treat it as a bare host instead of silently dropping the allowlist entry.
            broker_host = urllib.parse.urlparse('//' + broker).hostname
        if broker_host:
            allowed.add(broker_host.lower())

    parsed = urllib.parse.urlparse(token_url)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.hostname.lower() not in allowed:
        raise ValueError(
            f'{svc.product} token refresh URL {token_url!r} is not a trusted OAuth broker '
            '(expected https and one of: ' + ', '.join(sorted(allowed)) + '). '
            'Reconnect your Microsoft account; for a self-hosted broker, the operator sets RR_OAUTH_BROKER_URL '
            'on the RocketRide server.'
        )
    return token_url


def resolve_token_uri(svc: GraphService, token_uri: object) -> str:
    """Return a trusted Microsoft token endpoint, or raise for a tampered value.

    Defaults to Microsoft's standard common-tenant endpoint when absent. Any
    present value must be https with a login.microsoftonline.com host, else
    ValueError (fail loud, never silently POST the refresh_token to an
    attacker host).
    """
    default = 'https://login.microsoftonline.com/common/oauth2/v2.0/token'
    if not token_uri:
        return default
    if not isinstance(token_uri, str):
        raise ValueError(f'{svc.product} token_uri must be a string')
    parsed = urllib.parse.urlparse(token_uri)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.hostname.lower() not in _MS_TOKEN_HOSTS:
        raise ValueError(
            f'{svc.product} token_uri {token_uri!r} is not a trusted Microsoft OAuth endpoint '
            '(expected https and one of: ' + ', '.join(sorted(_MS_TOKEN_HOSTS)) + '). '
            'Reconnect your Microsoft account.'
        )
    return token_uri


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


class GraphAuth:
    def token(self) -> str:
        raise NotImplementedError


class ConnectionAuth(GraphAuth):
    """App-only Graph through the node's Microsoft 365 users connection: the egress proxy holds the app.

    The node holds no tenant, client or secret. The proxy trades the
    connection's client secret for a token (the ``microsoft-client-credentials``
    flow, scope ``https://graph.microsoft.com/.default``) and writes it into
    each request, and judges each request against the users the connection
    lists. So a request here carries no ``Authorization`` header, only the
    connection's label and the engine's token (``credential.headers()``), and
    goes to the connection's proxy URL (``credential.url``, ``/v1.0``
    included) on :func:`_connection_opener`.

    ``base`` replaces :data:`GRAPH_BASE`; :meth:`link` maps a link Graph
    handed back (``@odata.nextLink``, ``@odata.deltaLink``, which name
    graph.microsoft.com: the proxy relays bodies as they are) onto the
    proxy, its path and query kept, so the proxy judges it like any other
    request.
    """

    def __init__(self, svc: GraphService, credential: Any) -> None:
        self._svc = svc
        self.base = str(credential.url).rstrip('/')
        # The proxy's address for Graph's root: a link's path (/v1.0/...) goes below it
        self._root = self.base[: -len(_CLIENT_BASE)] if self.base.endswith(_CLIENT_BASE) else self.base
        self.headers = dict(credential.headers())
        self._opener = _connection_opener(credential, tuple(self.headers))

    def token(self) -> str:
        raise ValueError(
            f'{self._svc.product}: App authentication runs on a Microsoft 365 users connection, '
            'which holds the token; the node has none.'
        )

    def link(self, url: str) -> str:
        """A Graph URL (already checked to be https on a Graph host) on the proxy: its path and query kept."""
        parts = urllib.parse.urlsplit(url)
        return self._root + parts.path + (f'?{parts.query}' if parts.query else '')

    def open(self, req: urllib.request.Request, timeout: float):
        """Send one request to the proxy."""
        return self._opener.open(req, timeout=timeout)


def connection_auth(svc: GraphService, credential: Any) -> ConnectionAuth:
    """
    Build the app-only auth for ``svc`` on the node's connection (``self.server.credential()``).

    Args:
        svc: The Graph service profile.
        credential: The node's Microsoft 365 users connection at the egress proxy.

    Returns:
        The auth :func:`request` sends through.
    """
    return ConnectionAuth(svc, credential)


class BrokerUserAuth(GraphAuth):
    """Broker-issued user token; refresh POSTs the refresh_token to the broker.

    Refresh contract (design.md): POST {oauth_server_url} {'refresh_token': ...}
    -> 200 {'access_token': ..., 'expiry_date': <ms>}. Non-200 = rejection;
    200 without access_token = contract violation. Validate expiry_date BEFORE
    committing the new token; a missing expiry clears the old one (None = not expiring).
    """

    def __init__(self, svc, access_token, refresh_token, broker_url, expiry_ms):
        self._svc = svc
        self._token = access_token
        self._refresh_token = refresh_token
        self._broker_url = broker_url
        self._expiry_ms = expiry_ms

    def _is_expired(self) -> bool:
        if self._expiry_ms is None:
            return False
        # A 60s leeway: refresh before the token can expire mid-request,
        # because request() fails fast on 401 instead of retrying.
        return (self._expiry_ms / 1000.0) < (_time.time() + 60)

    def token(self) -> str:
        if self._token and not self._is_expired():
            return self._token
        if not self._broker_url or not self._refresh_token:
            raise ValueError(
                f'{self._svc.product} access token has expired. '
                'Please reconnect your Microsoft account in the node settings.'
            )
        body = json.dumps({'refresh_token': self._refresh_token}).encode()
        req = urllib.request.Request(
            self._broker_url,
            data=body,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with _urlopen(req, timeout=10) as resp:
                raw = resp.read().decode()
            data = json.loads(raw)
        except urllib.error.HTTPError as exc:
            # HTTPError subclasses URLError: catch it first so a broker
            # rejection (401/500/...) is not misreported as unreachable.
            status = exc.code
            exc.close()
            raise ValueError(
                f'{self._svc.product} token refresh was rejected by the broker (HTTP {status}). '
                'Please reconnect your Microsoft account.'
            ) from exc
        except urllib.error.URLError as exc:
            raise ValueError(
                f'{self._svc.product} token refresh failed (broker unreachable: {exc}). '
                'Please reconnect your Microsoft account.'
            ) from exc
        except OSError as exc:
            # e.g. a socket timeout raised from resp.read(); URLError is
            # a subclass of OSError so this branch must follow it.
            raise ValueError(
                f'{self._svc.product} token refresh failed (connection error during broker request: {exc}). '
                'Please reconnect your Microsoft account.'
            ) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                f'{self._svc.product} token refresh returned a malformed response. Please reconnect your Microsoft account.'
            ) from exc
        token = data.get('access_token') if isinstance(data, dict) else None
        if not token:
            # A 200 without an access token is a broker contract violation;
            # keeping the stale token would just fail again downstream.
            raise ValueError(
                f'{self._svc.product} token refresh returned no access token. Please reconnect your Microsoft account.'
            )
        # Validate the expiry BEFORE committing the token: a garbage
        # expiry_date must surface as ValueError, not leave the auth
        # half-updated (new token, stale expiry).
        ms = data.get('expiry_date')
        expiry_ms = None
        if ms:
            try:
                expiry_ms = float(ms)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f'{self._svc.product} token refresh returned an invalid expiry_date ({ms!r}). '
                    'Please reconnect your Microsoft account.'
                ) from exc
        self._token = token
        # A missing expiry must clear the old (past) value, or the fresh token
        # would look expired and re-POST to the broker on every call; None
        # means "not expiring".
        self._expiry_ms = expiry_ms
        return token


def token_scope_report(svc: GraphService, cfg: dict, required: list[str]) -> tuple[set[str], bool, list[str]]:
    """Decode the config's userAuth and report (granted, covered, missing) for ``required``.

    The single source of truth for scope diagnostics: ``IGlobal.validateConfig``,
    ``IInstance.check_connection``, and ``build_auth`` all judge scopes through
    this function so the three checks cannot drift. App-only auth carries no
    ``userAuth`` (its permissions are app roles, verified by a probe call in
    check_connection), so it always reports (set(), True, []). An absent/empty
    granted set is fail-open: older tokens may lack a scope field, and the
    absence of evidence must not block validation.
    """
    token_str = str(cfg.get('userAuth') or '').strip()
    if not token_str:
        return set(), True, []
    info = json.loads(_decode_blob(token_str))
    granted = {s for s in (info.get('scope') or '').split() if s}
    if not granted:
        return granted, True, []
    if granted & svc.superset_scopes:
        return granted, True, []
    missing = missing_scopes(granted, required)
    return granted, not missing, missing


def require_token_scopes(svc: GraphService, cfg: dict, scopes: list[str]) -> None:
    """
    Refuse a user grant that does not carry an access tier's scopes.

    Graph never binds the tier into the token (app-only asks for ``.default``,
    the broker refresh sends the refresh token alone), so the tier a call asks
    for is checked against the user's grant when the call uses it.

    Args:
        svc: The Graph service profile.
        cfg: The call's settings (the user branch's ``userAuth``).
        scopes: The scopes of the call's access tier.

    Raises:
        ValueError: The grant is missing a scope of the tier.
    """
    _granted, scopes_covered, missing = token_scope_report(svc, cfg, scopes)
    if not scopes_covered:
        raise ValueError(
            f'{svc.product}: your Microsoft account authorization is missing required scopes '
            'for the selected access tier. Please disconnect and reconnect your '
            f'Microsoft account. Missing: {", ".join(missing)}'
        )


def build_auth(svc: GraphService, auth_type: str, cfg: dict) -> GraphAuth:
    """Build the delegated user OAuth :class:`GraphAuth` for ``svc`` from the control's config.

    ``auth_type`` must be ``user`` (userAuth JSON, broker-refreshed): the
    app-only mode holds no credential of its own and runs on the node's
    Microsoft 365 users connection (:func:`connection_auth`). The access
    tier is not part of the credential: each call checks its own tier
    against a user grant with :func:`require_token_scopes`.
    """
    if auth_type == 'user':
        info = json.loads(_decode_blob(str(cfg.get('userAuth') or '')))
        access_token = info.get('access_token') or info.get('token') or ''
        resolve_token_uri(svc, info.get('token_uri') or 'https://login.microsoftonline.com/common/oauth2/v2.0/token')
        # Untrusted input: reject any refresh URL not pointing at a known broker.
        broker_url = resolve_refresh_url(svc, info.get('oauth_server_url'))
        refresh_token = info.get('refresh_token')
        expiry_ms = info.get('expiry_date')

        # Fail fast: if the token is already expired and there is no refresh path
        # (no broker URL and no refresh_token), the first Graph call would fail
        # with a cryptic error. Surface a clear message now.
        # Normalize once: the broker payload may carry expiry_date as int, float,
        # or a numeric string (JSON-in-a-string config); BrokerUserAuth divides it.
        try:
            if expiry_ms is not None:
                expiry_ms = float(expiry_ms)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f'{svc.product}: your Microsoft account authorization has an invalid expiry_date '
                f'({expiry_ms!r}). Please disconnect and reconnect your Microsoft account.'
            ) from exc
        is_expired = expiry_ms is not None and (expiry_ms / 1000.0) < _time.time()
        if is_expired and not (broker_url and refresh_token):
            raise ValueError(
                f'{svc.product} access token has expired. Please reconnect your Microsoft account in the node settings.'
            )

        return BrokerUserAuth(svc, access_token, refresh_token, broker_url, expiry_ms)

    raise ValueError(
        f'{svc.product}: App authentication runs on a Microsoft 365 users connection '
        '(Settings > Agent Connections), not on credentials in the node.'
    )


def user_base(cfg: dict) -> str:
    """Return the Graph base path for the acting identity: '/me' (user) or '/users/{upn}' (app-only)."""
    if (str(cfg.get('authType') or 'service')).strip() == 'user':
        return '/me'
    upn = str(cfg.get('userPrincipalName') or '').strip()
    if not upn:
        raise ValueError(
            'Acting User (userPrincipalName) is required for App authentication: app-only Graph calls target /users/{upn}.'
        )
    return f'/users/{upn}'


def _proxy_refusal(exc: urllib.error.HTTPError) -> str | None:
    """
    The egress proxy's own reason when it (not Graph) refused a request; None otherwise.

    The proxy marks its refusals (``x-rr-proxy: refused``) and says what it
    refused and why, never a key, a label or a value
    (:func:`ai.egress.client.proxy_refusal`, read here off urllib's error).

    Args:
        exc: The error the proxy's answer raised.

    Returns:
        The proxy's sentence, or None when the answer is Graph's.
    """
    from ai.egress.client import REFUSED_HEADER, proxy_refusal

    headers = exc.headers
    if not headers or headers.get(REFUSED_HEADER) != 'refused':
        return None
    try:
        raw = exc.read()
    except Exception:
        raw = b''
    # The answer as proxy_refusal reads one: its headers, status and JSON body
    answer = SimpleNamespace(headers=headers, status_code=exc.code, json=lambda: json.loads(raw.decode()))
    return proxy_refusal(answer)


def request(
    svc: GraphService,
    auth: GraphAuth,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    json_body: dict | None = None,
    data: bytes | None = None,
    content_type: str | None = None,
    binary: bool = False,
    extra_headers: dict | None = None,
) -> Any:
    """Run a Graph API request with exponential backoff on 429/5xx.

    ``binary=True`` returns the raw response bytes (download content);
    otherwise the JSON dict (or {} when the body is empty/whitespace). With 4
    attempts the sleeps are 1s, 2s, 4s (or a numeric Retry-After header when
    present, clamped to 0..30s) — worst case ~7s before the final raise. 429
    is retried for every method (Graph did not process the request); 5xx is
    retried only for idempotent methods (GET/HEAD/PUT/DELETE) because a POST
    may already have been applied. Transient network errors (URLError,
    timeout, connection reset) follow the same idempotent-only rule and
    budget, raising GraphError on exhaustion. An absolute ``path`` (deltaLink/nextLink)
    must be https on a Graph host, else ValueError — the bearer token is never
    sent to a foreign host. ``extra_headers`` are
    merged in after the defaults (e.g. an ``If-Match`` etag on a docx
    round-trip write), so a caller-supplied value can override
    Authorization/Content-Type when it needs to. 401/403 fail fast with an
    agent-readable message naming the consent fix; 409/412 (a stale
    If-Match) fail fast with a conflict message telling the caller to
    re-read and retry; other HTTP errors fail fast with the status and
    Graph error detail.

    On a :class:`ConnectionAuth` (app-only), every request goes to the
    connection's proxy URL with the proxy's headers and no Authorization,
    an absolute link is mapped onto the proxy (:meth:`ConnectionAuth.link`),
    a refusal by the proxy itself fails at once in the proxy's own words
    (never retried, never read as Graph's), and Graph's error detail is
    sanitized before it is quoted.
    """
    connection = auth if isinstance(auth, ConnectionAuth) else None
    if path.startswith('http'):
        parsed = urllib.parse.urlparse(path)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or host not in _GRAPH_HOSTS:
            raise ValueError(
                f'{svc.product}: refusing to send credentials to a non-Graph URL '
                f'(expected https and one of: {", ".join(sorted(_GRAPH_HOSTS))}).'
            )
        url = connection.link(path) if connection else path
    else:
        url = (connection.base if connection else GRAPH_BASE) + path
    retry_5xx = method.upper() in _IDEMPOTENT_METHODS
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    base_delay = 1.0
    for attempt in range(4):
        body = json.dumps(json_body).encode() if json_body is not None else data
        # Through a connection the proxy writes the token: the node sends its label and the engine's token only
        headers = dict(connection.headers) if connection else {'Authorization': f'Bearer {auth.token()}'}
        headers['Content-Type'] = content_type or (
            'application/json' if json_body is not None else 'application/octet-stream'
        )
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            opened = connection.open(req, timeout=60) if connection else _urlopen(req, timeout=60)
            with opened as resp:
                raw = resp.read()
            if binary:
                return raw
            return json.loads(raw.decode()) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            status = exc.code
            refused = _proxy_refusal(exc) if connection else None
            if refused is not None:
                exc.close()
                raise GraphError(
                    f'{svc.product}: the Microsoft 365 users connection refused this request: {refused}'
                ) from exc
            if status in _RETRY_STATUSES and attempt < 3 and (status == 429 or retry_5xx):
                try:
                    retry_after = exc.headers.get('Retry-After') if exc.headers else None
                    delay = base_delay * (2**attempt)
                    if retry_after:
                        try:
                            delay = min(max(float(retry_after), 0.0), _MAX_RETRY_AFTER)
                        except ValueError:
                            # Graph may send an HTTP-date instead of a delta-seconds
                            # value; fall back to the exponential backoff delay
                            # rather than raising out of the retry loop.
                            pass
                finally:
                    exc.close()
                _time.sleep(delay)
                continue
            detail = ''
            try:
                try:
                    err = (json.loads(exc.read().decode()).get('error')) or {}
                    detail = f'{err.get("code", "")}: {err.get("message", "")}'
                except Exception:
                    detail = str(exc)
            finally:
                exc.close()
            if connection:
                from ai.common.egress_chat import sanitize_provider_message

                detail = sanitize_provider_message(detail)
            if status in (401, 403):
                raise GraphError(
                    f'{svc.product}: access denied ({detail}). Check that the granted scopes/'
                    'application permissions cover this operation and that admin consent was granted '
                    '(AADSTS65001 means consent is required). Reconnect your Microsoft account or fix the Entra app.'
                ) from exc
            if status in (409, 412):
                raise GraphError(
                    f'{svc.product}: conflict (HTTP {status}; {detail}) — the file changed while editing; '
                    're-read and retry.'
                ) from exc
            raise GraphError(f'{svc.product}: Graph request failed (HTTP {status}; {detail}).') from exc
        except OSError as exc:
            # Transient network failure (URLError, socket timeout, connection
            # reset — all OSError subclasses; HTTPError is handled above).
            # Retry with the same budget/backoff, but only for idempotent
            # methods: a POST may have been applied before the link died.
            if retry_5xx and attempt < 3:
                _time.sleep(base_delay * (2**attempt))
                continue
            reason = str(exc)
            if connection:
                # The peer is the egress proxy: its host must never reach the pipeline's author
                from ai.common.egress_chat import sanitize_provider_message

                reason = sanitize_provider_message(reason)
            raise GraphError(f'{svc.product}: Graph request failed (network error: {reason}). Please retry.') from exc
    raise RuntimeError('request: retry loop exhausted unexpectedly')  # unreachable
