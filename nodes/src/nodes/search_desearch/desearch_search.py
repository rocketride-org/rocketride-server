# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================


from ai.common.utils import validate_public_url

_WEB_SEARCH_URL = 'https://api.desearch.ai/web'

_HTTP_ERRORS = {
    401: 'authentication failed',
    402: 'insufficient balance',
    429: 'rate limit exceeded',
}


class DesearchSearch:
    """Fetch and normalize Desearch web search results."""

    def __init__(self, apikey: str, start: int):
        self._apikey = apikey
        self._start = start

    def search(self, query: str) -> list[dict[str, str]]:
        """Fetch one page of results in provider order."""
        import requests

        try:
            response = requests.get(
                _WEB_SEARCH_URL,
                params={'query': query, 'start': self._start},
                headers={'Authorization': self._apikey},
                timeout=30,
                allow_redirects=False,
            )
        except requests.Timeout:
            raise TimeoutError('Desearch request timed out') from None
        except requests.RequestException:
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
            try:
                url = validate_public_url(item['link'])
            except ValueError:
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
