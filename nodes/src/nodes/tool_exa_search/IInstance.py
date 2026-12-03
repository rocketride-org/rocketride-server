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
Exa Search tool node instance.

Exposes ``exa_search`` as a @tool_function for semantic web search via the Exa API.
"""

from __future__ import annotations

import time
from typing import Any, Dict

import httpx

from rocketlib import IInstanceBase, tool_function, debug

from ai.common.utils import normalize_tool_input
from ai.egress.client import proxy_refusal

from .IGlobal import IGlobal

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

#: The search endpoint under the connection's URL (the exa type has no clientBase).
EXA_SEARCH_PATH = '/search'

#: Each attempt's timeout, in seconds: the node's own, as before the proxy.
EXA_REQUEST_TIMEOUT = 30

VALID_SEARCH_TYPES = {'auto', 'neural', 'keyword'}


class IInstance(IInstanceBase):
    """Node instance exposing Exa semantic web search as an agent tool."""

    IGlobal: IGlobal

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['query'],
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'The search query. Can be a natural language question or keyword phrase.',
                },
                'num_results': {
                    'type': 'integer',
                    'description': 'Number of results to return (1-50). Defaults to the node config value.',
                },
                'type': {
                    'type': 'string',
                    'enum': sorted(VALID_SEARCH_TYPES),
                    'description': 'Search type: "auto" (default), "neural" (semantic), or "keyword" (traditional).',
                },
                'use_autoprompt': {
                    'type': 'boolean',
                    'description': 'Whether to let Exa optimize the query for better results.',
                },
                'include_domains': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'Only return results from these domains (e.g. ["arxiv.org", "github.com"]).',
                },
                'exclude_domains': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'Exclude results from these domains.',
                },
                'start_published_date': {
                    'type': 'string',
                    'description': 'Only return results published after this date (ISO 8601, e.g. "2024-01-01").',
                },
                'end_published_date': {
                    'type': 'string',
                    'description': 'Only return results published before this date (ISO 8601, e.g. "2025-12-31").',
                },
                'include_text': {
                    'type': 'boolean',
                    'description': 'Whether to include full text content in results. Defaults to node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'query': {'type': 'string'},
                'num_results': {'type': 'integer'},
                'results': {'type': 'array', 'items': {'type': 'object'}},
                'error': {'type': 'string'},
            },
        },
        description='Search the web using Exa semantic search. Provide a natural language query to find relevant web pages. Returns structured results with title, URL, text content, relevance score, and published date.',
    )
    def exa_search(self, args):
        """Search the web using Exa semantic search."""
        args = normalize_tool_input(args, tool_name='exa_search')

        query = (args.get('query') or '').strip()
        if not query:
            return {
                'success': False,
                'query': '',
                'num_results': 0,
                'results': [],
                'error': 'query is required and must be a non-empty string',
            }

        settings = self.settings  # this call's search defaults
        num_results = args.get('num_results', settings.numResults)
        # bool is a subclass of int in Python — reject it explicitly so that
        # {'num_results': true} doesn't silently become 1.
        if isinstance(num_results, bool) or not isinstance(num_results, int):
            num_results = settings.numResults
        search_type = args.get('type', settings.searchType)
        use_autoprompt = args.get('use_autoprompt', settings.useAutoprompt)
        include_text = args.get('include_text', settings.includeText)

        # Build the search request payload
        payload: Dict[str, Any] = {
            'query': query,
            'numResults': max(1, min(50, num_results)),
            'useAutoprompt': use_autoprompt,
            'type': search_type if search_type in VALID_SEARCH_TYPES else 'auto',
        }

        # Optional domain filters
        include_domains = args.get('include_domains')
        if include_domains and isinstance(include_domains, list):
            payload['includeDomains'] = include_domains

        exclude_domains = args.get('exclude_domains')
        if exclude_domains and isinstance(exclude_domains, list):
            payload['excludeDomains'] = exclude_domains

        # Optional date filters
        start_date = args.get('start_published_date')
        if start_date:
            payload['startPublishedDate'] = str(start_date)

        end_date = args.get('end_published_date')
        if end_date:
            payload['endPublishedDate'] = str(end_date)

        # If we want text content, request it inline via the contents field
        if include_text:
            payload['contents'] = {'text': True}

        # No key goes with the request: the proxy writes the connection's
        # into the x-api-key header
        headers = {'accept': 'application/json'}

        client = self.IGlobal.client
        if client is None:
            # Failures come back to the agent as data, never raised
            return {
                'success': False,
                'query': query,
                'num_results': 0,
                'results': [],
                'error': 'Exa search client is not initialized',
            }

        try:
            response = _request_with_retry(client=client, path=EXA_SEARCH_PATH, headers=headers, payload=payload)
        except RuntimeError as exc:
            return {'success': False, 'query': query, 'num_results': 0, 'results': [], 'error': str(exc)}

        # Parse and structure the results
        results = []
        for item in response.get('results', []):
            result_entry: Dict[str, Any] = {
                'title': item.get('title', ''),
                'url': item.get('url', ''),
                'score': item.get('score'),
                'published_date': item.get('publishedDate'),
                'author': item.get('author'),
            }
            text = item.get('text')
            if text:
                result_entry['text'] = text
            results.append(result_entry)

        return {
            'success': True,
            'query': query,
            'num_results': len(results),
            'results': results,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _request_with_retry(
    *,
    client: httpx.Client,
    path: str,
    headers: Dict[str, str],
    payload: Dict[str, Any],
    max_retries: int = 3,
    base_delay: float = 2.0,
) -> Dict[str, Any]:
    """
    Execute an HTTP POST to the Exa API with retry logic for transient errors.

    Args:
        client: The control's client on its connection at the egress proxy.
        path: The endpoint's path under the connection's URL.
        headers: The request's headers (no key: the proxy writes it).
        payload: The JSON body.
        max_retries: Retries after the first attempt.
        base_delay: The first retry's wait, doubled on each one after.

    Returns:
        The decoded JSON response.

    Raises:
        RuntimeError: The request failed, or every attempt did.
    """
    for attempt in range(max_retries + 1):
        try:
            resp = client.post(path, headers=headers, json=payload, timeout=EXA_REQUEST_TIMEOUT)

            if resp.status_code == 429:
                if attempt < max_retries:
                    delay = base_delay * (2**attempt)
                    debug(f'Exa rate limit hit (429), retrying in {delay}s (attempt {attempt + 1}/{max_retries})')
                    time.sleep(delay)
                    continue
                resp.raise_for_status()

            if 500 <= resp.status_code < 600:
                if attempt < max_retries:
                    delay = base_delay * (2**attempt)
                    debug(
                        f'Exa server error ({resp.status_code}), retrying in {delay}s (attempt {attempt + 1}/{max_retries})'
                    )
                    time.sleep(delay)
                    continue
                resp.raise_for_status()

            resp.raise_for_status()
            return resp.json()

        except httpx.TimeoutException:
            if attempt < max_retries:
                delay = base_delay * (2**attempt)
                debug(f'Exa request timeout, retrying in {delay}s (attempt {attempt + 1}/{max_retries})')
                time.sleep(delay)
                continue
            raise RuntimeError('Exa search: request timed out after all retries') from None

        # A body that is not JSON fails as it did with requests (whose
        # JSONDecodeError was a RequestException)
        except (httpx.HTTPError, ValueError) as exc:
            status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
            detail = f' (HTTP {status})' if status else ''
            # The egress proxy's own refusal names why (R344 L2)
            refused = proxy_refusal(exc.response) if isinstance(exc, httpx.HTTPStatusError) else None
            if refused:
                raise RuntimeError(f'Exa search request refused by the egress proxy: {refused}') from None
            # A refused status reads HTTPError, as it did with requests
            name = 'HTTPError' if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
            raise RuntimeError(f'Exa search request failed{detail}: {name}') from None

    raise RuntimeError('Exa search: max retries exceeded')
