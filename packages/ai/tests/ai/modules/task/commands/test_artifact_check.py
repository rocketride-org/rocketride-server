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

"""A deploy reads the version's stored artifact first, and one that fails changes nothing (``artifact_check``)."""

import asyncio
import json
import ssl
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.account import deployment_backend
from ai.account.deployment_backend import FileDeploymentBackend
from ai.account.store import StorageError, StorageNotFoundError
from ai.account.store_providers.filesystem.filesystem import FilesystemStore
from ai.modules.task.commands import artifact_check, cmd_pipe
from ai.modules.task.commands.artifact_check import require_whole_artifact

from .test_cmd_deploy import _account_info, _make_conn, account_stub, any_readme  # noqa: F401 - fixtures

# Its pipes carry no README, which is not what this file is about
pytestmark = pytest.mark.usefixtures('any_readme')

ARTIFACT = {'schema': 2, 'project_id': 'proj-1', 'components': []}
HOOK = {'id': 'webhook_1', 'provider': 'rocketride.webhook', 'config': {'mode': 'Source'}}
ONE_SOURCE = {'schema': 2, 'project_id': 'p', 'components': [HOOK]}


def _caused(error, cause):
    """``error`` as a registry raises it, from ``cause``."""
    error.__cause__ = cause
    return error


GONE = _caused(StorageError('acme.proj-1 v1: artifact missing'), StorageNotFoundError('no such file'))
CHANGED = StorageError('acme.proj-1 v1: artifact sha256 mismatch - refusing to load')
NO_JSON = json.JSONDecodeError('Expecting value', '', 0)
NO_TEXT = _caused(StorageError('unreadable'), UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid start byte'))
NO_HASH = KeyError('sha256')
DOWN = StorageError('connection refused')
# A certificate's failure is a ValueError too, and a store's client often fails while it handles a KeyError
BAD_CERTIFICATE = _caused(StorageError('no TLS session'), ssl.SSLCertVerificationError(1, 'certificate has expired'))
# Raised while the missing file was handled, with no `from`
GONE_MEANWHILE = StorageError('unreadable')
GONE_MEANWHILE.__context__ = StorageNotFoundError('no such file')
BAD_REPLY = _caused(StorageError('no credentials'), KeyError('token'))


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """No read of another test under way, and the places of this test's own loop."""
    monkeypatch.setattr(artifact_check, '_reads', {})
    monkeypatch.setattr(artifact_check, '_sent', {})
    monkeypatch.setattr(artifact_check, '_slots', asyncio.Semaphore(artifact_check.MAX_READS))


class _Store:
    """A registry whose artifact reads are counted, and hang until :meth:`answer` while ``hangs``."""

    def __init__(self, hangs=False):
        self.reads, self.running, self.most = [], 0, 0
        self.cancelled = False
        self._open = asyncio.Event()
        self._moved = asyncio.Condition()
        if not hangs:
            self._open.set()

    def answer(self):
        self._open.set()

    def answer_those_under_way(self):
        """Answer the reads the store has now; the next ones hang again."""
        answered, self._open = self._open, asyncio.Event()
        answered.set()

    async def sent(self, count):
        """Until the store was sent ``count`` reads in all; the limit only stops a test that would hang."""
        async with self._moved:
            await asyncio.wait_for(self._moved.wait_for(lambda: len(self.reads) == count), 5)

    async def deployments_artifact(self, org_id, project_id, version):
        self.reads.append((project_id, version))
        self.running += 1
        self.most = max(self.most, self.running)
        async with self._moved:
            self._moved.notify_all()
        try:
            await self._open.wait()
            return {**ARTIFACT, 'version': version}
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            self.running -= 1


class _AsyncioWith:
    """asyncio as one module sees it, with some names replaced; everything else is the real one."""

    def __init__(self, **names):
        self.__dict__.update(names)

    def __getattr__(self, name):
        return getattr(asyncio, name)


class _Limit:
    """
    A deploy's limit on its wait for a read, run out by the test instead of by real time.

    It replaces ``asyncio.wait`` for ``artifact_check`` alone: ``asked`` holds the limit each wait was given, and
    :meth:`passes` makes the waits under way run out, as the clock would once that many seconds went by.
    """

    def __init__(self, monkeypatch):
        self.asked, self._waits = [], []
        self._changed = asyncio.Condition()
        monkeypatch.setattr(artifact_check, 'asyncio', _AsyncioWith(wait=self._wait))

    async def _wait(self, tasks, timeout=None):
        out = asyncio.get_running_loop().create_future()
        self.asked.append(timeout)
        self._waits.append(out)
        async with self._changed:
            self._changed.notify_all()
        try:
            await asyncio.wait({*tasks, out}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self._waits.remove(out)
        done = {task for task in tasks if task.done()}
        return done, set(tasks) - done

    async def waiting(self, count):
        """Until ``count`` deploys wait for a read; the limit only stops a test that would hang."""
        async with self._changed:
            await asyncio.wait_for(self._changed.wait_for(lambda: len(self._waits) == count), 5)

    def passes(self):
        for out in self._waits:
            if not out.done():
                out.set_result(None)


def _long_ago():
    """The reads the store was sent so far count as late."""
    for key in artifact_check._sent:
        artifact_check._sent[key] -= artifact_check.LATE_AFTER_SECONDS + 1


async def _settled():
    """Let every task that can go on do so."""
    for _ in range(5):
        await asyncio.sleep(0)


# ==== the deploy command ===================================================


def _admin():
    info = _account_info()
    info.organization['permissions'] = ['org.admin']
    return info


INTERNAL = ['@me', '=team/team-1', '@org']


@pytest.mark.asyncio
@pytest.mark.parametrize('target', [*INTERNAL, '@public'])
@pytest.mark.parametrize(
    'error',
    [GONE, GONE_MEANWHILE, CHANGED, NO_JSON, NO_TEXT, NO_HASH],
    ids=['gone', 'gone, no from', 'changed', 'no JSON', 'no text', 'no sha256'],
)
async def test_a_version_whose_artifact_is_gone_or_changed_is_not_deployed(error, target, account_stub):  # noqa: F811
    account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready'}]
    account_stub.deployments_artifact.side_effect = error
    conn = _make_conn(_admin())

    with pytest.raises(ValueError) as refused:
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})

    assert str(refused.value) == (
        'Version 1 of acme.proj-1 cannot be deployed: its stored artifact is missing or is not what was published, '
        'so no run of it could start. Deploy another version, or add it again'
    )
    _nothing_moved(account_stub, conn)


def _nothing_moved(stub, conn):
    """The rung, its schedules, its history, the version's state and the watchers are as they were."""
    stub.deployments_deploy.assert_not_awaited()
    stub.set_artifact_state.assert_not_awaited()
    stub.audit.assert_not_awaited()
    conn._test_scheduler.sync.assert_not_called()
    conn._server.broadcast_server_event.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('error', [DOWN, BAD_CERTIFICATE, BAD_REPLY], ids=['down', 'certificate', 'reply'])
@pytest.mark.parametrize('target', [*INTERNAL, '@public'])
async def test_a_store_that_fails_to_answer_says_to_try_again(target, error, account_stub):  # noqa: F811
    account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready'}]
    account_stub.deployments_artifact.side_effect = error
    conn = _make_conn(_admin())

    with pytest.raises(ValueError, match=r'could not be read \(.*\); nothing was changed, try again'):
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})
    _nothing_moved(account_stub, conn)


@pytest.mark.asyncio
@pytest.mark.parametrize('target', [*INTERNAL, '@public'])
async def test_a_whole_version_is_deployed_after_one_read_of_its_artifact(target, account_stub):  # noqa: F811
    account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready'}]
    order = []
    read, move = account_stub.deployments_artifact, account_stub.deployments_deploy
    read.side_effect = lambda *_args: order.append('read') or ARTIFACT
    dep = move.return_value
    move.side_effect = lambda *_args: order.append('move') or dep

    await _make_conn(_admin())._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': target})

    assert order == ['read', 'move']


@pytest.mark.asyncio
async def test_a_session_that_ended_during_the_read_moves_nothing(account_stub):  # noqa: F811
    account_stub.deployments_versions.return_value = [{'version': 1, 'state': 'ready'}]
    conn = _make_conn(_admin())

    async def ended(*_args):
        conn._account_info = None
        return ARTIFACT

    account_stub.deployments_artifact.side_effect = ended
    with pytest.raises(Exception, match='session'):
        await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 1, 'teamId': '@me'})
    _nothing_moved(account_stub, conn)


@pytest.mark.asyncio
async def test_a_version_the_registry_does_not_hold_is_left_to_the_pointer_write(account_stub):  # noqa: F811
    """Its sentence is the registry's, also for one deleted while its artifact was read.

    The rail's read of the versions, after the artifact's, refuses it in the registry's own words
    (``FileDeploymentBackend.deploy``) before any pointer is written: a version published meanwhile
    never slips past the gate.
    """
    account_stub.deployments_versions.return_value = [{'version': 3}]
    account_stub.deployments_artifact.side_effect = StorageError('acme.proj-1 v9: not in the registry')
    account_stub.deployments_deploy.side_effect = StorageError('acme.proj-1 has no version 9')

    with pytest.raises(ValueError, match='version 9 is not published for acme.proj-1'):
        await _make_conn(_admin())._deploy_deploy({}, {'projectId': 'proj-1', 'version': 9, 'teamId': '@me'})
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('then', ['rollback', 'remove', 'disable', 'the same version'])
async def test_a_slow_deploy_never_undoes_what_was_done_meanwhile(then, account_stub, tmp_path):  # noqa: F811
    """The artifact of version 2 is slow; a later command on the same place is answered first."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    for number in (1, 2):
        await backend.publish('org-1', 'acme.p', {**ONE_SOURCE, 'description': str(number)}, actor)
        await backend.set_artifact_state('org-1', 'acme.p', number, 'ready', actor)
    account_stub.review_ladder = False
    account_stub.deployments_versions, account_stub.deployments_get = backend.versions, backend.get
    account_stub.deployments_deploy, account_stub.deployments_set_state = backend.deploy, backend.set_state
    account_stub.deployments_history = backend.history
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def artifact(org_id, project_id, version):
        if version == 2:
            reading.set()
            await go_on.wait()
        return await backend.artifact(org_id, project_id, version)

    account_stub.deployments_artifact = artifact
    conn, place = _make_conn(_account_info()), {'projectId': 'p', 'teamId': '=team/team-1'}
    await conn._deploy_deploy({}, {**place, 'version': 1})
    slow = asyncio.create_task(conn._deploy_deploy({}, {**place, 'version': 2}))
    await asyncio.wait_for(reading.wait(), 5)

    if then == 'rollback':
        await conn._deploy_deploy({}, {**place, 'version': 1})
    elif then == 'remove':
        await conn._deploy_remove({}, place)
    elif then == 'disable':
        await conn._deploy_disable({}, place)
    else:
        await backend.deploy('org-1', '=team/team-1', 'acme.p', 2, actor)
    go_on.set()

    if then in ('rollback', 'remove'):
        stands = 'it is at version 1 now' if then == 'rollback' else 'it was removed'
        with pytest.raises(ValueError, match=f'{stands}, and this request changed nothing'):
            await slow
    else:
        await slow
    served = await backend.get('org-1', '=team/team-1', 'acme.p')
    assert (served and (served['version'], served['state'])) == {
        'rollback': (1, 'enabled'),
        'remove': None,
        'disable': (2, 'disabled'),
        'the same version': (2, 'enabled'),
    }[then]


@pytest.mark.asyncio
async def test_a_rollback_made_at_the_same_clock_reading_as_the_deploy_it_returns_to_still_refuses_the_slow_deploy(
    account_stub,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """A clock steps (by up to 15.6 ms on Windows; by a second in a database column), so two moves can share a reading."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    for number in (1, 2):
        await backend.publish('org-1', 'acme.p', {**ONE_SOURCE, 'description': str(number)}, actor)
        await backend.set_artifact_state('org-1', 'acme.p', number, 'ready', actor)
    account_stub.review_ladder = False
    account_stub.deployments_versions, account_stub.deployments_get = backend.versions, backend.get
    account_stub.deployments_deploy, account_stub.deployments_history = backend.deploy, backend.history
    reading, go_on = asyncio.Event(), asyncio.Event()

    async def artifact(org_id, project_id, version):
        if version == 2:
            reading.set()
            await go_on.wait()
        return await backend.artifact(org_id, project_id, version)

    account_stub.deployments_artifact = artifact
    conn, place = _make_conn(_account_info()), {'projectId': 'p', 'teamId': '=team/team-1'}
    # Every deploy from here on is stamped with one and the same reading (the backend reads no other clock)
    monkeypatch.setattr(deployment_backend, 'time', SimpleNamespace(time=lambda: 1_800_000_000.0))
    await conn._deploy_deploy({}, {**place, 'version': 1})
    slow = asyncio.create_task(conn._deploy_deploy({}, {**place, 'version': 2}))
    await asyncio.wait_for(reading.wait(), 5)
    await conn._deploy_deploy({}, {**place, 'version': 1})
    go_on.set()

    with pytest.raises(ValueError, match='it is at version 1 now, and this request changed nothing'):
        await slow
    assert (await backend.get('org-1', '=team/team-1', 'acme.p'))['version'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('look', ['first', 'last'])
async def test_a_redeploy_of_the_served_version_during_a_look_still_refuses_the_slow_deploy(
    look,
    account_stub,  # noqa: F811
    tmp_path,
):
    """A look reads the history and the deployment one after the other; a move may land between the two reads."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    for number in (1, 2):
        await backend.publish('org-1', 'acme.p', {**ONE_SOURCE, 'description': str(number)}, actor)
        await backend.set_artifact_state('org-1', 'acme.p', number, 'ready', actor)
    account_stub.review_ladder = False
    account_stub.deployments_versions, account_stub.deployments_artifact = backend.versions, backend.artifact
    account_stub.deployments_deploy, account_stub.deployments_history = backend.deploy, backend.history
    account_stub.deployments_get = backend.get
    conn, place = _make_conn(_account_info()), {'projectId': 'p', 'teamId': '=team/team-1'}
    await conn._deploy_deploy({}, {**place, 'version': 1})
    asked = []

    async def history(org_id, project_id, team_id=None, list_args=None):
        # A look asks for the last move twice. The other request lands right after the first of the two answers
        rows = await backend.history(org_id, project_id, team_id, list_args)
        if (list_args or {}).get('filters') == {'action': artifact_check.MOVES}:
            asked.append(len(asked))
            if asked[-1] == {'first': 0, 'last': 2}[look]:
                await backend.deploy('org-1', '=team/team-1', 'acme.p', 1, actor)
        return rows

    account_stub.deployments_history = history
    with pytest.raises(ValueError, match='it is at version 1 now, and this request changed nothing'):
        await conn._deploy_deploy({}, {**place, 'version': 2})
    assert (await backend.get('org-1', '=team/team-1', 'acme.p'))['version'] == 1


@pytest.mark.asyncio
async def test_a_removal_while_the_readme_is_read_is_not_undone(account_stub, tmp_path, monkeypatch):  # noqa: F811
    """The README is read from the store too, so the deploy's last look at its place comes after it."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    for number in (1, 2):
        await backend.publish('org-1', 'acme.p', {**ONE_SOURCE, 'description': str(number)}, actor)
        await backend.set_artifact_state('org-1', 'acme.p', number, 'ready', actor)
    account_stub.review_ladder = False
    account_stub.deployments_versions, account_stub.deployments_get = backend.versions, backend.get
    account_stub.deployments_deploy, account_stub.deployments_artifact = backend.deploy, backend.artifact
    account_stub.deployments_set_state, account_stub.deployments_history = backend.set_state, backend.history
    conn, place = _make_conn(_account_info()), {'projectId': 'p', 'teamId': '=team/team-1'}
    await conn._deploy_deploy({}, {**place, 'version': 1})

    async def removed_meanwhile(*_args):
        await conn._deploy_remove({}, place)

    monkeypatch.setattr(cmd_pipe, 'version_readme_refusal', removed_meanwhile)
    with pytest.raises(ValueError, match='it was removed, and this request changed nothing'):
        await conn._deploy_deploy({}, {**place, 'version': 2})
    assert await backend.get('org-1', '=team/team-1', 'acme.p') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('then', ['deployed', 'removed'])
async def test_a_change_after_the_last_look_is_overwritten_as_before(then, account_stub, tmp_path):  # noqa: F811
    """The registry's pointer write takes no "only if still at": what lands after the deploy's last look is undone."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    for number in (1, 2, 3):
        await backend.publish('org-1', 'acme.p', {**ONE_SOURCE, 'description': str(number)}, actor)
        await backend.set_artifact_state('org-1', 'acme.p', number, 'ready', actor)
    account_stub.review_ladder = False
    account_stub.deployments_versions, account_stub.deployments_get = backend.versions, backend.get
    account_stub.deployments_artifact, account_stub.deployments_set_state = backend.artifact, backend.set_state
    account_stub.deployments_deploy = backend.deploy
    conn, place = _make_conn(_account_info()), {'projectId': 'p', 'teamId': '=team/team-1'}
    await conn._deploy_deploy({}, {**place, 'version': 1})

    async def late(*args):
        # Another request lands after the deploy's last look, before the registry's write
        if then == 'deployed':
            await backend.deploy('org-1', '=team/team-1', 'acme.p', 3, actor)
        else:
            await backend.set_state('org-1', '=team/team-1', 'acme.p', 'removed', actor)
        return await backend.deploy(*args)

    account_stub.deployments_deploy = late
    await conn._deploy_deploy({}, {**place, 'version': 2})

    served = await backend.get('org-1', '=team/team-1', 'acme.p')
    assert (served['version'], served['state']) == (2, 'enabled')
    rows = (await backend.history('org-1', 'acme.p', '=team/team-1', {'page': 1, 'page_size': 2}))['rows']
    assert [(row['action'], row.get('version')) for row in rows] == [
        ('rollback', 2) if then == 'deployed' else ('deploy', 2),
        ('deploy', 3) if then == 'deployed' else ('remove', 1),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'then', ['deployed and removed', 'deployed, removed and another line', 'another line', 'nothing']
)
@pytest.mark.parametrize('earlier', ['never used', 'removed before'])
@pytest.mark.parametrize('command', ['deploy', 'deploy to the store', 'one-step add'])
async def test_a_place_deployed_and_removed_during_the_read_stays_removed(
    command,
    earlier,
    then,
    account_stub,  # noqa: F811
    tmp_path,
):
    """It reads as empty before and after; only the line the removal left in the registry's history tells."""
    backend = FileDeploymentBackend(FilesystemStore(f'filesystem://{tmp_path}'))
    actor = {'userId': 'user-1', 'display': 'A', 'email': 'a@example.com'}
    rung = '=team/team-1' if command == 'deploy' else '@public'
    for number in (1, 2):
        await backend.publish(
            'org-1', 'acme.proj-1', {**ARTIFACT, 'components': [HOOK], 'description': str(number)}, actor
        )
        await backend.set_artifact_state('org-1', 'acme.proj-1', number, 'ready', actor)

    async def deployed_and_removed():
        await backend.deploy('org-1', rung, 'acme.proj-1', 1, actor)
        await backend.set_state('org-1', rung, 'acme.proj-1', 'removed', actor)

    async def artifact(*args):
        if 'removed' in then:
            await deployed_and_removed()
        if 'another line' in then:
            await backend.history_append('org-1', 'acme.proj-1', 'reply', actor, 1)
        return await backend.artifact(*args)

    if earlier == 'removed before':
        await deployed_and_removed()
    account_stub.review_ladder = False
    account_stub.deployments_publish.return_value = account_stub.set_artifact_state.return_value = {'version': 2}
    account_stub.deployments_versions, account_stub.deployments_get = backend.versions, backend.get
    account_stub.deployments_deploy, account_stub.deployments_history = backend.deploy, backend.history
    account_stub.deployments_artifact = artifact
    conn = _make_conn(_admin())

    async def asked():
        if command == 'one-step add':
            pipe = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}
            return await conn._deploy_add_pipe({}, {'pipeline': pipe, 'deployTo': rung})
        return await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 2, 'teamId': rung})

    if 'removed' not in then:
        await asked()
        assert (await backend.get('org-1', rung, 'acme.proj-1'))['version'] == 2
    else:
        with pytest.raises(ValueError, match='it was removed, and '):
            await asked()
        assert await backend.get('org-1', rung, 'acme.proj-1') is None


@pytest.mark.asyncio
@pytest.mark.parametrize('command', ['_deploy_remove', '_deploy_disable'])
async def test_a_rung_on_a_broken_version_can_still_be_taken_down(command, account_stub):  # noqa: F811
    account_stub.deployments_artifact.side_effect = GONE
    conn = _make_conn(_admin())
    await getattr(conn, command)({}, {'projectId': 'proj-1', 'teamId': '@me'})
    account_stub.deployments_set_state.assert_awaited_once()
    account_stub.deployments_artifact.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_one_step_add_to_the_store_says_the_version_stands(account_stub):  # noqa: F811
    account_stub.review_ladder = False
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]
    account_stub.deployments_artifact.side_effect = DOWN
    conn = _make_conn(_admin())
    pipe = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}

    with pytest.raises(ValueError, match='it was added and not deployed, so deploy version 3'):
        await conn._deploy_add_pipe({}, {'pipeline': pipe, 'deployTo': '@public'})
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_slow_one_step_add_never_undoes_what_was_done_meanwhile(account_stub):  # noqa: F811
    """While the gate of the store reads the new version 3, the publication moves from version 1 to 2."""
    served = {'version': 1, 'deployedAt': 'then'}
    account_stub.review_ladder = False
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]
    account_stub.deployments_get.side_effect = lambda *_args: dict(served)

    async def read_then_moved(*_args):
        served.update(version=2, deployedAt='now')
        return {**ONE_SOURCE}

    account_stub.deployments_artifact.side_effect = read_then_moved
    pipe = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}
    with pytest.raises(ValueError, match='now, and version 3 was added and not deployed. Deploy it if'):
        await _make_conn(_admin())._deploy_add_pipe({}, {'pipeline': pipe, 'deployTo': '@public'})
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('target', INTERNAL)
async def test_a_one_step_add_to_any_place_but_the_store_deploys_without_either_check(target, account_stub):  # noqa: F811
    """The deploy docs say so: the same request stored the artifact a moment before (decisions 13 and 23)."""
    account_stub.review_ladder = False
    account_stub.deployments_publish.return_value = account_stub.set_artifact_state.return_value = {'version': 3}
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]
    account_stub.deployments_artifact.side_effect = GONE
    pipe = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}

    await _make_conn(_admin())._deploy_add_pipe({}, {'pipeline': pipe, 'deployTo': target})

    account_stub.deployments_deploy.assert_awaited_once()
    account_stub.deployments_artifact.assert_not_awaited()
    account_stub.deployments_get.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('target', [*INTERNAL, '@public'])
async def test_a_place_that_moved_during_the_read_stays_on_every_rung(target, account_stub):  # noqa: F811
    served = {'version': 1, 'deployedAt': 'then'}
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]
    account_stub.deployments_get.side_effect = lambda *_args: dict(served)

    async def read_then_moved(*_args):
        served.update(version=2, deployedAt='now')
        return {**ONE_SOURCE}

    account_stub.deployments_artifact.side_effect = read_then_moved
    with pytest.raises(ValueError, match='it is at version 2 now, and this request changed nothing'):
        await _make_conn(_admin())._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': target})
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('command', ['deploy', 'one-step add'])
async def test_a_session_that_ends_during_the_last_look_moves_nothing(command, account_stub):  # noqa: F811
    account_stub.review_ladder = False
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]
    account_stub.deployments_artifact.return_value = {**ONE_SOURCE}
    conn, looks = _make_conn(_admin()), []

    async def ends_at_the_second(*_args):
        looks.append(1)
        if len(looks) == 2:
            conn._account_info = None
        return {'version': 1, 'deployedAt': 'then'}

    account_stub.deployments_get.side_effect = ends_at_the_second
    pipe = {'schema': 2, 'project_id': 'proj-1', 'name': 'P', 'components': []}
    with pytest.raises(Exception, match='session'):
        if command == 'deploy':
            await conn._deploy_deploy({}, {'projectId': 'proj-1', 'version': 3, 'teamId': '@public'})
        else:
            await conn._deploy_add_pipe({}, {'pipeline': pipe, 'deployTo': '@public'})
    assert len(looks) == 2
    account_stub.deployments_deploy.assert_not_awaited()


# ==== a store that does not answer =========================================


@pytest.mark.asyncio
async def test_a_deploy_stops_waiting_and_never_cancels_the_read(monkeypatch):
    """A cancelled read that waits for a file's lock can stop the server's loop."""
    limit, store = _Limit(monkeypatch), _Store(hangs=True)
    deploy = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1))
    await limit.waiting(1)
    limit.passes()

    with pytest.raises(ValueError, match='could not be read within 30 seconds; nothing was changed, try again'):
        await deploy
    # It waited no longer than the half minute it promises
    assert limit.asked == [artifact_check.ARTIFACT_WAIT_SECONDS]

    await _settled()
    assert store.running == 1 and not store.cancelled
    # It ends by itself, and the next deploy reads again
    store.answer()
    await _settled()
    assert store.running == 0 and artifact_check._reads == artifact_check._sent == {}
    assert (await require_whole_artifact(store, 'org-1', 'acme.a', 1))['version'] == 1
    assert len(store.reads) == 2


@pytest.mark.asyncio
async def test_a_deploy_stops_waiting_for_a_registry_asked_about_a_failed_read(monkeypatch):
    """The question comes after the read failed, and has no more time than the read; one is asked for all who share."""
    limit, answer, asking, asked = _Limit(monkeypatch), asyncio.Event(), asyncio.Event(), []

    async def versions(*args):
        asked.append(args)
        asking.set()
        await answer.wait()
        return []

    store = SimpleNamespace(deployments_artifact=AsyncMock(side_effect=DOWN), deployments_versions=versions)
    deploys = [asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1)) for _ in range(3)]
    await limit.waiting(3)
    await asyncio.wait_for(asking.wait(), 5)
    limit.passes()
    ended, _waiting = await asyncio.wait(deploys, timeout=5)
    for deploy in deploys:
        deploy.cancel()

    assert len(ended) == 3 and asked == [('org-1', 'acme.a')]
    for deploy in ended:
        with pytest.raises(ValueError, match='could not be read within 30 seconds; nothing was changed, try again'):
            deploy.result()
    # The question is not cancelled either, and its answer serves the deploys that wait then
    late = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1))
    await _settled()
    answer.set()
    assert await late is None and len(asked) == 1
    await _settled()
    assert artifact_check._reads == artifact_check._sent == {}


@pytest.mark.asyncio
async def test_a_deploy_that_is_cancelled_leaves_the_read_to_the_others():
    store = _Store(hangs=True)
    first = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1))
    second = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1))
    await _settled()

    first.cancel()
    await _settled()
    store.answer()

    assert (await second)['version'] == 1 and not store.cancelled
    assert store.reads == [('acme.a', 1)]


@pytest.mark.asyncio
async def test_deploys_of_one_version_share_a_read_and_of_several_take_turns():
    """At most two reads at a time, so the worker threads stay free for every other read of the store."""
    store = _Store(hangs=True)
    names = ['acme.a'] * 5 + ['acme.b', 'acme.c', 'acme.d']
    deploys = [asyncio.create_task(require_whole_artifact(store, 'org-1', name, 1)) for name in names]
    await _settled()
    assert store.running == artifact_check.MAX_READS == 2

    store.answer()
    await asyncio.gather(*deploys)
    assert store.most == 2 and sorted(name for name, _version in store.reads) == sorted(set(names))


@pytest.mark.asyncio
async def test_a_read_is_shared_by_the_deploys_of_one_version_of_one_org_only():
    async def named(org_id, project_id, version):
        await asyncio.sleep(0)
        return (org_id, project_id, version)

    store = SimpleNamespace(deployments_artifact=named)
    wanted = [('org-1', 'acme.a', 1), ('org-2', 'acme.a', 1), ('org-1', 'acme.a', 2), ('org-1', 'acme.b', 1)]
    assert await asyncio.gather(*(require_whole_artifact(store, *one) for one in wanted)) == wanted


@pytest.mark.asyncio
async def test_a_read_that_failed_is_made_again_for_the_next_deploy():
    versions = AsyncMock(return_value=[{'version': 1}])
    store = SimpleNamespace(deployments_artifact=AsyncMock(side_effect=[DOWN, ARTIFACT]), deployments_versions=versions)

    with pytest.raises(ValueError, match='could not be read'):
        await require_whole_artifact(store, 'org-1', 'acme.a', 1)
    assert await require_whole_artifact(store, 'org-1', 'acme.a', 1) == ARTIFACT


def test_a_deploy_waits_half_a_minute_at_most():
    assert artifact_check.ARTIFACT_WAIT_SECONDS == 30 and artifact_check.LATE_AFTER_SECONDS == 10


@pytest.mark.asyncio
async def test_once_the_store_is_late_a_deploy_of_another_version_is_refused_at_once(monkeypatch):
    limit, store = _Limit(monkeypatch), _Store(hangs=True)
    waiting = [asyncio.create_task(require_whole_artifact(store, 'org-1', name, 1)) for name in ('acme.a', 'acme.b')]
    await store.sent(2)
    _long_ago()

    with pytest.raises(ValueError, match='the store does not answer; nothing was changed, try again'):
        await asyncio.wait_for(require_whole_artifact(store, 'org-1', 'acme.c', 1), 5)
    # At once: it neither waited nor asked the store
    assert len(limit.asked) == 2 and len(store.reads) == 2

    store.answer()
    await asyncio.gather(*waiting)
    # Once they ended it is read again
    assert (await require_whole_artifact(store, 'org-1', 'acme.c', 1))['version'] == 1


@pytest.mark.asyncio
async def test_once_the_store_is_late_no_deploy_joins_a_read_that_waits_its_turn(monkeypatch):
    """It would wait as long as one of any other version, behind the same two; one under way is still shared."""
    limit, store = _Limit(monkeypatch), _Store(hangs=True)
    names = ('acme.a', 'acme.b', 'acme.queued')
    waiting = [asyncio.create_task(require_whole_artifact(store, 'org-1', name, 1)) for name in names]
    await store.sent(2)
    await limit.waiting(3)
    _long_ago()

    with pytest.raises(ValueError, match='the store does not answer'):
        await asyncio.wait_for(require_whole_artifact(store, 'org-1', 'acme.queued', 1), 5)
    # At once: it did not wait behind the late reads
    assert len(limit.asked) == 3
    shared = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 1))
    await _settled()
    assert not shared.done()

    store.answer()
    assert [one['version'] for one in await asyncio.gather(*waiting, shared)] == [1] * 4
    assert len(store.reads) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('late', [False, True], ids=['no answer in time', 'already late'])
async def test_a_one_step_add_is_told_its_version_stands_when_the_store_hangs(late, monkeypatch):
    limit, store = _Limit(monkeypatch), _Store(hangs=True)
    if late:
        names = ('acme.b', 'acme.c')
        reads = [asyncio.create_task(require_whole_artifact(store, 'org-1', name, 1)) for name in names]
        await store.sent(2)
        await limit.waiting(2)
        limit.passes()
        await asyncio.gather(*reads, return_exceptions=True)
        _long_ago()

    added = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.a', 3, added=True))
    if not late:
        await limit.waiting(1)
        limit.passes()
    with pytest.raises(ValueError, match='; it was added and not deployed, so deploy version 3'):
        await asyncio.wait_for(added, 5)
    store.answer()
    await _settled()


@pytest.mark.asyncio
async def test_a_read_that_ends_with_the_server_is_forgotten_quietly():
    """The loop cancels its tasks when it closes; asking such a task for its failure raises."""
    loud = []
    asyncio.get_running_loop().set_exception_handler(lambda _loop, context: loud.append(context))
    deploy = asyncio.create_task(require_whole_artifact(_Store(hangs=True), 'org-1', 'acme.a', 1))
    await _settled()

    for read in list(artifact_check._reads.values()):
        read.cancel()
    await asyncio.gather(deploy, return_exceptions=True)
    await _settled()

    assert artifact_check._reads == artifact_check._sent == {} and loud == []


@pytest.mark.asyncio
async def test_one_late_read_does_not_stop_deploys_of_other_versions():
    slow, fast = _Store(hangs=True), _Store()
    waiting = asyncio.create_task(require_whole_artifact(slow, 'org-1', 'acme.a', 1))
    await _settled()
    _long_ago()

    assert (await require_whole_artifact(fast, 'org-1', 'acme.b', 1))['version'] == 1
    slow.answer()
    await waiting


@pytest.mark.asyncio
async def test_many_deploys_at_once_are_not_refused_while_the_store_answers(monkeypatch):
    """A read that waits for its turn says nothing of the store, however long it waits."""
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(artifact_check, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    store = _Store(hangs=True)
    deploys = [asyncio.create_task(require_whole_artifact(store, 'org-1', f'acme.p{n}', 1)) for n in range(40)]
    for turn in range(1, 11):
        await store.sent(2 * turn)
        # The two reads under way answer before they are late
        clock.now += artifact_check.LATE_AFTER_SECONDS - 1
        store.answer_those_under_way()
    await store.sent(22)
    # Eighteen deploys still wait their turn, for 90 seconds now
    assert store.running == 2 and not all(deploy.done() for deploy in deploys)

    last = asyncio.create_task(require_whole_artifact(store, 'org-1', 'acme.last', 1))
    await _settled()
    assert not last.done()
    store.answer()
    assert await last == {**ARTIFACT, 'version': 1}
    assert await asyncio.gather(*deploys) == [{**ARTIFACT, 'version': 1}] * 40


@pytest.mark.asyncio
async def test_a_failure_is_told_to_every_deploy_that_shared_the_read():
    store = SimpleNamespace(deployments_artifact=AsyncMock(side_effect=CHANGED))

    results = await asyncio.gather(
        *(require_whole_artifact(store, 'org-1', 'acme.a', 1) for _ in range(3)), return_exceptions=True
    )

    assert store.deployments_artifact.await_count == 1
    assert all(isinstance(result, ValueError) and 'cannot be deployed' in str(result) for result in results)
