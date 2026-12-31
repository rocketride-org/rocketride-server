"""Shared HTTP request helpers with tenacity-based retry.

Tool nodes that POST to third-party APIs (tool_tavily, and — via the next
dedup PR — tool_exa_search / tool_xtrace_memory) should use this instead of a
hand-rolled retry loop. ``tenacity`` is the repo's standard retry mechanism.

Each helper sends with ``requests`` by default. A node that keeps its own
``httpx.Client`` for its provider (its base URL at the provider) passes it
as ``client``. The request then goes through that client under the same
policy, with httpx's error types in place of requests' (see
:func:`post_with_retry`).
"""

from __future__ import annotations

from collections.abc import ItemsView, Mapping
from contextlib import closing
from typing import Any, Callable, Dict, Optional, Tuple, Union

import httpx
import requests
from tenacity import RetryCallState, Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from .no_env_http import no_cookie_session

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


def is_transient_http_error(exc: BaseException) -> bool:
    """
    Whether a failed ``requests`` or ``httpx`` call is worth another attempt: the rule this module retries by.

    A transport failure (a timeout, a refused or dropped connection) or a 429 / 5xx response counts;
    anything else is the server's answer.
    """
    return _is_retryable(exc) or _is_retryable_httpx(exc)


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
    and port, under the same path (or a path relative to it). A target on any
    other origin, or outside that path, or with userinfo or a dot segment, is
    never followed: a request there would leave the client's connection. A
    client with no base URL follows nothing.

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


def _replayable(request: Dict[str, Any]) -> bool:
    """
    Whether a request's body can be sent again whole: no part of it is a stream that cannot be rewound.

    httpx rewinds a seekable file part before it sends it again and sends
    bytes and text as they are; a stream that cannot seek (a pipe, a socket)
    was read by the first request, and sent again it would be an empty part.

    Args:
        request: The headers and body of a request, as ``httpx.Client.request`` takes them.

    Returns:
        True when every file part, and any raw content, is bytes, text or a seekable file, and any data
        is a form mapping (encoded again from its values on every send).
    """
    content = request.get('content')
    if content is not None and not isinstance(content, (bytes, str)):
        return False
    # A data body that is not a form mapping (a generator, an iterator, a file) is a stream the first send read
    data = request.get('data')
    if data is not None and not isinstance(data, (Mapping, bytes, str)):
        return False
    files = request.get('files') or {}
    # Any mapping of name to part (a UserDict too), else (name, part) pairs, as httpx takes them
    parts = files.values() if isinstance(files, Mapping) else [part for _, part in files]
    for part in parts:
        # A part is the file itself, or (filename, file[, content type[, headers]])
        file = part[1] if isinstance(part, tuple) else part
        if isinstance(file, (bytes, str)):
            continue
        seekable = getattr(file, 'seekable', None)
        if not (callable(seekable) and seekable()):
            return False
    return True


def _redirected(method: str, status: int, request: Dict[str, Any], dropped: bool) -> Tuple[str, Dict[str, Any], bool]:
    """
    The method, headers and body a redirect sends, as requests sent them (``Session.rebuild_method``).

    A 303, and a 302 to anything but a HEAD, becomes a GET, and a 301 to a
    POST does too; a 307 and a 308 keep the method and the body the request
    redirected had. Any other redirect drops the body and the headers that
    describe it, for this hop and every one after it: a POST turned into a
    GET by a 303 stays without its body through a 307 that follows. The
    caller's other headers go with it; the client's auth and hooks add their
    own at send.

    Args:
        method: The method of the request redirected.
        status: The redirect's status.
        request: The headers and body of the request redirected: the
            caller's for the first redirect, else what this returned for the
            hop before.
        dropped: Whether a redirect before this one dropped the body.

    Returns:
        The method, the headers and body (for :func:`_built`, and for the
        redirect after it), and whether the body has been dropped by now.
    """
    if (status in (302, 303) and method != 'HEAD') or (status == 301 and method == 'POST'):
        method = 'GET'
    headers = dict(request.get('headers') or {})
    if status in (307, 308):
        body = {name: value for name, value in request.items() if name not in ('headers', 'params')}
    else:
        body = {}
        dropped = True
        headers = {name: value for name, value in headers.items() if name.lower() not in _BODY_HEADERS}
    return method, {'headers': headers or None, **body}, dropped


def _built(
    client: httpx.Client, method: str, target: httpx.URL, timeout: float, hop: Dict[str, Any], dropped: bool
) -> httpx.Request:
    """
    A redirect's request, built through the client now, so it carries the client's cookies as they stand.

    The query is the target's alone: neither the first request's ``params``
    nor the client's default ``params`` are added to it. Once a redirect has
    dropped the body, the headers that describe a body go from the request
    built, the client's defaults among them (requests pops them from the
    prepared request, session headers included); a 307 or a 308 that keeps
    the body keeps them.

    Args:
        client: The client the request goes through.
        method: Its method (:func:`_redirected`).
        target: Where it goes (:func:`_redirect_target`).
        timeout: Each attempt's timeout, in seconds.
        hop: Its headers and body (:func:`_redirected`).
        dropped: Whether a redirect has dropped the body.

    Returns:
        The request to send.
    """
    sent = client.build_request(method, target, timeout=timeout, **hop)
    # build_request merges the client's default params into the URL, replacing the target's own query: put the
    # target back exactly. The Host header it set stays right, the target being on the client's own origin
    sent.url = target
    if dropped:
        for name in _BODY_HEADERS:
            sent.headers.pop(name, None)
    return sent


def _opened(client: httpx.Client, request: httpx.Request) -> httpx.Response:
    """Send ``request`` and return its answer with its headers read and its body not yet: a redirect is judged first."""
    return client.send(request, stream=True, follow_redirects=False)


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
        client: The ``httpx.Client`` to send through.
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
    # a 302, or a 301 to a POST). From then on that GET, and only it: the provider has acted on the
    # request the redirect answered (it may have created a record), so a retry sends that GET again,
    # never the first request; and a hop after it (a 307 to a worker) is asked for again through it,
    # never retried directly. The GET is built again on each retry, so it carries the cookies the
    # last answer set. The hops taken before it count toward the cap on every attempt
    resume: Dict[str, Any] = {}

    def _attempt() -> httpx.Response:
        if resume:
            # A retry after a redirect turned the request into a GET: that GET again
            hops, carried, dropped = resume['hops'], resume['carried'], True
            resp = _opened(client, _built(client, 'GET', resume['target'], timeout, carried, dropped))
        else:
            # The first request as the client builds any; only a redirect on the connection builds the
            # next one here. httpx never follows on its own, whatever the client was built with: each
            # target is judged here, from the answer's headers, before its body is read
            resp = _opened(client, client.build_request(method, url, timeout=timeout, **request))
            hops, dropped = 0, False
            # The headers and body of the request each redirect answers: the caller's, then each hop's own
            carried = request
        while True:
            target = _redirect_target(client, resp)
            # A 307 or 308 would send the body again: one with a stream the first send read is not
            # followed, and its 3xx raises below as a redirect anywhere else does
            if target is not None and resp.status_code in (307, 308) and not _replayable(carried):
                target = None
            if target is None:
                break
            # The redirect's body is never read: its headers said all, and it may never arrive
            resp.close()
            if hops == MAX_REDIRECTS:
                raise httpx.TooManyRedirects(f'more than {MAX_REDIRECTS} redirects', request=resp.request)
            hops += 1
            answered = resp.request.method
            method_now, carried, dropped = _redirected(answered, resp.status_code, carried, dropped)
            if method_now == 'GET' and answered != 'GET':
                resume.update(target=target, carried=carried, hops=hops)
            resp = _opened(client, _built(client, method_now, target, timeout, carried, dropped))
        # The answer kept is read whole before it is judged or returned; one whose body fails is closed
        try:
            resp.read()
        except BaseException:
            resp.close()
            raise
        resp.raise_for_status()
        return resp

    return _retrying(max_attempts, base_delay, max_delay, _is_retryable_httpx)(_attempt)


def _one_shot_form_value(value: Any) -> bool:
    """An iterable can hand out the same iterator without itself being an iterator."""
    if isinstance(value, (str, bytes)) or not hasattr(value, '__iter__'):
        return False
    return iter(value) is iter(value)


def _upload_positions(data: Any, files: Any) -> Optional[list[tuple[Any, int]]]:
    """Save the start of each requests upload, or return None for a one-shot body."""
    streams = []
    if hasattr(data, 'read'):
        streams.append(data)
    elif isinstance(data, (Mapping, list, tuple)):
        # requests iterates each form value, even when sending files alongside it.
        for entry in data.items() if isinstance(data, Mapping) else data:
            if _one_shot_form_value(entry):
                return None
            _, value = entry
            if _one_shot_form_value(value):
                return None
    elif data is not None and not isinstance(data, (bytes, bytearray, str)):
        # A streaming iterator cannot be inspected without consuming it.
        return None
    if files:
        if not isinstance(files, (Mapping, ItemsView, list, tuple)):
            return None
        for entry in files.items() if isinstance(files, Mapping) else files:
            # Unpacking a one-shot pair here would break even the first send.
            if _one_shot_form_value(entry):
                return None
            _, part = entry
            stream = part[1] if isinstance(part, (tuple, list)) else part
            if hasattr(stream, 'read'):
                streams.append(stream)

    positions = []
    for stream in streams:
        try:
            if not callable(getattr(stream, 'seek', None)):
                return None
            if hasattr(stream, 'seekable') and not stream.seekable():
                return None
            positions.append((stream, stream.tell()))
        except (AttributeError, OSError, ValueError):
            return None
    return positions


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
    body (e.g. a file-upload or form endpoint); all three are forwarded unchanged
    to ``Session.post`` on a session built by ``no_cookie_session`` -- one for the
    whole retry sequence, closed when it ends -- which reads no proxy, no
    ``.netrc`` and no CA bundle from the environment and keeps no cookie, through
    a redirect as well as between calls. Retries on timeouts, connection errors, and
    429 / 5xx responses. Returns the successful ``requests.Response``. When all
    attempts are exhausted the last exception is re-raised (``HTTPError`` for a
    final 429/5xx, ``Timeout`` / ``ConnectionError`` for transport failures).
    4xx responses other than 429 are raised immediately without retry.

    Each requests retry reads upload streams from their original positions.
    One-shot streams and form iterators get only one attempt. If rewinding
    fails, the last request error is raised without sending another POST.

    With ``client`` (an ``httpx.Client``), the POST goes through that client instead, ``url`` being a path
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
      on the client's own connection (its base URL's origin, under its path), up to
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

    # No client given: the request goes on a session built here rather than on the one requests
    # builds for a single call, which reads the engine's proxy and .netrc and keeps a cookie
    # through a redirect. One session for the whole retry, closed when the retries are done.
    positions = _upload_positions(data, files)
    if positions is None:
        max_attempts = 1

    def _rewind(state: RetryCallState) -> None:
        try:
            for stream, offset in positions or ():
                stream.seek(offset)
        except Exception:
            # Only called before a retry. Keep the request error and its response.
            assert state.outcome is not None
            state.outcome.result()

    with closing(no_cookie_session()) as session:

        def _attempt() -> requests.Response:
            resp = session.post(url, headers=headers, json=json, data=data, files=files, timeout=timeout)
            resp.raise_for_status()
            return resp

        retrying = _retrying(max_attempts, base_delay, max_delay)
        if positions:
            retrying.before_sleep = _rewind
        return retrying(_attempt)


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
    re-raised when all attempts are exhausted. With no ``client`` it sends on a session
    of its own on the same terms -- one for the whole sequence, closed when it ends,
    reading nothing from the environment and keeping no cookie.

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

    # As in post_with_retry: one session for the whole retry, built so it reads nothing from the
    # environment and keeps no cookie, and closed when the retries are done.
    with closing(no_cookie_session()) as session:

        def _attempt() -> requests.Response:
            resp = session.get(url, headers=headers, params=params, timeout=timeout)
            resp.raise_for_status()
            return resp

        return _retrying(max_attempts, base_delay, max_delay)(_attempt)
