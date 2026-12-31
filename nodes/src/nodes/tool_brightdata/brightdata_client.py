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

"""Bright Data client: the one REST endpoint, search-URL building, result
mapping, the fetch guardrails (domain allow-list, content cap) and error
normalization.

SURFACE: Web Unlocker and the SERP API share one endpoint,
``POST https://api.brightdata.com/request`` with ``Authorization: Bearer <key>``
and a body of ``zone``, ``url`` and ``format`` (``raw`` or ``json``), plus the
optional ``country``, ``data_format`` and ``render``. The engine is chosen by the
search URL; ``brd_json=1`` on that URL, with ``format: json`` and
``data_format: parsed``, asks for parsed JSON. That is the request Bright Data's
own playground generates for a SERP zone.

Every request costs a credit, so a request that returned a page is never sent
again. The one retry is for a 5xx or a timeout, which Bright Data does not bill.
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

REQUEST_URL = 'https://api.brightdata.com/request'
DEFAULT_TIMEOUT = 60
MAX_ERROR_LENGTH = 500

SEARCH_ENGINES = {
    'google': {'base': 'https://www.google.com/search', 'lang': 'hl', 'country': 'gl', 'count': 'num'},
    'bing': {'base': 'https://www.bing.com/search', 'lang': 'setlang', 'country': 'cc', 'count': 'count'},
}

_COUNTRY_RE = re.compile(r'^[a-z]{2}$')
_LANGUAGE_RE = re.compile(r'^[a-z]{2}(-[a-z]{2})?$')


class BrightDataAPIError(ValueError):
    """Raised when Bright Data answers with an error (or the request fails)."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _error_message(resp, api_key: str) -> str:
    """Bright Data's own wording for a failed request: its error header, else the body, without the API key."""
    header = ''
    try:
        header = (resp.headers.get('x-brd-err-msg') or '').strip()
    except AttributeError:
        pass
    text = header or (getattr(resp, 'text', '') or '').strip() or getattr(resp, 'reason', '') or 'unknown error'
    # Before the cut, so that no part of an echoed key survives at the end of the message
    if api_key:
        text = text.replace(api_key, '[api key]')
    return text[:MAX_ERROR_LENGTH]


def request(
    *,
    session: Any,
    api_key: str,
    zone: str,
    url: str,
    data_format: Optional[str] = None,
    response_format: str = 'raw',
    country: Optional[str] = None,
    render: bool = False,
    timeout: float = DEFAULT_TIMEOUT,
):
    """POST one request to Bright Data and return the ``requests`` response.

    ``response_format`` is ``raw`` for a page (the response body is the page) and
    ``json`` with ``data_format='parsed'`` for a SERP URL carrying ``brd_json=1``,
    as Bright Data's own playground sends it. A 5xx or a timeout is retried
    once; a response that is a page, successful or not, never is. Every failure
    raises ``BrightDataAPIError`` so callers catch one type.
    """
    import requests  # lazy

    body: Dict[str, Any] = {'zone': zone, 'url': url, 'format': response_format}
    if data_format:
        body['data_format'] = data_format
    if country:
        body['country'] = country
    if render:
        body['render'] = 'true'
    headers = {'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'}

    last: Optional[BrightDataAPIError] = None
    for attempt in range(2):
        try:
            resp = session.post(REQUEST_URL, headers=headers, json=body, timeout=timeout)
        except requests.exceptions.Timeout as exc:
            last = BrightDataAPIError(0, f'Bright Data timed out after {int(timeout)} s fetching {url}')
            last.__cause__ = exc
            continue
        except requests.exceptions.RequestException as exc:
            raise BrightDataAPIError(0, f'Bright Data request failed: {type(exc).__name__}') from exc

        if 500 <= resp.status_code < 600:
            last = BrightDataAPIError(
                resp.status_code, f'Bright Data {resp.status_code}: {_error_message(resp, api_key)}'
            )
            continue
        if resp.status_code == 401:
            raise BrightDataAPIError(
                401, 'Bright Data rejected the API key (HTTP 401): check the key in the Bright Data connection'
            )
        if resp.status_code >= 400:
            raise BrightDataAPIError(
                resp.status_code, f'Bright Data {resp.status_code}: {_error_message(resp, api_key)}'
            )
        return resp

    raise last or BrightDataAPIError(0, 'Bright Data request failed')


def unwrap_envelope(text: str) -> Tuple[Optional[int], str]:
    """Return ``(status, body)`` for a response body.

    A ``format: json`` style envelope, ``{"status_code": ..., "body": ...}``, is
    unwrapped so the caller sees the page; anything else is the page itself.
    """
    stripped = text.lstrip()
    if stripped.startswith('{'):
        try:
            data = json.loads(stripped)
        except ValueError:
            return None, text
        if isinstance(data, dict) and 'status_code' in data and 'body' in data:
            inner = data['body']
            status = data['status_code'] if isinstance(data['status_code'], int) else None
            return status, inner if isinstance(inner, str) else json.dumps(inner)
    return None, text


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------


def clean_country(value: Any) -> str:
    """A two-letter country code in lower case, or '' when ``value`` is not one."""
    code = str(value or '').strip().lower()
    return code if _COUNTRY_RE.match(code) else ''


def clean_language(value: Any) -> str:
    """A language tag such as ``en`` or ``pt-br`` in lower case, or '' when ``value`` is not one."""
    tag = str(value or '').strip().lower()
    return tag if _LANGUAGE_RE.match(tag) else ''


def build_search_url(engine: str, query: str, *, num: int, country: str = '', language: str = '') -> str:
    """The search-results URL for ``engine``, asking Bright Data for parsed JSON (``brd_json=1``)."""
    spec = SEARCH_ENGINES[engine]
    params: List[Tuple[str, Any]] = [('q', query)]
    if language:
        params.append((spec['lang'], language))
    if country:
        params.append((spec['country'], country))
    params.append((spec['count'], num))
    params.append(('brd_json', 1))
    return f'{spec["base"]}?{urlencode(params)}'


def parse_search_body(text: str) -> Dict[str, Any]:
    """Parse a SERP response into a dict, unwrapping an envelope; raise when it is not JSON."""
    _, inner = unwrap_envelope(text)
    try:
        data = json.loads(inner)
    except ValueError as exc:
        raise BrightDataAPIError(
            200, 'Bright Data returned a page that is not parsed JSON: check that serpZone is a SERP API zone'
        ) from exc
    if not isinstance(data, dict):
        raise BrightDataAPIError(200, 'Bright Data returned an unexpected search payload')
    return data


def _is_web_url(url: str) -> bool:
    """Whether ``url`` is an http(s) URL with a host; one that does not parse is not."""
    try:
        parts = urlsplit(url)
        return parts.scheme in ('http', 'https') and bool(parts.hostname)
    except ValueError:
        return False


def map_results(data: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    """Map the parsed ``organic`` results to ``{position, title, url, description}``."""
    organic = data.get('organic')
    if not isinstance(organic, list):
        return []
    results: List[Dict[str, Any]] = []
    for index, item in enumerate(organic, start=1):
        if not isinstance(item, dict):
            continue
        link = item.get('link') or item.get('url')
        if not isinstance(link, str) or not _is_web_url(link):
            continue
        position = item.get('rank') or item.get('global_rank')
        results.append(
            {
                'position': position if isinstance(position, int) and not isinstance(position, bool) else index,
                'title': str(item.get('title') or ''),
                'url': link,
                'description': str(item.get('description') or item.get('snippet') or ''),
            }
        )
        if len(results) >= limit:
            break
    return results


# ---------------------------------------------------------------------------
# Fetch guardrails
# ---------------------------------------------------------------------------


def parse_domains(value: str) -> List[str]:
    """Split the comma-separated allow-list into bare lower-case domains."""
    domains = []
    for part in (value or '').split(','):
        domain = part.strip().lower().lstrip('*').lstrip('.')
        if domain:
            domains.append(domain)
    return domains


def check_target(url: str, allowed_domains: str) -> str:
    """Return the host of ``url``; raise ``BrightDataAPIError`` if it is not an
    http(s) URL or is outside the allow-list. An empty allow-list allows any host.
    """
    try:
        parts = urlsplit(url)
        host = (parts.hostname or '').lower()
    except ValueError as exc:
        raise BrightDataAPIError(0, 'url must be an absolute http or https URL') from exc
    if parts.scheme not in ('http', 'https') or not host:
        raise BrightDataAPIError(0, 'url must be an absolute http or https URL')
    domains = parse_domains(allowed_domains)
    if domains and not any(host == d or host.endswith('.' + d) for d in domains):
        raise BrightDataAPIError(0, f'{host} is not in allowedDomains')
    return host


def clip_content(text: str, max_bytes: int) -> Tuple[str, bool]:
    """Cut ``text`` to at most ``max_bytes`` UTF-8 bytes; return ``(text, truncated)``."""
    raw = text.encode('utf-8')
    if len(raw) <= max_bytes:
        return text, False
    return raw[:max_bytes].decode('utf-8', errors='ignore'), True
