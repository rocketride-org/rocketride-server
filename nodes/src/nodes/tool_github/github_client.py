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
GitHub REST API v3 and GraphQL client.

Thin wrapper around requests — handles auth, headers, error parsing,
and response normalisation. All tool methods in IInstance call through here.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Callable
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, unquote, urljoin, urlsplit, urlunsplit
import datetime
import functools
import json
import math
import re
import threading
import time

import jwt
import requests
from requests.utils import requote_uri
from tenacity import RetryCallState, Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

from ai.common.utils import no_cookie_session

from .graphql_guard import mutation_refusal


class GitHubAPIError(ValueError):
    """Raised when the GitHub API returns an error response.

    Carries the status, the response headers and the parsed JSON body (``None`` when
    the body is not JSON). It keeps no response or request object as an attribute;
    those carry the Authorization header that was sent.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        headers: Mapping[str, str] | None = None,
        body: Any = None,
    ):
        super().__init__(f'GitHub API {status_code}: {message}')
        self.status_code = status_code
        self.message = message
        self.headers = headers if headers is not None else {}
        self.body = body


class RateLimitError(Exception):
    """Raised when GitHub signals a rate limit (429 or 403 secondary limit)."""

    def __init__(self, response: requests.Response):
        self.response = response


class CredentialError(ValueError):
    """The connection's GitHub App cannot serve a call: no installation is found for its repository.

    The message names the repository (or owner) and never a credential, so
    the envelope tools return it as their failure message.
    """


class UnsafePathError(ValueError):
    """A request path has a ``.``, ``..`` or empty segment, which could move it to another resource."""


# What the guard splits a decoded path on: a slash, and a backslash, which some servers read as one.
_PATH_SEPARATORS = re.compile(r'[/\\]')


def _decoded_path(path: str) -> str:
    """``path`` before its first raw ``?``, percent-decoded until decoding changes nothing.

    Each decoding that changes the text shortens it, so the loop ends, and what it returns
    holds no percent escape left to decode: ``%252F`` ends as ``/``, never as ``%2F``.
    """
    decoded = path.split('?', 1)[0]
    while (step := unquote(decoded)) != decoded:
        decoded = step
    return decoded


def _checked_path(path: str) -> str:
    """Refuse a path with a ``.``, ``..`` or empty segment, plain or percent-encoded; return it as given.

    The check decodes the path fully first and only then splits it, on ``/`` and ``\\``, so
    an encoded slash cannot hide a dot segment inside one raw segment
    (``x%2F..%2F..%2Fevil`` is refused). An empty segment between two separators (``a//b``,
    ``x%2F%2Fy``) is refused too; the empty first segment of a path that starts with ``/``
    and a trailing slash (a directory listing) are not. requests resolves dot segments
    before sending and GitHub reads ``%2F`` as a slash, so a tool argument such as a file
    path or a ref could otherwise take a request out of the repository whose credential it
    carries. Git never names a file or a ref ``.`` or ``..`` and never has an empty path
    part, so no valid GitHub path is refused, except a file whose name decodes to one
    (``%2e%2e``). The request is sent with the path exactly as given.
    """
    segments = _PATH_SEPARATORS.split(_decoded_path(path))
    if any(segment in ('.', '..') for segment in segments) or '' in segments[1:-1]:
        raise UnsafePathError(
            'Refused: the request path has a "." or ".." segment or an empty one, plain or percent-encoded, '
            'which could move the request to another repository.'
        )
    return path


def _rate_limit_hint(headers) -> str:
    """Human-readable retry hint from rate-limit headers, or '' if none present."""
    retry_after = headers.get('Retry-After')
    if retry_after:
        return f'retry after {retry_after}s'
    reset = headers.get('X-RateLimit-Reset')
    if reset:
        try:
            secs = max(0, int(float(reset) - time.time()))
            return f'rate limit resets in ~{secs}s'
        except ValueError:
            return f'rate limit resets at epoch {reset}'
    return ''


def is_too_large(exc: GitHubAPIError) -> bool:
    """Tell GitHub's refusal of a file over 100 MB (403 with error code ``too_large``) from other 403s."""
    if exc.status_code != 403 or not isinstance(exc.body, dict):
        return False
    errors = exc.body.get('errors')
    return isinstance(errors, list) and any(
        isinstance(error, dict) and error.get('code') == 'too_large' for error in errors
    )


def _raise_github_error(resp: requests.Response) -> None:
    """Parse GitHub error response and raise GitHubAPIError."""
    body = None
    try:
        err = resp.json()
        body = err
        msg = err.get('message', resp.text)
        if not isinstance(msg, str):
            msg = resp.text or resp.reason or 'unknown error'
        errors = err.get('errors')
        if errors:
            msg += ' — ' + '; '.join(e.get('message', str(e)) if isinstance(e, dict) else str(e) for e in errors)
    except Exception:
        msg = resp.text or resp.reason or 'unknown error'
    hint = _rate_limit_hint(resp.headers)
    if hint:
        msg += f' ({hint})'
    raise GitHubAPIError(resp.status_code, msg, headers=resp.headers, body=body)


#: GitHub.com's REST API: the API URL a GitHub connection's form starts with.
GITHUB_COM_API_URL = 'https://api.github.com'
#: The path a request names to reach the connection's GraphQL endpoint (``Api.url``).
GRAPHQL_PATH = '/graphql'
#: The path a GitHub Enterprise Server REST base ends with; its GraphQL endpoint is ``/api/graphql`` beside it.
_ENTERPRISE_REST_SUFFIX = '/api/v3'
#: The port each scheme is reached on when a URL writes none
_DEFAULT_PORTS = {'https': 443, 'http': 80}


def _normal_url(url: str) -> str:
    """``url`` with its scheme and host lower-cased and its scheme's own port dropped; the path kept as written.

    ``https://API.GITHUB.COM:443/x`` and ``https://api.github.com/x`` name the same place, and this writes both
    the second way. A URL whose port does not parse is returned as given.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return url
    scheme = parts.scheme.lower()
    host = parts.hostname or ''
    host = f'[{host}]' if ':' in host else host
    netloc = host if port is None or port == _DEFAULT_PORTS.get(scheme) else f'{host}:{port}'
    return urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


@dataclass(frozen=True)
class Api:
    """
    The GitHub a connection reaches: its REST API base and its GraphQL endpoint.

    Built from the connection's API URL (``Api.of``) and held by the control for
    the run, so every request it sends -- a tool call, a token mint, an
    installation lookup -- starts at that GitHub (a redirect is followed only to an
    https URL, or on an http connection only to the same server,
    ``_refuse_insecure_redirect``): GitHub.com
    (``https://api.github.com``, GraphQL at ``https://api.github.com/graphql``),
    GitHub Enterprise Cloud with data residency (``https://api.<name>.ghe.com``,
    the same shape), or GitHub Enterprise Server (``https://<host>/api/v3``,
    GraphQL at ``https://<host>/api/graphql``). A connection may name a GitHub
    Enterprise Server, or a test server, over plain ``http`` instead; the layout
    is the same.

    Attributes:
        rest: The REST API's base URL, with no trailing slash; a request's path is appended to it.
        graphql: The GraphQL endpoint's URL.
    """

    rest: str
    graphql: str

    @classmethod
    def of(cls, api_url: str) -> Api:
        """
        The API of a connection's API URL, already checked (``node_config.read_api_url``).

        The GraphQL endpoint is found from the REST base the way GitHub lays them
        out: a GitHub Enterprise Server base ends in ``/api/v3`` and its GraphQL
        endpoint is ``/api/graphql``; every other base serves GraphQL at
        ``/graphql`` beneath it.

        Args:
            api_url: The REST API's base URL.

        Returns:
            The API, its REST base without a trailing slash, in one normal form (``_normal_url``): scheme and
            host lower-cased, the scheme's own port dropped, the path (an Enterprise Server's ``/api/v3``) as
            written.
        """
        rest = _normal_url(api_url.rstrip('/'))
        if rest.endswith(_ENTERPRISE_REST_SUFFIX):
            return cls(rest, rest[: -len('/v3')] + GRAPHQL_PATH)
        return cls(rest, rest + GRAPHQL_PATH)

    def url(self, path: str) -> str:
        """The URL of ``path``: the GraphQL endpoint for ``GRAPHQL_PATH``, else ``path`` under the REST base."""
        return self.graphql if path == GRAPHQL_PATH else self.rest + path

    def repository(self, repository_url: str) -> str:
        """
        The ``owner/repo`` of a repository's REST URL under this API, as GitHub names one (``repository_url``).

        Both sides are compared in the normal form (``_normal_url``), so a base written ``https://API.GITHUB.COM``
        or with ``:443`` still matches GitHub's ``https://api.github.com/repos/acme/app``.

        Args:
            repository_url: The URL GitHub gave.

        Returns:
            ``owner/repo``, or the URL as given when it is not under this API's ``/repos/``.
        """
        prefix = f'{self.rest}/repos/'
        normal = _normal_url(repository_url)
        return normal[len(prefix) :] if normal.startswith(prefix) else repository_url


_CALL_TRANSPORT_FAILURE = 'GitHub request failed before an answer arrived. Check connectivity and retry.'
DEFAULT_TIMEOUT = 30

# GitHub caps App JWT exp at 10 minutes; use 9m30s to leave clock-skew margin.
APP_JWT_TTL_SECONDS = 570


#: The headers every GitHub API request sends: media type and API version.
_API_HEADERS = {
    'Accept': 'application/vnd.github+json',
    'X-GitHub-Api-Version': '2022-11-28',
}


class _Bearer(requests.auth.AuthBase):
    """
    The token as the request's own auth, so requests never reads a .netrc in its place.

    requests consults a .netrc only when a request names no auth; one there for the connection's
    GitHub host would otherwise replace the token's Authorization header with the engine host's own login.
    """

    def __init__(self, token: str) -> None:
        self._token = token

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        request.headers['Authorization'] = f'Bearer {self._token}'
        return request


def _auth_headers(token: str) -> dict:
    """The headers a request sent directly to GitHub carries: bearer auth, media type, API version."""
    return {'Authorization': f'Bearer {token}', **_API_HEADERS}


class RedirectRefused(requests.RequestException):
    """GitHub answered with a redirect that leaves https, or leaves an http connection's server; it was not followed.

    A ``requests`` error, so every caller reports it as the transport failure it already reports, with its
    own fixed words. The message names neither the URL nor anything in it (a query can hold a credential).
    """


def _refuse_insecure_redirect(response: requests.Response, *args, **kwargs) -> requests.Response:
    """A response hook: refuse a redirect that leaves https, or an http connection's server, before it is followed.

    ``requests`` runs a request's response hooks on every response, a redirect's included, before it
    resolves that redirect, so raising here sends nothing to the redirect's target. A 307 or 308 would
    resend the method and the body (a file's content, GraphQL variables) as they are; ``requests`` drops
    the Authorization header on that hop, but not the body. A ``Location`` that holds a space or a control
    character is refused outright: ``requests`` drops some of them before it reads the host, so the server
    it would follow is not the one such a ``Location`` reads as here. Any other is read as ``requests``
    reads it: requoted (``requote_uri``, which turns ``%68ttp://`` into ``http://``), then, when
    relative or scheme-relative, joined to the request's own URL. Two rules, by the scheme of the request
    that was answered:

    - An https request is redirected only to an https URL: a chain that starts on https stays on https.
    - An http request (only a connection whose API URL is http starts one, ``node_config.read_api_url``) is
      redirected only to the server that answered it: the same scheme, host and port. An http answer can be
      changed by anyone on the network path, so it may not choose another server for the node to call from
      inside the engine's network, with the request's body, and have that server's answer returned.

    Raises:
        RedirectRefused: The redirect's address holds a space or a control character, leaves https, or
            leaves the http server that answered; the response is closed, and nothing is sent.
    """
    if response.is_redirect:
        location = response.headers.get('Location') or ''
        # requests reads the scheme and host of the Location as written, before it requotes it, and that read
        # drops a control character or a space that leads it and a tab or a line break anywhere: to requests
        # '\x01http://other/' names another server, while requoted first it is the path '%01http://other/' on
        # this one. A URL holds none of these characters, so such a Location is not read at all. ASCII only: the
        # header is read as Latin-1, where a byte of a UTF-8 path can look like a space (0x85, 0xA0)
        if any(ord(char) <= 32 or ord(char) == 127 for char in location):
            response.close()
            raise RedirectRefused(
                'GitHub answered with a redirect whose address holds a space or a control character; it was not '
                'followed, and nothing was sent there'
            )
        target = urljoin(response.url, requote_uri(location))
        # Scheme, and host with its port, each in one normal form
        here, there = (tuple(urlsplit(_normal_url(url))[:2]) for url in (response.url, target))
        if here[0] == 'https' and there[0] != 'https':
            response.close()
            raise RedirectRefused(
                'GitHub answered with a redirect to a URL that is not https; it was not followed, and nothing '
                'was sent there'
            )
        if here[0] != 'https' and there != here:
            response.close()
            raise RedirectRefused(
                "GitHub answered with a redirect to another server than the connection's; it was not followed, "
                'and nothing was sent there'
            )
    return response


def _guarded(session):
    """``session`` with ``_refuse_insecure_redirect`` among its response hooks, added once; returned for the send.

    On the session rather than on each request, so every request it sends carries the hook -- the redirect's
    own included, which ``requests`` sends with the session's hooks -- and no request's arguments change.
    """
    hooks = session.hooks.setdefault('response', [])
    if _refuse_insecure_redirect not in hooks:
        hooks.append(_refuse_insecure_redirect)
    return session


def _send(token: str, method: str, path: str, session=None, *, api: Api, **kwargs) -> requests.Response:
    """Send one request to the connection's GitHub with ``token`` as its bearer, through ``session``.

    ``api`` is the connection's GitHub (``Api``), and it has no default: a request that names
    none is refused before anything is sent, so a token for a GitHub Enterprise Server never
    reaches GitHub.com because a caller forgot to say where it goes.

    A call with no session went through ``requests.request``, which builds a session for that one
    request with the environment read and the default cookie policy, and throws it away -- so the
    engine's proxy decided where a token went, and a redirect's cookie travelled with it. There is
    nowhere to set either rule on a session that exists for one call, so the caller's own session
    is passed in; where there is no caller (reading a connection's config, say) one is built for
    the call by the shared helper, which holds both rules, and closed again.

    Raises:
        TypeError: ``api`` is not an ``Api``; nothing is sent.
    """
    if not isinstance(api, Api):
        raise TypeError("tool_github: a GitHub request must name the connection's API; nothing was sent")
    url = api.url(path)
    # Both paths carry the hook that refuses a redirect off https, or off an http connection's server
    if session is not None:
        return _guarded(session).request(method, url, headers=_auth_headers(token), auth=_Bearer(token), **kwargs)
    with closing(no_cookie_session()) as own:
        return _guarded(own).request(method, url, headers=_auth_headers(token), auth=_Bearer(token), **kwargs)


def load_app_private_key(pem_text: str):
    """Parse a PEM RSA private key for a GitHub App. Raises ValueError on malformed or non-RSA input."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

    try:
        key = serialization.load_pem_private_key((pem_text or '').encode('utf-8'), password=None)
    except (ValueError, TypeError) as exc:
        raise ValueError(f'tool_github: invalid GitHub App private key: {exc}') from exc
    if not isinstance(key, RSAPrivateKey):
        raise ValueError('tool_github: GitHub App private key must be an RSA key (RS256 signing)')
    return key


def sign_app_jwt(app_id: str, private_key_pem: str) -> str:
    """Build and RS256-sign a short-lived JWT per GitHub App auth spec (iss=app_id)."""
    key = load_app_private_key(private_key_pem)
    now = int(time.time())
    # iat is backdated 60s so a client clock slightly ahead of GitHub's still passes.
    claims = {'iat': now - 60, 'exp': now + APP_JWT_TTL_SECONDS, 'iss': app_id}
    return jwt.encode(claims, key, algorithm='RS256')


def mint_installation_token(
    app_id: str, private_key_pem: str, installation_id: str, session=None, *, api: Api
) -> tuple[str, float]:
    """Mint a short-lived GitHub App installation token.

    POSTs to ``/app/installations/{installation_id}/access_tokens`` on the connection's
    GitHub (``api``), authenticated with a freshly-signed App JWT. Returns
    ``(token, expiry_epoch_seconds)``.

    The App JWT this sends is a credential, so it goes through ``session``: the caller's own where
    there is a caller, and one the shared helper builds for this call where there is not.
    """
    jwt_token = sign_app_jwt(app_id, private_key_pem)
    try:
        # _send builds the same bearer headers this used to build for itself
        resp = _send(
            jwt_token,
            'POST',
            f'/app/installations/{installation_id}/access_tokens',
            session,
            api=api,
            timeout=DEFAULT_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise ValueError(f'GitHub App token request failed: {exc}') from exc

    if not resp.ok:
        try:
            _raise_github_error(resp)
        except GitHubAPIError as exc:
            # The JWT exists only inside this call, so only this call can keep it out of
            # the error, which reaches the agent through the legacy tools.
            secrets = (jwt_token,)
            message = redact_result(exc.message, secrets)
            raise GitHubAPIError(
                exc.status_code, message, headers=exc.headers, body=redact_result(exc.body, secrets)
            ) from None

    try:
        data = resp.json()
    except ValueError as exc:
        raise GitHubAPIError(resp.status_code, f'installation token response is not JSON: {exc}') from exc
    token = data.get('token') if isinstance(data, dict) else None
    expires_at = data.get('expires_at') if isinstance(data, dict) else None
    if not token or not expires_at:
        raise GitHubAPIError(resp.status_code, 'installation token response missing token/expires_at')

    try:
        expiry = datetime.datetime.fromisoformat(str(expires_at).replace('Z', '+00:00')).timestamp()
    except ValueError as exc:
        raise GitHubAPIError(
            resp.status_code, f'installation token response has invalid expires_at: {expires_at}'
        ) from exc
    return token, expiry


def find_repo_installation(app_id: str, private_key_pem: str, repo: str, session=None, *, api: Api) -> str:
    """Return the ID of the App's installation on ``repo`` (``GET /repos/{repo}/installation``, App JWT).

    The lookup goes to the connection's GitHub (``api``).

    ``repo`` must already be a valid ``owner/repo``. Raises ``CredentialError`` naming the
    repository when the App is not installed there (404), GitHub refuses the JWT, the
    answer is not an installation, or GitHub cannot be reached. The message never holds the
    JWT or the response text.

    The App JWT goes through ``session``, as every credential this node sends does.
    """
    jwt_token = sign_app_jwt(app_id, private_key_pem)
    try:
        resp = _send(
            jwt_token,
            'GET',
            _checked_path(f'/repos/{repo}/installation'),
            session,
            api=api,
            timeout=DEFAULT_TIMEOUT,
        )
    except requests.RequestException:
        raise CredentialError(f'Could not reach GitHub to find the GitHub App installation for {repo}.') from None
    if resp.status_code == 404:
        raise CredentialError(
            f'The GitHub App is not installed on {repo}, its installation does not include that repository, '
            'or the repository does not exist. Install the App on the repository, or check its name.'
        )
    if resp.status_code == 401:
        raise CredentialError(
            f'GitHub rejected the GitHub App credential (HTTP 401) while finding the installation for {repo}. '
            'Check the App ID and private key.'
        )
    if not resp.ok:
        raise CredentialError(
            f'GitHub answered HTTP {resp.status_code} while finding the GitHub App installation for {repo}.'
        )
    try:
        data = resp.json()
    except ValueError:
        data = None
    installation_id = data.get('id') if isinstance(data, dict) else None
    if isinstance(installation_id, bool) or not isinstance(installation_id, int) or installation_id <= 0:
        raise CredentialError(
            f'GitHub returned an unexpected answer while finding the GitHub App installation for {repo}.'
        )
    return str(installation_id)


def call(
    token: str,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    session=None,
    api: Api,
) -> Any:
    """Make an authenticated GitHub API call and return the parsed JSON body.

    Raises ``ValueError`` with a human-readable message on HTTP errors.
    Returns an empty dict for 204 No Content responses. ``session`` is the caller's own, which
    reads nothing from the environment and keeps no cookie through a redirect; ``api`` is the
    connection's GitHub, which the request goes to.
    """
    resp = _exchange(token, method, path, params=params, body=body, session=session, api=api)
    if resp.status_code == 204:
        return {}
    try:
        return resp.json()
    except ValueError:
        if method.upper() in {'GET', 'HEAD'}:
            raise
    # A successful HTTP status with unreadable JSON cannot establish a write's
    # outcome. Keep response text and exception context out of the error.
    raise ValueError(_WRITE_TRANSPORT_FAILURE)


def _exchange(
    token: str,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    session=None,
    api: Api,
) -> requests.Response:
    """Send one authenticated request with the node's retry policy and return a 2xx response.

    Used by ``call``, which returns the body; the envelope tools use ``request_with_backoff``.
    A rate limit is retried (at most three attempts with bounded waits); any other
    non-2xx answer raises ``GitHubAPIError``, and a transport failure ``ValueError``.
    """
    checked = _checked_path(path)

    def _attempt() -> requests.Response:
        try:
            resp = _send(
                token,
                method.upper(),
                checked,
                session,
                api=api,
                params={k: v for k, v in (params or {}).items() if v is not None},
                json=body,
                timeout=DEFAULT_TIMEOUT,
            )
        except requests.RequestException:
            resp = None
        if resp is None:
            # Fixed text, raised outside the handler: requests' own message can quote a
            # header value, the token included, and it must not even be chained.
            message = _CALL_TRANSPORT_FAILURE if method.upper() in {'GET', 'HEAD'} else _WRITE_TRANSPORT_FAILURE
            raise ValueError(message)

        if not resp.ok:
            is_rate_limit = resp.status_code == 429 or (
                resp.status_code == 403
                and (
                    'Retry-After' in resp.headers
                    or resp.headers.get('X-RateLimit-Remaining') == '0'
                    or 'rate limit' in resp.text.lower()
                )
            )
            if is_rate_limit:
                raise RateLimitError(resp)

            _raise_github_error(resp)

        return resp

    def github_rate_limit_wait(retry_state: RetryCallState) -> float:
        exc = retry_state.outcome.exception()
        if isinstance(exc, RateLimitError):
            hdrs = exc.response.headers

            def _check_and_cap(w: float) -> float:
                import math

                if not math.isfinite(w) or w < 0:
                    raise ValueError()
                if w > DEFAULT_TIMEOUT:
                    # Fail fast if server requires waiting longer than local cap
                    raise exc
                return w

            # 1. Retry-After provides exactly how many seconds to wait
            if 'Retry-After' in hdrs:
                try:
                    return _check_and_cap(float(hdrs['Retry-After']))
                except ValueError:
                    pass

            # 2. X-RateLimit-Reset provides epoch timestamp of reset
            if 'X-RateLimit-Reset' in hdrs:
                try:
                    reset_epoch = float(hdrs['X-RateLimit-Reset'])
                    sleep_time = reset_epoch - time.time()
                    return _check_and_cap(max(1.0, sleep_time))
                except ValueError:
                    pass
        return float(wait_exponential(multiplier=2, min=2, max=DEFAULT_TIMEOUT)(retry_state))

    try:
        return Retrying(
            stop=stop_after_attempt(3),
            wait=github_rate_limit_wait,
            retry=retry_if_exception_type(RateLimitError),
            reraise=True,
        )(_attempt)
    except RateLimitError as exc:
        exhausted = exc.response
    # Raised outside the handler, so the error has no __context__ that holds the response.
    _raise_github_error(exhausted)


# ---------------------------------------------------------------------------
# Result envelope for the envelope tools (the repository reads, installation_repos,
# graphql and the envelope writes): status, data, rate-limit counters and the next
# page, with HTTP errors returned as results and credentials redacted. The
# pre-existing tools keep returning bare bodies.
# ---------------------------------------------------------------------------

MAX_MESSAGE_LENGTH = 2000


def envelope(status: int | None, headers, data: Any) -> dict:
    """Build a result from public response facts: status, rate-limit counters, next page."""
    headers = headers if headers is not None else {}

    def counter(name):
        try:
            return int(headers[name])
        except (KeyError, TypeError, ValueError):
            return None

    next_page = None
    for link in requests.utils.parse_header_links(headers.get('Link') or ''):
        if link.get('rel') == 'next':
            try:
                page = int(parse_qs(urlsplit(link['url']).query)['page'][0])
                next_page = page if page > 0 else None
            except (KeyError, ValueError, IndexError):
                pass
    return {
        'status': status,
        'data': data,
        'rate_limit': {
            'remaining': counter('X-RateLimit-Remaining'),
            'limit': counter('X-RateLimit-Limit'),
            'reset': counter('X-RateLimit-Reset'),
            'resource': headers.get('X-RateLimit-Resource'),
        },
        'next_page': next_page,
    }


def failure_result(message: str, status: int | None = None, headers=None) -> dict:
    """Describe a failure as a result without data; counters are null when no response exists."""
    result = envelope(status, headers, None)
    del result['data']
    result['message'] = message
    result['documentation_url'] = None
    return result


def shape_failure(result: dict, expected: str) -> dict:
    """Turn a 2xx result whose body is not the expected shape into a failure result."""
    failure = {key: value for key, value in result.items() if key != 'data'}
    failure['message'] = f'GitHub returned an unexpected response body; expected {expected}.'
    failure['documentation_url'] = None
    return failure


def _error_message(
    status: int | None, body: Any, secrets: tuple[str, ...] = (), redactor: Redactor | None = None
) -> str:
    """Compose a public message from the parsed error body, never from raw response text.

    The secrets are redacted before the cap, so a credential GitHub echoed across the
    cut cannot leave a prefix behind.
    """
    if not isinstance(body, dict) or not isinstance(body.get('message'), str):
        return f'GitHub returned HTTP {status} without a JSON error body.'
    message = body['message']
    errors = body.get('errors')
    if isinstance(errors, list) and errors:
        message = f'{message}: ' + '; '.join(_error_detail(error) for error in errors)
    return redact_result(message, secrets, redactor)[:MAX_MESSAGE_LENGTH]


def _error_detail(error) -> str:
    """One entry of GitHub's ``errors`` list as text: its ``message`` when it has one."""
    detail = error.get('message') if isinstance(error, dict) else None
    return detail if isinstance(detail, str) else str(error)


def _secret_pattern(secrets: frozenset[str]) -> re.Pattern[str]:
    """One compiled alternation of every secret.

    Longest first, so a secret that contains another is replaced whole.

    Compiling this leaves a copy of the pattern's text -- which for an alternation of
    secrets is the secrets -- in the regular expression library's own cache, keyed by that
    text, for as long as that cache keeps it. Nothing a node owns can reach it; the only
    call that empties it is ``re.purge()``, which would discard every compiled pattern in
    the engine and is not a node's to make. So this is called only where the saving pays
    for that: once per secret set of a caller that is scrubbing whole trees. A caller with
    no store compiles nothing and goes through ``_redact_one_by_one`` instead.
    """
    ordered = sorted(secrets, key=lambda secret: (-len(secret), secret))
    return re.compile('|'.join(re.escape(secret) for secret in ordered))


class Redactor:
    """The compiled redaction patterns of ONE caller, built as its secret sets appear.

    A caller's secret set grows over a run (every minted installation token joins it), and
    compiling an alternation of many secrets is worth doing once per set rather than once
    per call: a long run holds many tokens and a tree walk holds up to a million strings.

    One of these belongs to one control's IGlobal, which drops it in ``endGlobal``. It is
    deliberately NOT a module-level cache: a cache in module scope is shared by every
    caller in the engine process, so two controls' secret sets sit in one place and either
    one's end empties the other's.

    What this store does and does not hold, exactly, because the difference matters to a
    reader checking where a secret can be found. The store is this caller's alone: no
    other caller reads it, and ``endGlobal`` empties it. What it holds is the compiled
    patterns, keyed by the caller's own secret sets. What it does NOT control is the copy
    the regular expression library keeps: compiling an alternation of secrets puts that
    alternation's text into a cache belonging to the process, and emptying this store does
    not remove it -- see ``_secret_pattern``. So a secret this caller compiled a pattern
    for is out of this node's reach while that library cache keeps it, bounded by that
    cache's own size and read by nothing outside the library. Making the stronger claim
    true needs a multi-pattern matcher of our own, which would compile no secret into any
    pattern text at all; that belongs in ``ai.common``, not here.
    """

    #: How many secret sets of one caller are kept; past it the oldest goes.
    BOUND = 8

    def __init__(self) -> None:
        self._patterns: dict[frozenset[str], re.Pattern[str]] = {}
        # One control can have several requests in flight on one IGlobal, and the engine serializes
        # none of a node's methods: the look-up, the eviction and the insertion are one step, or two
        # threads evict the same entry and the second raises
        self._lock = threading.Lock()

    def pattern(self, secrets: frozenset[str]) -> re.Pattern[str]:
        """The compiled pattern for ``secrets``, compiled on this caller's first use of that set.

        Args:
            secrets: The secrets to redact, none of them empty.

        Returns:
            The pattern, the same object for the same set until it is dropped.
        """
        with self._lock:
            found = self._patterns.get(secrets)
            if found is None:
                if len(self._patterns) >= self.BOUND:
                    self._patterns.pop(next(iter(self._patterns)))
                found = self._patterns[secrets] = _secret_pattern(secrets)
            return found

    def clear(self) -> None:
        """Drop this caller's compiled patterns and the secret sets they are keyed by.

        That is the whole of what this store holds. It is not a promise that the secrets
        are gone from the process: the regular expression library still holds the text of
        every pattern compiled here, which is those secrets, until its own cache evicts
        them. See ``_secret_pattern``.
        """
        with self._lock:
            self._patterns.clear()

    def __len__(self) -> int:
        """How many secret sets this caller is holding a pattern for."""
        return len(self._patterns)


def _redact_one_by_one(value: Any, secrets: frozenset[str]) -> Any:
    """
    Replace every secret by hand, longest first, compiling nothing.

    ``re.compile`` keeps what it compiled in a cache belonging to the process, keyed by the
    pattern's own text -- which, for an alternation of secrets, IS the secrets. A caller that
    passes no store would otherwise leave them there for the process's life, which no
    ``clear()`` reaches. Longest first, so a secret that contains another goes whole.

    Args:
        value: The result, error text or body to scrub.
        secrets: The secrets, none of them empty.

    Returns:
        The same shape with every secret replaced.
    """
    ordered = sorted(secrets, key=lambda secret: (-len(secret), secret))

    def scrub(item: Any) -> Any:
        if isinstance(item, str):
            for secret in ordered:
                if secret in item:
                    item = item.replace(secret, '[REDACTED]')
            return item
        if isinstance(item, dict):
            return {scrub(key): scrub(entry) for key, entry in item.items()}
        if isinstance(item, list):
            return [scrub(entry) for entry in item]
        return item

    return scrub(value)


def redact_result(value: Any, secrets: tuple[str, ...], redactor: Redactor | None = None) -> Any:
    """Remove configured credentials from public read results, including errors.

    Every string, dict key and list item is scanned once by one compiled pattern, so the
    cost per string does not grow with the number of secrets: a tree walk result holds
    up to a million entries, and a long run holds many minted tokens.

    Args:
        value: The result, error text or body to scrub.
        secrets: The caller's credentials; empty ones are ignored.
        redactor: The caller's own pattern store, which keeps the compiled pattern for a
            secret set it has seen before. WITHOUT one nothing is compiled at all: the
            secrets are replaced one by one, longest first, because re.compile keeps the
            pattern it is given -- which here holds the secrets -- in a cache of the
            process's own that no caller can clear. The one caller that passes no store
            scrubs a single message (the App JWT's own error path).
    """
    present = frozenset(secret for secret in secrets if secret)
    if not present:
        return value
    if redactor is None:
        return _redact_one_by_one(value, present)
    substitute = functools.partial(redactor.pattern(present).sub, '[REDACTED]')

    def scrub(item: Any) -> Any:
        if isinstance(item, str):
            return substitute(item)
        if isinstance(item, dict):
            return {scrub(k): scrub(v) for k, v in item.items()}
        if isinstance(item, list):
            return [scrub(v) for v in item]
        return item

    return scrub(value)


# ---------------------------------------------------------------------------
# Rate-limit backoff for the envelope tools (request_result, which get_result and the
# writes use, and graphql_result). The legacy tools keep call()'s tenacity policy and
# their return shapes.
# ---------------------------------------------------------------------------

# 4 MiB: the issue's review query (40 pull requests with files, reviews, threads and checks)
# can pass 1 MiB.
DEFAULT_GRAPHQL_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_RETRY_BUDGET_SECONDS = 60
DEFAULT_MAX_RETRIES = 3
# GitHub: with no retry-after and no exhausted x-ratelimit-remaining, "wait for at least
# one minute before retrying", then "an exponentially increasing amount of time".
UNNAMED_WAIT_SECONDS = 60.0
# The shortest wait between attempts, so Retry-After: 0 or a past reset cannot spin.
MIN_WAIT_SECONDS = 1.0
_READ_CHUNK_BYTES = 64 * 1024
_TRANSPORT_FAILURE = 'GitHub request failed or returned invalid JSON. Check connectivity and retry.'
_GRAPHQL_UNKNOWN_OUTCOME = (
    'GitHub did not return a usable response. The mutation may already have been applied. '
    'Check its current state before retrying to avoid duplicate changes.'
)
AUTH_FAILURE = 'GitHub authentication failed. Check the GitHub connection and its installation access.'

# A token, or a function that returns the token to send; a function is called before
# every attempt, so a token refreshed (or a JWT signed again) during a wait is used.
Credential = str | Callable[[], str]


class AuthenticationFailed(Exception):
    """A credential could not be minted for a retry; the result is the fixed authentication failure."""


_WRITE_TRANSPORT_FAILURE = (
    'GitHub request failed or returned invalid JSON, so the write may or may not have been applied. '
    'Check its current state before you retry.'
)


@dataclass(frozen=True)
class RetryPolicy:
    """How long, and how often, an envelope call waits out a GitHub rate limit.

    ``budget_seconds`` caps the total time one tool call spends waiting, across every
    request it makes (see ``CallBudget``), and ``max_retries`` the retries of each
    request after its first attempt, so 3 retries means up to 4 attempts. ``sleep`` and
    ``clock`` are injectable for tests; ``None`` means ``time.sleep`` and ``time.time``,
    looked up when the call runs.
    """

    budget_seconds: float = DEFAULT_RETRY_BUDGET_SECONDS
    max_retries: int = DEFAULT_MAX_RETRIES
    sleep: Callable[[float], None] | None = None
    clock: Callable[[], float] | None = None


class RateLimitExhausted(GitHubAPIError):
    """A rate limit outlasted the retry budget or count.

    Like ``GitHubAPIError`` it carries the status, headers and parsed body, never the
    response. ``retry_after`` is the wait the next attempt needs, rounded up to whole
    seconds: the one GitHub named, or at least a minute when it named none.
    """

    def __init__(self, status_code: int, headers, body, retry_after: int, reason: str):
        super().__init__(status_code, 'GitHub rate limit.', headers=headers, body=body)
        self.retry_after = retry_after
        self.reason = reason


class CallBudget:
    """The wait budget of one tool call, shared by every request the call makes.

    A ``repo_tree`` walk passes one to each of its subtree reads, so
    ``rateLimitBudgetSeconds`` bounds the waiting of the whole call, not of each read.
    """

    def __init__(self) -> None:
        self.waited = 0.0


class Handed:
    """A credential provider that remembers every token it returned, for redaction.

    ``get_result`` and ``graphql_result`` redact with ``tokens``. ``IInstance._with_credentials``
    passes one in, so the node and the client read the same list and nothing counts a
    handed-out token twice.

    It also carries the caller's ``redactor``, since this is the object every client
    function is already given: the compiled patterns then belong to one control and are
    dropped with it, rather than living in module scope for the process. The caller's
    ``session`` rides here for the same reason -- it is the one object every request already
    has in hand, so no signature between here and the send has to grow one -- and so does
    ``api``, the connection's GitHub, which every request is sent to. A provider with no
    ``api`` sends nothing (``_send``).
    """

    def __init__(
        self, credential: Credential, redactor: Redactor | None = None, session=None, api: Api | None = None
    ) -> None:
        self._credential = credential
        self.tokens: list[str] = []
        self.redactor = redactor
        self.session = session
        self.api = api

    @classmethod
    def of(cls, credential: Credential | Handed) -> Handed:
        """``credential`` itself when it is already one of these, else a new provider around it."""
        return credential if isinstance(credential, cls) else cls(credential)

    def __call__(self) -> str:
        token = self._credential() if callable(self._credential) else self._credential
        self.tokens.append(token)
        return token


def request_with_backoff(
    credential: Credential,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    retry: RetryPolicy | None = None,
    max_bytes: int | None = None,
    graphql: bool = False,
    budget: CallBudget | None = None,
) -> tuple[requests.Response, bytes | None]:
    """Send a request, waiting out rate limits within ``retry``, and return ``(response, body)``.

    The request goes to ``credential.api`` (a ``Handed`` carries the connection's GitHub)
    through ``credential.session``; ``GRAPHQL_PATH`` is the GraphQL endpoint.

    See ``_rate_limit`` for what counts as a rate limit. A wait GitHub names
    (``Retry-After``, or ``X-RateLimit-Reset`` once ``X-RateLimit-Remaining`` is 0;
    the longer when both apply) is used as given, at least one second. With no named
    wait the first is a minute and each later one doubles. A wait that does not fit
    the budget left is never started, and neither is a retry past ``max_retries``:
    the call raises ``RateLimitExhausted`` with that wait as ``retry_after``. The budget
    is ``budget`` when given (one per tool call), else this request's own. A callable
    ``credential`` is called before every attempt, so a retry after a long wait sends
    a token minted for it. With
    ``max_bytes`` the body is streamed and the returned body is ``None`` once it
    exceeds the cap. Transport failures raise ``ValueError`` without the exception
    text, which may include the request URL, and are never retried.
    """
    _checked_path(path)
    policy = retry or RetryPolicy()
    sleep = policy.sleep or time.sleep
    clock = policy.clock or time.time
    budget = budget if budget is not None else CallBudget()
    kwargs: dict = {
        'params': {k: v for k, v in (params or {}).items() if v is not None},
        'json': body,
        'timeout': DEFAULT_TIMEOUT,
    }
    if max_bytes is not None:
        kwargs['stream'] = True
    retries = 0
    unnamed = 0
    while True:
        token = credential() if callable(credential) else credential
        try:
            resp = _send(
                token,
                method.upper(),
                path,
                getattr(credential, 'session', None),
                api=getattr(credential, 'api', None),
                **kwargs,
            )
            content = _read_body(resp, max_bytes)
        except requests.RequestException:
            raise ValueError('GitHub request failed') from None
        if content is None:
            return resp, None
        now = clock()
        limited, wait = _rate_limit(resp, content, now, graphql=graphql)
        if not limited:
            return resp, content
        named = wait is not None
        wait = max(MIN_WAIT_SECONDS, wait if named else UNNAMED_WAIT_SECONDS * 2**unnamed)
        left = policy.budget_seconds - budget.waited
        if retries >= policy.max_retries:
            reason = f'Gave up after rateLimitMaxRetries ({policy.max_retries}) retries.'
        elif wait > left:
            asks = 'GitHub asks to wait' if named else 'GitHub names no wait, so the next wait is'
            reason = (
                f'Not retried: {asks} {math.ceil(wait)} s, more than the '
                f'{max(0, math.floor(left))} s left of rateLimitBudgetSeconds.'
            )
        else:
            sleep(wait)
            budget.waited += wait
            retries += 1
            unnamed += 0 if named else 1
            continue
        raise RateLimitExhausted(resp.status_code, resp.headers, _parse_json(content), math.ceil(wait), reason)


def _read_body(resp: requests.Response, max_bytes: int | None) -> bytes | None:
    """Return the body, or ``None`` once it passes ``max_bytes``; the rest is never read."""
    if max_bytes is None:
        return resp.content
    # Content-Length counts encoded bytes; trust it only for an unencoded body.
    declared = resp.headers.get('Content-Length') or ''
    encoded = (resp.headers.get('Content-Encoding') or 'identity').strip().lower() != 'identity'
    if declared.isdecimal() and not encoded and int(declared) > max_bytes:
        resp.close()
        return None
    body = bytearray()
    for chunk in resp.iter_content(chunk_size=_READ_CHUNK_BYTES):
        body += chunk
        if len(body) > max_bytes:
            resp.close()
            return None
    return bytes(body)


def _seconds(value) -> float | None:
    """Parse a header as a finite, non-negative number of seconds."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


def _retry_after(value, now: float) -> float | None:
    """Read Retry-After as delta-seconds or as an HTTP date; ``None`` when it is neither."""
    seconds = _seconds(value)
    if seconds is not None or not isinstance(value, str):
        return seconds
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, when.timestamp() - now)


def _graphql_rate_limited(resp: requests.Response, content: bytes, exhausted: bool) -> bool:
    """Whether a query's GraphQL HTTP 200 is treated as a rate limit.

    Mutation documents never enter this classifier: a path-less error and exhausted
    quota do not prove that GitHub refused the write before executing it.

    Only an answer without ``data`` counts: one with partial data ran part of the
    document, so it is returned, never retried. It counts when it carries
    ``Retry-After``, an error of type ``RATE_LIMITED``, a message of GitHub's own that
    names a rate limit (the top-level ``message`` of a secondary limit, or an error
    without ``locations``), or, while ``X-RateLimit-Remaining`` is 0, an error without
    ``locations``. Parse and validation errors carry ``locations`` and may quote the
    document or its variables, so their text is never read as a rate limit. An error
    with ``path`` came from field execution, so GitHub ran the document: it never counts,
    whatever its headers, types or text say, since retrying could run a mutation twice (null
    propagation can empty ``data`` after a field ran).
    """
    hinted = b'RATE_LIMITED' in content or b'rate limit' in content.lower()
    if not ('Retry-After' in resp.headers or exhausted or hinted):
        return False
    # Parsed only when a hint is present, so an ordinary answer is parsed once.
    body = _parse_json(content)
    if not isinstance(body, dict) or body.get('data') is not None:
        return False
    raw_errors = body.get('errors')
    errors = [error for error in raw_errors if isinstance(error, dict)] if isinstance(raw_errors, list) else []
    if any(error.get('path') for error in errors):
        # Field execution happened, so the document ran at least in part: returned, never
        # retried, before any of the signals below is read.
        return False
    unlocated = [error for error in errors if not error.get('locations')]
    own_words = [body.get('message')] + [error.get('message') for error in unlocated]
    return (
        'Retry-After' in resp.headers
        or any(error.get('type') == 'RATE_LIMITED' for error in errors)
        or any(isinstance(text, str) and 'rate limit' in text.lower() for text in own_words)
        or (exhausted and bool(unlocated))
    )


def _rate_limit(resp: requests.Response, content: bytes, now: float, *, graphql: bool) -> tuple[bool, float | None]:
    """Return whether the answer is a rate limit and the seconds GitHub names (``None``: none).

    A 403 or 429 is one when GitHub marks it so (a 429, ``X-RateLimit-Remaining: 0``,
    ``Retry-After``, or a body naming a rate limit). With ``graphql``, so is an HTTP
    200 that ``_graphql_rate_limited`` accepts.
    """
    headers = resp.headers
    exhausted = headers.get('X-RateLimit-Remaining') == '0'
    if resp.status_code in (403, 429):
        limited = resp.status_code == 429 or exhausted or 'Retry-After' in headers or b'rate limit' in content.lower()
    else:
        limited = graphql and resp.status_code == 200 and _graphql_rate_limited(resp, content, exhausted)
    if not limited:
        return False, None
    waits = []
    retry_after = _retry_after(headers.get('Retry-After'), now)
    if retry_after is not None:
        waits.append(retry_after)
    reset = _seconds(headers.get('X-RateLimit-Reset')) if exhausted else None
    if reset is not None:
        waits.append(reset - now)
    return True, (max(waits) if waits else None)


def _parse_json(content: bytes) -> Any:
    return _decode_json(content)[0]


def _decode_json(content: bytes) -> tuple[Any, bool]:
    """``(value, True)`` for a JSON body, ``(None, False)`` for one that is not JSON."""
    try:
        return json.loads(content), True
    except ValueError:
        return None, False


def _with_retry_after(result: dict, exc: RateLimitExhausted) -> dict:
    """Add why the node stopped and when to retry to a rate-limit failure."""
    message = result['message'].rstrip()
    separator = ' ' if message.endswith(('.', ')', '!', '?')) else '. '
    result['message'] = f'{message}{separator}{exc.reason}'
    result['retry_after'] = exc.retry_after
    return result


def _graphql_error(
    status: int, headers, body: Any, secrets: tuple[str, ...] = (), redactor: Redactor | None = None
) -> dict:
    """Shape a GraphQL failure from its parsed body, never from raw response text."""
    body = body if isinstance(body, dict) else {}
    errors = body.get('errors')
    if isinstance(body.get('message'), str):
        message = _error_message(status, body, secrets, redactor)
    else:
        details = '; '.join(_error_detail(error) for error in errors) if isinstance(errors, list) else ''
        message = redact_result(details, secrets, redactor)[:MAX_MESSAGE_LENGTH]
        message = message or f'GitHub returned HTTP {status} without a JSON error body.'
    result = failure_result(message, status, headers)
    result['next_page'] = None
    documentation_url = body.get('documentation_url')
    result['documentation_url'] = documentation_url if isinstance(documentation_url, str) else None
    if errors is not None:
        result['errors'] = errors
    return result


def get_result(
    credential: Credential,
    path: str,
    *,
    params: dict | None = None,
    retry: RetryPolicy | None = None,
    secrets: tuple[str, ...] = (),
    budget: CallBudget | None = None,
) -> dict:
    """GET with the result envelope; see ``request_result``."""
    return request_result(credential, 'GET', path, params=params, retry=retry, secrets=secrets, budget=budget)


def request_result(
    credential: Credential,
    method: str,
    path: str,
    *,
    params: dict | None = None,
    body: dict | None = None,
    retry: RetryPolicy | None = None,
    secrets: tuple[str, ...] = (),
    budget: CallBudget | None = None,
) -> dict:
    """Send a REST request with the result envelope: HTTP errors become results.

    Every token sent and ``secrets`` (the node's other credentials) are redacted from
    GitHub's error message before it is capped at ``MAX_MESSAGE_LENGTH``, so a
    credential cut by the cap cannot leave its prefix behind. The rest of the result is
    redacted once, by the tool wrapper (``IInstance._redacting``), which every engine
    call goes through. Transport and JSON failures have ``status: None`` and a fixed
    message, so exception text never reaches a client. Rate limits back off within
    ``retry`` and ``budget`` (see ``request_with_backoff``); an exhausted budget or
    retry count returns the rate-limit answer with ``retry_after``.

    The same rule makes this safe for writes: only a rate-limit answer is retried, and
    GitHub sends one instead of processing the request. A timeout, a dropped connection,
    a 5xx or any other answer is returned at once, since the write may have been
    applied; for a write the transport message says so.
    """
    handed = Handed.of(credential)
    try:
        resp, _content = request_with_backoff(
            handed, method, path, params=params, body=body, retry=retry, budget=budget
        )
        if resp.status_code == 204:
            result = envelope(resp.status_code, resp.headers, {})
        elif not resp.ok:
            _raise_github_error(resp)
        else:
            result = envelope(resp.status_code, resp.headers, resp.json())
    except GitHubAPIError as exc:
        # Every token sent and the node's secrets leave the message before its cap, so a
        # credential the cap cuts leaves no prefix. The rest of the result is redacted
        # once, by the tool wrapper.
        hidden = (*handed.tokens, *secrets)
        result = failure_result(
            _error_message(exc.status_code, exc.body, hidden, handed.redactor), exc.status_code, exc.headers
        )
        if isinstance(exc.body, dict) and isinstance(exc.body.get('documentation_url'), str):
            result['documentation_url'] = redact_result(exc.body['documentation_url'], hidden, handed.redactor)
        if isinstance(exc, RateLimitExhausted):
            _with_retry_after(result, exc)
    except AuthenticationFailed:
        result = failure_result(AUTH_FAILURE)
    except UnsafePathError as exc:
        # Not sent to GitHub: a write's outcome is known (not applied)
        result = failure_result(str(exc))
    except (ValueError, requests.RequestException):
        result = failure_result(_TRANSPORT_FAILURE if method.upper() == 'GET' else _WRITE_TRANSPORT_FAILURE)
    return result


def graphql_result(
    credential: Credential,
    query: str,
    variables: dict | None = None,
    operation_name: str | None = None,
    *,
    retry: RetryPolicy | None = None,
    max_bytes: int = DEFAULT_GRAPHQL_MAX_BYTES,
    secrets: tuple[str, ...] = (),
    budget: CallBudget | None = None,
) -> dict:
    """POST a GraphQL document and return GitHub's ``data`` and ``errors`` in the envelope.

    The document goes to the connection's GraphQL endpoint (``Api.graphql``), which is
    not under the REST base on GitHub Enterprise Server. GraphQL errors arrive with HTTP 200 and are returned in ``data.errors``, never
    raised. A non-2xx answer, or a rate limit that outlasts the retry policy, is a
    failure result carrying any GraphQL ``errors`` GitHub sent. A JSON answer of
    another shape keeps its status and counters; only a body that is not JSON has
    ``status: None``. The body is streamed, and reading stops once it passes
    ``max_bytes`` decoded bytes; that answer becomes an error naming the cap.
    """
    # Conservatively treat an uncheckable document like a mutation. Selecting a named
    # query in a mixed document does not establish that retrying is safe.
    may_write = mutation_refusal(query) is not None
    payload: dict = {'query': query}
    if variables is not None:
        payload['variables'] = variables
    if operation_name is not None:
        payload['operationName'] = operation_name
    handed = Handed.of(credential)
    try:
        # A mutation can finish with null data and a path-less execution error even
        # when the rate-limit headers are exhausted. HTTP 200 is not proof that it
        # never ran: only queries may retry those GraphQL error bodies. Explicit
        # HTTP 403/429 rate-limit refusals still use the shared backoff for writes.
        resp, content = request_with_backoff(
            handed,
            'POST',
            GRAPHQL_PATH,
            body=payload,
            retry=retry,
            max_bytes=max_bytes,
            graphql=not may_write,
            budget=budget,
        )
    except RateLimitExhausted as exc:
        error = _graphql_error(exc.status_code, exc.headers, exc.body, (*handed.tokens, *secrets), handed.redactor)
        result = _with_retry_after(error, exc)
    except AuthenticationFailed:
        result = failure_result(AUTH_FAILURE)
    except (ValueError, requests.RequestException):
        result = failure_result(_graphql_transport_failure(may_write))
    else:
        result = _graphql_answer(
            resp,
            content,
            max_bytes=max_bytes,
            may_write=may_write,
            secrets=(*handed.tokens, *secrets),
            redactor=handed.redactor,
        )
    return redact_result(result, (*handed.tokens, *secrets), handed.redactor)


def _graphql_transport_failure(may_write: bool) -> str:
    """The message for an answer that was not used: a document that may write gets the uncertain-outcome text."""
    return _GRAPHQL_UNKNOWN_OUTCOME if may_write else _TRANSPORT_FAILURE


def _graphql_answer(
    resp: requests.Response,
    content: bytes | None,
    *,
    max_bytes: int,
    may_write: bool,
    secrets: tuple[str, ...],
    redactor: Redactor | None = None,
) -> dict:
    """Shape GitHub's answer to a GraphQL request as a result; ``content`` is ``None`` once it passed the cap."""
    if content is None:
        over_cap = (
            f'The GraphQL response is larger than graphqlMaxResponseBytes ({max_bytes} bytes). Select '
            'fewer fields or a smaller page, or raise the cap in the node configuration.'
        )
        if may_write:
            over_cap = f'{over_cap} {_GRAPHQL_UNKNOWN_OUTCOME}'
        return failure_result(over_cap, None, resp.headers)
    body, is_json = _decode_json(content)
    if not resp.ok:
        result = _graphql_error(resp.status_code, resp.headers, body, secrets, redactor)
        if may_write and resp.status_code >= 500:
            result['message'] = f'{result["message"].rstrip()} {_GRAPHQL_UNKNOWN_OUTCOME}'
        return result
    if not is_json:
        return failure_result(_graphql_transport_failure(may_write))
    if isinstance(body, dict) and ('data' in body or 'errors' in body):
        result = envelope(resp.status_code, resp.headers, {'data': body.get('data'), 'errors': body.get('errors')})
        result['next_page'] = None
        return result
    # JSON of the wrong shape: keep the status and counters, and GitHub's message if any.
    result = shape_failure(envelope(resp.status_code, resp.headers, None), 'a JSON object with data or errors')
    if isinstance(body, dict) and isinstance(body.get('message'), str):
        result['message'] = _error_message(resp.status_code, body, secrets, redactor)
        documentation_url = body.get('documentation_url')
        result['documentation_url'] = documentation_url if isinstance(documentation_url, str) else None
    if may_write:
        # A 2xx answer GitHub shaped another way may still have run the mutation.
        result['message'] = f'{result["message"].rstrip()} {_GRAPHQL_UNKNOWN_OUTCOME}'
    return result


# ---------------------------------------------------------------------------
# Response cleaners — strip noisy fields (node_id, _links, gravatar, etc.)
# so agents get compact, useful output.
# ---------------------------------------------------------------------------


def clean_user(u: dict | None) -> dict:
    if not isinstance(u, dict):
        return {}
    return {k: u[k] for k in ('login', 'id', 'avatar_url', 'html_url') if k in u}


def clean_label(lbl: dict | None) -> dict:
    if not isinstance(lbl, dict):
        return {}
    return {k: lbl[k] for k in ('id', 'name', 'color', 'description') if k in lbl}


def clean_issue(issue: dict) -> dict:
    return {
        'number': issue.get('number'),
        'title': issue.get('title'),
        'body': issue.get('body'),
        'state': issue.get('state'),
        'labels': [clean_label(lbl) for lbl in (issue.get('labels') or [])],
        'user': clean_user(issue.get('user')),
        'assignees': [clean_user(a) for a in (issue.get('assignees') or [])],
        'created_at': issue.get('created_at'),
        'updated_at': issue.get('updated_at'),
        'closed_at': issue.get('closed_at'),
        'html_url': issue.get('html_url'),
        'comments': issue.get('comments'),
    }


def clean_pr(pr: dict) -> dict:
    head = pr.get('head') or {}
    base = pr.get('base') or {}
    return {
        'number': pr.get('number'),
        'title': pr.get('title'),
        'body': pr.get('body'),
        'state': pr.get('state'),
        'merged': pr.get('merged', False),
        'draft': pr.get('draft', False),
        'head': {'ref': head.get('ref'), 'sha': head.get('sha')},
        'base': {'ref': base.get('ref'), 'sha': base.get('sha')},
        'user': clean_user(pr.get('user')),
        'created_at': pr.get('created_at'),
        'updated_at': pr.get('updated_at'),
        'merged_at': pr.get('merged_at'),
        'html_url': pr.get('html_url'),
        'commits': pr.get('commits'),
        'additions': pr.get('additions'),
        'deletions': pr.get('deletions'),
        'changed_files': pr.get('changed_files'),
    }


def clean_file_entry(f: dict) -> dict:
    return {k: f[k] for k in ('name', 'path', 'type', 'sha', 'size', 'download_url') if k in f}


def clean_commit(c: dict) -> dict:
    commit = c.get('commit') or {}
    author = commit.get('author') or {}
    return {
        'sha': c.get('sha'),
        'message': commit.get('message'),
        'author': author.get('name'),
        'date': author.get('date'),
        'html_url': c.get('html_url'),
    }


def clean_release(r: dict) -> dict:
    return {
        'id': r.get('id'),
        'tag_name': r.get('tag_name'),
        'name': r.get('name'),
        'body': r.get('body'),
        'draft': r.get('draft'),
        'prerelease': r.get('prerelease'),
        'created_at': r.get('created_at'),
        'published_at': r.get('published_at'),
        'html_url': r.get('html_url'),
        'author': clean_user(r.get('author')),
    }


def clean_workflow(w: dict) -> dict:
    return {k: w[k] for k in ('id', 'name', 'path', 'state', 'created_at', 'updated_at', 'html_url') if k in w}


def clean_repo(r: dict) -> dict:
    return {
        'id': r.get('id'),
        'full_name': r.get('full_name'),
        'description': r.get('description'),
        'private': r.get('private'),
        'fork': r.get('fork'),
        'default_branch': r.get('default_branch'),
        'language': r.get('language'),
        'stargazers_count': r.get('stargazers_count'),
        'forks_count': r.get('forks_count'),
        'open_issues_count': r.get('open_issues_count'),
        'created_at': r.get('created_at'),
        'updated_at': r.get('updated_at'),
        'pushed_at': r.get('pushed_at'),
        'html_url': r.get('html_url'),
        'clone_url': r.get('clone_url'),
    }
