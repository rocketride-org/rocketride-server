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
The check a deploy makes of a version's stored artifact before a rung points at it.

A start loads the artifact against the sha256 its registry entry records and
refuses one that is missing or changed, so a rung moved to such a version
would serve nothing. The deploy reads it first, once, and refuses in the same
case, before anything is written.

The store may be slow or not answer at all, and its read cannot be taken
back: cancelling one that waits for a file lock closes the lock's file on the
server's own loop, which can freeze the whole server on macOS. So a read is
never cancelled. A deploy stops waiting for it after
:data:`ARTIFACT_WAIT_SECONDS`, the deploys of one version share one read, and
at most :data:`MAX_READS` are made at a time, the others in turn, so deploys
never take the worker threads every other store read needs. Once the store has
left that many without an answer, a deploy that would have to wait behind them
is refused at once. No lock is held meanwhile.

As the read may take that long, a deploy looks at its rung before and after
it (:func:`look_at_rung`), and gives way to a request that moved the rung in
between (:func:`require_not_overtaken`).
"""

import asyncio
import json
import time
from typing import Any, Dict, Optional, Tuple

from rocketlib import debug

from ai.account.store import StorageNotFoundError

#: How long a deploy waits for the artifact. A cloud store tries a failing read again for minutes.
ARTIFACT_WAIT_SECONDS = 30.0

#: How many reads are made at a time, and how long after it was sent one counts as late (an artifact is one small file)
MAX_READS = 2
LATE_AFTER_SECONDS = 10.0

#: What :func:`look_at_rung` saw of a rung: its deployment (None for one that serves nothing), and the history
#: line of the last request that moved or removed it, as read before the deployment and again after it
RungLook = Tuple[Optional[Dict[str, Any]], Optional[int], Optional[int]]

#: The history actions that move a rung's pointer or take it away. Disabling, enabling and schedules are none.
MOVES = ['deploy', 'rollback', 'remove']

_slots = asyncio.Semaphore(MAX_READS)

#: The reads under way or waiting their turn, by the version read; and when each one under way was sent to the store
_reads: Dict[Tuple[str, str, int], 'asyncio.Task[Any]'] = {}
_sent: Dict[Tuple[str, str, int], float] = {}


async def require_whole_artifact(
    account: Any, org_id: str, project_id: str, version: int, *, added: bool = False
) -> Any:
    """
    The artifact of a version a deploy is about to point a rung at, refusing one no start could load.

    Args:
        account: The account singleton.
        org_id: The org the version belongs to.
        project_id: The registry name.
        version: The version to read.
        added: The version was added by this same request, so it stands although it is not deployed.

    Returns:
        The artifact, as a start reads it; or None for a version the registry does not hold, which the pointer
        write refuses by name.

    Raises:
        ValueError: The artifact is missing or is not what was published; or
            it could not be read, or not in time.
    """
    name = f'Version {version} of {project_id}'
    again = f'it was added and not deployed, so deploy version {version}' if added else 'nothing was changed, try again'

    # Step 1: the read of this version under way, or a new one; one that waits its turn behind reads the store
    # does not answer is not waited for
    key = (org_id, project_id, version)
    if key not in _sent:
        now = time.monotonic()
        late = sum(1 for sent in _sent.values() if now - sent > LATE_AFTER_SECONDS)
        if late >= MAX_READS:
            raise ValueError(f'{name} could not be read: the store does not answer; {again}')
    task = _reads.get(key)
    if task is None:
        task = asyncio.create_task(_read(account, *key))
        _reads[key] = task
        task.add_done_callback(lambda done: _read_ended(key, done))

    # Step 2: wait for it, never cancelling it, whatever becomes of this deploy
    await asyncio.wait({task}, timeout=ARTIFACT_WAIT_SECONDS)
    if not task.done():
        raise ValueError(f'{name} could not be read within {ARTIFACT_WAIT_SECONDS:g} seconds; {again}')

    # Step 3: what the read found
    error = task.exception()
    if error is None:
        return task.result()
    if _is_damaged(error):
        raise ValueError(
            f'{name} cannot be deployed: its stored artifact is missing or is not what was published, so no run of '
            'it could start. Deploy another version, or add it again'
        ) from error
    raise ValueError(f'{name} could not be read ({error}); {again}') from error


async def look_at_rung(account: Any, org_id: str, team_id: str, project_id: str) -> RungLook:
    """
    What a rung serves now, for :func:`require_not_overtaken` to compare with a later look.

    The look holds the history line of the rung's last move (:data:`MOVES`), which is a position in the history
    and never a time: two moves have two lines however close together they were made. So a rung moved away and
    back to the version it served, and one deployed and removed again, both read as moved, although what the rung
    serves reads the same before and after.

    The line is read before the deployment and again after it, as no one read gives both. A move that lands
    during a look is then told from the look itself: the earlier look answers for the line it read first, the
    later look for the line it read last (:func:`require_not_overtaken`), and such a move lies between the two.

    Args:
        account: The account singleton.
        org_id: The org the rung belongs to.
        team_id: The rung's audience.
        project_id: The registry name.

    Returns:
        The rung's deployment (``deployments_get``), None for one that serves nothing; and the ``seq`` of its last
        move as read before the deployment and as read after it, each None for a rung never deployed to.
    """

    async def last_move() -> Optional[int]:
        moves = await account.deployments_history(
            org_id, project_id, team_id, {'filters': {'action': MOVES}, 'page': 1, 'page_size': 1}
        )
        return next((row.get('seq') for row in moves['rows']), None)

    first = await last_move()
    deployment = await account.deployments_get(org_id, team_id, project_id)
    return deployment or None, first, await last_move()


def require_not_overtaken(
    project_id: str,
    version: int,
    before: RungLook,
    now: RungLook,
    *,
    added: bool = False,
) -> None:
    """
    Refuse a deploy whose rung another request moved or removed while the version's artifact was read.

    That one was asked for later, or answered first, so this request does not undo it. Disabling, enabling and
    schedules are no move: a deploy leaves them as they are.

    Args:
        project_id: The registry name.
        version: The version this request deploys.
        before: The rung before the read (:func:`look_at_rung`).
        now: The same after it.
        added: The same request added the version, which stands.

    Raises:
        ValueError: The rung was moved to another version, or removed.
    """
    # The oldest line the earlier look read against the newest the later look read: a move made during either
    # look lies between them. The version too: it tells a rung at another version whatever the history answers
    served, first_line, _last = before
    serves, _first, last_line = now
    same_version = (served or {}).get('version') == (serves or {}).get('version')
    if (same_version and first_line == last_line) or (serves or {}).get('version') == version:
        return
    stands = f'it is at version {serves["version"]} now' if serves else 'it was removed'
    left = (
        f'version {version} was added and not deployed. Deploy it'
        if added
        else f'this request changed nothing. Deploy version {version} again'
    )
    raise ValueError(
        f'The publication of {project_id} was changed while version {version} was being read: {stands}, and '
        f'{left} if it should still be served'
    )


async def _read(account: Any, org_id: str, project_id: str, version: int) -> Any:
    """
    One version's artifact, read when one of the :data:`MAX_READS` places is free; None for a version not listed.

    The registry is asked about a failed read in here, so that the deploys that share the read share the question,
    and none waits for its answer past its own limit.
    """
    async with _slots:
        key = (org_id, project_id, version)
        _sent[key] = time.monotonic()
        try:
            return await account.deployments_artifact(*key)
        except Exception:
            if await _is_unlisted(account, *key):
                return None
            raise
        finally:
            del _sent[key]


async def _is_unlisted(account: Any, org_id: str, project_id: str, version: int) -> bool:
    """Whether the registry answers that it holds no such version (it was deleted during the read, say)."""
    try:
        entries = await account.deployments_versions(org_id, project_id)
    except Exception as exc:
        # The read's own failure is the one to tell
        debug(f'[DEPLOY] the versions of {project_id} could not be listed: {exc}')
        return False
    return all(int(entry.get('version', 0)) != version for entry in entries)


def _read_ended(key: Tuple[str, str, int], task: 'asyncio.Task[Any]') -> None:
    """Forget a read that ended, saying why it failed when no deploy may be left to say so."""
    _reads.pop(key, None)
    if not task.cancelled() and task.exception() is not None:
        debug(f'[DEPLOY] the artifact of {key[1]} v{key[2]} was not read: {task.exception()}')


def _is_damaged(error: BaseException) -> bool:
    """
    Whether a failed read says the artifact itself is gone or changed, rather than that the store did not answer.

    Gone: the store holds no such file. Changed: the registry's own sha256 check (its sentence, as every edition's
    registry raises one error type for all its failures), bytes that are no text or no JSON, or an entry that
    records no sha256. A failure under another one (a store's client gives many, a certificate's among them) is
    read for the first two and for bytes that are no text only.

    Args:
        error: The failure, with what caused it.

    Returns:
        True when reading again would fail the same way.
    """
    if isinstance(error, (json.JSONDecodeError, KeyError)):
        return True
    seen = 0
    while error is not None and seen < 8:
        if isinstance(error, (StorageNotFoundError, UnicodeDecodeError)) or 'sha256 mismatch' in str(error):
            return True
        error, seen = error.__cause__ or error.__context__, seen + 1
    return False
