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

- credential construction from the one Microsoft 365 connection: app-only
  client credentials in its ``app`` mode (:func:`app_auth`), or its sign-in's
  access token in its ``user`` mode (:class:`SignedInAuth`, kept fresh by the
  server and renewed by the calling instance);
- scope diagnostics (:func:`scope_report`) shared by ``check_connection`` and
  the calls' own check (:func:`require_granted`), so the two cannot drift;
- request execution with exponential backoff on 429/5xx, while permission
  401/403s and other errors fail fast with an agent-readable message.

Per-service subpackages keep only their tool functions and response cleaners,
and bind these functions via ``functools.partial`` (see e.g. ``excel/client.py``).
"""

from __future__ import annotations

import json
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from nodes.core.microsoft_access import missing_scopes

GRAPH_BASE = 'https://graph.microsoft.com/v1.0'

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


def _urlopen(req, timeout=30):
    """
    Seam for tests; all HTTP goes through here (redirects strip auth cross-host).

    Through the outbound helper's opener, built per call: never urllib's default, which reads HTTP_PROXY,
    HTTPS_PROXY and NO_PROXY from the engine's environment, so a variable on the host would decide where a request
    carrying the bearer token goes. It sends through the operator's proxy and trusts the operator's CA when the
    install names them, and nothing else; an opener built at import would hold no setting, since the engine reads it
    after its nodes load. Where a request may go at all is still request()'s host check (_GRAPH_HOSTS).
    """
    from ai.common.utils.outbound import urllib_opener

    return urllib_opener(_AuthStrippingRedirectHandler).open(req, timeout=timeout)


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


class GraphAuth:
    """What a Graph request takes its bearer token from."""

    def token(self) -> str:
        """The bearer token for the next request."""
        raise NotImplementedError


class AppOnlyAuth(GraphAuth):
    """Client-credentials token, cached in-process until 60s before expiry."""

    def __init__(self, svc, tenant_id, client_id, client_secret):
        self._svc, self._tenant, self._id, self._secret = svc, tenant_id, client_id, client_secret
        self._token, self._exp = None, 0.0

    def token(self) -> str:
        if self._token and _time.time() < self._exp - 60:
            return self._token
        body = urllib.parse.urlencode(
            {
                'grant_type': 'client_credentials',
                'client_id': self._id,
                'client_secret': self._secret,
                'scope': 'https://graph.microsoft.com/.default',
            }
        ).encode()
        req = urllib.request.Request(
            f'https://login.microsoftonline.com/{self._tenant}/oauth2/v2.0/token',
            data=body,
            headers={'Content-Type': 'application/x-www-form-urlencoded'},
            method='POST',
        )
        try:
            with _urlopen(req, timeout=10) as resp:
                raw = resp.read().decode()
            data = json.loads(raw)
        except urllib.error.HTTPError as exc:
            # HTTPError subclasses URLError: catch it first so a Microsoft
            # rejection (401/500/...) is not misreported as unreachable.
            status = exc.code
            exc.close()
            raise ValueError(
                f'{self._svc.product} token acquisition was rejected by Microsoft (HTTP {status}). '
                'Check the Entra app credentials.'
            ) from exc
        except urllib.error.URLError as exc:
            raise ValueError(
                f'{self._svc.product} token acquisition failed (Microsoft token endpoint unreachable: {exc}). '
                'Check the Entra app credentials.'
            ) from exc
        except OSError as exc:
            # e.g. a socket timeout raised from resp.read(); URLError is
            # a subclass of OSError so this branch must follow it.
            raise ValueError(
                f'{self._svc.product} token acquisition failed (connection error: {exc}). '
                'Check the Entra app credentials.'
            ) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                f'{self._svc.product} token acquisition returned a malformed response. Check the Entra app credentials.'
            ) from exc
        token = data.get('access_token') if isinstance(data, dict) else None
        if not token:
            raise ValueError(
                f'{self._svc.product}: Microsoft token endpoint returned no access token. '
                'Check the Entra app credentials.'
            )
        self._token = token
        self._exp = _time.time() + float(data.get('expires_in') or 0)
        return token


class SignedInAuth(GraphAuth):
    """A Microsoft 365 sign-in connection's token, as the node holds it (``nodes.core.signin.SignIn``).

    The node never holds a refresh token: the server refreshes the grant, and the
    calling instance asks it again (``SignIn.token`` with its server) before each
    call, so this reads the token that left.
    """

    def __init__(self, signin: Any) -> None:
        self._signin = signin

    def token(self) -> str:
        return self._signin.token()


def scope_report(svc: GraphService, granted: frozenset[str] | set[str], required: list[str]) -> tuple[bool, list[str]]:
    """Report (covered, missing) for ``required`` against the scopes a sign-in grants.

    The single source of truth for scope diagnostics: ``IInstance.check_connection``
    and :func:`require_granted` both judge scopes through this function so the two
    checks cannot drift. A grant that names no scope yields (True, []): the absence
    of evidence does not block a call.
    """
    granted = set(granted)
    if not granted or granted & svc.superset_scopes:
        return True, []
    missing = missing_scopes(granted, required)
    return not missing, missing


def require_granted(svc: GraphService, granted: frozenset[str] | set[str], scopes: list[str]) -> None:
    """
    Refuse a sign-in that does not grant an access tier's scopes.

    Graph never binds the tier into the token, so the tier a call asks for is
    checked against what the sign-in granted when the call uses it.

    Args:
        svc: The Graph service profile.
        granted: The scopes the sign-in grants.
        scopes: The scopes of the call's access tier.

    Raises:
        ValueError: The sign-in is missing a scope of the tier.
    """
    covered, missing = scope_report(svc, granted, scopes)
    if not covered:
        raise ValueError(
            f"{svc.product}: the Microsoft 365 connection's sign-in does not grant the access this node asks for. "
            f'Sign in again on the connection with that access allowed. Missing: {", ".join(missing)}'
        )


def app_auth(svc: GraphService, fields: Any) -> GraphAuth:
    """App-only Graph auth (client credentials) from the fields of a Microsoft 365 connection in its ``app`` mode."""
    for key, title in (('tenantId', 'Tenant ID'), ('clientId', 'Client ID'), ('clientSecret', 'Client Secret')):
        if not str(fields.get(key) or '').strip():
            raise ValueError(f"{svc.product}: the Microsoft 365 connection's app registration has no {title} ({key}).")
    return AppOnlyAuth(svc, fields['tenantId'].strip(), fields['clientId'].strip(), fields['clientSecret'].strip())


#: What an acting user's name may never hold: a character that would leave the path segment or end
#: the path, and whitespace. No directory writes a name with one of these, so such a name is refused
#: at start rather than encoded. Everything else a name may legitimately hold -- a guest's "#EXT#"
#: above all -- is encoded where the path is built, never refused.
_UPN_REFUSED = frozenset('/?\\')


def acting_user(name: Any) -> str:
    """
    The acting user's name, as the Graph path is built from it and every check compares it.

    It is the connection's own ``userPrincipalName`` (its app mode's Act as user). One reading for
    the start and every call, so a name can never be checked in one form and sent in another. It is
    stripped (a padded name is the same name), and refused when it holds a character that would
    leave the ``/users/<name>`` segment, or is ``.`` or ``..``, which make that segment a dot segment.

    Args:
        name: The connection's ``userPrincipalName``, as served (None or empty where it names none).

    Returns:
        The name, stripped; an empty string where the connection names none.

    Raises:
        ValueError: The name is ``.`` or ``..``, or holds a character no name holds.
    """
    upn = str(name or '').strip()
    if not upn:
        return ''
    # A dot segment holds no refused character, but /users/. and /users/.. name no user
    if upn in ('.', '..'):
        raise ValueError(
            "The Microsoft 365 connection's Act as user (userPrincipalName) is not a user name. "
            'Give the account its own name, as it is written in the directory.'
        )
    bad = sorted(
        {
            character
            for character in upn
            if character in _UPN_REFUSED or character.isspace() or ord(character) < 0x20 or ord(character) == 0x7F
        }
    )
    if bad:
        shown = ' '.join(repr(character) for character in bad)
        raise ValueError(
            f"The Microsoft 365 connection's Act as user (userPrincipalName) holds characters a user name cannot "
            f'hold ({shown}). Give the account its own name, as it is written in the directory.'
        )
    return upn


def user_base(acting: str, signed_in: bool) -> str:
    """
    Return the Graph base path for the acting identity: '/me' (a sign-in) or '/users/{upn}' (app-only).

    Args:
        acting: The user an app-mode control acts for, as :func:`acting_user` read it; unused for a sign-in.
        signed_in: Whether the control calls Graph as the person who signed in.

    Raises:
        ValueError: An app-mode control that acts for no user (the start refuses one first).
    """
    if signed_in:
        return '/me'
    upn = acting_user(acting)
    if not upn:
        raise ValueError(
            "The Microsoft 365 connection's app registration names no user to act as (Act as user): "
            'app-only Graph calls target /users/{upn}.'
        )
    # Encoded as one path segment: a guest's UPN holds "#EXT#", which a URL would otherwise read as
    # the start of a fragment and cut the rest of the path away. "@" is left as it is written, as
    # Graph and every directory write it.
    return f'/users/{urllib.parse.quote(upn, safe="@")}'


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
    """
    if path.startswith('http'):
        parsed = urllib.parse.urlparse(path)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or host not in _GRAPH_HOSTS:
            raise ValueError(
                f'{svc.product}: refusing to send credentials to a non-Graph URL '
                f'(expected https and one of: {", ".join(sorted(_GRAPH_HOSTS))}).'
            )
        url = path
    else:
        url = GRAPH_BASE + path
    retry_5xx = method.upper() in _IDEMPOTENT_METHODS
    if params:
        url += ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    base_delay = 1.0
    for attempt in range(4):
        body = json.dumps(json_body).encode() if json_body is not None else data
        headers = {'Authorization': f'Bearer {auth.token()}'}
        headers['Content-Type'] = content_type or (
            'application/json' if json_body is not None else 'application/octet-stream'
        )
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with _urlopen(req, timeout=60) as resp:
                raw = resp.read()
            if binary:
                return raw
            return json.loads(raw.decode()) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            status = exc.code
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
            raise GraphError(f'{svc.product}: Graph request failed (network error: {exc}). Please retry.') from exc
    raise RuntimeError('request: retry loop exhausted unexpectedly')  # unreachable
