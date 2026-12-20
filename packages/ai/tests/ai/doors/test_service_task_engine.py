# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
The doors' ends through the task engine and the task server: a released or new hold ends the engine-level door
handles, a binding's dispatch flag is recorded and read back, and a binding's end through the engine closes its
door handles and no other.

These drive TaskEngine and TaskServer, so they travel with the server's wiring of the doors; the listener's own
cases are test_service.py's, whose rig they use.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, List, Tuple

import pytest

from ai.account.models import AccountInfo
from ai.doors.service import install
from tests.ai.doors.test_service import ALICE, Rig


def test_a_released_hold_ends_the_engine_level_door_handles(monkeypatch):
    # Failing first: binding_control('') reads the engine's holds, so the handles decided on
    # them end when a hold goes; a release of a control that held nothing here changes nothing (the pair)
    from ai.doors import service as doors_service
    from ai.modules.task.task_engine import TaskEngine

    ended: List[Tuple[Any, str]] = []
    monkeypatch.setattr(doors_service, 'end_binding', lambda engine_id, cid: ended.append((engine_id, cid)))
    engine = TaskEngine.__new__(TaskEngine)
    engine._holds = {'=control/aaaa': True}
    engine._bindings = {}
    engine._task_metrics = None
    engine.engine_id = 7
    engine._server = SimpleNamespace()
    assert engine.release('=control/bbbb') == 1
    assert ended == []
    assert engine.release('=control/aaaa') == 0
    assert ended == [(7, '')]


def test_a_new_holder_ends_the_engine_level_door_handles(monkeypatch):
    # On acquire (failing first: acquire ended nothing, so the '' handle decided while one control
    # held the engine kept serving that decision after a second holder joined). The pairs: the first hold
    # and a holder taking its hold again end nothing
    from ai.doors import service as doors_service
    from ai.modules.task.task_engine import TaskEngine

    ended: List[Tuple[Any, str]] = []
    monkeypatch.setattr(doors_service, 'end_binding', lambda engine_id, cid: ended.append((engine_id, cid)))
    engine = TaskEngine.__new__(TaskEngine)
    engine._holds = {}
    # No first holder recorded, as __init__ leaves it: the first acquire on an engine holding nothing records it
    engine._first_holder = ''
    engine._task_metrics = None
    engine._last_activity = 0.0
    engine.engine_id = 7
    engine.acquire('=control/aaaa', 60, True)
    assert ended == []
    engine.acquire('=control/aaaa', 60, True)
    assert ended == []
    engine.acquire('=control/bbbb', 60, True)
    assert ended == [(7, '')]
    assert set(engine._holds) == {'=control/aaaa', '=control/bbbb'}


def test_the_engine_records_the_dispatch_flag_with_the_binding_and_reads_it_back():
    from ai.modules.task.task_engine import TaskEngine

    engine = TaskEngine.__new__(TaskEngine)
    engine._bindings = {}
    engine._task_metrics = None
    engine.engine_id = 7
    install(None)
    engine.admit_binding('c1', '=control/aaaa', ALICE)
    engine.admit_binding('c2', '=control/aaaa', ALICE, dispatch=True)
    assert engine.binding_is_dispatch('c1') is False
    assert engine.binding_is_dispatch('c2') is True
    assert engine.binding_is_dispatch('') is False and engine.binding_is_dispatch('nope') is False
    engine.end_binding('c2')
    assert engine.binding_is_dispatch('c2') is False


def _admitting_server():
    """A TaskServer holding one control on a real TaskEngine shell: what admit_binding needs, and no more."""
    from ai.modules.task.task_engine import TaskEngine
    from ai.modules.task.task_server import TaskServer

    engine = TaskEngine.__new__(TaskEngine)
    engine._bindings = {}
    engine._task_metrics = None
    engine._holds = {'=control/aaaa': True}
    engine.engine_id = 7
    control = SimpleNamespace(
        key='=control/aaaa',
        task=engine,
        moved=False,
        id='aaaa',
        version=1,
        registered_at=0.0,
        deployment=None,
        credentials={},
        index_map=None,
    )
    server = TaskServer.__new__(TaskServer)
    server._engines_stopping = set()
    server._task_control = {control.key: control}
    server._scope_revoked = {}
    return server, engine, control


@pytest.mark.parametrize(
    'auth, said, recorded',
    [('', False, False), ('', True, True), ('rr_key', False, False), ('rr_key', True, True), (None, True, False)],
)
def test_the_server_records_the_dispatch_its_connection_said_and_never_reads_the_credential(auth, said, recorded):
    # The dispatch is what the request's connection said (TaskConn.deploy_dispatch), never an empty auth: an
    # empty auth is also AccountInfo's default, so reading it would make every credentialless caller the dispatch.
    # A binding with no caller is never the dispatch's (the doors read no limits for it)
    server, engine, control = _admitting_server()
    caller = None if auth is None else AccountInfo(userId='alice', auth=auth)
    server.admit_binding(control, engine, 'c1', caller, dispatch=said)
    assert engine.binding_is_dispatch('c1') is recorded


def test_only_the_deploy_dispatchs_own_connection_says_it_is_the_dispatch(monkeypatch):
    # A client's connection never is (the class says no, and nothing on the wire sets it); an in-process
    # connection that authenticates a token is not either; the deploy dispatch's builder says yes
    import ai.account
    from ai.modules.task import task_server_facade as facade
    from ai.modules.task.task_conn import TaskConn
    from ai.modules.task.task_control import Attribution

    assert TaskConn.deploy_dispatch is False
    built = []

    class Conn(facade._InProcessConn):
        """The in-process connection, recorded, answering execute and auth itself."""

        def __init__(self, server, **kwargs):
            # No real server: only the flag and the recorded instance matter here
            self.deploy_dispatch = kwargs.get('deploy_dispatch', False)
            built.append(self)

        async def request(self, command, **kwargs):
            return {'success': True, 'body': {'token': 'k'}}

    server = SimpleNamespace(control_by_key=lambda key: SimpleNamespace(key=key))
    monkeypatch.setattr(facade, '_InProcessConn', Conn)
    monkeypatch.setattr(ai.account, 'account', SimpleNamespace(capabilities=[]))

    async def run():
        await facade.start_server_task(server, 'rr_key', {'schema': 2, 'components': []})
        await facade.start_server_task_as_team(
            server,
            {'schema': 2, 'components': []},
            attribution=Attribution(
                rung='me', owner_kind='user', owner_id='alice', org_id='org-1', user_id='alice', team_id='', env_team=''
            ),
            deployment=None,
            developer_id='dev-1',
        )

    asyncio.run(run())
    assert [conn.deploy_dispatch for conn in built] == [False, True]


@pytest.mark.parametrize('dispatch', [False, True])
def test_a_caller_with_an_empty_credential_is_refused_unless_its_connection_is_the_deploy_dispatch(dispatch):
    # The pin of the account's rule end to end through the server's record: an edition that refuses an empty
    # credential except for the deploy dispatch (as the multi-tenant one does) refuses a non-dispatch caller whose
    # auth is '' at the door, and reads the dispatch's limits
    from ai.doors.authorize import LIMITS_UNREADABLE, DoorTargetRefused, authorize_door
    from ai.doors.scope import DoorScope
    from ai.account.base import DbDecision

    class Account:
        """Refuses an empty credential unless the binding is the deploy dispatch's."""

        def __init__(self):
            self.read = []

        async def credential_limits(self, info, *, deploy):
            self.read.append(deploy)
            if not info.auth and not deploy:
                raise PermissionError('no credential')
            return {}

        async def authorize_door_target(self, target):
            return DbDecision(True, target['how'])

        async def audit(self, *args, **kwargs):
            return None

    server, engine, control = _admitting_server()
    control = SimpleNamespace(owner_type='user', owner_id='alice', control_id='ctl', key=control.key, rung='me')
    caller = AccountInfo(userId='alice', auth='')
    server.admit_binding(server._task_control['=control/aaaa'], engine, 'c1', caller, dispatch=dispatch)
    account = Account()

    async def decide():
        return await authorize_door(
            account, engine, 'c1', control, caller, DoorScope('org-1', '=team/team-dev'), '', 'database'
        )

    if dispatch:
        assert asyncio.run(decide())['door'] == 'database'
    else:
        with pytest.raises(DoorTargetRefused) as refused:
            asyncio.run(decide())
        assert refused.value.code == LIMITS_UNREADABLE
    assert account.read == [dispatch]


def test_a_bindings_end_through_the_task_engine_closes_its_door_handles_and_no_other(tmp_path):
    # Failing first: a merge left TaskEngine._release_binding defined twice and the copy that
    # won never called the doors' end_binding, so a binding's end left its database, vector and graph handles open
    # (and their transactions with them) until the idle sweep. Ended through the engine, as the server ends it
    from ai.modules.task.task_engine import TaskEngine

    async def run():
        rig = Rig(tmp_path)
        install(rig.service, asyncio.get_running_loop())
        try:
            await rig.open(cid='c1')
            await rig.open(cid='c2')
            engine = TaskEngine.__new__(TaskEngine)
            engine._bindings = {}
            engine._task_metrics = None
            engine.engine_id = 'e1'
            # From the engine's own thread, with no loop there: the door handles still close (the files' release
            # is the engine end's then, release_engine)
            await asyncio.to_thread(engine.end_binding, 'c1')
            for _ in range(20):
                await asyncio.sleep(0.01)
                await rig.settle()
            # Closed: the backend's close rolls an open transaction back (FakeBackend.close)
            assert rig.made[0].closed and not rig.made[1].closed
            assert rig.service.open_handles('e1') == 1
        finally:
            install(None)

    asyncio.run(run())
