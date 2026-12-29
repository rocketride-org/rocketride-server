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
n8n HTTP client.

Thin wrapper around requests with two distinct surfaces:

* ``call`` — the n8n public REST API (``{base_url}/api/v1/...``), authenticated
  with the ``X-N8N-API-KEY`` header. Used to list/inspect workflows and poll
  executions.
* ``trigger_webhook`` — fires a workflow's webhook (``{base_url}/webhook/...``).
  This is the ONLY way to run a workflow on demand; n8n has no synchronous
  "run-by-id" REST endpoint. Webhook auth (header/basic) is separate from the
  REST API key.

``preflight`` turns an unreachable instance into an actionable, deploy-aware
error (the localhost-in-Docker footgun). All requests thread the n8n connection's ``verify_tls``
field so a self-signed local n8n over HTTPS can be reached with verification off.
A request that carries the API key or a webhook credential follows no redirect:
requests would carry a custom header (the key, a header-auth value) to whatever
host the redirect names, so the redirect is an error naming that host.
Every function takes the caller's one ``requests.Session`` (``open_http_session``).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter

from ai.common.utils import no_cookie_session
from ai.common.utils.outbound import roots_pem, ssl_context

API_PREFIX = '/api/v1'
DEFAULT_TIMEOUT = 30
PREFLIGHT_TIMEOUT = 5

# Transient statuses worth retrying on idempotent GETs.
_RETRY_STATUSES = {429, 500, 502, 503, 504}
# The statuses a redirect answers with: a request carrying a credential follows none of them.
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_MAX_GET_RETRIES = 2
_MAX_BACKOFF = 8.0
# Cap on workflows/executions paged through, to bound a runaway scan.
_MAX_PAGES = 20

# n8n's default response when a webhook fires but the workflow has no
# "Respond to Webhook" node (and isn't set to respond when the last node
# finishes). Detecting it lets us warn instead of returning a useless ack.
_STARTED_ACK = 'workflow was started'

_LOCAL_HOSTS = {'localhost', '127.0.0.1', '0.0.0.0', '::1'}
_READ_CHUNK_SIZE = 8192


def _requests_error(names: Tuple[str, ...], message: str) -> Exception:
    exc_mod = getattr(requests, 'exceptions', None)
    for name in names:
        cls = getattr(exc_mod, name, None)
        if isinstance(cls, type) and issubclass(cls, BaseException):
            return cls(message)
    return requests.RequestException(message)


def _translate_urllib3_error(exc: Exception) -> Exception:
    name = type(exc).__name__
    if name == 'ReadTimeoutError':
        return _requests_error(('ReadTimeout', 'Timeout'), 'Read timed out.')
    if name == 'SSLError':
        return _requests_error(('SSLError', 'ConnectionError'), name)
    if name == 'DecodeError':
        return _requests_error(('ContentDecodingError', 'ConnectionError'), name)
    return _requests_error(('ConnectionError',), name)


class _DeadlineSocket:
    """Proxy over a live socket that shrinks its timeout to a shared wall-clock deadline before each read."""

    def __init__(self, sock: Any, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def _bound(self) -> None:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Read timed out.')
        self._sock.settimeout(remaining)

    def recv_into(self, *args: Any, **kwargs: Any) -> Any:
        self._bound()
        return self._sock.recv_into(*args, **kwargs)

    def recv(self, *args: Any, **kwargs: Any) -> Any:
        self._bound()
        return self._sock.recv(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


def _read_response_with_deadline(resp: Any, deadline: float) -> None:
    """Read a streamed response body under one wall-clock deadline and close it cleanly.

    ``requests`` applies ``timeout=`` per socket read rather than to the whole
    response, so a server dripping bytes faster than the timeout would keep the
    call open indefinitely. Wrapping the buffered reader's underlying socket so
    every ``recv``/``recv_into`` shrinks its timeout to the remaining budget
    bounds Content-Length, chunked (including extensions and trailers), and
    compressed responses alike.
    """
    resp_cls = getattr(requests, 'Response', None)
    if not (isinstance(resp_cls, type) and isinstance(resp, resp_cls)):
        return
    if getattr(resp, '_content_consumed', False):
        return
    raw = getattr(resp, 'raw', None)
    if raw is None or not (hasattr(raw, 'read1') and hasattr(raw, '_init_decoder') and hasattr(raw, '_decode')):
        return

    try:
        from urllib3.exceptions import HTTPError as Urllib3HTTPError
    except ImportError:
        Urllib3HTTPError = ()  # type: ignore[assignment]

    fp_raw = getattr(getattr(getattr(raw, '_fp', None), 'fp', None), 'raw', None)
    orig_fp_sock = getattr(fp_raw, '_sock', None) if fp_raw is not None else None
    wrapped_fp_sock = False
    if fp_raw is not None and orig_fp_sock is not None and hasattr(orig_fp_sock, 'settimeout'):
        fp_raw._sock = _DeadlineSocket(orig_fp_sock, deadline)
        wrapped_fp_sock = True

    buf = bytearray()
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _requests_error(('ReadTimeout', 'Timeout'), 'Read timed out.')
            try:
                if not wrapped_fp_sock:
                    sock = getattr(getattr(raw, '_connection', None), 'sock', None)
                    if sock is not None:
                        sock.settimeout(remaining)
                chunk = raw.read1(_READ_CHUNK_SIZE, decode_content=False)
            except TimeoutError:
                raise _requests_error(('ReadTimeout', 'Timeout'), 'Read timed out.') from None
            except requests.RequestException:
                raise
            except (OSError, Urllib3HTTPError) as exc:
                raise _translate_urllib3_error(exc) from None
            if not chunk:
                if time.monotonic() > deadline:
                    raise _requests_error(('ReadTimeout', 'Timeout'), 'Read timed out.')
                break
            buf.extend(chunk)
        if buf:
            try:
                raw._init_decoder()
                body = raw._decode(bytes(buf), decode_content=True, flush_decoder=True)
            except Urllib3HTTPError as exc:
                raise _translate_urllib3_error(exc) from None
        else:
            body = b''
        resp._content = body
        resp._content_consumed = True
    except BaseException:
        # Discard a partially-read connection rather than returning it to the pool.
        conn = getattr(raw, '_connection', None)
        if conn is not None:
            conn.close()
        resp.close()
        raise
    else:
        resp.close()
    finally:
        if wrapped_fp_sock:
            fp_raw._sock = orig_fp_sock


class SystemTrustAdapter(HTTPAdapter):
    """HTTPS transport that verifies against the system's certificate store as well as certifi's bundle.

    requests alone verifies against certifi's bundle. n8n is commonly
    self-hosted, and a self-hosted instance behind a private CA is trusted
    through the system's store, so every verifying connection uses one context
    holding both. A call that turns verification off gets requests' own
    unverified pool and never touches that context.
    """

    def __init__(self) -> None:
        """Build the verifying context once: the system's store and the operator's CA, then certifi's bundle."""
        # roots_pem() is certifi's bundle with the operator's CA beside it, as the system's store has it here
        self._context = ssl_context(system_store=True, extra_pem=roots_pem())
        super().__init__()

    def build_connection_pool_key_attributes(self, request, verify, cert=None):  # noqa: ANN001, ANN201
        """The pool key requests builds, with the shared context for a verifying call."""
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(request, verify, cert)
        if verify is True:
            pool_kwargs['ssl_context'] = self._context
        return host_params, pool_kwargs

    def cert_verify(self, conn, url, verify, cert) -> None:  # noqa: ANN001
        """The check requests makes, without loading a bundle per connection: the context already holds the trust."""
        super().cert_verify(conn, url, verify, cert)
        if verify is True:
            conn.ca_certs = None
            conn.ca_cert_dir = None


def open_http_session() -> requests.Session:
    """Build the one HTTP session a caller's n8n calls share.

    It carries no credential: the API key and the webhook auth stay per-call
    headers, so a webhook never sees the REST key. It reads nothing from the
    process environment (no proxy, ``.netrc``, ``REQUESTS_CA_BUNDLE`` or
    ``CURL_CA_BUNDLE``), verifies HTTPS against the system's certificate store
    and certifi's bundle (``SystemTrustAdapter``), and keeps no cookie from one
    call for the next, as the per-call requests it replaces did not. The owner
    closes it when the pipeline ends.
    """
    http = no_cookie_session()
    http.mount('https://', SystemTrustAdapter())
    return http


# ---------------------------------------------------------------------------
# Public REST API ({base_url}/api/v1/...)
# ---------------------------------------------------------------------------


def call(
    http: requests.Session,
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
    verify_tls: bool = True,
    timeout: float = DEFAULT_TIMEOUT,
) -> Any:
    """Make an authenticated n8n public-API call and return parsed JSON.

    The call carries the API key, so it follows no redirect: a redirect is an
    error naming the host it points to. Raises ``ValueError`` with a
    human-readable message on missing key, redirect, transport failure, or
    HTTP error. Returns ``{}`` for 204 No Content.
    """
    if not api_key:
        raise ValueError(
            'n8n API key is required for this operation (listing workflows or polling '
            "executions). Set the n8n connection's API Key (X-N8N-API-KEY)."
        )

    url = f'{base_url}{API_PREFIX}{path}'
    headers = {'X-N8N-API-KEY': api_key, 'accept': 'application/json'}
    method_u = method.upper()
    clean_params = {k: v for k, v in (params or {}).items() if v is not None}

    # Retry transient failures, but ONLY on idempotent GETs (never replay a POST
    # like activate/deactivate). Honors Retry-After on 429/503.
    attempt = 0
    while True:
        deadline = time.monotonic() + timeout
        try:
            resp = http.request(
                method_u,
                url,
                headers=headers,
                params=clean_params,
                json=body,
                timeout=timeout,
                verify=verify_tls,
                stream=True,
                allow_redirects=False,
            )
            _read_response_with_deadline(resp, deadline)
        except requests.RequestException as exc:
            if method_u == 'GET' and attempt < _MAX_GET_RETRIES:
                attempt += 1
                time.sleep(min(2.0**attempt, _MAX_BACKOFF))
                continue
            # The type only: requests' InvalidSchema and InvalidURL quote the whole URL, a login in it included
            raise ValueError(f'n8n API request failed: {type(exc).__name__}') from None
        if resp.status_code in _RETRY_STATUSES and method_u == 'GET' and attempt < _MAX_GET_RETRIES:
            attempt += 1
            time.sleep(_retry_delay(resp, attempt))
            continue
        break

    if resp.status_code in _REDIRECT_STATUSES:
        raise ValueError(_redirect_refusal(url, resp))

    if resp.status_code == 204:
        return {}

    if resp.status_code in (401, 403):
        raise ValueError(f'n8n API {resp.status_code}: unauthorized — check the API key (X-N8N-API-KEY).')

    if not resp.ok:
        raise ValueError(f'n8n API {resp.status_code}: {_error_message(resp)}')

    try:
        return resp.json()
    except ValueError:
        return {}


# ---------------------------------------------------------------------------
# Webhook trigger ({base_url}/webhook/... or /webhook-test/...)
# ---------------------------------------------------------------------------


def trigger_webhook(
    http: requests.Session,
    base_url: str,
    path: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    files: Optional[Dict[str, Any]] = None,
    method: str = 'POST',
    auth: Optional[Dict[str, str]] = None,
    test_mode: bool = False,
    verify_tls: bool = True,
    timeout: float = DEFAULT_TIMEOUT,
) -> Any:
    """Fire a workflow's webhook and return the parsed response body.

    ``path`` is the webhook path configured on the workflow's Webhook node
    (not the workflow id). ``test_mode`` targets ``/webhook-test/`` (the editor's
    one-shot listener) instead of the activated production ``/webhook/`` route.

    A webhook call that carries the connection's webhook credential follows no
    redirect: a redirect is an error naming the host it points to. One with no
    credential follows redirects.

    Raises ``ValueError`` on redirect (with a credential), transport failure or
    HTTP error; a 404 is mapped to a clear "activate/publish the workflow"
    message since a production webhook only exists once the workflow is active.
    """
    segment = 'webhook-test' if test_mode else 'webhook'
    url = f'{base_url}/{segment}/{path.lstrip("/")}'
    headers, basic_auth = _apply_webhook_auth(auth)
    signed = bool(headers) or basic_auth is not None

    kwargs: Dict[str, Any] = {
        'headers': headers,
        'auth': basic_auth,
        'timeout': timeout,
        'stream': True,
        # The n8n connection's Verify TLS field, as call and preflight pass it (their named exceptions in the node
        # lint); a key of this dict, so that rule does not see it here
        'verify': verify_tls,
        'allow_redirects': not signed,
    }
    if files:
        # multipart/form-data: text fields (data=) + binary parts (files=)
        kwargs['data'] = payload or {}
        kwargs['files'] = files
    elif method.upper() != 'GET':
        kwargs['json'] = payload or {}
    elif payload:
        kwargs['params'] = payload

    deadline = time.monotonic() + timeout
    try:
        resp = http.request(method.upper(), url, **kwargs)
        _read_response_with_deadline(resp, deadline)
    except requests.RequestException as exc:
        # The type only: requests' InvalidSchema and InvalidURL quote the whole URL, a login in it included
        raise ValueError(f'n8n webhook request failed: {type(exc).__name__}') from None

    if signed and resp.status_code in _REDIRECT_STATUSES:
        raise ValueError(_redirect_refusal(url, resp))

    if resp.status_code == 404:
        raise ValueError(
            f'n8n webhook not found at {_without_login(url)}. A production webhook only exists once the '
            'workflow is activated/published in n8n — activate it, or enable test mode while '
            'editing the workflow.'
        )

    if not resp.ok:
        raise ValueError(f'n8n webhook {resp.status_code}: {_error_message(resp)}')

    return parse_response(resp)


# Content types we treat as binary (returned to the caller as raw bytes).
_BINARY_CTYPES = {'application/octet-stream', 'application/pdf', 'application/zip'}


def parse_response(resp: 'requests.Response') -> Any:
    """Parse an n8n response: binary (image/audio/video/octet-stream) → bytes dict,
    JSON when possible, else text.
    """
    ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
    if ctype.startswith(('image/', 'audio/', 'video/')) or ctype in _BINARY_CTYPES:
        return {'__rr_binary__': True, 'mime': ctype or 'application/octet-stream', 'data': resp.content}
    try:
        return resp.json()
    except ValueError:
        return resp.text


def is_started_ack(body: Any) -> bool:
    """True if ``body`` is n8n's "workflow started" ack (i.e. no result was returned).

    A workflow returns real data only when it ends in a "Respond to Webhook" node
    (or the Webhook node is set to respond when the last node finishes). Otherwise
    n8n replies with ``{"message": "Workflow was started"}`` and the caller should
    be told to add a Respond node rather than treating the ack as a result.
    """
    return isinstance(body, dict) and str(body.get('message', '')).strip().lower() == _STARTED_ACK


# ---------------------------------------------------------------------------
# Async execution polling
# ---------------------------------------------------------------------------

# Execution states that mean the run is over (n8n reports these in `status`).
_FINISHED_STATES = {'success', 'error', 'crashed', 'canceled'}


def find_workflow_id_by_path(
    http: requests.Session,
    base_url: str,
    api_key: str,
    path: str,
    *,
    verify_tls: bool = True,
) -> str:
    """Resolve a webhook path to its workflow id via the public API.

    Async polling filters executions by **workflow id**, but the node is
    configured with the webhook **path** — this bridges the two. Raises
    ``ValueError`` if no workflow exposes the path (or the API key is missing).
    """
    target = path.lstrip('/')
    cursor: Optional[str] = None
    # Page through the whole catalog (cursor-paginated) instead of truncating at
    # one page — a path on workflow #300 must still resolve.
    for _ in range(_MAX_PAGES):
        params: Dict[str, Any] = {'limit': 100}
        if cursor:
            params['cursor'] = cursor
        data = call(http, base_url, api_key, 'GET', '/workflows', params=params, verify_tls=verify_tls)
        items = data.get('data', []) if isinstance(data, dict) else (data or [])
        for workflow in items:
            if not isinstance(workflow, dict):
                continue
            # The list endpoint normally embeds nodes; fall back to a detail fetch if not.
            if 'nodes' not in workflow and workflow.get('id'):
                try:
                    workflow = call(
                        http, base_url, api_key, 'GET', f'/workflows/{workflow["id"]}', verify_tls=verify_tls
                    )
                except ValueError:
                    continue
            if target in extract_webhook_paths(workflow):
                return str(workflow.get('id'))
        cursor = data.get('nextCursor') if isinstance(data, dict) else None
        if not cursor:
            break
    raise ValueError(
        f'No workflow with webhook path "{target}" found on the n8n instance — check the path '
        "on the workflow's Webhook node."
    )


def _parse_iso(ts: Any) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp to a tz-aware datetime (UTC when no offset).

    Tolerates a trailing ``Z`` (how n8n renders UTC) as well as ``+00:00`` (how we
    render ``started_after``), so execution timestamps compare chronologically
    instead of lexicographically. Returns ``None`` if missing or unparseable.
    """
    if not ts:
        return None
    s = str(ts)
    if s.endswith('Z'):
        s = s[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def wait_for_execution(
    http: requests.Session,
    base_url: str,
    api_key: str,
    workflow_id: str,
    *,
    correlation_id: Optional[str] = None,
    started_after: Optional[str] = None,
    timeout: float = 120,
    poll_interval: float = 2.0,
    verify_tls: bool = True,
) -> Dict[str, Any]:
    """Poll executions for ``workflow_id`` until a matching run finishes.

    Matching: prefer an execution whose data echoes ``correlation_id`` (we inject
    it into the trigger payload, so the webhook node's recorded input contains
    it). Without a correlation id, fall back to the first finished execution with
    ``startedAt > started_after`` — documented as racy under concurrent runs.

    Returns the shaped execution (with data). Raises ``ValueError`` if the run
    finished in a non-success state or nothing matched before ``timeout``.
    """
    deadline = time.monotonic() + timeout
    interval = max(0.5, poll_interval)
    checked: set = set()
    started_dt = _parse_iso(started_after)

    while time.monotonic() < deadline:
        data = call(
            http,
            base_url,
            api_key,
            'GET',
            '/executions',
            params={'workflowId': workflow_id, 'limit': 50},
            verify_tls=verify_tls,
        )
        items = data.get('data', []) if isinstance(data, dict) else (data or [])
        for summary in items:
            if not isinstance(summary, dict):
                continue
            eid = summary.get('id')
            if eid in checked:
                continue
            if started_dt is not None:
                summary_dt = _parse_iso(summary.get('startedAt'))
                if summary_dt is not None and summary_dt < started_dt:
                    checked.add(eid)
                    continue
            if summary.get('status') not in _FINISHED_STATES:
                continue  # still running — recheck next round

            full = call(
                http,
                base_url,
                api_key,
                'GET',
                f'/executions/{eid}',
                params={'includeData': 'true'},
                verify_tls=verify_tls,
            )
            checked.add(eid)
            if correlation_id and correlation_id not in json.dumps(full.get('data') or {}, default=str):
                continue  # finished, but not our run

            status = full.get('status') or summary.get('status')
            if status != 'success':
                raise ValueError(f'n8n execution {eid} finished with status "{status}" — check the workflow run.')
            return clean_execution(full, base_url=base_url)

        time.sleep(interval)
        interval = min(interval * 1.5, 10.0)

    msg = (
        f'Timed out after {timeout:.0f}s waiting for the n8n execution to finish — the workflow may '
        "still be running. Check n8n's Executions view, or raise the async timeout in the node config."
    )
    if correlation_id:
        msg += (
            ' If the workflow never echoes `_rr_correlation_id` in its data, async matching cannot '
            'identify the run — pass that field through the workflow, or use sync mode.'
        )
    raise ValueError(msg)


# ---------------------------------------------------------------------------
# Reachability preflight
# ---------------------------------------------------------------------------


def preflight(
    http: requests.Session, base_url: str, *, verify_tls: bool = True, timeout: float = PREFLIGHT_TIMEOUT
) -> None:
    """Probe the n8n instance; raise a deploy-aware ``ValueError`` if unreachable.

    Converts the opaque connection error users hit when RocketRide runs in Docker
    (where ``localhost`` is the container, not the host) into a concrete fix.
    """
    deadline = time.monotonic() + timeout
    try:
        resp = http.get(f'{base_url}/healthz', timeout=timeout, verify=verify_tls, stream=True)
        _read_response_with_deadline(resp, deadline)
        return
    except requests.RequestException as exc:
        # Chained to nothing, as the request errors are: requests' text can quote the whole URL, a login in it
        raise ValueError(_unreachable_message(base_url, exc)) from None


def _unreachable_message(base_url: str, exc: Exception) -> str:
    host = (urlparse(base_url).hostname or '').lower()
    base = f'Could not reach n8n at {_without_login(base_url)} ({type(exc).__name__}).'
    if host in _LOCAL_HOSTS and _in_container():
        return (
            f'{base} RocketRide appears to be running in a container, so "{host}" points at the '
            'container itself, not your machine. Use http://host.docker.internal:5678 (Docker '
            'Desktop, or add `extra_hosts: ["host.docker.internal:host-gateway"]` on Linux), or '
            'put n8n on the same Docker network and use http://n8n:5678.'
        )
    return f"{base} Is n8n running, and is the n8n connection's URL correct?"


def _without_login(url: str) -> str:
    """The URL as a message or a returned link shows it: a login written before its host left out.

    A base URL may carry ``user:pass@`` before its host; the address is printed in the unreachable and 404 messages
    and in an execution's link, none of which may quote that password.

    Args:
        url: The URL to show.

    Returns:
        The URL with any ``user:pass@`` (or ``user@``) before its host removed; any other URL unchanged.
    """
    # Split by hand, not with urlsplit: a malformed address (an unclosed IPv6 bracket) makes urlsplit raise, and this
    # builds an error message, which must not fail in turn
    scheme, sep, rest = url.partition('://')
    if not sep:
        scheme, rest = '', url
    end = min((i for i in (rest.find(c) for c in '/?#') if i >= 0), default=len(rest))
    authority = rest[:end]
    if '@' not in authority:
        return url
    return f'{scheme}{sep}{authority.rpartition("@")[2]}{rest[end:]}'


def _in_container() -> bool:
    """Best-effort detection of whether we're running inside a container."""
    if os.path.exists('/.dockerenv'):
        return True
    try:
        with open('/proc/1/cgroup', encoding='utf-8') as fh:
            contents = fh.read()
        return any(marker in contents for marker in ('docker', 'kubepods', 'containerd'))
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _redirect_refusal(url: str, resp: 'requests.Response') -> str:
    """
    The sentence a redirect on a request carrying the connection's credential meets: it names the host, never a secret.

    Args:
        url: The URL the request was sent to.
        resp: n8n's redirect answer.

    Returns:
        The refusal, naming the host the redirect points to (no path, query or login).
    """
    try:
        target = urlparse(urljoin(url, resp.headers.get('Location') or '')).hostname or ''
    except ValueError:
        target = ''
    shown = target or 'an address that names no host'
    return (
        f"n8n answered with a redirect to {shown}; the node follows no redirect with the n8n connection's API key or "
        "webhook credential. Set the connection's URL to the address n8n answers on itself."
    )


def _retry_delay(resp: 'requests.Response', attempt: int) -> float:
    """Seconds to wait before a retry — honor Retry-After, else exponential backoff."""
    retry_after = resp.headers.get('Retry-After')
    if retry_after:
        try:
            return min(float(retry_after), _MAX_BACKOFF)
        except ValueError:
            pass
    return min(2.0**attempt, _MAX_BACKOFF)


def _apply_webhook_auth(auth: Optional[Dict[str, str]]) -> Tuple[Dict[str, str], Optional[Tuple[str, str]]]:
    """Translate a webhook-auth config dict into (headers, requests-basic-auth)."""
    headers: Dict[str, str] = {}
    if not auth:
        return headers, None
    kind = (auth.get('type') or 'none').lower()
    if kind == 'header':
        name = (auth.get('name') or '').strip()
        if name:
            headers[name] = auth.get('value', '')
    elif kind == 'basic':
        return headers, (auth.get('user', ''), auth.get('password', ''))
    elif kind in ('bearer', 'jwt'):
        # n8n's Bearer and JWT webhook auth both expect the token in the
        # Authorization header as a Bearer credential.
        token = (auth.get('value') or '').strip()
        if token:
            headers['Authorization'] = f'Bearer {token}'
    return headers, None


def _error_message(resp: requests.Response) -> str:
    """Extract a concise error message from an n8n error response."""
    try:
        data = resp.json()
        if isinstance(data, dict):
            return str(data.get('message') or data.get('error') or resp.text or resp.reason)
    except ValueError:
        pass
    return resp.text or resp.reason or 'unknown error'


# ---------------------------------------------------------------------------
# Response shapers — compact, agent-friendly output
# ---------------------------------------------------------------------------


def clean_workflow(w: Dict[str, Any]) -> Dict[str, Any]:
    """Shape an n8n workflow object, including any webhook paths it exposes."""
    if not isinstance(w, dict):
        return {}
    return {
        'id': w.get('id'),
        'name': w.get('name'),
        'active': w.get('active'),
        'createdAt': w.get('createdAt'),
        'updatedAt': w.get('updatedAt'),
        'tags': [t.get('name') for t in (w.get('tags') or []) if isinstance(t, dict)],
        'webhookPaths': extract_webhook_paths(w),
    }


def clean_execution(e: Dict[str, Any], base_url: Optional[str] = None) -> Dict[str, Any]:
    """Shape an n8n execution object (keeps ``data`` when present).

    When ``base_url`` is given and the id + workflow id are known, also include a
    ``url`` deep-link into n8n's execution view for cross-system observability.
    """
    if not isinstance(e, dict):
        return {}
    shaped = {
        'id': e.get('id'),
        'finished': e.get('finished'),
        'mode': e.get('mode'),
        'status': e.get('status'),
        'startedAt': e.get('startedAt'),
        'stoppedAt': e.get('stoppedAt'),
        'workflowId': e.get('workflowId'),
    }
    if 'data' in e:
        shaped['data'] = e.get('data')
    if base_url and shaped.get('id') and shaped.get('workflowId'):
        shown = _without_login(base_url).rstrip('/')
        shaped['url'] = f'{shown}/workflow/{shaped["workflowId"]}/executions/{shaped["id"]}'
    return shaped


def extract_webhook_paths(workflow: Dict[str, Any]) -> list:
    """Pull the configured ``path`` from any Webhook trigger nodes in a workflow.

    Useful for the config picker: a workflow id is not its webhook path, so the
    path must be read from the Webhook node's parameters.
    """
    paths = []
    for node in workflow.get('nodes') or []:
        if not isinstance(node, dict):
            continue
        if 'webhook' in str(node.get('type', '')).lower():
            path = (node.get('parameters') or {}).get('path')
            if path:
                paths.append(path)
    return paths
