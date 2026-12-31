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

import codecs
import json
import re
import ssl
import time
from typing import Any, Dict, Optional
from urllib.parse import quote, urlsplit

import requests
from requests.auth import HTTPBasicAuth
from requests.compat import chardet

from ai.common.utils import (
    HostResolutionError,
    abort_after,
    canonicalize_url,
    pinned_session,
    read_capped,
    resolve_public_addresses,
    url_has_dot_segments,
)

DEFAULT_TIMEOUT_SECONDS = 30
MAX_TIMEOUT_SECONDS = 300
# Largest body returned by default (the node's maxResponseKB); the rest is not read and the result says `truncated: true`.
MAX_BODY_BYTES = 1024 * 1024
# Largest total of header names and values returned; the headers past it are left out.
MAX_HEADER_BYTES = 64 * 1024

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
    origin: Optional[Any] = None,
    ca_bundle: Optional[str] = None,
    ca_pem: str = '',
    max_body_bytes: int = MAX_BODY_BYTES,
    process: Any,
) -> Dict[str, Any]:
    """Execute an HTTP request and return a structured response.

    ``origin`` is the connection's (``ai.common.utils.ConnectionOrigin``) in the connection mode: the final URL,
    every path and query parameter applied, must be on its server and under its path, or nothing is resolved, no
    credential is attached and nothing is sent. None in every other mode.

    ``ca_bundle`` is the file a connection that gives its own CA verifies against (that CA and the operator's only),
    ``ca_pem`` that CA's text: a server whose certificate does not chain to it is refused in words. None and '' in
    every other case, which verifies as before.

    ``max_body_bytes`` is the largest body returned. ``process`` is the node's ``self.process``: it starts the timer
    that aborts a request still running when ``timeout`` has passed, the body's download included.

    Raises ``requests.RequestException`` on transport-level failures (``requests.Timeout`` once ``timeout`` has
    passed), and ``ConnectionOriginError`` (a ``ValueError``) for a URL off the connection's origin.
    """
    start = time.monotonic()
    resolved_url = _build_final_url(url, path_params=path_params, query_params=query_params, auth=auth)
    if origin is not None:
        origin.require(resolved_url)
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
    context = None
    if ca_bundle:
        # Deferred: an engine-path import, reached only on a connection that gives its own CA
        from ai.common.utils.outbound import connection_context, connection_requests_kwargs

        # The connection's own CA and the operator's only: the public roots are not in the file, and the session
        # verifies with a pinned context, since one urllib3 built would trust the machine's store beside the file
        req_kwargs.update(connection_requests_kwargs(ca_bundle))
        context = connection_context(ca_pem, pinned=True)

    transport_error = None
    try:
        resp, body, truncated = _request_with_validated_addresses(
            req_kwargs, validated_addresses, max_body_bytes, process, context
        )
    except _DeadlineExceeded as error:
        transport_error = error
    except requests.RequestException as error:
        transport_error = _pinned_refusal(error, ca_pem) or _sanitize_transport_error(error)
    if transport_error is not None:
        raise transport_error
    elapsed_ms = round((time.monotonic() - start) * 1000)

    return _build_response(resp, body, truncated, elapsed_ms)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


class _DeadlineExceeded(requests.Timeout):
    """The request, its body's download included, ran past its timeout; the message names no URL."""


def _request_with_validated_addresses(
    req_kwargs: Dict[str, Any],
    addresses: tuple[ResolvedAddress, ...],
    max_body_bytes: int,
    process: Any,
    context: Optional[ssl.SSLContext] = None,
) -> tuple[requests.Response, bytes, bool]:
    """Execute one request using only the DNS addresses already validated.

    The shared pinned session ignores environment proxies and ``.netrc``,
    keeps a custom CA bundle, and connects only to ``addresses``; ``context``,
    when given, is the TLS context it verifies with (a connection's pinned CA). The socket timeout restarts with
    every byte, so the session is also aborted once ``req_kwargs['timeout']`` has passed.

    Returns the response, its body read up to ``max_body_bytes``, and whether more was left unread.
    """
    seconds = req_kwargs['timeout']
    with pinned_session(addresses, context) as session, abort_after(session, seconds, process=process) as timed_out:
        try:
            resp = session.request(**req_kwargs, stream=True)
            body, truncated = read_capped(resp, max_body_bytes)
        except (requests.RequestException, OSError):
            if not timed_out.is_set():
                raise
        # A body without Content-Length ends without an error when the abort shuts its socket
        if timed_out.is_set():
            raise _DeadlineExceeded(f'HTTP request timed out after {seconds:g}s')
        return resp, body, truncated


def _pinned_refusal(error: requests.RequestException, ca_pem: str) -> Optional[requests.RequestException]:
    """
    A connection that gives its own CA, met by a server whose certificate does not chain to it: the reason in words.

    Returns None when the connection gives no CA or the failure is another, so the usual sanitizing applies.
    """
    if not ca_pem.strip():
        return None
    # Deferred: an engine-path import, reached only on a connection that gives its own CA
    from ai.common.utils.outbound import pinned_refusal

    sentence = pinned_refusal(error, ca_pem)
    return requests.ConnectionError(sentence) if sentence else None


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


def _build_response(resp: requests.Response, body: bytes, truncated: bool, elapsed_ms: int) -> Dict[str, Any]:
    """Convert a ``requests.Response`` and its read body into a structured dict for the agent."""
    content_type = resp.headers.get('Content-Type', '')

    # As resp.text: the response's charset, else the one detected from the bytes (a byte-order mark included)
    encoding = resp.encoding
    if not encoding and truncated:
        # The cap can split the last character, and the detector then rejects UTF-8 for the whole body
        try:
            codecs.getincrementaldecoder('utf-8')().decode(body)
            encoding = 'utf-8-sig'
        except UnicodeDecodeError:
            pass
    encoding = encoding or (chardet.detect(body)['encoding'] if chardet else None) or 'utf-8'
    try:
        text = str(body, encoding, errors='replace')
    except (LookupError, TypeError):
        text = str(body, errors='replace')

    # A cut body is not parsed
    parsed_json = None
    if not truncated and ('json' in content_type or 'javascript' in content_type):
        try:
            parsed_json = json.loads(text)
        except Exception:
            pass

    headers, headers_cut = _capped_headers(resp.headers)

    return {
        'status_code': resp.status_code,
        'status_text': resp.reason or '',
        'headers': headers,
        'body': text,
        'truncated': truncated or headers_cut,
        'json': parsed_json,
        'elapsed_ms': elapsed_ms,
        'content_type': content_type,
    }


def _capped_headers(raw: Any) -> tuple[Dict[str, str], bool]:
    """The response headers in order, up to ``MAX_HEADER_BYTES`` of names and values; and whether any were left out."""
    headers: Dict[str, str] = {}
    total = 0
    for name, value in raw.items():
        total += len(name) + len(value)
        if total > MAX_HEADER_BYTES:
            return headers, True
        headers[name] = value
    return headers, False
