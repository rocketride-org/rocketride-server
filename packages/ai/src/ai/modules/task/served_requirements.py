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
A published agent's requirements, as a function of the versions actually served (R76 gap 1, R301).

A member who never ran a published pipeline, or an app's pipe, must still see
what its nodes need, so they can choose connections before the first run. The
requirement rows of a published key (``<developerId>.<pipeId>``) and of an
app's pipe key (``app:<appId>/<projectId>``) are therefore one function of
the SERVED versions, recomputed WHOLE:

- **Served** is what a run can resolve: a live publish row whose serving gate
  passes (:func:`~ai.account.pipe_deploy.pipe_serving_block_of` for a pipe,
  :func:`~ai.account.app_rows.serving_block_of` for an app). A version added
  but served nowhere, pending review, withdrawn, failed or not yet built is
  never read, so nothing unserved is shown to the org.
- **The rows** merge each served version's needs, read from its own stored
  bytes as a run reads them (converted, then
  :func:`~ai.modules.task.task_credentials.pipeline_requirements`; rule 6
  holds). A node two served versions give different types takes the row of
  the version served to the most audiences, the newer on a tie: a pending
  version never takes a live version's row.
- **One writer.** The recompute runs on every serve change
  (:func:`on_serve_change`, from ``deploy_events.broadcast_deploy_changed``,
  which every deploy, publish, review and build change reaches) and once per
  key per process on a run's start (:func:`on_run`), which also replaces rows
  an older server's runs and validations wrote. Runs and validations no longer
  write these keys' rows (``record_requirements``); a dev key's rows are
  unchanged. Every write is the complete set for nobody (one replace), so the
  last recompute's answer stands.

Within one server a lock and an epoch per artifact order the recomputes: one
that finishes behind a newer serve change runs again before it returns.
Across servers, two serve changes to one artifact in the same instant on two
replicas can still write in the wrong order: the rows then show one served
version's needs too few or too many until the next serve change or the next
process's first run of the key recomputes them. A choice is never refused or
granted by the rows; they only say what a member is offered to choose for.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from rocketlib import warning

from ai.egress.keyring import keyring_backend

from .task_convert import convert_pipeline
from .task_credentials import APP_KEY_PREFIX, app_key_for, is_dev_key, pipeline_requirements

# ==== Constants ===================================================================

#: How long a run's start waits for its key's first recompute (seconds): the
#: recompute goes on after it, and the run never fails over it.
RUN_BOUND = 2.0

#: Deploy actions that change nothing a run can resolve: no recompute.
_NOT_SERVING = frozenset({'run', 'errored'})

#: What a requirement row says of its node.
_REQUIREMENT_KEYS = ('node_id', 'type', 'scopes', 'title', 'pipeline')

# ==== State: one lock and one epoch per artifact ==================================

_locks: Dict[Tuple[str, str], asyncio.Lock] = {}
_epochs: Dict[Tuple[str, str], int] = {}
_run_started: Set[Tuple[str, str]] = set()
_tasks: Set['asyncio.Task[None]'] = set()


def _lock(slot: Tuple[str, str]) -> asyncio.Lock:
    """The artifact's lock, made on first use (on the server's one loop)."""
    lock = _locks.get(slot)
    if lock is None:
        lock = _locks[slot] = asyncio.Lock()
    return lock


def reset() -> None:
    """Forget every lock, epoch and run mark: a test's fresh process."""
    _locks.clear()
    _epochs.clear()
    _run_started.clear()


# ==== The served versions =========================================================


def artifact_of_key(key: str) -> Optional[str]:
    """
    The artifact a published or app pipe key's rows come from, or None for a dev key.

    Args:
        key: A pipeline key (``task_credentials.pipeline_key``).

    Returns:
        The registry name: the pipe's (``<developerId>.<pipeId>``, the key
        itself) or the app's (``<appId>`` of ``app:<appId>/<projectId>``).
    """
    if not isinstance(key, str) or not key or is_dev_key(key):
        return None
    if key.startswith(APP_KEY_PREFIX):
        app_id = key[len(APP_KEY_PREFIX) :].split('/', 1)[0]
        return app_id or None
    return key


async def _served(org_id: str, artifact_id: str) -> Tuple[str, Dict[int, int]]:
    """
    The artifact's kind and its served versions, each with how many audiences serve it.

    Raises:
        Exception: The registry could not be read (never read as "nothing served").
    """
    from ai.account import account
    from ai.account.app_rows import serving_block_of
    from ai.account.audience import PUBLIC_AUDIENCE, audience_of_fields
    from ai.account.pipe_deploy import pipe_serving_block_of

    kind = (await account.deployments_kinds(org_id, [artifact_id])).get(artifact_id) or 'pipe'
    served: Dict[int, int] = {}
    for row in await account.publish_of_app(org_id, kind, artifact_id):
        version = row.get('version')
        if not isinstance(version, int):
            continue
        if kind == 'app':
            blocked = serving_block_of(row, bool(account.review_ladder))
        else:
            public = audience_of_fields(row.get('audience') or {}) == PUBLIC_AUDIENCE
            blocked = pipe_serving_block_of(row.get('state') or '', row.get('artifactState') or '', public=public)
        if not blocked:
            served[version] = served.get(version, 0) + 1
    return kind, served


def _needs(pipeline: Any) -> List[Dict[str, Any]]:
    """A stored pipeline's requirements, read as a run reads it (converted first)."""
    if not isinstance(pipeline, Mapping):
        return []
    flat = pipeline.get('pipeline') if isinstance(pipeline.get('pipeline'), Mapping) else pipeline
    return pipeline_requirements(convert_pipeline(flat).pipeline)


async def _pipe_needs(org_id: str, pipe_id: str, versions: Iterable[int]) -> Dict[str, Dict[int, List[Dict[str, Any]]]]:
    """``{key: {version: needs}}`` of a pipe's served versions: one key, the pipe's own."""
    from ai.account import account

    found: Dict[int, List[Dict[str, Any]]] = {}
    for version in versions:
        found[version] = _needs(await account.deployments_artifact(org_id, pipe_id, version))
    return {pipe_id: found}


async def _app_needs(org_id: str, app_id: str, versions: Iterable[int]) -> Dict[str, Dict[int, List[Dict[str, Any]]]]:
    """
    ``{key: {version: needs}}`` of an app's served versions: one key per pipe each recorded.

    A pipe's bytes are read from the version's source tree, and used only when
    they are the bytes the version recorded (as a by-reference run reads
    them). A version deployed before apps recorded their pipes (R303) has none.
    """
    from ai.account.app_deploy import recorded_pipes, registry_entry_of
    from ai.account.deployment_backend import artifact_content_dir

    from .app_pipe import read_store_bytes

    found: Dict[str, Dict[int, List[Dict[str, Any]]]] = {}
    for version in versions:
        entry = await registry_entry_of(org_id, app_id, version)
        if entry is None:
            # A served version whose entry cannot be read: never read as one with no
            # pipes, which would clear the app's rows because the lookup failed
            raise LookupError(f'version {version} of {app_id} could not be read from the registry')
        artifact_path = str(entry.get('artifactPath') or '')
        for record in recorded_pipes(entry) or []:
            project_id = record.get('projectId')
            if not isinstance(project_id, str) or not project_id or not artifact_path:
                continue
            raw = await read_store_bytes(f'{artifact_content_dir(artifact_path)}/source/{record.get("path")}')
            if hashlib.sha256(raw).hexdigest() != record.get('sha256'):
                warning(f'A pipe of version {version} of {app_id} is not the file it shipped: its needs are not read')
                continue
            found.setdefault(app_key_for(app_id, project_id), {})[version] = _needs(json.loads(raw))
    return found


def merged(by_version: Mapping[int, List[Dict[str, Any]]], audiences: Mapping[int, int]) -> List[Dict[str, Any]]:
    """
    One key's rows from its served versions' needs.

    Versions are read in preference order: the most audiences first, the
    newer on a tie. A node keeps the first version's row; a later version of
    the same type adds its scopes, of another type changes nothing.

    Args:
        by_version: Each served version's needs.
        audiences: How many audiences serve each version.

    Returns:
        The rows, the preferred version's nodes first.
    """
    rows: Dict[str, Dict[str, Any]] = {}
    for version in sorted(by_version, key=lambda v: (audiences.get(v, 0), v), reverse=True):
        for node in by_version[version]:
            kept = rows.get(node['node_id'])
            if kept is None:
                rows[node['node_id']] = {name: node.get(name) for name in _REQUIREMENT_KEYS}
            elif kept.get('type') == node.get('type'):
                kept['scopes'] = list(dict.fromkeys([*(kept.get('scopes') or []), *(node.get('scopes') or [])]))
    return list(rows.values())


# ==== The recompute ===============================================================


async def recompute(org_id: str, artifact_id: str) -> None:
    """
    Write the artifact's keys' rows from its served versions, whole; a key nothing serves loses its rows.

    A registry that cannot be read writes nothing: rows are never cleared
    because the store was down.

    Args:
        org_id: The publishing org.
        artifact_id: The pipe's or the app's registry name.
    """
    backend = keyring_backend()
    if backend is None or not org_id or not artifact_id:
        return

    # Step 1: what is served, and each served version's needs per key
    kind, audiences = await _served(org_id, artifact_id)
    if kind == 'app':
        wanted = await _app_needs(org_id, artifact_id, sorted(audiences))
        prefix = f'{APP_KEY_PREFIX}{artifact_id}/'
    else:
        wanted = await _pipe_needs(org_id, artifact_id, sorted(audiences))
        prefix = None

    # Step 2: written per key, only when it changed; a key no longer served is emptied
    def write() -> None:
        held: Dict[str, List[Dict[str, Any]]] = {}
        for row in backend.requirements(org_id=org_id):
            key = row.get('pipeline_key')
            if (row.get('recorded_by') or None) is not None or not isinstance(key, str):
                continue
            if key == artifact_id or (prefix is not None and key.startswith(prefix)):
                held.setdefault(key, []).append({name: row.get(name) for name in _REQUIREMENT_KEYS})
        keys = set(wanted) | set(held) | ({artifact_id} if prefix is None else set())
        for key in sorted(keys):
            rows = merged(wanted.get(key, {}), audiences)
            if rows != held.get(key, []):
                backend.put_requirements(org_id=org_id, pipeline_key=key, nodes=rows)

    await asyncio.to_thread(write)


async def _recompute_ordered(org_id: str, artifact_id: str) -> None:
    """:func:`recompute` under the artifact's lock, again while a serve change came in during it."""
    slot = (org_id, artifact_id)
    async with _lock(slot):
        while True:
            seen = _epochs.get(slot, 0)
            await recompute(org_id, artifact_id)
            if _epochs.get(slot, 0) == seen:
                return


async def on_serve_change(org_id: str, artifact_id: str, action: str = '') -> None:
    """
    A serve change of an artifact (deploy, publish, review, build, removal): its keys' rows are recomputed.

    Never raises: a deploy is never failed over what the connections screens
    list. A failure is logged by its type only.

    Args:
        org_id: The org.
        artifact_id: The registry name the change was to.
        action: The change, as the deploy event names it; a run's own events change nothing served.
    """
    if action in _NOT_SERVING or not org_id or not artifact_id:
        return
    slot = (org_id, artifact_id)
    _epochs[slot] = _epochs.get(slot, 0) + 1
    await _recompute_logged(org_id, artifact_id)


async def _recompute_logged(org_id: str, artifact_id: str) -> None:
    """:func:`_recompute_ordered`, its failure logged by type only, never raised."""
    try:
        await _recompute_ordered(org_id, artifact_id)
    except Exception as exc:
        warning(f'The requirements of {artifact_id!r} were not recomputed: {type(exc).__name__}')


def schedule_serve_change(org_id: str, artifact_id: str, action: str = '') -> None:
    """
    :func:`on_serve_change` as its own task: the deploy event's broadcast never waits for it.

    The epoch is bumped at once, so a recompute already running sees the change
    and runs again; the recompute itself goes on in the background under the
    artifact's lock. A caller cancelled meanwhile no longer stops it, nor is the
    caller's own work (the deploy event's broadcast) held back by a slow registry.

    Args:
        org_id: The org.
        artifact_id: The registry name the change was to.
        action: The change, as the deploy event names it; a run's own events change nothing served.
    """
    if action in _NOT_SERVING or not org_id or not artifact_id:
        return
    slot = (org_id, artifact_id)
    _epochs[slot] = _epochs.get(slot, 0) + 1
    task = asyncio.get_running_loop().create_task(_recompute_logged(org_id, artifact_id))
    # A reference held until it ends, so the loop never drops a task still running
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def on_run(org_id: str, key: str) -> None:
    """
    A run or validation of a published or app key: its rows recomputed once in this process, bounded.

    The first run of a key after the server starts recomputes its rows, so a
    pipeline published before this server has rows without a redeploy, and
    rows an older server's runs wrote are replaced. The run waits at most
    :data:`RUN_BOUND` seconds and never fails over it; the recompute goes on.

    Args:
        org_id: The run's org.
        key: The run's pipeline key; a dev key does nothing here.
    """
    artifact_id = artifact_of_key(key)
    if artifact_id is None or not org_id:
        return
    slot = (org_id, artifact_id)
    if slot in _run_started:
        return
    _run_started.add(slot)
    task = asyncio.ensure_future(on_serve_change(org_id, artifact_id, 'run-start'))
    try:
        await asyncio.wait_for(asyncio.shield(task), RUN_BOUND)
    except asyncio.TimeoutError:
        warning(f'The requirements of {artifact_id!r} are still being recomputed; the run goes on')
