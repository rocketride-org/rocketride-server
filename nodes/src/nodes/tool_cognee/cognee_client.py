# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
HTTP client helpers for the cognee node.

Thin wrappers over the cognee REST API (``/api/v1/*``) so ``IInstance`` stays a
plain adapter that's unit-testable without the engine. Every call goes through
the control's ``httpx.Client`` on the node's Cognee connection at the egress
proxy (``IGlobal.client``): its base URL is the connection's server at the
proxy, and the proxy writes the connection's key into each request, so no key
is ever in the node. Every call raises ``CogneeRequestError`` (a
``RuntimeError``) on failure, with a message that names no host, URL, key or
Cognee text; callers surface that to the agent.

Why REST, not the cognee SDK: the ``cognee`` package is a heavy, fully-async
library that pulls its own LLM/embedding client stack and embedded databases,
which conflicts with the engine's provider nodes — the same reason ``tool_mem0``
talks to Mem0 over REST rather than importing ``mem0ai``. Only ``httpx`` (the
engine's own) and the shared idempotent GET helper are used here.

Modern memory endpoints are ``remember``, ``recall``, and dataset status.
"""

from __future__ import annotations

import json
import ssl
from typing import Any, Dict, Optional

import httpx

from ai.common.egress_chat import CONNECTION_FIX
from ai.common.utils import get_with_retry
from ai.egress.client import REFUSAL_REASON_HEADER, proxy_refusal

_REMEMBER_PATH = '/api/v1/remember'
_RECALL_PATH = '/api/v1/recall'
_DATASETS_PATH = '/api/v1/datasets'
_STATUS_PATH = '/api/v1/datasets/status'

#: The node's title, which starts each first-use sentence.
NODE_TITLE = 'Cognee'

#: A key Cognee refused (its 401): the connection's key, never a field of the node's.
KEY_REFUSED = f'{NODE_TITLE}: Cognee refused the key: {CONNECTION_FIX}'

#: Every request's headers: no key (the proxy writes the connection's into X-Api-Key).
_HEADERS: Dict[str, str] = {'accept': 'application/json'}

#: The fix for a connection whose URL is plain http where the proxy sends no key without TLS.
_TLS_FIX = (
    'put TLS (https) in front of the Cognee server, or, on a RocketRide server of your own, '
    'use its private address with egress.allow_private on'
)

#: Plain http to a public address: the proxy sends a key across a public network over TLS only.
PLAIN_HTTP_PUBLIC = (
    f'{NODE_TITLE}: the egress proxy will not send the Cognee key over plain http to a public address: {_TLS_FIX}'
)

#: Plain http where the server allows no private address (the hosted one, or egress.allow_private off).
PLAIN_HTTP_REFUSED = f'{NODE_TITLE}: the egress proxy will not send the Cognee key over plain http here: {_TLS_FIX}'

#: The egress proxy's refusal code for a destination it will not connect to (``http_relay``'s ``destination_refused``).
_DESTINATION_REFUSED = 'destination_refused'

#: The starts of the proxy's two sentences for plain http (``http_relay._PublicBackend.connect_tcp`` and
#: ``_PublicTransport.handle_async_request``), each followed by the URL's scheme and host, which are never shown.
_PUBLIC_OVER_TLS_ONLY = 'The proxy sends a key to a public address over TLS only'
_OVER_TLS_ONLY = 'The proxy sends a key over TLS only'


class CogneeRequestError(RuntimeError):
    """A redacted Cognee HTTP or response error safe to surface to an agent."""


def remember(
    client: httpx.Client,
    *,
    text: str,
    dataset: str,
    run_in_background: bool,
    timeout: float,
) -> dict[str, Any]:
    """
    Ingest text and build its knowledge graph with one non-retried request.

    Args:
        client: The control's client on its connection at the egress proxy.
        text: The plain text to remember, sent as one UTF-8 markdown file.
        dataset: The dataset to remember it in.
        run_in_background: Queue processing and return at once when True.
        timeout: The request's timeout, in seconds.

    Returns:
        Cognee's run result (``status`` and, when given, the dataset and run ids).

    Raises:
        CogneeRequestError: The request failed, or its answer is not a run result.
    """
    files = [('data', ('memory.md', text.encode('utf-8'), 'text/markdown'))]
    form = {
        'datasetName': dataset,
        'run_in_background': json.dumps(bool(run_in_background)),
    }
    try:
        response = client.post(
            _REMEMBER_PATH,
            headers=_HEADERS,
            files=files,
            data=form,
            timeout=timeout,
            follow_redirects=False,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _as_request_error(exc, 'remember') from exc

    payload = _required_json(response, 'remember')
    if not isinstance(payload, dict) or not isinstance(payload.get('status'), str) or not payload['status']:
        raise CogneeRequestError('cognee: remember returned an invalid response')
    return payload


def recall(
    client: httpx.Client,
    *,
    query: str,
    dataset: str,
    search_type: str,
    top_k: int,
    include_references: bool,
    timeout: float,
) -> list[dict[str, Any]]:
    """
    Recall ranked memory results while requesting references in one POST attempt.

    ``include_references`` remains in the helper signature for adapter compatibility,
    but the wire contract always enables it so callers cannot disable provenance.

    Args:
        client: The control's client on its connection at the egress proxy.
        query: The natural-language question.
        dataset: The dataset to recall from.
        search_type: Cognee's retrieval strategy.
        top_k: The most results to retrieve.
        include_references: Ignored: references are always requested.
        timeout: The request's timeout, in seconds.

    Returns:
        The result objects.

    Raises:
        CogneeRequestError: The request failed, or its answer is not a list of objects.
    """
    payload = {
        'query': query,
        'datasets': [dataset],
        'searchType': search_type,
        'topK': top_k,
        'includeReferences': True,
    }
    try:
        response = client.post(
            _RECALL_PATH,
            headers=_HEADERS,
            json=payload,
            timeout=timeout,
            follow_redirects=False,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise _as_request_error(exc, 'recall') from exc

    results = _required_json(response, 'recall')
    if not isinstance(results, list) or not all(isinstance(result, dict) for result in results):
        raise CogneeRequestError('cognee: recall returned an invalid response')
    return results


def list_datasets(client: httpx.Client, *, timeout: float) -> list[dict[str, Any]]:
    """
    List datasets visible to the authenticated Cognee user.

    Args:
        client: The control's client on its connection at the egress proxy.
        timeout: Each attempt's timeout, in seconds.

    Returns:
        The dataset rows (a bare list, or the ``datasets`` of an envelope).

    Raises:
        CogneeRequestError: The request failed, or its answer is not a list of objects.
    """
    try:
        response = get_with_retry(_DATASETS_PATH, headers=_HEADERS, timeout=timeout, client=client)
    except httpx.HTTPError as exc:
        raise _as_request_error(exc, 'list datasets') from exc

    payload = _json_of(response)
    rows = payload.get('datasets') if isinstance(payload, dict) else payload
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise CogneeRequestError('cognee: list datasets returned an invalid response')
    return rows


def get_dataset_status(
    client: httpx.Client,
    *,
    dataset_id: str,
    timeout: float,
) -> str:
    """
    Return a stable pending/running/completed/failed dataset status.

    Args:
        client: The control's client on its connection at the egress proxy.
        dataset_id: The dataset's id (from :func:`list_datasets`).
        timeout: Each attempt's timeout, in seconds.

    Returns:
        ``pending``, ``running``, ``completed`` or ``failed``.

    Raises:
        CogneeRequestError: The request failed, or its answer names no known status.
    """
    try:
        response = get_with_retry(
            _STATUS_PATH,
            headers=_HEADERS,
            timeout=timeout,
            params={'dataset': dataset_id, 'pipeline': 'cognify_pipeline'},
            client=client,
        )
    except httpx.HTTPError as exc:
        raise _as_request_error(exc, 'dataset status') from exc

    payload = _json_of(response)
    remote_status = payload.get(dataset_id) if isinstance(payload, dict) else None
    if isinstance(remote_status, dict):
        remote_status = remote_status.get('cognify_pipeline')
    normalized = {
        'DATASET_PROCESSING_INITIATED': 'pending',
        'DATASET_PROCESSING_STARTED': 'running',
        'DATASET_PROCESSING_COMPLETED': 'completed',
        'DATASET_PROCESSING_ERRORED': 'failed',
    }.get(str(remote_status).upper())
    if normalized is None:
        raise CogneeRequestError('cognee: dataset status returned an invalid response')
    return normalized


def _json_of(resp: httpx.Response) -> Any:
    """Parse a JSON response body, tolerating an empty body."""
    if not resp.content:
        return {}
    try:
        return resp.json()
    except ValueError:
        return {}


def _required_json(resp: httpx.Response, op: str) -> Any:
    """Parse a required JSON body without exposing response content on failure."""
    if not resp.content:
        raise CogneeRequestError(f'cognee: {op} returned an invalid response')
    try:
        return resp.json()
    except ValueError:
        raise CogneeRequestError(f'cognee: {op} returned an invalid response') from None


def _as_request_error(exc: httpx.HTTPError, op: str) -> CogneeRequestError:
    """
    Name a failed Cognee request in one sentence an agent may see: never a host, URL, key or Cognee's text.

    A server out of reach and a refused key are a fixed classification naming
    the connection, where they are fixed. The egress proxy's own refusal (no
    connection chosen, a request its rules do not allow, the server out of its
    reach) is shown in the proxy's words, which name no value. Any other
    status keeps the node's message, naming the status only (402 its budget).

    Args:
        exc: The failure: an ``httpx.HTTPStatusError`` or a transport error.
        op: The operation, as the message names it.

    Returns:
        The error to raise.
    """
    # Step 1: a transport failure between the node and the proxy: the timeout first (a timeout is one too)
    if isinstance(exc, httpx.TimeoutException):
        return CogneeRequestError(f'{NODE_TITLE}: could not reach Cognee (timed out): {CONNECTION_FIX}')
    if not isinstance(exc, httpx.HTTPStatusError):
        reason = 'TLS refused' if _caused_by_tls(exc) else 'unreachable'
        return CogneeRequestError(f'{NODE_TITLE}: could not reach Cognee ({reason}): {CONNECTION_FIX}')

    # Step 2: the egress proxy's own refusal, not Cognee's: plain http it will
    # not carry the key over says why and what to do, any other in its own words
    refused = proxy_refusal(exc.response)
    if refused:
        plain_http = _plain_http_refusal(exc.response, refused)
        return CogneeRequestError(plain_http or f'Cognee request refused by the egress proxy: {refused}')

    # Step 3: Cognee's answer, by status. A 403 is a permission Cognee's user
    # lacks on a dataset, not a refused key, so it keeps the generic message
    status: Optional[int] = exc.response.status_code
    if status == 401:
        return CogneeRequestError(KEY_REFUSED)
    if status == 402:
        return CogneeRequestError(f'cognee: {op} request failed (HTTP 402): token budget exhausted')
    # A refused status reads HTTPError, as it did with requests
    return CogneeRequestError(f'cognee: {op} request failed (HTTP {status}): HTTPError')


def _plain_http_refusal(response: httpx.Response, reason: str) -> Optional[str]:
    """
    The node's sentence for the proxy's refusal to send the key over plain http, or None for any other refusal.

    The proxy refuses a connection URL in plain http with ``403
    destination_refused`` and one of two sentences: to a public address
    wherever it runs, and to any address where private addresses are not
    allowed (the hosted server, or ``egress.allow_private`` off). Both name
    the host, which this sentence does not; it says why and what to do.

    Args:
        response: The proxy's refusal.
        reason: Its sentence, as :func:`~ai.egress.client.proxy_refusal` read it.

    Returns:
        :data:`PLAIN_HTTP_PUBLIC`, :data:`PLAIN_HTTP_REFUSED`, or None.
    """
    # The code is in the body, or before the sentence in the header (an answer with no body)
    try:
        body = response.json()
    except ValueError:
        body = None
    code = body.get('error') if isinstance(body, dict) else None
    if code is None:
        code = str(response.headers.get(REFUSAL_REASON_HEADER) or '').partition(': ')[0]
    if code != _DESTINATION_REFUSED:
        return None
    if reason.startswith(_PUBLIC_OVER_TLS_ONLY):
        return PLAIN_HTTP_PUBLIC
    if reason.startswith(_OVER_TLS_ONLY):
        return PLAIN_HTTP_REFUSED
    return None


def _caused_by_tls(error: BaseException) -> bool:
    """
    Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Follows ``__cause__``, else ``__context__``, and stops at an error it has
    already seen, so a chain that loops back on itself ends.

    Args:
        error: The transport error.

    Returns:
        True when an ``ssl.SSLError`` caused it.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False
