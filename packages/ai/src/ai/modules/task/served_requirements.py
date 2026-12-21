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
A published agent's requirements, as a function of the versions actually served.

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
  bytes as a run reads them
  (:func:`~ai.modules.task.task_credentials.pipeline_requirements`; rule 6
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
import json
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

from rocketlib import warning

from ai.credentials.keyring import keyring_backend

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
#: (org, artifact, publisher) whose first run's recompute SUCCEEDED in this process; a failed one is tried again
_run_started: Set[Tuple[str, str, str]] = set()
#: (org, artifact, publisher) whose first run's recompute is under way, so concurrent first runs start one
_run_pending: Set[Tuple[str, str, str]] = set()
#: (org, artifact, publisher) whose last recompute left out a version only because the caller's org held no
#: subscription: such a run is never marked done, so the caller's next run after subscribing gets its rows
_run_withheld: Set[Tuple[str, str, str]] = set()
#: How many serve changes each (publisher, artifact) has had: a first run's recompute that one overtook
#: (it read the versions served before it) is never marked done
_serve_gens: Dict[Tuple[str, str], int] = {}
_tasks: Set['asyncio.Task[Any]'] = set()

#: Every key of an app: one of its served versions names no pipes (deployed by an older server)
_EVERY_KEY = '*'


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
    _run_pending.clear()
    _run_withheld.clear()
    _serve_gens.clear()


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


async def _served(
    org_id: str, artifact_id: str, *, public_only: bool = False, caller_org: str = ''
) -> Tuple[str, Dict[int, int], bool]:
    """
    The artifact's kind, its served versions (each with how many audiences serve it), and whether one was withheld.

    The third value is True when a version that would serve was left out only because the caller's org
    holds no subscription: the rows written from this are complete for now, not for good (the caller
    may subscribe), so a run is never marked done on them (:func:`on_run`).

    Args:
        org_id: The publisher's org.
        artifact_id: The registry name.
        public_only: Count only the publisher's ``@public`` rows: the one rung
            that reaches a caller in another org (``pipe_deploy.resolve_pins``
            Step 3). A version served to the publisher's own team, org or a
            person is never a cross-org caller's, so its nodes, titles and
            scope names are never written into that caller's rows.
        caller_org: The run's org, when ``public_only``: a public version of a
            subscription app (``app_rows.needs_subscription``) counts only when
            that org holds the subscription (``account.has_subscription``, the
            question ``app_deploy.org_subscribed`` asks for the bundle gate); a
            free version beside it always counts.

    Raises:
        Exception: The registry, or a subscription, could not be read (never
            read as "nothing served" or "not subscribed").
    """
    from ai.account import account
    from ai.account.app_rows import needs_subscription, serving_block_of
    from ai.account.audience import PUBLIC_AUDIENCE, audience_of_fields
    from ai.account.pipe_deploy import build_incomplete, pipe_serving_block_of

    kind = (await account.deployments_kinds(org_id, [artifact_id])).get(artifact_id) or 'pipe'
    served: Dict[int, int] = {}
    subscribed: Optional[bool] = None
    withheld = False
    for row in await account.publish_of_app(org_id, kind, artifact_id):
        version = row.get('version')
        if not isinstance(version, int):
            continue
        public = audience_of_fields(row.get('audience') or {}) == PUBLIC_AUDIENCE
        if public_only and not public:
            continue
        # A version that cannot serve counts for nothing, so its subscription is never asked: a failed lookup
        # for a disabled version must not stop the versions that do serve from being written
        if kind == 'app':
            blocked = serving_block_of(row, bool(account.review_ladder))
        else:
            # A seeded version whose files were not all stored serves no rung (node_deploy._read_served_row)
            blocked = pipe_serving_block_of(
                row.get('state') or '', row.get('artifactState') or '', public=public
            ) or build_incomplete(str(row.get('artifactBuild') or ''))
        if blocked:
            continue
        # A subscription app's version, for a caller outside its publisher: only with the
        # subscription, as the bundle gate serves it (the row's org is the publisher's)
        if (
            public_only
            and kind == 'app'
            and needs_subscription({**row, 'orgId': row.get('orgId') or org_id}, caller_org, account.platform_org_id())
        ):
            if subscribed is None:
                # Asked directly, never through org_subscribed, which reads a failed lookup as "no":
                # a failure raises, so the rows stay and the run's next start asks again
                subscribed = bool(await account.has_subscription(caller_org, artifact_id))
            if not subscribed:
                withheld = True
                continue
        served[version] = served.get(version, 0) + 1
    return kind, served, withheld


def _flat(pipeline: Any) -> Optional[Dict[str, Any]]:
    """A stored pipeline as a run reads it: flat, or the one wrapped under ``pipeline``; None for no object."""
    if not isinstance(pipeline, Mapping):
        return None
    flat = pipeline.get('pipeline') if isinstance(pipeline.get('pipeline'), Mapping) else pipeline
    return dict(flat)


def _needs(pipeline: Any) -> List[Dict[str, Any]]:
    """A stored pipeline's requirements, read as a run reads it, by the nodes the request being served resolved."""
    flat = _flat(pipeline)
    return pipeline_requirements(flat) if flat is not None else []


def _platform_part(flat: Mapping[str, Any]) -> Dict[str, Any]:
    """
    The components of a stored pipeline that name a platform node.

    A recompute runs for no person, and no one's uploaded node
    (``<developerId>.<name>``) is served to no caller: only the platform's
    nodes are resolved for it.

    Args:
        flat: The stored pipeline, flat (:func:`_flat`).

    Returns:
        ``{'components': [...]}``, the form ``node_store.resolve`` takes.
    """
    from ai.account.node_deploy import PLATFORM_NAMESPACE

    components = flat.get('components')
    return {
        'components': [
            component
            for component in (components if isinstance(components, list) else [])
            if isinstance(component, dict)
            and str(component.get('provider') or '').partition('.')[0].lower() == PLATFORM_NAMESPACE
        ]
    }


async def _needs_or_none(read: Any, what: str) -> Optional[List[Dict[str, Any]]]:
    """
    :func:`_needs` of one served version, or None when that version cannot be read (logged by type only).

    Its nodes' declarations are read from their definitions as the rail serves
    them with no caller (the platform's public nodes, ``node_store.resolve``):
    the recompute runs for no person. One version whose bytes do not parse or
    convert, or whose nodes cannot be read, must not make every other served
    version of the artifact unreadable: it is left out, and its key is then
    never emptied on its account (review M4).
    """
    from . import node_store

    try:
        pipeline = read() if callable(read) else read
        flat = _flat(pipeline)
        # Strict: a platform node whose definition cannot be read or expanded raises, so the version is
        # unknown. Left out instead, its needs would read as none and the rows it holds would be cleared
        nodes = await node_store.resolve(None, _platform_part(flat)) if flat is not None else {}
        with node_store.using(nodes):
            return _needs(pipeline)
    except Exception as exc:
        warning(f'The needs of {what} could not be read: {type(exc).__name__}; that version is left out')
        return None


async def _pipe_needs(
    org_id: str, pipe_id: str, versions: Iterable[int]
) -> Tuple[Dict[str, Dict[int, List[Dict[str, Any]]]], Set[str]]:
    """
    ``({key: {version: needs}}, unknown keys)`` of a pipe's served versions: one key, the pipe's own.

    A version whose stored pipeline cannot be read is left out, and the pipe's
    key is returned as unknown: never emptied because of it.
    """
    from ai.account import account

    found: Dict[int, List[Dict[str, Any]]] = {}
    unknown: Set[str] = set()
    for version in versions:
        stored = await account.deployments_artifact(org_id, pipe_id, version)
        needs = await _needs_or_none(stored, f'version {version} of {pipe_id}')
        if needs is None:
            unknown.add(pipe_id)
            continue
        found[version] = needs
    return {pipe_id: found}, unknown


async def _app_needs(
    org_id: str, app_id: str, versions: Iterable[int]
) -> Tuple[Dict[str, Dict[int, List[Dict[str, Any]]]], Set[str]]:
    """
    ``({key: {version: needs}}, unknown keys)`` of an app's served versions: one key per pipe each recorded.

    A pipe's bytes are read from the version's source tree, and used only when
    they are the bytes the version recorded (as a by-reference run reads
    them). What cannot be read is UNKNOWN, never empty (review M2), so its rows
    are kept: a version deployed before apps recorded their pipes, which
    names none, makes every key of the app unknown (:data:`_EVERY_KEY`); a
    pipe whose bytes are not the ones recorded, or do not parse, makes its own
    key unknown.
    """
    from ai.account.app_deploy import recorded_pipes, registry_entry_of
    from ai.account.deployment_backend import artifact_content_dir

    from .app_pipe import read_recorded_bytes

    found: Dict[str, Dict[int, List[Dict[str, Any]]]] = {}
    unknown: Set[str] = set()
    for version in versions:
        entry = await registry_entry_of(org_id, app_id, version)
        if entry is None:
            # A served version whose entry cannot be read: never read as one with no
            # pipes, which would clear the app's rows because the lookup failed
            raise LookupError(f'version {version} of {app_id} could not be read from the registry')
        artifact_path = str(entry.get('artifactPath') or '')
        records = recorded_pipes(entry)
        if records is None:
            # Deployed before R303: its pipes are not named, so no key of the app is known to be empty
            unknown.add(_EVERY_KEY)
            continue
        for record in records:
            project_id = record.get('projectId')
            if not isinstance(project_id, str) or not project_id or not artifact_path:
                continue
            key = app_key_for(app_id, project_id)
            raw = await read_recorded_bytes(
                f'{artifact_content_dir(artifact_path)}/source/{record.get("path")}', record.get('sha256')
            )
            if raw is None:
                warning(f'A pipe of version {version} of {app_id} is not the file it shipped: its needs are not read')
                unknown.add(key)
                continue
            needs = await _needs_or_none(lambda raw=raw: json.loads(raw), f'a pipe of version {version} of {app_id}')
            if needs is None:
                unknown.add(key)
                continue
            found.setdefault(key, {})[version] = needs
    return found, unknown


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


async def recompute(org_id: str, artifact_id: str, served_org: str = '') -> None:
    """
    Write the artifact's keys' rows from its served versions, whole; a key nothing serves loses its rows.

    The served versions are the PUBLISHER's (``served_org``): an org B member
    who runs org A's public pipe gets rows in B, read from what A serves
    (review M1). A registry that cannot be read writes nothing: rows are never
    cleared because the store was down. A key one of whose served versions
    could not be read is never EMPTIED on its account (unknown is not empty,
    review M2/M4): its rows are replaced only by what the readable versions
    give, and kept when they give nothing.

    Args:
        org_id: The org whose rows are written: the run's org.
        artifact_id: The pipe's or the app's registry name.
        served_org: The org that publishes the artifact; the run's own org when empty.
    """
    backend = keyring_backend()
    if backend is None or not org_id or not artifact_id:
        return
    publisher = served_org or org_id

    # Step 1: what the publisher serves THIS org, and each served version's needs per key: in
    # another org, only its @public versions (a team-only version is never the caller's)
    kind, audiences, withheld = await _served(
        publisher, artifact_id, public_only=publisher != org_id, caller_org=org_id
    )
    if kind == 'app':
        wanted, unknown = await _app_needs(publisher, artifact_id, sorted(audiences))
        prefix = f'{APP_KEY_PREFIX}{artifact_id}/'
    else:
        wanted, unknown = await _pipe_needs(publisher, artifact_id, sorted(audiences))
        prefix = None

    # Step 2: written per key, only when it changed; a key no longer served is emptied,
    # unless a served version that could not be read may still need it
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
            if not rows and key in held and (_EVERY_KEY in unknown or key in unknown):
                continue
            if rows != held.get(key, []):
                backend.put_requirements(org_id=org_id, pipeline_key=key, nodes=rows)

    await asyncio.to_thread(write)

    # Step 3: the rows of (org, artifact) are now this publisher's, whole. They are keyed by name, not by
    # publisher, so a run of ANOTHER publisher's same-named artifact marked done no longer has its rows in
    # place: it recomputes on its next run. And rows written with a version withheld for want of a
    # subscription are not this run's for good (the caller may subscribe): on_run does not mark it done
    for slot in [slot for slot in _run_started if slot[:2] == (org_id, artifact_id) and slot[2] != publisher]:
        _run_started.discard(slot)
    if withheld:
        _run_withheld.add((org_id, artifact_id, publisher))
    else:
        _run_withheld.discard((org_id, artifact_id, publisher))


async def _recompute_ordered(org_id: str, artifact_id: str, served_org: str = '') -> None:
    """:func:`recompute` under the artifact's lock, again while a serve change came in during it."""
    slot = (org_id, artifact_id)
    async with _lock(slot):
        while True:
            seen = _epochs.get(slot, 0)
            await recompute(org_id, artifact_id, served_org)
            if _epochs.get(slot, 0) == seen:
                return


async def on_serve_change(org_id: str, artifact_id: str, action: str = '', served_org: str = '') -> bool:
    """
    A serve change of an artifact (deploy, publish, review, build, removal): its keys' rows are recomputed.

    Never raises: a deploy is never failed over what the connections screens
    list. A failure is logged by its type only.

    Args:
        org_id: The org whose rows are written.
        artifact_id: The registry name the change was to.
        action: The change, as the deploy event names it; a run's own events change nothing served.
        served_org: The org that publishes the artifact; ``org_id`` when empty.

    Returns:
        True when the rows were recomputed (or there was nothing to do), False when the recompute failed.
    """
    if action in _NOT_SERVING or not org_id or not artifact_id:
        return True
    slot = (org_id, artifact_id)
    _epochs[slot] = _epochs.get(slot, 0) + 1
    return await _recompute_logged(org_id, artifact_id, served_org)


async def _recompute_logged(org_id: str, artifact_id: str, served_org: str = '') -> bool:
    """:func:`_recompute_ordered`, its failure logged by type only, never raised; True when it succeeded."""
    try:
        await _recompute_ordered(org_id, artifact_id, served_org)
    except Exception as exc:
        warning(f'The requirements of {artifact_id!r} were not recomputed: {type(exc).__name__}')
        return False
    return True


def _forget_runs(artifact_id: str, publisher: str) -> None:
    """
    Forget that runs of a publisher's artifact recomputed, in every org, so each org's next run recomputes again.

    A serve change recomputes only the publisher's own rows. An org that ran
    the artifact (a public pipe or app) recomputed its rows from what the
    publisher served at its first run, and was marked done; without this it
    would keep a withdrawn or changed version's node titles and scope names
    until the process restarts. A first run still recomputing may have read
    what was served before this change: the publisher's serve generation
    moves on, so that run is not marked done when it ends (:func:`on_run`).

    Args:
        artifact_id: The registry name the change was to.
        publisher: The org whose serve changed.
    """
    _serve_gens[(publisher, artifact_id)] = _serve_gens.get((publisher, artifact_id), 0) + 1
    for slot in [slot for slot in _run_started if slot[1] == artifact_id and slot[2] == publisher]:
        _run_started.discard(slot)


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
    # Another org that ran this publisher's artifact kept rows from what it served then:
    # its next run recomputes them, never a withdrawn version's titles and scope names
    _forget_runs(artifact_id, org_id)
    task = asyncio.get_running_loop().create_task(_recompute_logged(org_id, artifact_id))
    # A reference held until it ends, so the loop never drops a task still running
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def on_run(org_id: str, key: str, served_org: str = '') -> None:
    """
    A run or validation of a published or app key: its rows recomputed once in this process, bounded.

    The first run of a key after the server starts recomputes its rows, so a
    pipeline published before this server has rows without a redeploy, and
    rows an older server's runs wrote are replaced. The run waits at most
    :data:`RUN_BOUND` seconds and never fails over it; the recompute goes on.
    A key counts as done only when its recompute SUCCEEDED (review M3): one
    that failed (the registry down) is tried again on the key's next run.

    Args:
        org_id: The run's org, whose rows are written.
        key: The run's pipeline key; a dev key does nothing here.
        served_org: The org that publishes the key (a run of another org's
            public pipe: its deployment's org); ``org_id`` when empty.
    """
    artifact_id = artifact_of_key(key)
    if artifact_id is None or not org_id:
        return
    # By publisher too: a validation that recorded under the caller's own org (or another
    # publisher) never marks done the recompute a run of another org's artifact needs
    slot = (org_id, artifact_id, served_org or org_id)
    if slot in _run_started or slot in _run_pending:
        return
    _run_pending.add(slot)
    # The publisher's serve generation before the recompute reads what it serves
    serves = (served_org or org_id, artifact_id)
    generation = _serve_gens.get(serves, 0)

    def settled(done: 'asyncio.Task[bool]') -> None:
        # Marked done only on success, only when the publisher's serve did not change meanwhile (the
        # recompute may have read the versions served before it), and only when no version was withheld
        # for want of a subscription (the caller may subscribe); else the key is the next run's
        _run_pending.discard(slot)
        if (
            not done.cancelled()
            and done.exception() is None
            and done.result()
            and _serve_gens.get(serves, 0) == generation
            and slot not in _run_withheld
        ):
            _run_started.add(slot)

    task = asyncio.ensure_future(on_serve_change(org_id, artifact_id, 'run-start', served_org))
    task.add_done_callback(settled)
    # A reference held until it ends: after the bound below only this keeps it (review M5)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    try:
        await asyncio.wait_for(asyncio.shield(task), RUN_BOUND)
    except asyncio.TimeoutError:
        warning(f'The requirements of {artifact_id!r} are still being recomputed; the run goes on')
