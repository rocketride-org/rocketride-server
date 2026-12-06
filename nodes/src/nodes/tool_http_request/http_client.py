# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OF OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
HTTP request execution engine.

Accepts a fully-specified request descriptor (URL, method, headers, auth, body,
params) and returns a structured response dict.  Uses the ``requests`` library.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Optional
from urllib.parse import quote, urlsplit

import requests
from requests.auth import HTTPBasicAuth

from ai.common.utils import (
    HostResolutionError,
    canonicalize_url,
    pinned_session,
    resolve_public_addresses,
    url_has_dot_segments,
)

DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 300

#: The sentence a full URL is refused with on the connection. It never echoes the URL, which names another host.
OTHER_ORIGIN_REFUSED = (
    'url must be a path on the connection\'s server, such as "/users/1": Bearer and Basic run on the '
    "node's connection, which reaches only its own server, so a URL that names a scheme or a host "
    '(another origin) is refused'
)

#: The sentence a path the connection will not be sent is refused with. It never echoes the path.
PATH_REFUSED = (
    'url must be a path that starts with a single "/": no backslash, no "#", no "@" before the query, '
    'no ".." and no encoded "/" or "\\"'
)

#: ``%2f`` and ``%5c`` in any case: an encoded "/" or "\", which a server may decode into a separator.
_ENCODED_SEPARATOR = re.compile(r'%(2f|5c)', re.IGNORECASE)

# (family, socktype, proto, sockaddr) from ai.common.utils.resolve_public_addresses.
ResolvedAddress = tuple[int, int, int, tuple]


def execute_request(
    *,
    url: str,
    method: str,
    query_params: Optional[Dict[str, str]] = None,
    path_params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    auth: Optional[Dict[str, Any]] = None,
    body: Optional[Dict[str, Any]] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Execute an HTTP request and return a structured response.

    Raises ``requests.RequestException`` on transport-level failures.
    """
    start = time.monotonic()
    resolved_url = _build_final_url(url, path_params=path_params, query_params=query_params, auth=auth)
    validated_addresses = _validate_public_url(resolved_url)

    req_headers = dict(headers or {})
    req_auth = None

    _apply_auth(auth, req_headers, req_auth_out := [None])
    req_auth = req_auth_out[0]

    if any(name.lower() == 'host' for name in req_headers):
        raise ValueError('The Host header is derived from the validated URL and cannot be overridden')

    req_kwargs: Dict[str, Any] = {
        'method': method.upper(),
        'url': resolved_url,
        'headers': req_headers,
        'params': None,
        'auth': req_auth,
        # Redirect targets have not passed the URL whitelist or network-address
        # checks. Return 3xx responses to the caller instead of following them.
        'allow_redirects': False,
    }

    _apply_body(body, req_headers, req_kwargs)

    if timeout is not None and timeout > 0:
        req_kwargs['timeout'] = min(timeout, MAX_TIMEOUT_SECONDS)
    else:
        req_kwargs['timeout'] = DEFAULT_TIMEOUT_SECONDS

    transport_error = None
    try:
        resp = _request_with_validated_addresses(req_kwargs, validated_addresses)
    except requests.RequestException as error:
        transport_error = _sanitize_transport_error(error)
    if transport_error is not None:
        raise transport_error
    elapsed_ms = round((time.monotonic() - start) * 1000)

    return _build_response(resp, elapsed_ms)


def connection_path(url: str, path_params: Optional[Dict[str, str]] = None) -> str:
    """
    The path a call on the connection sends, its ``:name`` placeholders replaced; refused unless it can only address the connection's server.

    The path is appended to the connection's URL at the egress proxy, and the
    session sends to the proxy's origin only. The node never sees the
    connection's own server, so a full URL (a scheme, or a ``//host`` prefix)
    cannot be told to be that server's and is refused as another origin. Every
    other spelling that could steer a URL parser (the node's, the proxy's or
    the server's) toward another path root is refused too: a backslash, a ``#``
    (dropped before sending, so the path checked would not be the path sent),
    an ``@`` before the query, a ``..`` segment and an encoded ``/`` or ``\\``.

    Args:
        url: The ``url`` the agent gave.
        path_params: Path-only parameter replacements, each kept one segment.

    Returns:
        The path, with its query when it carried one.

    Raises:
        ValueError: The URL names an origin, or the path is one the connection is never sent.
    """
    if urlsplit(url).scheme or url.startswith('//') or '://' in url:
        raise ValueError(OTHER_ORIGIN_REFUSED)
    path = _resolve_path_params(url, path_params)
    route = path.split('?', 1)[0]
    if not path.startswith('/') or path.startswith('//') or '\\' in path or '#' in path:
        raise ValueError(PATH_REFUSED)
    if '@' in route or url_has_dot_segments(f'http://h{route}') or '..' in route or _ENCODED_SEPARATOR.search(route):
        raise ValueError(PATH_REFUSED)
    return path


def execute_connection_request(
    *,
    session: Any,
    base_url: str,
    path: str,
    method: str,
    query_params: Optional[Dict[str, str]] = None,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[Dict[str, Any]] = None,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Send one request on the node's connection and return the same structured response as :func:`execute_request`.

    The request goes to the egress proxy (``base_url`` is the connection's URL
    there), which writes the connection's credential into it; the node adds no
    Authorization of its own. No DNS or public-address check runs here: the
    proxy is the engine's own, and it judges the connection's server under the
    server's network rules. A refusal of the proxy's own is raised by the
    session as ``ProxyRefused``, in the proxy's words (``proxy_refusal``).

    Args:
        session: The control's session at the proxy (``ai.egress.sdk.sdk_requests_session``).
        base_url: The connection's URL at the proxy.
        path: The path on the connection's server (:func:`connection_path`).
        method: The HTTP method.
        query_params: Query parameters appended to the path.
        headers: The request's headers (defaults merged under the call's).
        body: The canonical body descriptor.
        timeout: Seconds, capped at :data:`MAX_TIMEOUT_SECONDS`; the default when unset.

    Returns:
        The structured response.

    Raises:
        requests.RequestException: A transport failure, with no request URL in it.
        ProxyRefused: The egress proxy refused the request; the message is its own sentence.
    """
    start = time.monotonic()
    req_headers = dict(headers or {})
    if any(name.lower() == 'host' for name in req_headers):
        raise ValueError('The Host header is derived from the connection and cannot be overridden')

    req_kwargs: Dict[str, Any] = {
        'method': method.upper(),
        'url': base_url.rstrip('/') + path,
        'headers': req_headers,
        'params': query_params or None,
        # A redirect target is no path on the connection: return 3xx responses as before
        'allow_redirects': False,
    }
    _apply_body(body, req_headers, req_kwargs)
    req_kwargs['timeout'] = (
        min(timeout, MAX_TIMEOUT_SECONDS) if timeout is not None and timeout > 0 else DEFAULT_TIMEOUT_SECONDS
    )

    transport_error = None
    try:
        resp = session.request(**req_kwargs)
    except requests.RequestException as error:
        transport_error = _sanitize_transport_error(error)
    if transport_error is not None:
        raise transport_error
    return _build_response(resp, round((time.monotonic() - start) * 1000))


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _request_with_validated_addresses(req_kwargs: Dict[str, Any], addresses: tuple[ResolvedAddress, ...]):
    """Execute one request using only the DNS addresses already validated.

    The shared pinned session ignores environment proxies and ``.netrc``,
    keeps a custom CA bundle, and connects only to ``addresses``.
    """
    with pinned_session(addresses) as session:
        return session.request(**req_kwargs)


def _sanitize_transport_error(error: requests.RequestException) -> requests.RequestException:
    """Return a same-type transport error without request URL state."""
    try:
        return type(error)('HTTP request failed')
    except TypeError:
        return requests.RequestException('HTTP request failed')


def _validate_public_url(url: str) -> tuple[ResolvedAddress, ...]:
    """Reject malformed URLs and destinations outside the public Internet."""
    parsed = urlsplit(url)
    _reject_url_userinfo(parsed)
    if parsed.scheme.lower() not in {'http', 'https'}:
        raise ValueError('URL scheme must be http or https')
    if not parsed.hostname:
        raise ValueError('URL must include a hostname')

    if url_has_dot_segments(url):
        raise ValueError('URL path must not contain dot segments')

    try:
        port = parsed.port
    except ValueError:
        raise ValueError('URL port is invalid') from None
    if port == 0:
        raise ValueError('URL port is invalid')

    try:
        return resolve_public_addresses(url)
    except HostResolutionError as error:
        # A DNS failure is a transport error, not a policy rejection.
        raise requests.ConnectionError(str(error)) from None


def _reject_url_userinfo(parsed) -> None:
    """Reject URL credentials so they cannot alter the validated destination."""
    if parsed.username is not None:
        raise ValueError('URL must not include userinfo')


def _resolve_path_params(url: str, path_params: Optional[Dict[str, str]]) -> str:
    """Replace ``:name`` placeholders in the URL path with literal segments."""
    if not path_params:
        return url
    parsed = urlsplit(url)
    resolved_path = parsed.path
    for key, value in path_params.items():
        if str(value) in {'.', '..'}:
            raise ValueError('Path parameter values cannot be dot segments')
        # Encode (safe='') so the value stays one path segment and cannot slip
        # past the final URL allowlist. The function replacement keeps it
        # literal (no re.sub backslash/group-ref interpretation, e.g. '\1' ->
        # re.error). Only the parsed path is eligible for substitution, so a
        # parameter cannot replace the URL's scheme, hostname, port, or query.
        replacement = quote(str(value), safe='')
        resolved_path = re.sub(rf':{re.escape(key)}\b', lambda _m, r=replacement: r, resolved_path)
    return parsed._replace(path=resolved_path).geturl()


def _build_final_url(
    url: str,
    *,
    path_params: Optional[Dict[str, str]] = None,
    query_params: Optional[Dict[str, str]] = None,
    auth: Optional[Dict[str, Any]] = None,
) -> str:
    """Return the canonical URL after every URL-affecting request option."""
    resolved_url = canonicalize_url(_resolve_path_params(url, path_params))
    merged_params = dict(query_params or {})
    merged_params.update(_api_key_query_params(auth))
    if not merged_params:
        return resolved_url
    prepared_url = requests.Request('GET', resolved_url, params=merged_params).prepare().url
    return canonicalize_url(prepared_url)


def _api_key_query_params(auth: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Extract query-based API-key auth for final URL construction."""
    if not isinstance(auth, dict):
        return {}
    auth_type = auth.get('type') or 'none'
    if not isinstance(auth_type, str) or auth_type.strip().lower() != 'api_key':
        return {}
    api_key = auth.get('api_key') or {}
    if not isinstance(api_key, dict):
        return {}
    add_to = api_key.get('add_to') or 'header'
    if not isinstance(add_to, str) or add_to.strip().lower() != 'query_param':
        return {}
    return {api_key.get('key', ''): api_key.get('value', '')}


def _apply_auth(
    auth: Optional[Dict[str, Any]],
    headers: Dict[str, str],
    req_auth_out: list,
) -> None:
    """Mutate *headers* / *req_auth_out* based on auth config."""
    if not auth:
        return
    auth_type = (auth.get('type') or 'none').strip().lower()
    if auth_type == 'none':
        return

    if auth_type == 'basic':
        basic = auth.get('basic') or {}
        req_auth_out[0] = HTTPBasicAuth(
            basic.get('username', ''),
            basic.get('password', ''),
        )

    elif auth_type == 'bearer':
        bearer = auth.get('bearer') or {}
        token = bearer.get('token', '')
        headers['Authorization'] = f'Bearer {token}'

    elif auth_type == 'api_key':
        api_key = auth.get('api_key') or {}
        key = api_key.get('key', '')
        value = api_key.get('value', '')
        add_to = (api_key.get('add_to') or 'header').strip().lower()
        if add_to != 'query_param':
            headers[key] = value


def _apply_body(
    body: Optional[Dict[str, Any]],
    headers: Dict[str, str],
    req_kwargs: Dict[str, Any],
) -> None:
    """Populate *req_kwargs* with the appropriate body payload."""
    if not body:
        return
    body_type = (body.get('type') or 'none').strip().lower()
    if body_type == 'none':
        return

    if body_type == 'raw':
        raw = body.get('raw') or {}
        content = raw.get('content', '')
        content_type = raw.get('content_type', 'application/json')
        headers.setdefault('Content-Type', content_type)
        req_kwargs['data'] = content

    elif body_type == 'form_data':
        form_data = body.get('form_data') or {}
        # multipart/form-data: pass each field as a tuple so ``requests``
        # builds the multipart envelope automatically.
        req_kwargs['files'] = {k: (None, v) for k, v in form_data.items()}

    elif body_type == 'x_www_form_urlencoded':
        urlencoded = body.get('urlencoded') or {}
        req_kwargs['data'] = urlencoded


def _build_response(resp: requests.Response, elapsed_ms: int) -> Dict[str, Any]:
    """Convert a ``requests.Response`` into a structured dict for the agent."""
    content_type = resp.headers.get('Content-Type', '')

    parsed_json = None
    if 'json' in content_type or 'javascript' in content_type:
        try:
            parsed_json = resp.json()
        except Exception:
            pass

    return {
        'status_code': resp.status_code,
        'status_text': resp.reason or '',
        'headers': dict(resp.headers),
        'body': resp.text,
        'json': parsed_json,
        'elapsed_ms': elapsed_ms,
        'content_type': content_type,
    }
