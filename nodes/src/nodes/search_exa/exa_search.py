# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

from __future__ import annotations

import ipaddress
import json
import os
import socket
from typing import Any, Dict, List, Mapping
from urllib.parse import urlparse

import httpx

from ai.common.chat import ChatBase
from ai.common.schema import Answer, Question
from ai.egress.client import Credential, http_client, proxy_refusal


#: The search endpoint under the connection's URL (the exa type has no clientBase).
_EXA_SEARCH_PATH = '/search'

#: Each search request's timeout, in seconds: the node's own, as before the proxy.
_HTTP_TIMEOUT_SEC = 30

_URL_FIELDS = {'url', 'image', 'favicon'}

#: The resolver errors that mean the engine cannot resolve names at all (no
#: answer for now, or no DNS server), as opposed to a host that does not exist.
_RESOLVER_UNAVAILABLE = frozenset(getattr(socket, name) for name in ('EAI_AGAIN', 'EAI_FAIL') if hasattr(socket, name))


class ResolverUnavailableError(RuntimeError):
    """The engine's DNS resolver cannot answer, so the result URLs cannot be checked: the search fails."""


def _get_question_texts(question: Question) -> List[str]:
    """Extract normalized text queries from a RocketRide question payload."""
    texts: List[str] = []
    if hasattr(question, 'questions'):
        qs = getattr(question, 'questions') or []
        for item in qs:
            text = getattr(item, 'text', None) or str(item)
            text = str(text).strip()
            if text:
                texts.append(text)
    if not texts and hasattr(question, 'text'):
        text = str(getattr(question, 'text', None) or '').strip()
        if text:
            texts.append(text)
    return texts


class ExaSearch(ChatBase):
    """Search backend that sends a single user query to Exa and returns raw JSON.

    It holds no key: its client is aimed at the node's connection at the
    egress proxy, which writes the connection's key into each request.
    """

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], credential: Credential):
        """
        Initialize the ExaSearch node.

        Args:
            provider: The provider name.
            config: The control's resolved config. The search knobs (type,
                numResults, includeHighlights, highlightChars) are each call's:
                ``chat`` takes them.
            bag: The endpoint bag (read-only; the backend lives on the IGlobal).
            credential: The node's connection at the proxy (``self.server.credential()``).
        """
        super().__init__(provider, config, bag)

        # The client's base URL is Exa's API at the proxy, and its hook adds
        # the label and the engine's token to each request
        self._client = http_client(credential)

    def close(self) -> None:
        """Close the HTTP client."""
        self._client.close()

    def getTokens(self, value: str) -> int:
        """Estimate token usage for the given text using a word-based heuristic."""
        return max(1, int(len(str(value).split()) / 0.75))

    def chat(self, question: Question, settings: Any) -> Answer:
        """Execute one Exa search request and return the raw result payload as an answer.

        Args:
            question: The call's question; exactly one question text.
            settings: The call's settings (type, numResults, includeHighlights, highlightChars).

        Returns:
            The raw Exa result as a JSON answer.
        """
        queries = _get_question_texts(question)
        if not queries:
            raise ValueError('search_exa requires a non-empty question')
        if len(queries) > 1:
            raise ValueError('search_exa expects exactly one question')
        query = queries[0]

        payload: Dict[str, Any] = {
            'query': query,
            'type': settings.type,
            'numResults': int(settings.numResults),
        }
        if settings.includeHighlights:
            payload['contents'] = {
                'highlights': {
                    'maxCharacters': int(settings.highlightChars),
                }
            }

        # No key goes with the request: the proxy writes the connection's
        # into the x-api-key header
        try:
            response = self._client.post(_EXA_SEARCH_PATH, json=payload, timeout=_HTTP_TIMEOUT_SEC)
        except httpx.TimeoutException as e:
            raise TimeoutError('Exa request timed out') from e
        except (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ProxyError) as e:
            # A connection refused, reset or dropped mid-response: requests'
            # ConnectionError ("connection aborted") covered all of these
            raise ConnectionError('Unable to connect to Exa') from e
        except httpx.HTTPError as e:
            raise RuntimeError(f'Exa request failed: {e}') from e

        # Any status but a 2xx fails the search: httpx follows no redirect, so
        # a 3xx's body is never taken for a result
        if not 200 <= response.status_code < 300:
            raise self._map_error(response)

        body = response.json()
        body = self._sanitize_result_urls(body)
        answer = Answer(expectJson=question.expectJson)
        answer.setAnswer(json.dumps(body, indent=2))
        return answer

    def _sanitize_result_urls(self, value: Any) -> Any:  # noqa: ANN401
        if os.environ.get('RR_MOCK'):
            return value

        if isinstance(value, list):
            sanitized_items = []
            for item in value:
                sanitized_item = self._sanitize_result_urls(item)
                if sanitized_item is not None:
                    sanitized_items.append(sanitized_item)
            return sanitized_items

        if isinstance(value, dict):
            sanitized: Dict[str, Any] = {}
            for key, item in value.items():
                if key in _URL_FIELDS and isinstance(item, str):
                    try:
                        sanitized[key] = self._validate_public_url(item)
                    except ValueError:
                        if key == 'url':
                            return None
                        continue
                else:
                    sanitized[key] = self._sanitize_result_urls(item)
            return sanitized

        return value

    def _validate_public_url(self, raw_url: str) -> str:
        """
        Return the URL when it is http(s) and every address of its host is public.

        Raises:
            ValueError: The URL is invalid, its host does not resolve, or an address is not public.
            ResolverUnavailableError: The resolver itself cannot answer (no DNS
                server, or no answer for now): no result is dropped for that.
        """
        parsed = urlparse(raw_url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname:
            raise ValueError(f'Exa returned an invalid URL: {raw_url}')

        try:
            addrinfo = socket.getaddrinfo(parsed.hostname, None, type=socket.SOCK_STREAM)
        except socket.gaierror as e:
            if e.errno in _RESOLVER_UNAVAILABLE:
                raise ResolverUnavailableError(
                    f"cannot check the result URLs: the engine's DNS resolver is unavailable ({e})"
                ) from e
            raise ValueError(f'Exa returned an unresolved URL host: {parsed.hostname}') from e

        for _, _, _, _, sockaddr in addrinfo:
            ip = ipaddress.ip_address(sockaddr[0])
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_reserved
                or ip.is_multicast
                or ip.is_unspecified
            ):
                raise ValueError(f'Exa returned a blocked URL host: {parsed.hostname}')

        return raw_url

    def _map_error(self, response: httpx.Response) -> Exception:
        """The failure a response that is not a 2xx raises: the egress proxy's refusal with its reason, 401 and 429 by name, any other with its status."""
        # The proxy's own refusal (its 401 included: a bad engine token, never Exa's
        # verdict on the key) names why, in the proxy's words (R344 L2)
        refused = proxy_refusal(response)
        if refused:
            return RuntimeError(f'Exa request refused by the egress proxy: {refused}')
        try:
            payload = response.json()
        except ValueError:
            payload = None

        if isinstance(payload, dict):
            message = payload.get('error') or payload.get('message') or response.text
        else:
            message = response.text
        if response.status_code == 401:
            return PermissionError(f'Exa authentication failed: {message}')
        if response.status_code == 429:
            return RuntimeError(f'Exa rate limit exceeded: {message}')
        return RuntimeError(f'Exa request failed ({response.status_code}): {message}')
