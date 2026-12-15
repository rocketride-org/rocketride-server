# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The catalog command's search mode: the functions and pipes a caller may find (MCP plan 4.2).

With a search pipeline configured (``RR_MCP_SEARCH_PIPE``, run as RocketRide
with ``RR_MCP_SEARCH_KEY``), one index holds every function and every served
pipe README, one row per audience. The caller's audiences come from the
session (``search_audiences``), the pipeline ranks keyword and meaning matches
within them, and each pipe hit is re-checked with the resolver a run uses
(``reachable_pipe_entry``), so a pipe outside a scoped key, or one that
stopped serving after it was indexed, never reaches the results or the count.

Without one (self-hosted engines), the caller's own pipes are matched by
keyword with ``catalog_filter``, one word of the query at a time, and ranked
by how many of its words they hold; functions are searched by the MCP server
with the same words (:func:`keyword_words`).

Index rows, written by the engine's index trigger (piece 4d):

- a function: id ``function:<name>``, audience :data:`FUNCTIONS_AUDIENCE`;
- a pipe: id ``pipe:<developerId.pipeId>|<audience>``, one row for each
  audience that serves it (``=user/<uid>``, ``=team/<tid>``, ``=org/<oid>``
  or ``@public``).
"""

import os
import re
from typing import Any, Dict, List, Sequence

#: The audience of every function row: functions are visible to everyone.
FUNCTIONS_AUDIENCE = '@functions'

#: The most hits one search returns.
MAX_COUNT = 20

#: Index rows fetched per hit asked for: a pipe has a row for each audience
#: that serves it, and rows that fail the re-check are skipped.
_ROWS_PER_HIT = 5

_STOP_WORDS = frozenset(
    'a an and are as at be by can do for from how i in is it me my of on or so the this to what with you your'.split()
)


def keyword_words(text: str) -> List[str]:
    """The words a keyword search matches on: lower case, stop words dropped, plain endings cut."""
    return [_stem(word) for word in re.findall(r'[a-z0-9]+', text.lower()) if word not in _STOP_WORDS]


def _stem(word: str) -> str:
    for suffix in ('ing', 'ed', 's'):
        if len(word) > len(suffix) + 2 and word.endswith(suffix) and not word.endswith('ss'):
            return word[: -len(suffix)]
    return word


def function_row_id(name: str) -> str:
    """The index id of a function's row."""
    return f'function:{name}'


def pipe_row_id(address: str, audience: str) -> str:
    """The index id of a pipe's row for one audience."""
    return f'pipe:{address}|{audience}'


async def search_catalog(account: Any, account_info: Any, query: str, count: int, engine_uri: str) -> Dict[str, Any]:
    """
    The hits for ``query`` the caller may see, best first, at most ``count``.

    Args:
        account: The account singleton.
        account_info: The caller (from the session).
        query: The search text.
        count: The most hits to return.
        engine_uri: This engine's own address, where the search pipeline runs.

    Returns:
        ``{'match': 'hybrid' | 'keyword', 'results': [...]}``. A function hit is
        ``{'kind': 'function', 'name', 'score'}``; a pipe hit is its Catalog
        entry (``kind: 'pipe'``, ``pipe``, ...) plus ``score``: the index's
        rank score, or by keyword the number of the query's words it holds.

    Raises:
        PermissionError: Unauthenticated.
        Exception: The index or the store could not be read.
    """
    from ai.account.pipe_deploy import search_audiences

    pipe = os.environ.get('RR_MCP_SEARCH_PIPE', '').strip()
    if not pipe:
        return {'match': 'keyword', 'results': await _keyword_hits(account, account_info, query, count)}
    audiences = search_audiences(account_info) + [FUNCTIONS_AUDIENCE]
    rows = await query_index(engine_uri, pipe, audiences, query, count * _ROWS_PER_HIT)
    return {'match': 'hybrid', 'results': await _visible(account, account_info, rows, count)}


async def query_index(
    engine_uri: str, pipe: str, audiences: Sequence[str], query: str, limit: int
) -> List[Dict[str, Any]]:
    """
    The index rows matching ``query`` within ``audiences``, best first.

    THE one place the audience filter is set, and it is always set: the search
    pipeline covers every audience when a question has no ``parents``, so no
    audiences means no search at all.

    Args:
        engine_uri: The engine the search pipeline runs on.
        pipe: The search pipeline's address.
        audiences: The audiences the rows may belong to.
        query: The search text.
        limit: The most rows to return.

    Returns:
        The pipeline's documents (``page_content``, ``score``, ``metadata``).
    """
    if not audiences:
        return []
    from rocketride import RocketRideClient
    from rocketride.schema import DocFilter, Question

    question = Question()
    question.addQuestion(query)
    question.filter = DocFilter(parents=list(audiences), limit=limit)
    client = RocketRideClient(uri=engine_uri, auth=os.environ.get('RR_MCP_SEARCH_KEY', '').strip(), env={})
    await client.connect()
    try:
        answer = await client.chat(token=pipe, question=question)
    finally:
        await client.disconnect()
    return [doc for doc in (answer or {}).get('documents') or [] if isinstance(doc, dict)]


async def _visible(account: Any, account_info: Any, rows: List[Dict[str, Any]], count: int) -> List[Dict[str, Any]]:
    """
    The rows' hits the caller may see, in rank order, each function or pipe once, at most ``count``.

    A function row counts as it is. A pipe row counts only when the resolver
    serves the pipe to the caller now, through the publication at the row's
    own audience. A row whose id does not match its audience is dropped.
    """
    from ai.account.pipe_deploy import reachable_pipe_entry

    hits: List[Dict[str, Any]] = []
    seen = set()
    for row in rows:
        if len(hits) >= count:
            break
        meta = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
        kind, _, name = str(meta.get('objectId') or '').partition(':')
        parent = str(meta.get('parent') or '')
        score = row.get('score')
        if kind == 'function' and parent == FUNCTIONS_AUDIENCE and name and (kind, name) not in seen:
            seen.add((kind, name))
            hits.append({'kind': 'function', 'name': name, 'score': score})
            continue
        address, _, audience = name.partition('|')
        if (
            kind != 'pipe'
            or not address
            or audience != parent
            or parent == FUNCTIONS_AUDIENCE
            or (kind, address) in seen
        ):
            continue
        entry = await reachable_pipe_entry(account, account_info, address, audience=parent)
        if entry is not None:
            seen.add((kind, address))
            hits.append({**entry, 'score': score})
    return hits


async def _keyword_hits(account: Any, account_info: Any, query: str, count: int) -> List[Dict[str, Any]]:
    """
    The caller's own pipes holding words of ``query``, most words first, re-checked, at most ``count``.

    A pipe holds a word when its id, name, description or tagline contains
    it (``catalog_filter``). Its ``score`` is how many of the query's words
    it holds, the same measure the MCP server ranks functions by.
    """
    from ai.account.pipe_deploy import own_pipe_publications, reachable_pipe_entry

    own = await own_pipe_publications(account, account_info)
    holding = [
        {picked['pipe'] for picked in account.catalog_filter(own, {'search': word})}
        for word in dict.fromkeys(keyword_words(query))
    ]
    scored = [(sum(entry['pipe'] in pipes for pipes in holding), entry['pipe']) for entry in own]
    hits: List[Dict[str, Any]] = []
    for score, pipe in sorted((s for s in scored if s[0]), key=lambda s: -s[0]):
        if len(hits) >= count:
            break
        entry = await reachable_pipe_entry(account, account_info, pipe)
        if entry is not None:
            hits.append({**entry, 'score': score})
    return hits
