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

- credential construction: a Google connection's access token in its
  ``user`` mode (``nodes.core.signin.SignIn``, kept fresh by the server and
  renewed by the calling instance), or its :class:`ServiceAccount` in its
  ``serviceAccount`` mode: the connection's key and the Google Workspace user
  it acts for;
- scope diagnostics (:func:`scope_report`), shared by ``check_connection`` and
  ``build_service`` so the two checks cannot drift;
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
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from http.client import HTTPException as _HTTPException
from typing import Any, NamedTuple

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


class ServiceAccount(NamedTuple):
    """A service account connection's credential: its key, and the Google Workspace user it acts for.

    ``key`` is the key file's JSON text. ``email`` is the connection's Act as
    user, acted for through the account's domain-wide delegation, '' to act as
    the service account itself; Drive's sharing gate reads its domain as it
    reads a sign-in's email.
    """

    key: str
    email: str = ''


# HTTP status codes worth retrying (rate-limit + transient server errors).
_RETRY_STATUSES = {429, 500, 502, 503, 504}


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
    """Return text from a raw string or a base64 ``data:`` URL (a service account key)."""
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


def scope_report(svc: GoogleService, granted: frozenset[str] | set[str], required: list[str]) -> tuple[bool, list[str]]:
    """Report (covered, missing) for ``required`` against the scopes a sign-in grants.

    The single source of truth for scope diagnostics: ``IInstance.check_connection``
    and ``build_service`` both judge scopes through this function so the two
    checks cannot drift. A grant that names no scope yields (True, []): nothing
    to judge.
    """
    granted = set(granted)
    if not granted:
        return True, []
    missing = _missing_scopes(svc, granted, required)
    return not missing, missing


@lru_cache(maxsize=1)
def _signed_in_class() -> type:
    """The google-auth user credentials of a sign-in connection: built on first use (google-auth is a node dependency)."""
    from google.oauth2.credentials import Credentials

    class SignedInCredentials(Credentials):
        """User credentials whose token is the sign-in connection's: refresh takes the token the node holds now.

        The node never holds a refresh token: the server refreshes the grant, and the calling
        instance asks it again (``SignIn.token``) before the token expires. A refresh here
        reads what that left, and fails when it is still expired.
        """

        _signin: Any = None
        _product: str = ''

        def refresh(self, request: object) -> None:  # type: ignore[override]
            import google.auth.exceptions as _gae

            self.token = self._signin.token()
            self.expiry = self._signin.expiry
            if not self.valid:
                raise _gae.RefreshError(
                    f'{self._product}: the Google sign-in token has expired. Run the call again; if it fails '
                    'again, sign in again on the Google connection.'
                )

    return SignedInCredentials


def _signed_in_credentials(svc: GoogleService, signin: Any, scopes: list[str]) -> Any:
    """User credentials for ``svc`` from a sign-in connection, refused when the grant lacks the tier's scopes."""
    covered, missing = scope_report(svc, signin.scopes, scopes)
    if not covered:
        raise ValueError(
            f"{svc.product}: the Google connection's sign-in does not grant the access this node asks for. "
            f'Sign in again on the connection with that access ticked. Missing: {", ".join(missing)}'
        )
    creds = _signed_in_class()(token=signin.token(), scopes=scopes)
    creds._signin = signin
    creds._product = svc.product
    creds.expiry = signin.expiry
    return creds


def build_service(svc: GoogleService, credential: Any, scopes: list[str]) -> Any:
    """Build a discovery service for ``svc``, scoped to ``scopes``.

    ``credential`` is a user connection's ``SignIn`` (user credentials), or a
    service account connection's :class:`ServiceAccount`, which acts for its
    user through domain-wide delegation, or as the account itself when it names
    none.
    """
    from googleapiclient.discovery import build

    if isinstance(credential, ServiceAccount):
        from google.oauth2 import service_account

        info = json.loads(_decode_blob(credential.key))
        creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
        if credential.email:
            creds = creds.with_subject(credential.email)
    else:
        creds = _signed_in_credentials(svc, credential, scopes)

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
    the ones httplib2 itself picks when the environment names none.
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
