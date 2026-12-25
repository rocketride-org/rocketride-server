# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


import socket

import httpx

from ai.common.utils import no_cookies, validate_public_url
from ai.common.utils.outbound import httpx_kwargs

_API_URL = 'https://api.desearch.ai'
_WEB_SEARCH_PATH = '/web'
_TIMEOUT_SEC = 30

_HTTP_ERRORS = {
    401: 'authentication failed',
    402: 'insufficient balance',
    403: 'authentication failed',
    429: 'rate limit exceeded',
}

#: The resolver errors that mean the engine cannot resolve names at all, as
#: opposed to a host that does not exist.
_RESOLVER_UNAVAILABLE = frozenset(getattr(socket, name) for name in ('EAI_AGAIN', 'EAI_FAIL') if hasattr(socket, name))


def _public_url(url: str) -> str | None:
    """Return the URL if it is public, None if not; fail when the resolver cannot answer."""
    try:
        return validate_public_url(url)
    except ValueError as exc:
        cause = exc.__cause__
        if isinstance(cause, socket.gaierror) and cause.errno in _RESOLVER_UNAVAILABLE:
            raise RuntimeError(
                "Desearch result URLs cannot be checked: the engine's DNS resolver is unavailable"
            ) from None
        return None


class DesearchSearch:
    """Fetch and normalize Desearch web search results."""

    def __init__(self, apikey: str):
        # The key goes in a header, so a client shared across requests keeps no cookies
        self._client = httpx.Client(
            **httpx_kwargs(),
            cookies=no_cookies(),
            base_url=_API_URL,
            headers={'Authorization': apikey},
            timeout=_TIMEOUT_SEC,
        )

    def close(self) -> None:
        """Close the HTTP client."""
        self._client.close()

    def search(self, query: str, start: int) -> list[dict[str, str]]:
        """Fetch one page of results in provider order, skipping the first ``start``."""
        try:
            response = self._client.get(_WEB_SEARCH_PATH, params={'query': query, 'start': start})
        except httpx.TimeoutException:
            raise TimeoutError('Desearch request timed out') from None
        except httpx.HTTPError:
            raise RuntimeError('Desearch request failed') from None

        if response.status_code != 200:
            detail = _HTTP_ERRORS.get(response.status_code, 'request failed')
            raise RuntimeError(f'Desearch {detail} (HTTP {response.status_code})')

        try:
            body = response.json()
        except ValueError:
            raise RuntimeError('Desearch returned invalid JSON') from None

        if not isinstance(body, dict) or not isinstance(body.get('data'), list):
            raise RuntimeError('Desearch returned an invalid results payload')

        results = []
        for item in body['data']:
            if not isinstance(item, dict) or not isinstance(item.get('link'), str):
                continue
            url = _public_url(item['link'])
            if url is None:
                continue
            title = item.get('title')
            snippet = item.get('snippet')
            results.append(
                {
                    'title': title if isinstance(title, str) else '',
                    'url': url,
                    'snippet': snippet if isinstance(snippet, str) else '',
                }
            )
        return results
