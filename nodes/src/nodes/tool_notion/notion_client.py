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

"""Notion API client: headers, retry, error normalization, and the
block-tree-to-plain-text flattening that page content needs.

The node holds no key. Every call goes through the control's httpx client on
its ``notion`` connection at the egress proxy (``IGlobal.client``, built by
``ai.egress.client.http_client``), whose base URL is Notion's API under the
connection (the type's clientBase is /v1, so a path here is ``/search``, not
``/v1/search``). The proxy writes the connection's integration secret into
each request's ``Authorization: Bearer`` header; the node still sends
``Notion-Version`` itself, since the version is the node's API contract and
not the connection's.

VERIFIED SURFACE: endpoints and shapes are read directly from
developers.notion.com, not paraphrased. Notably, the 2025-09-03 API version
split what older docs/tutorials call "databases" into two concepts --
``/v1/databases/{id}`` for the container (title, parent, and a `data_sources`
list) and ``/v1/data_sources/{data_source_id}/query`` for querying entries,
replacing the old `/v1/databases/{id}/query`. This client targets that current
shape (``Notion-Version: 2026-03-11``), not the older single-database one a lot
of existing Notion API content still shows.
"""

from __future__ import annotations

import ssl
import time
from typing import Any, Dict, List, Optional

import httpx

from ai.common.egress_chat import sanitize_provider_message
from ai.egress.client import proxy_refusal

NOTION_VERSION = '2026-03-11'
DEFAULT_TIMEOUT = 30

#: Where a converted node's key is fixed: its connection, never a field of its own.
CONNECTION_FIX = 'check the connection chosen for this node in Agent Connections'

#: A key Notion refused (HTTP 401). Notion's own words are never shown: a body can echo the key.
KEY_REFUSED = f'Notion: Notion refused the key: {CONNECTION_FIX}'


class NotionAPIError(ValueError):
    """Raised when the Notion API returns an error response (or retries are exhausted)."""

    def __init__(self, status_code: int, code: str, message: str, *, plain: bool = False):
        """
        Args:
            status_code: The HTTP status, or 0 when no answer came back.
            code: Notion's error code, or this client's own (``connection_error`` ...).
            message: Notion's message, or this node's own sentence when ``plain``.
            plain: The message is a whole sentence of this node's (a refused key,
                an unreachable service, the egress proxy's refusal), shown as it is
                rather than after ``Notion API <status> (<code>):``.
        """
        super().__init__(message if plain else f'Notion API {status_code} ({code}): {message}')
        self.status_code = status_code
        self.code = code


def _headers() -> Dict[str, str]:
    """
    The headers every call sends: no ``Authorization``, which the egress proxy writes from the connection.

    Returns:
        The API version and the content type.
    """
    return {
        'Notion-Version': NOTION_VERSION,
        'Content-Type': 'application/json',
    }


def request(
    method: str,
    path: str,
    *,
    client: httpx.Client,
    json_body: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    max_retries: int = 3,
    base_delay: float = 2.0,
) -> Dict[str, Any]:
    """Execute one Notion API call, retrying on connection errors, rate limits (429), and 5xx.

    Every failure mode raises ``NotionAPIError`` (never a raw ``httpx``
    exception), so callers only need to catch one type. A redirect is not
    followed (httpx's default; Notion's API does not redirect): it comes back
    as an error.

    Args:
        method: The HTTP method.
        path: The API path under the connection's URL, such as ``/search``.
        client: The control's httpx client on its connection at the egress proxy (``IGlobal.client``).
        json_body: The JSON body, if any.
        params: The query parameters, if any.
        max_retries: Retries after the first attempt (0 for a write of unknown outcome).
        base_delay: The first backoff, in seconds, doubled on each retry.

    Returns:
        The parsed JSON body, or ``{}`` for an empty one.

    Raises:
        NotionAPIError: Notion or the egress proxy refused the call, or Notion could not be reached.
    """
    headers = _headers()
    for attempt in range(max_retries + 1):
        try:
            resp = client.request(method, path, headers=headers, json=json_body, params=params, timeout=DEFAULT_TIMEOUT)
        except httpx.RequestError as exc:
            if attempt < max_retries:
                time.sleep(base_delay * (2**attempt))
                continue
            # The transport's own text names the proxy's address: it stays on the cause, not in the message
            raise NotionAPIError(0, 'connection_error', _unreachable(exc), plain=True) from exc
        except httpx.InvalidURL as exc:
            # Not a RequestError: httpx refuses the URL before sending (a control character in
            # an id, for example). Nothing was sent, so no retry; the sentence names no value
            raise NotionAPIError(
                0, 'invalid_url', 'Notion: the request was not sent: an argument is not valid in a URL', plain=True
            ) from exc

        if (resp.status_code == 429 or 500 <= resp.status_code < 600) and attempt < max_retries:
            delay = base_delay * (2**attempt)
            # Notion sends Retry-After (seconds) on 429s; honor it when longer
            # than our own backoff rather than hammering a rate limit early.
            retry_after = resp.headers.get('Retry-After')
            if retry_after:
                try:
                    delay = max(delay, float(retry_after))
                except ValueError:
                    pass
            time.sleep(delay)
            continue

        if resp.is_success:
            if not resp.content:
                return {}
            try:
                return resp.json()
            except ValueError as exc:
                raise NotionAPIError(
                    resp.status_code,
                    'invalid_json_response',
                    'Expected JSON in successful response',
                ) from exc

        _raise_for_error(resp)

    raise NotionAPIError(0, 'retry_exhausted', 'Notion API: max retries exceeded')


def _raise_for_error(resp: httpx.Response) -> None:
    """
    Raise the error an answer that is not a success names.

    The egress proxy's own refusal (no connection chosen, a call the
    connection does not allow, Notion unreachable from the proxy) is shown in
    the proxy's words, which name the connection's type and what was refused,
    never a value. A 401 is a key Notion refused: the connection's, so the
    sentence names the connection and never Notion's words. Any other status
    keeps Notion's code and message, which say what to share with the
    integration or which argument was wrong, through
    ``sanitize_provider_message`` (no URL, host or key; one line of at most
    300 characters); a body that is not Notion's JSON is sanitized the same.

    Args:
        resp: The answer.

    Raises:
        NotionAPIError: Always.
    """
    refused = proxy_refusal(resp)
    if refused:
        raise NotionAPIError(
            resp.status_code, 'proxy_refused', f'Notion request refused by the egress proxy: {refused}', plain=True
        )
    if resp.status_code == 401:
        raise NotionAPIError(401, 'unauthorized', KEY_REFUSED, plain=True)
    try:
        body = resp.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        code, message = body.get('code', 'unknown'), body.get('message', resp.text)
    else:
        code, message = 'unknown', resp.text
    # Notion's words (or its whole body) reach the agent sanitized: no URL, host or key, one line of at most
    # 300 characters
    code = sanitize_provider_message(str(code)) or 'unknown'
    # Notion names its objects by UUID ("Could not find page with ID: ..."), and its key is no UUID: kept
    message = sanitize_provider_message(str(message or ''), keep_uuids=True) or resp.reason_phrase or 'unknown error'
    raise NotionAPIError(resp.status_code, code, message)


def _unreachable(exc: httpx.RequestError) -> str:
    """
    Name a call that got no answer, in one sentence with a fixed classification.

    Args:
        exc: The last attempt's transport failure.

    Returns:
        ``Notion: could not reach Notion (<timed out | TLS refused | unreachable>): ...``,
        never a host, a URL or the transport's own text.
    """
    if isinstance(exc, httpx.TimeoutException):
        reason = 'timed out'
    elif _caused_by_tls(exc):
        reason = 'TLS refused'
    else:
        reason = 'unreachable'
    return f'Notion: could not reach Notion ({reason}): {CONNECTION_FIX}'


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


# ---------------------------------------------------------------------------
# Database / data source resolution
# ---------------------------------------------------------------------------


def resolve_data_source_id(database_id: str, *, client: httpx.Client, data_source_id: Optional[str] = None) -> str:
    """Return a data_source_id to query.

    A database commonly has exactly one data source (multi-source databases
    are the newer, less common case), so callers can pass just a
    ``database_id`` in the common case; an explicit ``data_source_id``, when
    given, always wins and skips the lookup. Raises when the database has no
    data source, or more than one and the caller didn't disambiguate.

    Args:
        database_id: The database (container) to resolve.
        client: The control's httpx client on its connection at the egress proxy.
        data_source_id: An explicit data source, which wins without a request.

    Returns:
        The data source's id.

    Raises:
        NotionAPIError: The lookup failed, or the database has no single data source.
    """
    if data_source_id:
        return data_source_id
    db = request('GET', f'/databases/{database_id}', client=client)
    sources = db.get('data_sources') or []
    if not sources:
        raise NotionAPIError(0, 'no_data_source', f'database {database_id} has no data sources')
    if len(sources) > 1:
        names = ', '.join(f'{s.get("name")} ({s.get("id")})' for s in sources)
        raise NotionAPIError(
            0,
            'ambiguous_data_source',
            f'database {database_id} has {len(sources)} data sources ({names}); pass data_source_id to disambiguate',
        )
    return sources[0]['id']


def get_title_property_name(data_source_id: str, *, client: httpx.Client) -> str:
    """Return the name of a data source's title property (there is exactly one).

    Property keys are per-database (e.g. a "Task" column instead of "Name"),
    so a page created as a database row must use whichever key the schema
    actually defines, not a guessed default.

    Args:
        data_source_id: The data source whose schema is read.
        client: The control's httpx client on its connection at the egress proxy.

    Returns:
        The title property's name.

    Raises:
        NotionAPIError: The lookup failed, or the schema has no title property.
    """
    ds = request('GET', f'/data_sources/{data_source_id}', client=client)
    for name, prop in (ds.get('properties') or {}).items():
        if isinstance(prop, dict) and prop.get('type') == 'title':
            return name
    raise NotionAPIError(0, 'no_title_property', f'data source {data_source_id} has no title property')


# ---------------------------------------------------------------------------
# Block tree -> plain text (page content)
# ---------------------------------------------------------------------------

# Block types whose text lives at block[type]['rich_text']. Types with no text
# (divider, image, table, etc.) are silently skipped rather than guessed at.
_TEXT_BLOCK_TYPES = frozenset(
    {
        'paragraph',
        'heading_1',
        'heading_2',
        'heading_3',
        'bulleted_list_item',
        'numbered_list_item',
        'to_do',
        'toggle',
        'quote',
        'callout',
        'code',
    }
)


def _block_plain_text(block: Dict[str, Any]) -> str:
    """The plain text of one block, or '' for a type with no rich_text."""
    block_type = block.get('type')
    if block_type not in _TEXT_BLOCK_TYPES:
        return ''
    payload = block.get(block_type) or {}
    rich_text = payload.get('rich_text') or []
    return ''.join(item.get('plain_text', '') for item in rich_text if isinstance(item, dict))


def get_page_content(block_id: str, *, client: httpx.Client, max_depth: int = 4, _depth: int = 0) -> str:
    """Fetch and flatten a page's (or block's) children into plain text.

    Notion page content is a block tree, not plain text -- this walks it and
    joins each block's text onto its own line, indenting nested children (e.g.
    a toggle's contents, a nested bullet) up to ``max_depth`` levels. Blocks
    with no text (dividers, images, tables, ...) contribute nothing.

    Args:
        block_id: The page or block whose children are read.
        client: The control's httpx client on its connection at the egress proxy.
        max_depth: How many levels of nested children are read.
        _depth: The current level (the recursion's own).

    Returns:
        The page's text, one block per line.

    Raises:
        NotionAPIError: A read failed.
    """
    lines: List[str] = []
    cursor: Optional[str] = None
    while True:
        params: Dict[str, Any] = {'page_size': 100}
        if cursor:
            params['start_cursor'] = cursor
        body = request('GET', f'/blocks/{block_id}/children', client=client, params=params)

        for block in body.get('results', []):
            text = _block_plain_text(block)
            if text:
                lines.append(('  ' * _depth) + text)
            if block.get('has_children') and _depth < max_depth:
                child_id = block.get('id')
                if child_id:
                    nested = get_page_content(child_id, client=client, max_depth=max_depth, _depth=_depth + 1)
                    if nested:
                        lines.append(nested)

        cursor = body.get('next_cursor')
        if not body.get('has_more') or not cursor:
            break

    return '\n'.join(lines)


# ---------------------------------------------------------------------------
# Rich-text property helpers (writes)
# ---------------------------------------------------------------------------


def title_property(text: str) -> Dict[str, Any]:
    return {'title': [{'type': 'text', 'text': {'content': text}}]}


# Notion's documented request limits (developers.notion.com/reference/request-limits):
# a rich_text `text.content` string tops out at 2000 characters, and a single
# PATCH /blocks/{id}/children call accepts at most 100 block children.
MAX_RICH_TEXT_LENGTH = 2000
MAX_BLOCKS_PER_APPEND = 100


def paragraph_blocks(text: str) -> List[Dict[str, Any]]:
    """One paragraph block per non-empty line of ``text``.

    Raises ``NotionAPIError`` if any line exceeds Notion's per-rich-text
    character limit -- callers should shorten the line rather than have it
    silently truncated or rejected by the API with a less specific error.
    """
    blocks = []
    for line in text.split('\n'):
        if not line.strip():
            continue
        if len(line) > MAX_RICH_TEXT_LENGTH:
            raise NotionAPIError(
                0,
                'line_too_long',
                f'a line is {len(line)} characters, over Notion’s {MAX_RICH_TEXT_LENGTH}-character rich-text limit',
            )
        blocks.append(
            {
                'object': 'block',
                'type': 'paragraph',
                'paragraph': {'rich_text': [{'type': 'text', 'text': {'content': line}}]},
            }
        )
    return blocks


def append_block_children(block_id: str, blocks: List[Dict[str, Any]], *, client: httpx.Client) -> int:
    """Append ``blocks`` to a page/block's children, batching into Notion's
    100-blocks-per-request limit. Returns the number of blocks appended.

    Each batch is sent with ``max_retries=0``: appending is a non-idempotent
    mutation, so a connection error or 5xx of unknown outcome must not be
    blindly retried and risk appending the same blocks twice.

    Args:
        block_id: The page or block appended to.
        blocks: The blocks, in order.
        client: The control's httpx client on its connection at the egress proxy.

    Returns:
        The number of blocks appended.

    Raises:
        NotionAPIError: A batch failed (the batches before it were appended).
    """
    appended = 0
    for start in range(0, len(blocks), MAX_BLOCKS_PER_APPEND):
        batch = blocks[start : start + MAX_BLOCKS_PER_APPEND]
        request('PATCH', f'/blocks/{block_id}/children', client=client, json_body={'children': batch}, max_retries=0)
        appended += len(batch)
    return appended
