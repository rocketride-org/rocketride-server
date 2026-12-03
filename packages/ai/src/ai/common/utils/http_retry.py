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

from typing import Any, Callable, Dict, Optional, Union

import httpx
import requests
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

#: The httpx transport failures retried as requests' ``Timeout`` and
#: ``ConnectionError`` are: a timeout (connect, read, write, pool), a network
#: error (connect, read, write, close), a connection the server dropped
#: mid-response, and a proxy refusal. A malformed request (an unsupported
#: scheme, a local protocol error) is never retried.
_HTTPX_TRANSIENT = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError)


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
    """

    def _attempt() -> httpx.Response:
        # Never followed, whatever the client was built with: a 3xx raises at once, as documented
        resp = client.request(method, url, timeout=timeout, follow_redirects=False, **request)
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
    - a redirect is not followed (the client's own default) and its 3xx
      raises ``httpx.HTTPStatusError`` at once, where requests followed it;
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
