"""Shared HTTP request helpers with tenacity-based retry.

Tool nodes that POST to third-party APIs (tool_tavily, and — via the next
dedup PR — tool_exa_search / tool_xtrace_memory) should use this instead of a
hand-rolled retry loop. ``tenacity`` is the repo's standard retry mechanism.

Each helper sends with ``requests`` by default. A node that reaches its
provider through the egress proxy passes ``client``: the ``httpx.Client``
``ai.egress.client.http_client`` builds on its connection (base URL at the
proxy, the proxy's hooks, no environment proxy, the hop's TLS). The request
then goes through that client under the same policy, with httpx's error
types in place of requests' (see :func:`post_with_retry`).
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple, Union

import httpx
import requests
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

#: The httpx transport failures retried as requests' ``Timeout`` and
#: ``ConnectionError`` are: a timeout (connect, read, write, pool), a network
#: error (connect, read, write, close), a connection the server dropped
#: mid-response, and a proxy refusal. A malformed request (an unsupported
#: scheme, a local protocol error) is never retried.
_HTTPX_TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)

#: The most redirects one attempt follows through a client: far past any real
#: chain (an http-to-https hop and a trailing slash), and under requests' 30.
MAX_REDIRECTS = 10

#: The headers that describe a body: dropped with the body when a redirect turns
#: the request into a GET, as requests drops them.
_BODY_HEADERS = frozenset({'content-type', 'content-length', 'transfer-encoding'})


def _retryable_status(status_code: int) -> bool:
    """A 429 or a 5xx: the responses worth another attempt."""
    return status_code == 429 or 500 <= status_code < 600


def _is_retryable(exc: BaseException) -> bool:
    """Retry transient transport failures and 429 / 5xx responses only."""
    if isinstance(exc, (requests.exceptions.Timeout, requests.exceptions.ConnectionError)):
        return True
    if isinstance(exc, requests.exceptions.HTTPError):
        resp = exc.response
        return resp is not None and (resp.status_code == 429 or 500 <= resp.status_code < 600)
    return False


def _is_retryable_httpx(exc: BaseException) -> bool:
    """:func:`_is_retryable` for a request sent through an ``httpx.Client``."""
    if isinstance(exc, _HTTPX_TRANSIENT):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return _retryable_status(exc.response.status_code)
    return False


def _retrying(
    max_attempts: int,
    base_delay: float,
    max_delay: float,
    retryable: Callable[[BaseException], bool] = _is_retryable,
) -> Retrying:
    """Shared tenacity retry policy so POST and GET helpers can't drift apart."""
    return Retrying(
        stop=stop_after_attempt(max_attempts),
        wait=wait_exponential(multiplier=base_delay, max=max_delay),
        retry=retry_if_exception(retryable),
        reraise=True,
    )


def _redirect_target(client: httpx.Client, response: httpx.Response) -> Optional[httpx.URL]:
    """
    Where a redirect sends the request, when that is the client's own connection; None for anything else.

    Only a target on the client's base URL is followed: the same scheme, host
    and port, under the same path (through the egress proxy, the connection's
    own ``/h/<type>/`` path, where the proxy rewrites a redirect on the
    connection's origin, or a path relative to it). A target on any other
    origin, or outside that path, or with userinfo or a dot segment, is never
    followed: a request there would leave the proxy, or reach another
    connection's path. A client with no base URL follows nothing.

    Args:
        client: The client the request went through.
        response: Its answer.

    Returns:
        The absolute URL to follow, or None.
    """
    if not response.has_redirect_location:
        return None
    base = client.base_url
    try:
        target = response.url.join(response.headers['location'])
    except (httpx.InvalidURL, ValueError):
        return None
    if not base.scheme or not base.host:
        return None
    if (target.scheme, target.host, target.port) != (base.scheme, base.host, base.port) or target.userinfo:
        return None
    # The base URL keeps a trailing slash (httpx adds one), so a prefix match is a path match
    prefix = base.path if base.path.endswith('/') else base.path + '/'
    if not target.path.startswith(prefix) or any(part in ('.', '..') for part in target.path.split('/')):
        return None
    return target


def _redirected(
    client: httpx.Client, method: str, status: int, target: httpx.URL, timeout: float, request: Dict[str, Any]
) -> Tuple[httpx.Request, Dict[str, Any]]:
    """
    The request a redirect makes, as requests made it (``Session.rebuild_method``).

    A 303, and a 302 to anything but a HEAD, becomes a GET, and a 301 to a
    POST does too; a 307 and a 308 keep the method and the body the request
    redirected had. Any other redirect drops the body and the headers that
    describe it, for this hop and every one after it: a POST turned into a
    GET by a 303 stays without its body through a 307 that follows. The
    caller's other headers go with it; the client's auth and hooks add their
    own at send. The query is the target's alone: neither the first request's
    ``params`` nor the client's default ``params`` are added to it.

    Args:
        client: The client the request goes through.
        method: The method of the request redirected.
        status: The redirect's status.
        target: Where it goes (:func:`_redirect_target`).
        timeout: Each attempt's timeout, in seconds.
        request: The headers and body of the request redirected: the
            caller's for the first redirect, else what this returned for the
            hop before.

    Returns:
        The request to send, and its headers and body for the redirect after it.
    """
    if (status in (302, 303) and method != 'HEAD') or (status == 301 and method == 'POST'):
        method = 'GET'
    headers = dict(request.get('headers') or {})
    if status in (307, 308):
        body = {name: value for name, value in request.items() if name not in ('headers', 'params')}
    else:
        body = {}
        headers = {name: value for name, value in headers.items() if name.lower() not in _BODY_HEADERS}
    hop: Dict[str, Any] = {'headers': headers or None, **body}
    sent = client.build_request(method, target, timeout=timeout, **hop)
    # build_request merges the client's default params into the URL, replacing the target's own query: put the
    # target back exactly. The Host header it set stays right, the target being on the client's own origin
    sent.url = target
    return sent, hop


def _send_httpx(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    timeout: float,
    max_attempts: int,
    base_delay: float,
    max_delay: float,
    **request: Any,
) -> httpx.Response:
    """
    Send one request through ``client`` under the shared policy.

    A redirect on the client's own connection is followed, as requests
    followed one, up to :data:`MAX_REDIRECTS` (:func:`_redirect_target`,
    :func:`_redirected`); a redirect anywhere else is never followed, whatever
    the client was built with, and its 3xx raises at once.

    Args:
        client: The client to send through (``ai.egress.client.http_client``).
        method: ``POST`` or ``GET``.
        url: A path under the client's base URL, or an absolute URL.
        timeout: Each attempt's timeout, in seconds.
        max_attempts: Attempts in all, the first included.
        base_delay: The first retry's wait; the waits grow exponentially.
        max_delay: The longest wait between attempts.
        **request: The request's headers, body and query, as ``httpx.Client.request`` takes them.

    Returns:
        The successful (2xx) response.

    Raises:
        httpx.TooManyRedirects: More than :data:`MAX_REDIRECTS` redirects on the connection.
    """
    # Where a later attempt starts: the first request, until a redirect turns it into a GET (a 303,
    # a 302, or a 301 to a POST). From then on that GET: the provider has acted on the request the
    # redirect answered (it may have created a record), so a retry sends the GET again, never the
    # first request. The hops already taken count toward the cap on every attempt
    resume: Dict[str, Any] = {}

    def _attempt() -> httpx.Response:
        if resume:
            # A retry after a redirect turned the request into a GET: that GET again
            hops, carried = resume['hops'], resume['carried']
            resp = client.send(resume['sent'], follow_redirects=False)
        else:
            # The first request as the client sends any (client.request); only a redirect on the
            # connection builds and sends the next one itself. httpx never follows on its own,
            # whatever the client was built with: each target is judged here
            resp = client.request(method, url, timeout=timeout, follow_redirects=False, **request)
            hops = 0
            # The headers and body of the request each redirect answers: the caller's, then each hop's own
            carried = request
        while True:
            target = _redirect_target(client, resp)
            if target is None:
                break
            resp.close()
            if hops == MAX_REDIRECTS:
                raise httpx.TooManyRedirects(f'more than {MAX_REDIRECTS} redirects', request=resp.request)
            hops += 1
            answered = resp.request.method
            sent, carried = _redirected(client, answered, resp.status_code, target, timeout, carried)
            if resume or (sent.method == 'GET' and answered != 'GET'):
                resume.update(sent=sent, carried=carried, hops=hops)
            resp = client.send(sent, follow_redirects=False)
        resp.raise_for_status()
        return resp

    return _retrying(max_attempts, base_delay, max_delay, _is_retryable_httpx)(_attempt)


def post_with_retry(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json: Any = None,
    data: Any = None,
    files: Any = None,
    timeout: float = 30,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    client: Optional[httpx.Client] = None,
) -> Union[requests.Response, httpx.Response]:
    """POST with exponential-backoff retry (via ``tenacity``).

    Pass ``json`` for a JSON body, or ``data`` / ``files`` for a form / multipart
    body (e.g. a file-upload or form endpoint); all three are forwarded to
    ``requests.post`` unchanged. Retries on timeouts, connection errors, and
    429 / 5xx responses. Returns the successful ``requests.Response``. When all
    attempts are exhausted the last exception is re-raised (``HTTPError`` for a
    final 429/5xx, ``Timeout`` / ``ConnectionError`` for transport failures).
    4xx responses other than 429 are raised immediately without retry.

    With ``client`` (an ``httpx.Client``, as ``ai.egress.client.http_client``
    builds), the POST goes through that client instead, ``url`` being a path
    under its base URL (or an absolute URL), with the same attempts, waits and
    per-attempt ``timeout``. What differs is httpx's:

    - the result is an ``httpx.Response`` (``status_code``, ``json()``,
      ``text``, ``content``, ``headers``, ``raise_for_status()`` as before;
      ``is_success`` in place of ``ok``);
    - a final 429/5xx, or any other 4xx at once, raises
      ``httpx.HTTPStatusError`` (its ``response`` set);
    - a transport failure retries and finally raises its
      ``httpx.TimeoutException``, ``httpx.NetworkError`` (``ConnectError``
      among them), ``httpx.RemoteProtocolError`` or ``httpx.ProxyError``;
    - a redirect is followed, as requests followed it, only while it stays
      on the client's own connection (its base URL's origin, under its path:
      through the proxy, the connection's ``/h/<type>/`` path), up to
      :data:`MAX_REDIRECTS`, with requests' methods (a 303 or a 302 becomes a
      GET, a 301 to a POST too, without the body; a 307 or a 308 keeps both);
      one anywhere else is never followed and its 3xx raises
      ``httpx.HTTPStatusError`` at once, where requests followed it off the
      connection too; past the cap, ``httpx.TooManyRedirects``;
    - a body that is not JSON makes ``json()`` raise ``json.JSONDecodeError``
      (a ``ValueError``), where requests raised its own ``JSONDecodeError``.
    """
    if client is not None:
        body: Dict[str, Any] = {'headers': headers, 'json': json, 'files': files}
        # httpx takes raw bytes or text as content, and a form mapping as data
        body['content' if isinstance(data, (bytes, str)) else 'data'] = data
        return _send_httpx(
            client,
            'POST',
            url,
            timeout=timeout,
            max_attempts=max_attempts,
            base_delay=base_delay,
            max_delay=max_delay,
            **body,
        )

    def _attempt() -> requests.Response:
        resp = requests.post(url, headers=headers, json=json, data=data, files=files, timeout=timeout)
        resp.raise_for_status()
        return resp

    return _retrying(max_attempts, base_delay, max_delay)(_attempt)


def get_with_retry(
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Any = None,
    timeout: float = 30,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    client: Optional[httpx.Client] = None,
) -> Union[requests.Response, httpx.Response]:
    """GET with exponential-backoff retry (via ``tenacity``).

    Same policy as :func:`post_with_retry` (shared ``_retrying`` / ``_is_retryable``):
    retries timeouts, connection errors, and 429 / 5xx responses; other 4xx are raised
    immediately. Returns the successful ``requests.Response``; the last exception is
    re-raised when all attempts are exhausted.

    With ``client``, the GET goes through that ``httpx.Client`` exactly as
    :func:`post_with_retry` describes, and returns an ``httpx.Response``.
    """
    if client is not None:
        return _send_httpx(
            client,
            'GET',
            url,
            timeout=timeout,
            max_attempts=max_attempts,
            base_delay=base_delay,
            max_delay=max_delay,
            headers=headers,
            params=params,
        )

    def _attempt() -> requests.Response:
        resp = requests.get(url, headers=headers, params=params, timeout=timeout)
        resp.raise_for_status()
        return resp

    return _retrying(max_attempts, base_delay, max_delay)(_attempt)
