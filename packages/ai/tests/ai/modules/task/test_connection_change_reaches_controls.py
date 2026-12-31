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

"""A connection's write, through the credentials command, reaches the live controls that run on it.

A node fetches its connection once, when its IGlobal starts, and keeps it
until that IGlobal ends. So a rotated or disabled connection reaches a running
pipeline only when the server retires the IGlobals built on the old value: the
engine running the control is told to end every slot of it, and the next
request builds a fresh one, whose fetch reads the row as it is now.

These cases drive the whole path end to end, with nothing between the two
halves stood in: the real ``rrext_credentials`` command against the OSS file
keyring, on a connection whose server is a real ``TaskServer`` holding one
live control on the row written. Only the engine's side is recorded (its
``release_globals``), as the global key tests record it.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any, List, Tuple

import pytest

from ai.modules.task.task_credentials import NodeCredential, NodeScopes
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.types import EngineState

from . import test_task_engine_sharing as sharing
from .commands import test_cmd_credentials as credentials
from .commands.test_cmd_credentials import ROTATED, _call, _conn, _create_args, _no_secret
from .test_task_engine_sharing import _pipeline, _server, _start

# The fixtures the two halves are built with, under their own names
catalog = sharing.catalog
engines = sharing.engines
file_keyring = credentials.file_keyring

#: The connection id the control's resolved value carries: any 32 hex digits, since only its presence is read.
CONNECTION = 'c' * 32

# =============================================================================
# HELPERS
# =============================================================================


class _Released(list):
    """Every ``release`` the server sends, as ``(engine, control key)``, and beside them the key each named."""

    def __init__(self) -> None:
        super().__init__()
        #: The ``global_key`` each release named, in order (None: every configuration of the control)
        self.keys: List[Any] = []


@pytest.fixture
def released(monkeypatch) -> List[Tuple[TaskEngine, str]]:
    """Record every ``release`` the server sends in place of the frame, so no engine process is needed.

    Returns:
        The releases as ``(engine, control key)``, in order; ``.keys`` holds the global key each named.
    """
    sent = _Released()

    async def release(self, control_id, global_key=None):
        sent.append((self, control_id))
        sent.keys.append(global_key)
        return True

    monkeypatch.setattr(TaskEngine, 'release_globals', release)
    return sent


async def _drain(ts) -> None:
    """Let every release the server put in the background reach its engine."""
    while ts._release_tasks:
        await asyncio.gather(*list(ts._release_tasks))
        # A finished task leaves the set by its done callback: one turn of the loop runs it
        await asyncio.sleep(0)


async def _live_control_on(ts, ring, row_id: str, project_id: str = 'docBrain'):
    """Start one control and resolve its prompt onto ``row_id``, as a start on that connection would.

    The value is built by hand in the shape a start gives it (the node, the control, the type and the connection's
    id), so the case reads nothing a later version added to it.

    Args:
        ts: The task server.
        ring: The keyring holding the row.
        row_id: The row the control's prompt runs on.
        project_id: The pipeline's project: another one starts another control.

    Returns:
        The control, its global key computed from that value, on a running engine.
    """
    control = await _start(ts, _pipeline(project_id=project_id))
    account = ring.get(row_id)
    value = {
        'node': 'prompt_1',
        'control': control.control_id,
        'type': account.provider,
        'connection': CONNECTION,
    }
    control.credentials = {'prompt_1': NodeCredential(account, NodeScopes(), value)}
    control.refresh_global_key()
    # The release path sends nothing to an engine that is not running: the case needs one that is
    assert control.task is not None and control.task.state is EngineState.RUNNING
    return control


# =============================================================================
# A WRITE OF THE ROW REACHES THE CONTROL
# =============================================================================


@pytest.mark.asyncio
async def test_a_rotated_connection_releases_the_old_iglobals_of_a_live_control_on_it(
    catalog, engines, file_keyring, released
):
    """A secret rotation through the command releases every IGlobal of the control on the row.

    Without the release the control's IGlobal keeps the secret it fetched before the rotation for as long as the
    engine keeps the slot, so the rotation never reaches the running pipeline.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    engine = control.task

    # A rotation alone: the key moves and nothing else about the connection does
    # The destination is the one the connection was created with: a new key must say where it goes
    destination = {'url': _create_args()['fields']['url']}
    body = await _call(
        conn, 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination=destination
    )
    await _drain(ts)

    # The engine was told to end every slot of this control (None: every configuration, every caller's)
    assert released == [(engine, control.key)] and released.keys == [None]
    assert body['released'] == 1
    _no_secret(body)


@pytest.mark.asyncio
async def test_a_rotation_reaches_a_live_control_on_a_keyring_that_keeps_no_revision(
    catalog, engines, file_keyring, released, monkeypatch
):
    """A keyring whose rows carry no revision (the hosted one today): the rotation still ends the control's IGlobal.

    Nothing about the control's resolved value moves on such a keyring, so a release that waited for its key to
    change would send nothing while the reply counted the control as released.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    engine = control.task
    # The keyring answers the row with no revision, as a keyring that keeps none does
    read = file_keyring.get
    monkeypatch.setattr(file_keyring, 'get', lambda row_id: replace(read(row_id), revision=''))

    destination = {'url': _create_args()['fields']['url']}
    body = await _call(
        conn, 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination=destination
    )
    await _drain(ts)

    # The control's own slot is among those ended, and the count says what was sent
    assert released == [(engine, control.key)]
    assert body['released'] == 1
    _no_secret(body)


@pytest.mark.asyncio
async def test_a_disabled_connection_releases_the_old_iglobals_of_a_live_control_on_it(
    catalog, engines, file_keyring, released
):
    """Disabling the row through the command releases every IGlobal of the control on it.

    A disabled connection is one whose key must stop being used: an IGlobal kept past the disable would go on
    sending it.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    engine = control.task

    body = await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert body['status'] == 'disabled'
    assert released == [(engine, control.key)] and released.keys == [None]


@pytest.mark.asyncio
async def test_a_disabled_connection_stops_a_live_control_whose_work_holds_the_old_key(
    catalog, engines, file_keyring, released, monkeypatch
):
    """Disabling the row ends a control whose request under way still runs on the IGlobal holding the old key.

    The release retires the slot only when its last binding lets go: work under way keeps it, and with it the key a
    disable must stop. The server stops that control instead of letting the work finish on the revoked key.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    # A request is running through the control: its IGlobal is held until that request ends
    control.inflight = 1

    stopped: List[Tuple[str, str]] = []

    async def stop_task(key, reason='user'):
        stopped.append((key, reason))
        return True

    monkeypatch.setattr(ts, 'stop_task', stop_task)

    body = await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert body['status'] == 'disabled'
    assert stopped == [(control.key, 'connection revoked')]


# =============================================================================
# WHAT THE REPLY COUNTS
# =============================================================================


@pytest.mark.asyncio
async def test_a_control_whose_engine_is_not_running_is_not_counted_as_released(
    catalog, engines, file_keyring, released, monkeypatch
):
    """An engine that is stopping holds no IGlobal to end: nothing is sent to it, and the reply counts nothing.

    A count of a release that was never sent would tell the person rotating the key that a pipeline was reached
    when it was not.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    monkeypatch.setattr(control.task, 'state', EngineState.STOPPING)

    destination = {'url': _create_args()['fields']['url']}
    body = await _call(
        conn, 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination=destination
    )
    await _drain(ts)

    assert body['released'] == 0 and body['stillHeld'] == 0
    assert released == []


@pytest.mark.asyncio
async def test_a_control_that_cannot_be_counted_leaves_every_other_control_on_the_row_reached(
    catalog, engines, file_keyring, released, monkeypatch
):
    """One control on the row whose state cannot be read: the others are still released and counted.

    A failure on one control must not leave every later control on the row running on the old secret.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    broken = await _live_control_on(ts, file_keyring, created['id'])
    fine = await _live_control_on(ts, file_keyring, created['id'], project_id='docBrainOther')
    assert broken.key != fine.key

    # Reading whether the first control's work holds its IGlobal fails, for that control alone
    bindings_of = broken.task.bindings_of

    def unreadable(key):
        if key == broken.key:
            raise RuntimeError('unreadable')
        return bindings_of(key)

    monkeypatch.setattr(broken.task, 'bindings_of', unreadable)

    destination = {'url': _create_args()['fields']['url']}
    body = await _call(
        conn, 'update', credentialId=created['id'], secretFields={'apikey': ROTATED}, destination=destination
    )
    await _drain(ts)

    # Both controls' engines were told, the unreadable one included, and the reply counts both
    assert sorted(key for _, key in released) == sorted([broken.key, fine.key])
    assert body['released'] == 2


# =============================================================================
# A REVOCATION NOTHING ELSE WOULD RETIRE
# =============================================================================


def _recorded_stops(ts, monkeypatch) -> List[Tuple[str, str]]:
    """Every ``stop_task`` the server starts, as ``(control key, reason)``, recorded in place of the stop."""
    stopped: List[Tuple[str, str]] = []

    async def stop_task(key, reason='user'):
        stopped.append((key, reason))
        return True

    monkeypatch.setattr(ts, 'stop_task', stop_task)
    return stopped


@pytest.mark.asyncio
async def test_a_disable_stops_a_listener_whose_engine_is_still_starting(
    catalog, engines, file_keyring, released, monkeypatch
):
    """A self-driven source fetches its connection while its engine starts, before it can be told of a release.

    Disabled in that window, the connection's secret would stay with the source once it finished starting.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    monkeypatch.setattr(control.task, 'self_driven', True)
    monkeypatch.setattr(control.task, 'state', EngineState.STARTING)
    stopped = _recorded_stops(ts, monkeypatch)

    body = await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert body['status'] == 'disabled'
    assert stopped == [(control.key, 'connection revoked')]


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['delete', 'disable'])
async def test_a_revocation_ends_an_idle_live_control_on_the_row(
    catalog, engines, file_keyring, released, monkeypatch, how
):
    """No request is under way: the control still goes, and the reply counts it ended.

    Kept, its next request would build an IGlobal whose fetch is refused, and so would every one after it.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    stopped = _recorded_stops(ts, monkeypatch)

    if how == 'delete':
        body = await _call(conn, 'delete', credentialId=created['id'])
    else:
        body = await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert stopped == [(control.key, 'connection revoked')]
    assert (body['released'], body['stillHeld'], body['ended']) == (1, 0, 1)


@pytest.mark.asyncio
async def test_a_disable_stops_a_control_whose_engine_could_not_be_told(catalog, engines, file_keyring, monkeypatch):
    """The release frame failed (the engine's data channel): the revoked secret's slots would stay, so the control goes.

    The control holds no work: only the failed release makes it a stop.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])

    async def release_fails(self, control_id, global_key=None):
        return False

    monkeypatch.setattr(TaskEngine, 'release_globals', release_fails)
    stopped = _recorded_stops(ts, monkeypatch)

    body = await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert body['status'] == 'disabled'
    assert stopped == [(control.key, 'connection revoked')]


# =============================================================================
# ANOTHER CALLER'S OWN CONNECTION
# =============================================================================


async def _control_another_caller_fetched_for(ts, conn, ring):
    """A live control on one connection, and another caller's own connection its fetch was served (recorded).

    Returns:
        The control and the other caller's row id.
    """
    mine = await _call(conn, 'create', **_create_args())
    theirs = await _call(conn, 'create', **_create_args(name='their-vectors'))
    control = await _live_control_on(ts, ring, mine['id'])
    # What a fetch served to another caller on their own row leaves on the control (node_credentials)
    control.caller_rows = {theirs['id']}
    return control, theirs['id']


@pytest.mark.asyncio
async def test_a_rotation_of_another_callers_own_connection_releases_the_control_they_called(
    catalog, engines, file_keyring, released
):
    """A caller ran someone else's control on their own connection: rotating it ends the IGlobal built on it.

    The control's credentials name only its own row, so the caller's row is found through what their fetch recorded.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    control, theirs = await _control_another_caller_fetched_for(ts, conn, file_keyring)

    destination = {'url': _create_args()['fields']['url']}
    body = await _call(conn, 'update', credentialId=theirs, secretFields={'apikey': ROTATED}, destination=destination)
    await _drain(ts)

    assert released == [(control.task, control.key)] and released.keys == [None]
    assert body['released'] == 1


@pytest.mark.asyncio
async def test_a_disable_of_another_callers_own_connection_releases_the_control_and_stops_nothing(
    catalog, engines, file_keyring, released, monkeypatch
):
    """Their connection is revoked, not the control's: the IGlobal built on it goes, and the control keeps running.

    The control holds work (a request under way), which a revocation of its own row would stop.
    """
    ts = _server()
    conn = _conn()
    conn._server = ts
    control, theirs = await _control_another_caller_fetched_for(ts, conn, file_keyring)
    control.inflight = 1
    stopped = _recorded_stops(ts, monkeypatch)

    body = await _call(conn, 'update', credentialId=theirs, status='disabled')
    await _drain(ts)

    assert released == [(control.task, control.key)] and released.keys == [None]
    assert stopped == []
    assert body['released'] == 1 and body['ended'] == 0


@pytest.mark.asyncio
async def test_use_after_the_name_finds_another_row_restarts_the_control_on_it_instead_of_reusing_the_old_row(
    catalog, engines, file_keyring, released, monkeypatch
):
    """When a node's connection name now finds another row (one added at a nearer level), use() puts it in place."""
    import ai.modules.task.task_server as ts_mod

    ts = _server()
    conn = _conn()
    conn._server = ts
    first_row = await _call(conn, 'create', **_create_args(name='old-key'))
    second_row = await _call(conn, 'create', **_create_args(name='new-key'))

    chosen = {'row_id': first_row['id']}

    async def fake_resolve(ctrl, told=None, *, record=True):
        account = file_keyring.get(chosen['row_id'])
        ctrl.credentials = {
            'prompt_1': NodeCredential(
                account,
                NodeScopes(),
                {
                    'node': 'prompt_1',
                    'control': ctrl.control_id,
                    'type': account.provider,
                    'scopes': [],
                    'connection': CONNECTION,
                },
            )
        }

    monkeypatch.setattr(ts_mod, 'resolve_credentials', fake_resolve)
    c1 = await _start(ts, _pipeline())
    # Same row (e.g. rotated or disabled+re-enabled) still reuses the control
    c1_again = await _start(ts, _pipeline())
    assert c1_again.control_id == c1.control_id

    # The same name now finds second_row: the caller's control is restarted in place on it, never reused as it was
    chosen['row_id'] = second_row['id']

    c2 = await _start(ts, _pipeline())
    assert c2.control_id == c1.control_id
    assert c2.credentials['prompt_1'].account.row_id == second_row['id']


@pytest.mark.asyncio
async def test_connection_revoked_control_returns_coded_unavailable_to_owner_and_denied_to_foreign(
    catalog, engines, file_keyring, released
):
    """After a revocation stops a control, its owner gets TASK_ENGINE_UNAVAILABLE while a stranger still gets denied."""
    from ai.account.models import AccountInfo
    from ai.modules.task.types import TaskError, TaskPermissionDenied

    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    control.inflight = 1

    await _call(conn, 'update', credentialId=created['id'], status='disabled')

    owner = AccountInfo(userId=control.owner_id)
    stranger = AccountInfo(userId='stranger')
    for after_drain in (False, True):
        if after_drain:
            await _drain(ts)
            ts._task_control.pop(control.key, None)
        with pytest.raises(TaskError) as exc:
            ts.control_by_id(control.key, owner, 'task.data')
        assert exc.value.code == TaskError.ENGINE_UNAVAILABLE
        assert exc.value.reason == 'connection revoked'
        assert 'connection' in str(exc.value).lower()
        with pytest.raises(TaskPermissionDenied):
            ts.control_by_id(control.key, stranger, 'task.data')


@pytest.mark.asyncio
async def test_connection_revoked_control_still_allows_authorized_terminate_retry(
    catalog, engines, file_keyring, released, monkeypatch
):
    """When a revocation stop leaves a control registered, its authorized owner can retry terminate while data stays refused."""
    from types import MethodType
    from unittest.mock import MagicMock

    from ai.account.models import AccountInfo
    from ai.modules.task.commands.cmd_task import TaskCommands
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.types import TaskError, TaskPermissionDenied

    ts = _server()
    conn = _conn()
    conn._server = ts
    created = await _call(conn, 'create', **_create_args())
    control = await _live_control_on(ts, file_keyring, created['id'])
    control.inflight = 1

    # First stop triggered by revocation fails to finish teardown, leaving the control registered.
    stops = []

    async def stop_first_fails(key, reason='user'):
        stops.append((key, reason))
        return len(stops) > 1

    monkeypatch.setattr(ts, 'stop_task', stop_first_fails)
    await _call(conn, 'update', credentialId=created['id'], status='disabled')
    await _drain(ts)

    assert control.key in ts._task_control
    assert stops == [(control.key, 'connection revoked')]

    owner_conn = MagicMock()
    owner_conn._server = ts
    owner_conn._account_info = AccountInfo(userId=control.owner_id, permissions=['task.control', 'task.data'])
    owner_conn.get_token_slot = MethodType(TaskConn.get_token_slot, owner_conn)
    owner_conn.get_control = MethodType(TaskConn.get_control, owner_conn)
    owner_conn.build_response = lambda req, body=None: {'type': 'response', 'body': body or {}}

    # Data calls remain blocked with TASK_ENGINE_UNAVAILABLE.
    with pytest.raises(TaskError) as exc:
        ts.control_by_id(control.key, owner_conn._account_info, 'task.data')
    assert exc.value.code == TaskError.ENGINE_UNAVAILABLE
    assert exc.value.reason == 'connection revoked'

    # Stranger still cannot terminate the revoked control.
    stranger_conn = MagicMock()
    stranger_conn._server = ts
    stranger_conn._account_info = AccountInfo(userId='stranger', permissions=['task.control'])
    stranger_conn.get_token_slot = MethodType(TaskConn.get_token_slot, stranger_conn)
    stranger_conn.get_control = MethodType(TaskConn.get_control, stranger_conn)
    with pytest.raises(TaskPermissionDenied):
        await TaskCommands.on_terminate(stranger_conn, {'arguments': {'token': control.control_id}})

    # Authorized owner can retry terminate and reaches stop_task.
    response = await TaskCommands.on_terminate(owner_conn, {'arguments': {'token': control.control_id}})
    assert response['type'] == 'response'
    assert stops == [(control.key, 'connection revoked'), (control.key, 'user')]
