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
The MCP search index, kept in step with what is served (MCP plan 4.2).

One index holds every function and every served pipe README, in the row
format of ``catalog_search``. The engine writes it through the index
pipeline (``RR_MCP_INDEX_PIPE``), run as RocketRide (``RR_MCP_SEARCH_KEY``)
on its own address:

- **Pipes.** Every deploy, publish, review and build change reaches
  ``deploy_events.broadcast_deploy_changed``, which calls
  :func:`schedule_pipe_update`. The update runs as its own task and
  recomputes the pipe's rows from the publications that serve it now, as
  ``served_requirements`` does for requirements: one row per serving
  audience, holding the README of the version live there. An audience that
  stopped serving it, or whose version has no real README, leaves the index.
  Nodes and apps share the trigger and are skipped. A failed update is tried
  again after a growing wait; one that keeps failing is logged, and never
  fails the change that triggered it.
- **Functions.** At start, and whenever the index pipeline itself changes,
  the function rows are replaced when the function table's rows differ from
  the ones last written. Their digest is kept in the index as the id of a
  row under :data:`INDEX_AUDIENCE`, which no search covers.
- **Re-index.** :func:`reindex` writes the function rows and updates every
  pipe that serves or has rows: the first backfill, and the repair after
  updates that kept failing.

An engine with no index pipeline (self-hosted) does none of this.
"""

import asyncio
import hashlib
import json
import os
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from rocketlib import error, warning

from .catalog_search import FUNCTIONS_AUDIENCE, function_row_id, pipe_row_id

#: The audience of the function table's digest row: never one a caller searches.
INDEX_AUDIENCE = '@index'

#: How a digest row's id starts; the rest is the digest of the function rows it records.
DIGEST_PREFIX = 'functions-digest:'

#: Tries per update, and the wait before the second (doubled before each later one), in seconds.
ATTEMPTS = 6
BACKOFF = 1.0

#: How long after start the function rows are first brought up to date, in seconds.
START_DELAY = 2.0


#: Deploy actions that change nothing served: no update. A schedule, a source's configuration
#: and a run are a pipeline's and move no publication.
_NOT_SERVING = frozenset({'run', 'schedule', 'schedule_pause', 'schedule_resume', 'source_config'})

#: Rows read per page when listing the index.
_PAGE = 1000

#: The longest one request to the index pipeline may take, in ms (its cold start included).
_REQUEST_TIMEOUT_MS = 120000

#: The web server this engine listens on, for its own address (set by :func:`start`).
_web: Any = None

_locks: Dict[str, asyncio.Lock] = {}
#: The audiences named by the changes of each key whose update is queued and has not started
_queued: Dict[str, Set[str]] = {}
_tasks: Set['asyncio.Task[Any]'] = set()


class Row(NamedTuple):
    """One index row: its id, the audience it is filed under, and its text."""

    id: str
    audience: str
    text: str


def index_pipe() -> str:
    """The index pipeline's address, a bare registry name (``developerId.pipeId``), or '' on an engine with no index."""
    return os.environ.get('RR_MCP_INDEX_PIPE', '').strip()


# ==== The index pipeline ==========================================================


class _Index:
    """The index pipeline's rows, read and written as RocketRide over one connection."""

    def __init__(self, client: Any, address: str) -> None:
        self._client = client
        self._address = address
        self._store = ''

    async def put(self, rows: Iterable[Row]) -> None:
        """Add or replace each row (the pipeline embeds its text)."""
        for row in rows:
            result = await self._client.send(
                self._address, row.text, objinfo={'name': row.audience, 'objectId': row.id}
            )
            # A node that fails the row (the vector store refusing it) answers with an error, never a raise
            failure = result.get('error') if isinstance(result, dict) else None
            if failure:
                raise RuntimeError(f'row {row.id}: {failure.get("message") if isinstance(failure, dict) else failure}')

    async def delete(self, ids: Iterable[str]) -> None:
        """Delete the rows with these ids; an id with no row is not an error."""
        ids = sorted(set(ids))
        if ids:
            await self._tool('delete', {'object_ids': ids})

    async def ids(self, parent: Optional[str] = None) -> List[Tuple[str, str]]:
        """``(id, audience)`` of every row under ``parent``, or of every row."""
        found: List[Tuple[str, str]] = []
        while True:
            page = await self._tool(
                'list_documents', {'offset': len(found), 'limit': _PAGE, **({'parent': parent} if parent else {})}
            )
            docs = page.get('documents') or []
            found += [(str(doc.get('object_id') or ''), str(doc.get('parent') or '')) for doc in docs]
            if not docs or not page.get('has_more'):
                return found

    async def _store_node(self) -> str:
        """The id of the pipeline's one store node, read from its interfaces: the node its row tools run on."""
        if not self._store:
            found = await self._client.interfaces(self._address)
            stores = [
                entry.get('nodeId')
                for by_class in ((found or {}).get('interfaces') or {}).values()
                for entry in (by_class or {}).get('store') or []
            ]
            if len(stores) != 1 or not stores[0]:
                raise RuntimeError(f'the index pipeline {self._address} has {len(stores)} store nodes, not one')
            self._store = stores[0]
        return self._store

    async def _tool(self, tool: str, args: Dict[str, Any]) -> Dict[str, Any]:
        node = await self._store_node()
        result = await self._client.tool(tool=tool, address=self._address, node_id=node, input=args)
        if not isinstance(result, dict) or result.get('success') is False:
            raise RuntimeError(f'{tool}: {result.get("error") if isinstance(result, dict) else result!r}')
        return result


@asynccontextmanager
async def _connected() -> AsyncIterator[_Index]:
    """The index pipeline on this engine's own address, as RocketRide, for one piece of work."""
    from rocketride import RocketRideClient

    port = _web.get_port() if _web is not None else 0
    if not port:
        raise RuntimeError('the engine is not listening yet')
    # A bound on each request, so an answer that never comes fails the try instead of holding the lock
    client = RocketRideClient(
        uri=f'http://localhost:{port}',
        auth=os.environ.get('RR_MCP_SEARCH_KEY', '').strip(),
        env={},
        request_timeout=_REQUEST_TIMEOUT_MS,
    )
    await client.connect()
    try:
        yield _Index(client, index_pipe())
    finally:
        await client.disconnect()


# ==== Rows ========================================================================


async def pipe_rows(org_id: str, address: str) -> Tuple[Optional[Dict[str, Row]], Set[str]]:
    """
    The rows a pipe should have now, and every audience it has a live publication at.

    A publication serves by the pipe gate (``pipe_serving_block_of``), as a
    run resolves it. Its row holds the README of the version live there, read
    from the version's stored content; a version without a real README
    (``readme_refusal``) has no row.

    Args:
        org_id: The publisher's org.
        address: The registry name ``developerId.pipeId``.

    Returns:
        ``({id: Row}, audiences)``, or ``(None, set())`` for a node or an app.

    Raises:
        Exception: The registry or a README could not be read.
    """
    from ai.account import account
    from ai.account.audience import PUBLIC_AUDIENCE, audience_of_fields
    from ai.account.pipe_bundle import readme_refusal, stored_readme
    from ai.account.pipe_deploy import pipe_serving_block_of

    # Step 1: a pipe (a name with no row yet is read as one), and the version serving each audience
    kind = (await account.deployments_kinds(org_id, [address])).get(address)
    if kind not in (None, 'pipe'):
        return None, set()
    audiences: Set[str] = set()
    serving: Dict[str, int] = {}
    for row in await account.publish_of_app(org_id, 'pipe', address):
        audience = audience_of_fields(row.get('audience') or {})
        version = row.get('version')
        audiences.add(audience)
        blocked = pipe_serving_block_of(
            row.get('state') or '', row.get('artifactState') or '', public=audience == PUBLIC_AUDIENCE
        )
        if isinstance(version, int) and not blocked:
            serving[audience] = version

    # Step 2: each serving version's README, read once per version
    entries = {}
    if serving:
        entries = {entry.get('version'): entry for entry in await account.deployments_versions(org_id, address)}
    readmes: Dict[int, Optional[str]] = {}
    for version in set(serving.values()):
        path, data = await stored_readme(org_id, entries[version]) if version in entries else ('', None)
        real = data is not None and readme_refusal(path, data) is None
        readmes[version] = data.decode('utf-8', errors='replace').replace('\r\n', '\n').strip() if real else None
    rows = {}
    for audience, version in serving.items():
        if readmes[version] is not None:
            row_id = pipe_row_id(address, audience)
            rows[row_id] = Row(row_id, audience, readmes[version])
    return rows, audiences


def function_text(name: str, entry: Dict[str, Any]) -> str:
    """
    A function's index text: ``name: description``, then its search phrasings, one per line.

    The phrasings (``phrasings`` in the function table) are plain ways to ask
    for the function, so a question in everyday words finds it. Only the
    index holds them: the model reads the description alone.
    """
    phrasings = entry.get('phrasings') or []
    lines = [f'{name}: {entry.get("description") or ""}']
    lines += [str(text).strip() for text in phrasings if str(text).strip()]
    return '\n'.join(lines)


def function_rows() -> Dict[str, Row]:
    """One row per function a hosted engine offers, from the function table (:func:`function_text`)."""
    import yaml

    from ai.common.function_table import LOCAL_ENGINE_ONLY, table_path

    entries = yaml.safe_load(table_path().read_text(encoding='utf-8')) or {}
    rows = {}
    for name, entry in entries.items():
        if name not in LOCAL_ENGINE_ONLY:
            rows[function_row_id(name)] = Row(function_row_id(name), FUNCTIONS_AUDIENCE, function_text(name, entry))
    return rows


async def _write_pipe(index: _Index, address: str, rows: Dict[str, Row], audiences: Iterable[str]) -> Tuple[int, int]:
    """Write a pipe's rows and delete its rows at every other audience named; ``(written, deleted)``."""
    gone = {pipe_row_id(address, audience) for audience in audiences if audience} - set(rows)
    await index.put(rows.values())
    await index.delete(gone)
    return len(rows), len(gone)


async def _replace_functions(index: _Index, force: bool) -> int:
    """
    The function rows, replaced when the table's rows differ from the ones last written, or when forced.

    The digest row is written last and the old one deleted after it, so a
    replacement cut short is done again at the next start.

    Returns:
        How many function rows were written (0 when they were current).
    """
    rows = function_rows()
    digest = hashlib.sha256(json.dumps(sorted(rows.values())).encode('utf-8')).hexdigest()
    marker = Row(f'{DIGEST_PREFIX}{digest}', INDEX_AUDIENCE, 'The function rows were written from this function table.')
    markers = {row_id for row_id, _ in await index.ids(INDEX_AUDIENCE) if row_id.startswith(DIGEST_PREFIX)}
    if marker.id in markers and not force:
        return 0
    held = {row_id for row_id, _ in await index.ids(FUNCTIONS_AUDIENCE)}
    await index.put(rows.values())
    await index.delete(held - set(rows))
    await index.put([marker])
    await index.delete(markers - {marker.id})
    return len(rows)


# ==== Updates =====================================================================


def _lock(key: str) -> asyncio.Lock:
    """The lock of one pipe (its address) or of the function rows, made on first use."""
    lock = _locks.get(key)
    if lock is None:
        lock = _locks[key] = asyncio.Lock()
    return lock


def _schedule(key: str, what: str, audience: str, work: Callable[[Set[str]], Awaitable[Any]]) -> None:
    """
    Run ``work`` for ``key`` (a pipe's address, or the function rows) as its own task, at most one queued per key.

    A change that finds an update of the key already queued only adds its
    audience to it: that update has not read what is served yet.
    """
    if key in _queued:
        _queued[key].add(audience)
        return
    _queued[key] = {audience}
    task = asyncio.get_running_loop().create_task(_retried(key, what, work))
    # A reference held until it ends, so the loop never drops a task still running
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _retried(key: str, what: str, work: Callable[[Set[str]], Awaitable[Any]]) -> None:
    """
    The queued update of ``key``, under its lock, tried up to :data:`ATTEMPTS` times. Never raises.

    Each failure but the last is logged as a warning before the next try, and
    the last as an error. An update that fails while a newer one is queued
    behind it stops and hands its audiences over: the newer one reads what is
    served when it runs.
    """
    async with _lock(key):
        audiences = _queued.pop(key, set())
        for attempt in range(1, ATTEMPTS + 1):
            try:
                await work(audiences)
                return
            except Exception as exc:
                if key in _queued:
                    _queued[key] |= audiences
                    return
                reason = f'{type(exc).__name__}: {str(exc)[:200]}'
                if attempt == ATTEMPTS:
                    error(
                        f'[SEARCH] index update of {what} failed {ATTEMPTS} times, last {reason}; '
                        'the re-index command (rrext_search_reindex) repairs it'
                    )
                    return
                wait = BACKOFF * 2 ** (attempt - 1)
                warning(
                    f'[SEARCH] index update of {what} failed (attempt {attempt} of {ATTEMPTS}): {reason}; '
                    f'trying again in {wait:g} s'
                )
                await asyncio.sleep(wait)


async def _update_pipe(org_id: str, address: str, named: Set[str]) -> None:
    """One try at a pipe's rows. ``named`` are the audiences the changes named, which may have no publication now."""
    rows, audiences = await pipe_rows(org_id, address)
    if rows is None:
        return
    async with _connected() as index:
        await _write_pipe(index, address, rows, audiences | named)


async def _sync_functions(_: Set[str]) -> None:
    """One try at the function rows, written only when the table changed."""
    async with _connected() as index:
        await _replace_functions(index, force=False)


def schedule_pipe_update(org_id: str, address: str, audience: str, action: str) -> None:
    """
    Update a pipe's rows after a serve change, as its own task: the deploy event never waits for it.

    Within one engine, updates of one pipe run one at a time, and each reads
    what is served when it runs. Two replicas changing one pipe in the same
    instant can still write in the wrong order: the rows then lag until the
    pipe's next change or a re-index. A change to the index pipeline itself
    also brings the function rows up to date (a new table starts empty).

    Args:
        org_id: The publisher's org.
        address: The registry name the change was to (a pipe's, a node's or an app's).
        audience: The audience the change was at ('' for a registry-only change).
        action: The change, as the deploy event names it; runs and schedule changes move nothing served.
    """
    if not index_pipe() or action in _NOT_SERVING or not org_id or not address:
        return
    _schedule(address, f'pipe {address}', audience, lambda named: _update_pipe(org_id, address, named))
    if address == index_pipe():
        _schedule(FUNCTIONS_AUDIENCE, 'the function rows', '', _sync_functions)


def start(web: Any) -> None:
    """
    At engine start: note the engine's own address, and bring the function rows up to date.

    Args:
        web: The web server this engine listens on.
    """
    global _web
    _web = web
    if index_pipe():
        # Not at once: the engine listens only after every module has started, and a try before
        # that would log a refused connection on every start (the retries cover a slower start)
        asyncio.get_running_loop().call_later(
            START_DELAY, _schedule, FUNCTIONS_AUDIENCE, 'the function rows', '', _sync_functions
        )


async def reindex() -> Dict[str, Any]:
    """
    Rebuild the index: the function rows, and every pipe's rows from what it serves now.

    The pipes are every pipe with an enabled publication in any org, and every
    pipe the index holds rows for, so rows left by changes whose update kept
    failing go too. Each pipe is updated once, under its own lock, so a change
    meanwhile runs before or after it, never against it.

    Returns:
        ``{'functions', 'pipes', 'rows', 'removed', 'failed'}``: function rows
        written, pipes updated, their rows written and deleted, and the
        addresses whose update failed (logged).

    Raises:
        Exception: The index or the registry could not be listed.
    """
    from ai.account import account

    publishers: Dict[str, str] = {}
    async for dep in account.deployments_iter_enabled():
        publishers.setdefault(str(dep['projectId']), str(dep['orgId']))
    summary: Dict[str, Any] = {'functions': 0, 'pipes': 0, 'rows': 0, 'removed': 0, 'failed': []}
    async with _connected() as index:
        async with _lock(FUNCTIONS_AUDIENCE):
            summary['functions'] = await _replace_functions(index, force=True)
        held: Dict[str, Set[str]] = {}
        for row_id, _ in await index.ids():
            kind, _, rest = row_id.partition(':')
            address, sep, audience = rest.partition('|')
            if kind == 'pipe' and sep:
                held.setdefault(address, set()).add(audience)
        for address in sorted(set(publishers) | set(held)):
            try:
                async with _lock(address):
                    org_id = publishers.get(address) or await account.get_org_of_developer_id(address.split('.')[0])
                    rows, audiences = await pipe_rows(org_id, address) if org_id else ({}, set())
                    written, deleted = await _write_pipe(
                        index, address, rows or {}, audiences | held.get(address, set())
                    )
            except Exception as exc:
                error(f'[SEARCH] re-index of pipe {address} failed: {type(exc).__name__}: {str(exc)[:200]}')
                summary['failed'].append(address)
                continue
            summary['pipes'] += 1
            summary['rows'] += written
            summary['removed'] += deleted
    return summary
