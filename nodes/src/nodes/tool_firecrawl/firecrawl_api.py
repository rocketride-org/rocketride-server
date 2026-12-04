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
The two Firecrawl v2 calls the node makes, through its connection at the egress proxy.

The node used firecrawl-py 4.60.0's ``Firecrawl(api_key).scrape(url)`` and
``.map(url)``, whose client sends with module-level ``requests.post`` and so
cannot carry the proxy's hooks. These are the same two requests, sent on the
control's httpx client (``ai.egress.client.http_client`` on the connection,
whose base URL is the Firecrawl origin at the proxy): the same bodies (less
the SDK's ``origin`` attribution), the same answer read the same way, the same
errors, and the same transport retry and scrape resume the SDK did. Unlike the
SDK, each request is bounded (``REQUEST_TIMEOUT``). No key is sent from here:
the proxy writes the connection's key into each request.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, List, Optional

import httpx

from ai.egress.client import proxy_refusal

#: Each request's timeout: 300 s to read, 10 s to connect. firecrawl-py sent none at all
#: (requests.post(timeout=None): the node built the client without one); this bounds it.
REQUEST_TIMEOUT = httpx.Timeout(300.0, connect=10.0)

#: firecrawl-py's transport retry: three attempts on a 502 or a transport error, 0.5 s then 1 s apart.
_ATTEMPTS = 3
_BACKOFF_SEC = 0.5

#: firecrawl-py's scrape resume, for a document that keeps processing past the request's window.
_RESUME_MAX_ATTEMPTS = 5
_RESUME_MAX_TOTAL_WAIT_SEC = 20 * 60
_RESUME_MIN_DELAY_SEC = 5
_RESUME_MAX_DELAY_SEC = 10 * 60

#: Response metadata keys, camelCase as Firecrawl sends them, to the snake_case names the node reported.
_METADATA_KEYS = {
    'ogTitle': 'og_title',
    'ogDescription': 'og_description',
    'ogUrl': 'og_url',
    'ogImage': 'og_image',
    'ogAudio': 'og_audio',
    'ogDeterminer': 'og_determiner',
    'ogLocale': 'og_locale',
    'ogLocaleAlternate': 'og_locale_alternate',
    'ogSiteName': 'og_site_name',
    'ogVideo': 'og_video',
    'dcTermsCreated': 'dc_terms_created',
    'dcDateCreated': 'dc_date_created',
    'dcDate': 'dc_date',
    'dcTermsType': 'dc_terms_type',
    'dcType': 'dc_type',
    'dcTermsAudience': 'dc_terms_audience',
    'dcTermsSubject': 'dc_terms_subject',
    'dcSubject': 'dc_subject',
    'dcDescription': 'dc_description',
    'dcTermsKeywords': 'dc_terms_keywords',
    'modifiedTime': 'modified_time',
    'publishedTime': 'published_time',
    'articleTag': 'article_tag',
    'articleSection': 'article_section',
    'sourceURL': 'source_url',
    'statusCode': 'status_code',
    'scrapeId': 'scrape_id',
    'numPages': 'num_pages',
    'totalPages': 'total_pages',
    'contentType': 'content_type',
    'proxyUsed': 'proxy_used',
    'cacheState': 'cache_state',
    'cachedAt': 'cached_at',
    'creditsUsed': 'credits_used',
    'concurrencyLimited': 'concurrency_limited',
    'concurrencyQueueDurationMs': 'concurrency_queue_duration_ms',
}

#: The message prefix of each status firecrawl-py named; any other status is "Unexpected error".
_STATUS_MESSAGES = {
    400: 'Bad Request: Failed to {action}.',
    401: 'Unauthorized: Failed to {action}.',
    402: 'Payment Required: Failed to {action}.',
    403: 'Website Not Supported: Failed to {action}.',
    408: 'Request Timeout: Failed to {action} as the request timed out.',
    429: 'Rate Limit Exceeded: Failed to {action}.',
    500: 'Internal Server Error: Failed to {action}.',
}

#: Error codes whose message firecrawl-py reported without the status prefix.
_PLAIN_CODES = {(400, 'CATEGORY_REMOVED'), (403, 'THIRD_PARTY_DATA_TERMS_REQUIRED')}
_TARGET_CODES = ('SCRAPE_DNS_RESOLUTION_ERROR', 'SCRAPE_SSL_ERROR')

_NO_ERROR = 'No error message provided.'
_NO_DETAILS = 'No additional error details provided.'


class FirecrawlError(Exception):
    """A Firecrawl request that failed, with firecrawl-py's message and the HTTP status (``status_code``)."""

    def __init__(
        self, message: str, status_code: int, code: Optional[str] = None, retry_after: Optional[float] = None
    ) -> None:
        """
        Args:
            message: The message, as firecrawl-py worded it.
            status_code: The HTTP status of the answer.
            code: Firecrawl's machine-readable error code, if the answer had one.
            retry_after: The seconds the answer's Retry-After asked to wait, if it had a usable one.
        """
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.retry_after = retry_after


def _retry_after(value: Optional[str]) -> Optional[float]:
    """
    The seconds a Retry-After header asks to wait: a number of seconds or an HTTP date; None if absent or unusable.

    Args:
        value: The header's value.

    Returns:
        The seconds, never negative, or None.
    """
    if not value:
        return None
    seconds = None
    try:
        seconds = _finite(float(value))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - datetime.now(timezone.utc)).total_seconds()
    return None if seconds is None else max(0.0, seconds)


def _error(response: httpx.Response, action: str) -> FirecrawlError:
    """
    The error for a failed answer, worded as firecrawl-py's ``handle_response_error`` worded it.

    Args:
        response: The answer.
        action: ``scrape`` or ``map``.

    Returns:
        The error, to raise.
    """
    # Step 1: the egress proxy's own refusal, in its words, never worded as
    # Firecrawl's (a 403 from the proxy read "Website Not Supported", R344 L2);
    # its status stays, so a 502 or 504 from the proxy is retried as before
    status, code = response.status_code, None
    refused = proxy_refusal(response)
    if refused:
        return FirecrawlError(
            f'Firecrawl request refused by the egress proxy: {refused}',
            status,
            None,
            _retry_after(response.headers.get('Retry-After')),
        )

    # Step 2: the message, the details and the code from the JSON body, or a note on a body that is not JSON
    try:
        body = response.json()
        message, details, code = body.get('error', _NO_ERROR), body.get('details', _NO_DETAILS), body.get('code')
    except Exception:
        text = response.text[:500]
        if text.strip():
            message, details = f'Server returned non-JSON response: {text}', f'Full response status: {status}'
        else:
            message, details = f'Server returned empty response with status {status}', 'No additional details available'

    # Step 3: the wording for the code or the status
    if code in _TARGET_CODES:
        text = f'Failed to {action}. {message}' + (f' - {details}' if details != _NO_DETAILS else '')
    elif (status, code) in _PLAIN_CODES or status == 410:
        text = message
    elif status in _STATUS_MESSAGES:
        text = f'{_STATUS_MESSAGES[status].format(action=action)} {message} - {details}'
    else:
        text = f'Unexpected error during {action}: Status code {status}. {message} - {details}'
    return FirecrawlError(text, status, code, _retry_after(response.headers.get('Retry-After')))


def _post(client: httpx.Client, path: str, body: Dict[str, Any]) -> httpx.Response:
    """
    POST a body with firecrawl-py's transport retry: up to three attempts on a 502 or a transport error.

    This is the only retry a 502 gets: ``utils.firecrawl_wrapper`` raises a 502 at once (R331).

    Args:
        client: The control's httpx client on the connection.
        path: The v2 path under the connection's URL.
        body: The request body.

    Returns:
        The answer of the last attempt.
    """
    for attempt in range(_ATTEMPTS):
        last = attempt == _ATTEMPTS - 1
        try:
            response = client.post(path, json=body, timeout=REQUEST_TIMEOUT)
        except httpx.TransportError:
            if last:
                raise
        else:
            if response.status_code != 502 or last:
                return response
        time.sleep(_BACKOFF_SEC * (2**attempt))
    raise AssertionError('unreachable')  # pragma: no cover


def _resume_delay(response: httpx.Response) -> Optional[float]:
    """The seconds to wait before re-sending a scrape whose document keeps processing, or None for any other answer."""
    if response.status_code != 408:
        return None
    try:
        body = response.json()
    except Exception:
        return None
    details = body.get('details') if isinstance(body, dict) else None
    if (
        not isinstance(details, dict)
        or body.get('code') != 'SCRAPE_TIMEOUT'
        or details.get('state') != 'processing_continues'
    ):
        return None
    seconds = _finite(details.get('retryAfterSeconds'))
    if seconds is None:
        try:
            seconds = _finite(float(response.headers.get('Retry-After', '')))
        except (TypeError, ValueError):
            seconds = None
    return min(_RESUME_MAX_DELAY_SEC, max(_RESUME_MIN_DELAY_SEC, 60.0 if seconds is None else seconds))


def _finite(value: Any) -> Optional[float]:
    """A number of seconds, or None for a boolean, a non-number, NaN or an infinity."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


def _metadata(metadata: Any) -> Dict[str, Any]:
    """A document's metadata as the node reported it: snake_case names, no empty value."""
    if not isinstance(metadata, dict):
        return {}
    mapped = {_METADATA_KEYS.get(key, key): value for key, value in metadata.items()}
    if isinstance(mapped.get('status_code'), str):
        try:
            mapped['status_code'] = int(mapped['status_code'])
        except ValueError:
            pass
    return {key: value for key, value in mapped.items() if value is not None}


def scrape(client: httpx.Client, url: str) -> Dict[str, Any]:
    """
    Scrape one page (POST /v2/scrape with no options), as firecrawl-py's ``scrape(url)`` did.

    Args:
        client: The control's httpx client on the connection.
        url: The page to scrape.

    Returns:
        The document: ``markdown``, ``html``, ``raw_html`` and the other formats Firecrawl sent, and its
        ``metadata`` with snake_case names.

    Raises:
        ValueError: The URL is empty.
        FirecrawlError: Firecrawl answered with an error, or without ``success``.
    """
    if not url or not url.strip():
        raise ValueError('URL cannot be empty')

    # Step 1: the request, re-sent while Firecrawl says the document keeps processing
    resumes, waited = 0, 0.0
    while True:
        response = _post(client, '/v2/scrape', {'url': url.strip()})
        # Only a 2xx is an answer: no redirect is followed, so a 3xx fails the
        # request whatever its body says (firecrawl-py's requests followed it)
        if 200 <= response.status_code < 300:
            break
        delay = _resume_delay(response)
        if delay is None or resumes >= _RESUME_MAX_ATTEMPTS or waited + delay > _RESUME_MAX_TOTAL_WAIT_SEC:
            raise _error(response, 'scrape')
        resumes, waited = resumes + 1, waited + delay
        time.sleep(delay)

    # Step 2: the document, its keys named as the node read them
    body = response.json()
    if not body.get('success'):
        raise _error(response, 'scrape')
    document = dict(body.get('data') or {})
    if 'rawHtml' in document and 'raw_html' not in document:
        document['raw_html'] = document.pop('rawHtml')
    if 'changeTracking' in document and 'change_tracking' not in document:
        document['change_tracking'] = document.pop('changeTracking')
    document['metadata'] = _metadata(document.get('metadata'))
    return document


def map_links(client: httpx.Client, url: str) -> List[str]:
    """
    Map a site (POST /v2/map with no options), as firecrawl-py's ``map(url)`` did.

    Args:
        client: The control's httpx client on the connection.
        url: The site's root URL.

    Returns:
        The URL of each link Firecrawl found, in its order.

    Raises:
        ValueError: The URL is empty.
        FirecrawlError: Firecrawl answered with an error, or without ``success``.
    """
    if not url or not url.strip():
        raise ValueError('URL cannot be empty')

    response = _post(client, '/v2/map', {'url': url.strip()})
    # Only a 2xx is an answer: a 3xx fails the request whatever its body says
    if not 200 <= response.status_code < 300:
        raise _error(response, 'map')
    body = response.json()
    if not body.get('success'):
        raise _error(response, 'map')

    links = []
    for item in body.get('links', []):
        if isinstance(item, dict):
            links.append(item.get('url', ''))
        elif isinstance(item, str):
            links.append(item)
    return links
