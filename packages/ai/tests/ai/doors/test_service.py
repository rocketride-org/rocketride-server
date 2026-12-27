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
Unit tests for ai.doors.service: the doors service.

A fake backend, a fake account and a fake task engine stand in for the
database, the account layer and the server; the scope resolver and the OSS
target map are the real ones (the files land in a temporary directory). Most
tests drive :meth:`DoorsService.answer`, the path the listener answers every
request through; the hello is driven over a real loopback socket.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account.base import AccountBase, DbDecision
from ai.account.models import AccountInfo
from ai.doors.backend import (
    KIND_OVERFLOW,
    MAX_REPLY_BYTES,
    MAX_REQUEST_BYTES,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from ai.doors import service as service_module
from ai.doors.service import (
    HANDLE_REFUSED,
    INSTANCE_REFUSAL,
    KIND_HANDLE_GONE,
    MAX_BINDING_HANDLES,
    MAX_INSTANCE_HANDLES,
    REQUEST_TOO_LARGE,
    DoorsService,
    answer,
    door_target,
    end_binding,
    end_engine,
    install,
)
from ai.doors.targets import TargetResolver
from ai.doors.identity import EngineRef
from ai.doors.scope import DoorScope
from ai.modules.task.task_control import TaskControl

# ==== Fakes ======================================================================

TOKENS = {'token-1': 'e1', 'token-2': 'e2'}

#: The broker's two settings: the targets come from the provisioner, their DSNs cached.
BROKER = {'RR_DB_BROKER_URL': 'https://broker.example/provision', 'RR_DB_BROKER_TOKEN': 'broker-token'}

#: A backend's fixed sentence for a connect or login failure (backend.DoorConnectFailure).
CONNECT_FAILURE = 'the database door could not reach its database or log in to it; the server log names the cause'


class FakeBackend:
    """
    A backend that records its calls and the threads it ran on; ``execute`` answers ``count`` rows of ``width`` characters.

    ``block`` waits on its rig's gate; ``connect_failure``,
    ``cursor_connect_failure`` (``handle_intact``), ``overflow``,
    ``type_error`` raise what a backend raises for an unreachable target and
    for arguments not of an operation's shape.
    """

    def __init__(self, target: Target, made: List['FakeBackend'], rig: Any = None) -> None:
        self.target = target
        self.dialect = target.dialect
        self.calls: List[Tuple[str, Dict[str, Any], Optional[bytes]]] = []
        self.closed = False
        self._open = False
        self.rig = rig
        self.threads: Dict[str, str] = {'build': threading.current_thread().name}
        # cancel(): how often it was called, and the event a stuck operation waits on
        self.cancels = 0
        self.cancelled = threading.Event()
        made.append(self)

    @property
    def in_transaction(self) -> bool:
        return self._open

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        self.calls.append((op, args, data))
        self.threads['call'] = threading.current_thread().name
        if op == 'block':
            self.rig.blocked.append(self)
            self.rig.gate.wait(10)
            return {'op': op}, None
        if op == 'stuck':
            # A statement that lifted its own bound: it returns only when cancelled
            self.rig.blocked.append(self)
            if not self.cancelled.wait(10):
                return {'op': op}, None
            raise DoorQueryFailure('query', 'canceling statement due to user request')
        if op == 'connect_failure':
            raise DoorConnectFailure(CONNECT_FAILURE)
        if op == 'cursor_connect_failure':
            # A database cursor's own connection failed: the handle's is untouched
            raise DoorConnectFailure(CONNECT_FAILURE, handle_intact=True)
        if op == 'overflow':
            raise OverflowError('int too large to convert to float')
        if op == 'type_error':
            raise TypeError("'<' not supported between instances of 'NoneType' and 'int'")
        if op == 'begin':
            self._open = True
            return {'inTransaction': True}, None
        if op in ('commit', 'rollback'):
            if op == 'commit' and self.rig is not None and self in self.rig.stuck:
                # A COMMIT whose deferred trigger lifted its bound: it returns only when cancelled
                self.rig.blocked.append(self)
                self.cancelled.wait(10)
                self._open = False
                raise DoorQueryFailure('query', 'canceling statement due to user request')
            if op == 'commit' and self.rig is not None and self in self.rig.slow:
                # A slow commit (deferred constraint triggers): it holds its commit worker until the gate opens
                self.rig.committing.append(self)
                self.rig.commit_gate.wait(10)
            self._open = False
            return {'inTransaction': False}, None
        if op == 'execute' and args.get('stuck'):
            # A long write (a write has no deadline of the door's): it returns only when cancelled
            self.rig.blocked.append(self)
            if not self.cancelled.wait(10):
                return {'columns': [], 'rows': [], 'affectedRows': 1}, None
            raise DoorQueryFailure('query', 'canceling statement due to user request')
        if op == 'execute':
            rows = [{'n': i, 'text': 'x' * int(args.get('width', 10))} for i in range(int(args.get('count', 1)))]
            return {'columns': ['n', 'text'], 'rows': rows, 'affectedRows': 0}, data
        if op == 'query_failure':
            raise DoorQueryFailure('aborted', 'current transaction is aborted')
        if op == 'memory_failure':
            raise DoorMemoryFailure('cursor_gone', "This pipeline's share of the server's memory is in use")
        if op == 'bad_argument':
            raise ValueError('maxRows is a whole number up to 25000')
        if op == 'refuse':
            raise DoorRefusal('the backend refuses this')
        if op == 'crash':
            raise RuntimeError('could not connect to postgresql://role:s3cret@pooler:5432/t_x')
        if op == 'held_failure':
            # A failure raised while its frame holds a large value, as a door's does holding the row it fetched
            held = bytearray(int(args.get('bytes', 0)))
            raised = args.get('raise')
            if raised == 'memory':
                raise DoorMemoryFailure('too_large', "This pipeline's share of the server's memory is in use")
            if raised == 'query':
                raise DoorQueryFailure('query', 'invalid input syntax')
            if raised == 'refused':
                raise DoorRefusal('the backend refuses this')
            if raised == 'argument':
                raise ValueError('maxRows is a whole number up to 25000')
            raise RuntimeError(f'failed holding {len(held)} bytes')
        return {'op': op}, None

    def close(self) -> None:
        self.threads['close'] = threading.current_thread().name
        self.closed = True
        self._open = False

    def cancel(self) -> None:
        self.threads['cancel'] = threading.current_thread().name
        self.cancels += 1
        self.cancelled.set()


class RecordingResolver(TargetResolver):
    """The real owner-to-target map, recording every DSN it is told to forget."""

    def __init__(self, **options: Any) -> None:
        super().__init__(**options)
        self.forgotten: List[str] = []

    def forget(self, target_key: str) -> None:
        self.forgotten.append(target_key)
        super().forget(target_key)

    def retire(self, target_key: str) -> None:
        # A retirement drops the DSN too
        self.forgotten.append(target_key)
        super().retire(target_key)


class FakeAccount:
    """The account layer: a fixed decision, every target and audit entry recorded."""

    def __init__(self, allowed: bool = True, reason: str = 'single_tenant', limits: Any = None) -> None:
        self.allowed = allowed
        self.reason = reason
        self.limits = {'kind': 'key_scope', 'team_id': 'team-dev'} if limits is None else limits
        self.limit_calls: List[Tuple[str, bool]] = []
        self.targets: List[Dict[str, Any]] = []
        self.audits: List[Dict[str, Any]] = []
        self.dsn_calls: List[Tuple[str, str, str]] = []
        self.team_ids: List[str] = []
        self.team_calls: List[Tuple[str, str]] = []

    async def resolve_db_dsn(self, client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        self.dsn_calls.append((client_id, scope, owner_id))
        return f'postgresql://t_role:s3cret{len(self.dsn_calls)}@pg-tenant.internal:6432/t_{scope}'

    async def credential_limits(self, info: AccountInfo, *, deploy: bool) -> Dict[str, Any]:
        self.limit_calls.append((info.userId, deploy))
        if isinstance(self.limits, Exception):
            raise self.limits
        return dict(self.limits)

    async def authorize_door_target(self, target: Dict[str, Any]) -> DbDecision:
        self.targets.append(target)
        return DbDecision(self.allowed, self.reason)

    async def person_teams(self, org_id: str, user_id: str) -> List[Dict[str, Any]]:
        self.team_calls.append((org_id, user_id))
        return [{'id': tid, 'name': tid, 'permissions': ['task.data']} for tid in self.team_ids]

    async def audit(self, user_id, source, reason, request_data=None, response_data=None, org_id=None) -> None:
        self.audits.append({'user_id': user_id, 'source': source, 'reason': reason, 'request': request_data})


class FakeEngine:
    """A task engine's binding records: ``binding_control`` / ``binding_caller`` as TaskEngine answers them."""

    def __init__(self, self_driven: bool = False) -> None:
        self.self_driven = self_driven
        self.bindings: Dict[str, Tuple[TaskControl, Optional[AccountInfo]]] = {}
        self.dispatched: set = set()
        self.engine_level: Optional[TaskControl] = None

    def admit(
        self, correlation_id: str, control: TaskControl, caller: Optional[AccountInfo], dispatch: bool = False
    ) -> None:
        self.bindings[correlation_id] = (control, caller)
        if dispatch:
            self.dispatched.add(correlation_id)

    def binding_is_dispatch(self, correlation_id: Any) -> bool:
        return correlation_id in self.dispatched

    def binding_control(self, correlation_id: Any) -> Optional[TaskControl]:
        if not correlation_id:
            return self.engine_level
        return self.bindings.get(correlation_id, (None, None))[0]

    def binding_caller(self, correlation_id: Any) -> Optional[AccountInfo]:
        if not correlation_id:
            return None
        return self.bindings.get(correlation_id, (None, None))[1]


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


ALICE = AccountInfo(
    userId='alice',
    organization={
        'id': 'org-1',
        'name': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-dev', 'name': 'Development', 'permissions': ['task.data']}],
    },
    teamOrder=['team-dev'],
)


def _control(**fields: Any) -> TaskControl:
    """A control of alice's Play unless told otherwise."""
    values = dict(
        control_id='=control/aaaa',
        key='=control/aaaa',
        rung='me',
        owner_kind='user',
        userId='alice',
        teamId='team-dev',
        orgId='org-1',
        env_team='team-dev',
        caller_id='alice',
    )
    values.update(fields)
    return TaskControl(**values)


class Rig:
    """
    A service over fakes, with two engines and alice's bindings ``c1`` and ``c2`` on e1.

    ``environ`` is what the target map reads the broker from (none: the OSS
    files); ``fail_builds`` are raised, in order, by the next backend builds;
    ``gate`` holds every ``block`` operation, and ``blocked`` lists the
    backends waiting on it; ``commit_gate`` holds the commit of every backend
    in ``slow``, and ``committing`` lists those holding it. Any other keyword
    goes to the service.
    """

    def __init__(
        self,
        tmp_path: Any,
        *,
        account: Optional[FakeAccount] = None,
        environ: Optional[Dict[str, str]] = None,
        **options: Any,
    ):
        self.made: List[FakeBackend] = []
        self.account = account or FakeAccount()
        self.clock = Clock()
        self.engines = {'e1': FakeEngine(), 'e2': FakeEngine()}
        self.engines['e1'].admit('c1', _control(), ALICE)
        self.engines['e1'].admit('c2', _control(control_id='=control/bbbb', key='=control/bbbb'), ALICE)
        self.fail_builds: List[Exception] = []
        self.gate = threading.Event()
        self.blocked: List[FakeBackend] = []
        # The backends whose commit is slow, held at commit_gate; committing lists those holding a commit worker
        self.slow: set = set()
        # The backends whose commit never returns until cancelled
        self.stuck: set = set()
        self.commit_gate = threading.Event()
        self.committing: List[FakeBackend] = []
        self.resolver = RecordingResolver(environ=environ or {}, root=lambda: tmp_path)
        self.forgotten = self.resolver.forgotten

        def factory(target: Target) -> FakeBackend:
            if self.fail_builds:
                raise self.fail_builds.pop(0)
            return FakeBackend(target, self.made, self)

        self.service = DoorsService(
            engine_of=self.engines.get,
            account=self.account,
            resolver=self.resolver,
            backends={'database': factory, 'vector': factory, 'graph': factory},
            clock=self.clock,
            **options,
        )

    async def ask(self, engine: str, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None):
        return await self.service.answer(EngineRef(engine), command, arguments, data)

    async def open(
        self, engine: str = 'e1', cid: str = 'c1', door: str = 'database', scope: str = '', instance: str = 'i1'
    ) -> str:
        arguments = {'correlationId': cid, 'door': door, 'scope': scope, 'instance': instance}
        body, _ = await self.ask(engine, 'door.open', arguments)
        assert 'handle' in body, body
        return body['handle']

    async def settle(self) -> None:
        # Every task the service started, to its end; a finished task leaves _tasks in its done callback, which
        # needs a turn of the loop, so the loop is given one each time round (else the wait spins on Windows)
        while self.service._closing:
            pending = [task for task in self.service._closing if not task.done()]
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await asyncio.sleep(0)

    async def until(self, condition: Any, seconds: float = 5.0) -> None:
        for _ in range(int(seconds / 0.01)):
            if condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError('the condition never held')

    def admit(self, engine: str, count: int) -> List[str]:
        """``count`` more bindings of alice on an engine, each its own correlationId."""
        cids = [f'{engine}-b{n}' for n in range(count)]
        for cid in cids:
            self.engines[engine].admit(cid, _control(), ALICE)
        return cids


def _error(body: Dict[str, Any]) -> Dict[str, Any]:
    assert 'error' in body, body
    return body['error']


# ==== The hello ==================================================================


async def _closed(reader) -> bool:
    """Whether the listener closed the connection (EOF within a few seconds)."""
    try:
        return await asyncio.wait_for(reader.read(1), 5) == b''
    except ConnectionError:
        return True


def _settles(memory, level):
    """Wait until the pool is back at ``level``: True when it is."""

    async def wait():
        for _ in range(300):
            if memory.used == level:
                return True
            await asyncio.sleep(0.01)
        return memory.used == level

    return wait()


def _opening(seq=1):
    return {
        'seq': seq,
        'command': 'door.open',
        'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
    }


_HELLO = {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}
_CLOSING = {'seq': 1, 'command': 'door.close', 'arguments': {'correlationId': 'c1', 'handle': 'no-such'}}


# ==== Opening ====================================================================


def test_open_resolves_the_scope_and_asks_the_account_with_the_whole_target(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        target = rig.account.targets[-1]
        assert target == {
            'org_id': 'org-1',
            'kind': 'user',
            'id': 'alice',
            'how': 'own',
            'actor_user_id': 'alice',
            'door': 'database',
            'control_id': '=control/aaaa',
            'rung': '@me',
            'limits': {'kind': 'key_scope', 'team_id': 'team-dev'},
            'owner_kind': 'user',
            'owner_id': 'alice',
        }
        # The limits came from the caller's credential, on the development rung
        assert rig.account.limit_calls == [('alice', False)]
        # The OSS file of alice in org-1, its folder made on first use
        assert rig.made[-1].target.key == str(tmp_path / '.node-db' / 'org-1' / 'user-alice.sqlite')
        assert (tmp_path / '.node-db' / 'org-1').is_dir()
        assert handle in rig.service._handles
        # An allow of the caller's own target is not audited (C23)
        assert rig.account.audits == []

    asyncio.run(run())


def test_open_with_each_scope_word_reaches_its_own_target(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        await rig.open(scope='@team')
        await rig.open(scope='@org')
        await rig.open(scope='@development')
        keys = [b.target.key for b in rig.made]
        assert keys == [
            str(tmp_path / '.node-db' / 'org-1' / 'team-team-dev.sqlite'),
            str(tmp_path / '.node-db' / 'org-1' / 'org.sqlite'),
            str(tmp_path / '.node-db' / 'org-1' / 'team-team-dev.sqlite'),
        ]
        assert [t['how'] for t in rig.account.targets] == ['default_team', 'org', 'named_team']
        # The named-team allow is audited (C23)
        assert [a['reason'] for a in rig.account.audits] == ['door_named_team']

    asyncio.run(run())


def test_a_team_id_with_a_member_caller_opens_as_a_named_team_and_is_audited(tmp_path):
    # Failing first: =team/<tid> fell through to default_team, so the account was told the caller's own default
    # team was reached and the allow went unaudited (C23); a team by id is a named team, as a team by name is
    async def run():
        rig = Rig(tmp_path)
        await rig.open(scope='=team/team-dev')
        assert rig.made[-1].target.key == str(tmp_path / '.node-db' / 'org-1' / 'team-team-dev.sqlite')
        target = rig.account.targets[-1]
        assert (target['how'], target['kind'], target['id']) == ('named_team', 'team', 'team-dev')
        assert [a['reason'] for a in rig.account.audits] == ['door_named_team']
        # The mutation pair: @team reaches the same team as the caller's default, unaudited
        await rig.open(scope='@team', instance='i2')
        assert rig.account.targets[-1]['how'] == 'default_team'
        assert [a['reason'] for a in rig.account.audits] == ['door_named_team']

    asyncio.run(run())


@pytest.mark.parametrize(
    'arguments, words',
    [
        ({'instance': 'i1', 'correlationId': 'nope', 'door': 'database'}, 'no control'),
        ({'instance': 'i1', 'correlationId': 'c1', 'door': 'table'}, 'door is one of'),
        (
            {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': '=user/u-other'},
            'names an identity no door reaches by id',
        ),
        ({'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': '@nobody'}, 'not a member'),
        ({'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': 7}, 'scope word'),
    ],
)
def test_open_refusals_name_their_reason_and_build_nothing(tmp_path, arguments, words):
    async def run():
        rig = Rig(tmp_path)
        body, _ = await rig.ask('e1', 'door.open', arguments)
        error = _error(body)
        assert error['class'] == 'refused' and words in error['message']
        assert rig.made == []

    asyncio.run(run())


def test_a_request_binding_with_no_caller_is_refused_on_every_door(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e1'].admit('c3', _control(), None)
        for door in ('database', 'vector', 'graph'):
            body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c3', 'door': door})
            assert 'no caller' in _error(body)['message']
        assert rig.made == []

    asyncio.run(run())


def test_a_shared_controls_request_is_served_as_the_bindings_caller(tmp_path):
    # A shared control names no one caller; the binding's own caller is the one served (C20)
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e1'].admit('c4', _control(caller_id=''), ALICE)
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c4', 'door': 'database'})
        assert 'handle' in body

    asyncio.run(run())


def test_engine_level_work_of_a_self_driven_engine_resolves_through_its_rung(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        engine = rig.engines['e2'] = FakeEngine(self_driven=True)
        engine.engine_level = _control(rung='team', owner_kind='team', teamId='team-dev', caller_id='')
        await rig.open(engine='e2', cid='')
        target = rig.account.targets[-1]
        assert (target['kind'], target['id'], target['how'], target['actor_user_id']) == (
            'team',
            'team-dev',
            'deployment',
            '',
        )
        # A callerless run has no credential, so no limits, and the hook is not asked
        assert target['limits'] == {} and rig.account.limit_calls == []

    asyncio.run(run())


def test_a_persons_callerless_run_opens_a_team_of_theirs_by_id_as_a_named_team(tmp_path):
    # Failing first: the listener refused every team id on a person's run with no caller. The
    # person's teams are read live from the account, the person acts, and the reach is a named team: audited (C23)
    async def run():
        rig = Rig(tmp_path)
        rig.account.team_ids = ['team-dev']
        engine = rig.engines['e2'] = FakeEngine(self_driven=True)
        engine.engine_level = _control(rung='me', caller_id='')
        await rig.open(engine='e2', cid='', scope='=team/team-dev')
        target = rig.account.targets[-1]
        assert (target['kind'], target['id'], target['how'], target['actor_user_id']) == (
            'team',
            'team-dev',
            'named_team',
            'alice',
        )
        assert rig.account.team_calls == [('org-1', 'alice')] and rig.account.limit_calls == []
        assert [a['reason'] for a in rig.account.audits] == ['door_named_team']

        # The pair: a team she is no member of is refused, and nothing is asked of the account or built for it
        made, targets = len(rig.made), len(rig.account.targets)
        arguments = {'instance': 'i2', 'correlationId': '', 'door': 'database', 'scope': '=team/team-ops'}
        error = _error((await rig.ask('e2', 'door.open', arguments))[0])
        assert error['class'] == 'refused' and "not a member of team 'team-ops'" in error['message']
        assert len(rig.made) == made and len(rig.account.targets) == targets

    asyncio.run(run())


def test_a_persons_callerless_team_id_opens_nothing_on_an_edition_that_cannot_read_their_teams(tmp_path):
    # Fail closed: an account with the base's own person_teams (NoAccountCheck) refuses the open before any decision
    async def run():
        rig = Rig(tmp_path, account=EditionAccount(('saas',)))
        engine = rig.engines['e2'] = FakeEngine(self_driven=True)
        engine.engine_level = _control(rung='me', caller_id='')
        arguments = {'instance': 'i1', 'correlationId': '', 'door': 'database', 'scope': '=team/team-dev'}
        error = _error((await rig.ask('e2', 'door.open', arguments))[0])
        assert error['class'] == 'refused' and "no account check of a person's teams" in error['message']
        assert rig.account.team_calls == [('org-1', 'alice')] and rig.account.targets == [] and rig.made == []

    asyncio.run(run())


def test_engine_level_work_on_an_engine_that_does_not_drive_itself_is_refused(tmp_path):
    # Failing first (the self-driven test above is its pair): on a private engine with one
    # control, binding_control('') names that control and binding_caller('') is None, so an empty
    # correlationId skipped C20 and the credential limits and was served through the control's rung
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e1'].engine_level = _control()
        for door in ('database', 'vector', 'graph'):
            body, _ = await rig.ask(
                'e1', 'door.open', {'instance': 'i1', 'correlationId': '', 'door': door, 'scope': ''}
            )
            error = _error(body)
            assert error['class'] == 'refused' and 'names no binding' in error['message']
        # No correlationId at all is the same
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'door': 'database', 'scope': '@org'})
        assert 'names no binding' in _error(body)['message']
        assert rig.made == [] and rig.account.targets == [] and rig.account.limit_calls == []

    asyncio.run(run())


def _self_driven(rig: Rig) -> FakeEngine:
    """Make e2 a self-driven engine whose engine-level work is its team control's."""
    engine = rig.engines['e2'] = FakeEngine(self_driven=True)
    engine.engine_level = _control(rung='team', owner_kind='team', teamId='team-dev', caller_id='')
    engine.admit('d1', _control(control_id='=control/cccc', key='=control/cccc'), ALICE)
    return engine


def test_end_binding_with_an_empty_correlation_id_closes_the_engine_level_handles(tmp_path):
    # Failing first: end_binding ignored '', so the engine-level handles lived until idle
    async def run():
        rig = Rig(tmp_path)
        _self_driven(rig)
        await rig.open(engine='e2', cid='')
        await rig.open(engine='e2', cid='d1')
        level, bound = rig.made
        install(rig.service, asyncio.get_running_loop())
        try:
            await asyncio.to_thread(end_binding, 'e2', '')
            await rig.until(lambda: level.closed)
            await rig.settle()
        finally:
            install(None)
        assert level.closed and not bound.closed
        assert rig.service.open_handles('e2') == 1

    asyncio.run(run())


def test_the_engine_level_handles_close_with_their_engine(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        _self_driven(rig)
        await rig.open(engine='e2', cid='')
        rig.service.end_engine_now('e2')
        await rig.settle()
        assert rig.made[0].closed and rig.service.open_handles('e2') == 0

    asyncio.run(run())


def test_deploy_is_the_dispatch_flag_never_the_rung(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        # A caller on a published rung is no dispatch: deploy=False
        rig.engines['e1'].admit('c5', _control(rung='public'), ALICE)
        await rig.open(cid='c5')
        # The in-process deploy dispatch's binding: deploy=True
        rig.engines['e1'].admit('c6', _control(rung='team', owner_kind='team'), ALICE, dispatch=True)
        await rig.open(cid='c6')
        assert rig.account.limit_calls == [('alice', False), ('alice', True)]

    asyncio.run(run())


def test_an_unreadable_credential_refuses_the_open(tmp_path):
    async def run():
        rig = Rig(tmp_path, account=FakeAccount(limits=RuntimeError('key row for rr_secret unreadable')))
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'refused' and 'credential limits could not be read' in error['message']
        assert 'rr_secret' not in error['message']
        assert rig.account.targets == [] and rig.made == []

    asyncio.run(run())


def test_a_denial_is_refused_with_its_reason_and_audited(tmp_path):
    async def run():
        rig = Rig(tmp_path, account=FakeAccount(allowed=False, reason='not_member'))
        body, _ = await rig.ask(
            'e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'vector', 'scope': '@org'}
        )
        error = _error(body)
        assert error['class'] == 'refused' and 'not_member' in error['message']
        assert rig.account.audits[0]['reason'] == 'door_denied'
        assert rig.account.audits[0]['request']['door'] == 'vector'
        assert rig.made == []

    asyncio.run(run())


class EditionAccount(FakeAccount):
    """The fakes' account with the base Account's own doors hooks, on an edition's ``capabilities`` tag."""

    _single_tenant = AccountBase._single_tenant

    def __init__(self, capabilities: Tuple[str, ...]) -> None:
        super().__init__()
        self.capabilities = capabilities

    async def credential_limits(self, info: AccountInfo, *, deploy: bool) -> Dict[str, Any]:
        self.limit_calls.append((info.userId, deploy))
        return await AccountBase.credential_limits(self, info, deploy=deploy)

    async def authorize_door_target(self, target: Dict[str, Any]) -> DbDecision:
        self.targets.append(target)
        return await AccountBase.authorize_door_target(self, target)

    async def person_teams(self, org_id: str, user_id: str) -> List[Dict[str, Any]]:
        self.team_calls.append((org_id, user_id))
        return await AccountBase.person_teams(self, org_id, user_id)


def test_a_multi_tenant_account_with_no_override_refuses_every_open(tmp_path):
    # The server fails closed by itself. A server deployed ahead of the account's half of the doors runs an
    # account that never overrode the hooks; its opens are refused, caller or not.
    # Before: the base hooks allowed every target ('single_tenant') and read every key as unlimited ({})
    async def run():
        rig = Rig(tmp_path, account=EditionAccount(('saas',)))
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'refused' and 'credential limits could not be read' in error['message']
        assert rig.account.targets == []
        # A callerless run (no credential to read): the decision itself refuses, and is audited
        _self_driven(rig)
        body, _ = await rig.ask('e2', 'door.open', {'instance': 'i1', 'correlationId': '', 'door': 'graph'})
        error = _error(body)
        assert error['class'] == 'refused' and 'no_account_check' in error['message']
        assert [audit['reason'] for audit in rig.account.audits] == ['door_denied']
        assert rig.made == []

    asyncio.run(run())


def test_the_single_tenant_account_opens_as_today(tmp_path):
    # The pair: OSS's own tag keeps the base hooks' answer, an allow and no limits
    async def run():
        rig = Rig(tmp_path, account=EditionAccount(('oss',)))
        await rig.open(door='database', scope='@org')
        assert [target['limits'] for target in rig.account.targets] == [{}]
        assert rig.account.audits == []

    asyncio.run(run())


def test_another_engines_binding_is_refused_at_open(tmp_path):
    # e2 names e1's correlationId with its own token
    async def run():
        rig = Rig(tmp_path)
        body, _ = await rig.ask('e2', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert _error(body)['class'] == 'refused'
        assert rig.made == []

    asyncio.run(run())


def test_an_end_while_the_door_opens_closes_it_again(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        original = rig.service._decide

        async def decide(*args):
            decided = await original(*args)
            rig.service.end_binding_now('e1', 'c1')
            return decided

        rig.service._decide = decide
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert 'ended while its door was opening' in _error(body)['message']
        assert rig.made[-1].closed and not rig.service._handles

    asyncio.run(run())


# ==== A handle is its binding's alone =============================================


def test_a_handle_is_refused_to_another_binding_another_engine_and_after_its_end(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(cid='c1')
        # This engine's other binding names it
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c2', 'handle': handle})
        assert _error(body) == {'class': 'refused', 'kind': KIND_HANDLE_GONE, 'message': HANDLE_REFUSED}
        # Another engine names it with the right binding
        body, _ = await rig.ask('e2', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # Neither closed it
        body, _ = await rig.ask('e2', 'door.close', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        assert not rig.made[-1].closed and rig.made[-1].calls == []
        # Used after its pipe ended
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # An unknown handle
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': 'f' * 32})
        assert _error(body)['kind'] == KIND_HANDLE_GONE

    asyncio.run(run())


def test_a_handle_serves_only_its_own_door(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(door='vector')
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        assert 'vector door' in _error(body)['message']
        body, _ = await rig.ask('e1', 'vec.search', {'correlationId': 'c1', 'handle': handle, 'limit': 3})
        assert body == {'op': 'search'}
        assert rig.made[-1].calls == [('search', {'limit': 3}, None)]

    asyncio.run(run())


# ==== Operating ==================================================================


def test_begin_is_forwarded_without_a_listener_cap(tmp_path):
    # The database backend holds C13; the listener only forwards
    async def run():
        rig = Rig(tmp_path)
        # Five handles of one binding: one per scope word (a word opened twice is one handle)
        handles = [await rig.open(scope=word) for word in ('', '@me', '@team', '@org', '@development')]
        for handle in handles:
            body, _ = await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': handle})
            assert body == {'inTransaction': True}
        assert all(b.calls == [('begin', {}, None)] for b in rig.made)

    asyncio.run(run())


def test_one_handles_operations_run_one_at_a_time(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        backend = rig.made[-1]
        running = []
        overlap = []

        def slow(op, args, data):
            running.append(op)
            if len(running) > 1:
                overlap.append(op)
            threading.Event().wait(0.05)
            running.pop()
            return {'op': op}, None

        backend.call = slow
        await asyncio.gather(*[rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': handle}) for _ in range(4)])
        assert overlap == []

    asyncio.run(run())


@pytest.mark.parametrize(
    'op, expected',
    [
        ('query_failure', {'class': 'query', 'kind': 'aborted', 'message': 'current transaction is aborted'}),
        # A refusal the doors' byte pool caused: its own class, its kind unchanged
        (
            'memory_failure',
            {
                'class': 'memory',
                'kind': 'cursor_gone',
                'message': "This pipeline's share of the server's memory is in use",
            },
        ),
        ('bad_argument', {'class': 'refused', 'message': 'db.bad_argument: maxRows is a whole number up to 25000'}),
        ('refuse', {'class': 'refused', 'message': 'the backend refuses this'}),
        ('connect_failure', {'class': 'refused', 'message': CONNECT_FAILURE}),
        # Failing first: an argument error that is not a ValueError was a transport failure
        ('overflow', {'class': 'refused', 'message': 'db.overflow: int too large to convert to float'}),
        (
            'type_error',
            {
                'class': 'refused',
                'message': "db.type_error: '<' not supported between instances of 'NoneType' and 'int'",
            },
        ),
        (
            'crash',
            {'class': 'transport', 'message': 'the database door failed on the server; the server log names the cause'},
        ),
    ],
)
def test_error_replies_carry_their_class_and_never_the_failures_text(tmp_path, op, expected):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        body, _ = await rig.ask('e1', f'db.{op}', {'correlationId': 'c1', 'handle': handle})
        assert body == {'error': expected}
        assert 's3cret' not in json.dumps(body)

    asyncio.run(run())


def test_a_request_and_a_reply_of_several_mebibytes_pass_and_one_past_its_limit_is_refused(tmp_path):
    """A request and a reply each hold 16 MiB: several MiB of either pass, and one past its limit is refused in words.

    Fails before this change: both were held to 1 MiB, so a vector upsert of about a hundred 1536-dimension chunks,
    or an INSERT of a few thousand rows, was refused whole and nothing of it was written.
    """
    assert MAX_REQUEST_BYTES == MAX_REPLY_BYTES == 16 * 1024 * 1024
    several = 4 * 1024 * 1024

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        arguments = {'correlationId': 'c1', 'handle': handle}

        # 4 MiB of arguments: the operation runs
        body, _ = await rig.ask('e1', 'db.execute', {**arguments, 'pad': 'x' * several})
        assert 'error' not in body and rig.made[0].calls[-1][0] == 'execute'

        # Past the request's limit: refused in words naming it, and the backend is never called
        ran = len(rig.made[0].calls)
        body, _ = await rig.ask('e1', 'db.execute', {**arguments, 'pad': 'x' * MAX_REQUEST_BYTES})
        assert body == {'error': {'class': 'refused', 'message': REQUEST_TOO_LARGE}}
        assert str(MAX_REQUEST_BYTES) in REQUEST_TOO_LARGE and len(rig.made[0].calls) == ran

        # A reply of 4 MiB is answered whole; two rows that together pass the reply's limit are an overflow
        body, _ = await rig.ask('e1', 'db.execute', {**arguments, 'count': 1, 'width': several})
        assert len(body['rows'][0]['text']) == several
        body, _ = await rig.ask('e1', 'db.execute', {**arguments, 'count': 2, 'width': MAX_REPLY_BYTES * 6 // 10})
        assert body['error']['kind'] == KIND_OVERFLOW and str(MAX_REPLY_BYTES) in body['error']['message']

    asyncio.run(run())


@pytest.mark.parametrize(
    'op, forgets',
    [
        ('connect_failure', True),
        ('cursor_connect_failure', True),
        ('overflow', False),
        ('type_error', False),
        ('bad_argument', False),
        ('crash', False),
        ('query_failure', False),
        ('refuse', False),
    ],
)
def test_only_a_connect_failure_drops_the_targets_dsn(tmp_path, op, forgets):
    # Failing first both ways: a DoorConnectFailure, a DoorRefusal, was re-raised before
    # the DSN was dropped, while any other failure (an OverflowError from timeout=10**400 among them)
    # dropped it
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', f'db.{op}', {'correlationId': 'c1', 'handle': handle})
        assert rig.forgotten == ([rig.made[0].target.key] if forgets else [])

    asyncio.run(run())


# ==== A target that cannot be reached ============================================


def test_a_connect_failure_at_open_is_refused_and_the_next_open_resolves_the_dsn_again(tmp_path):
    # Failing first: the DoorConnectFailure was re-raised before the DSN was dropped, so the stale DSN
    # was used for DSN_TTL
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        rig.fail_builds.append(DoorConnectFailure(CONNECT_FAILURE))
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert _error(body) == {'class': 'refused', 'message': CONNECT_FAILURE}
        assert rig.forgotten == ['user:org-1:alice']
        await rig.open()
        assert len(rig.account.dsn_calls) == 2
        for secret in ('s3cret', 'pg-tenant', '6432', 't_role'):
            assert secret not in json.dumps(body)

    asyncio.run(run())


def test_any_other_failure_at_open_keeps_the_dsn_and_says_nothing_of_the_driver(tmp_path):
    # The pair of the test above: only DoorConnectFailure drops the DSN
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        rig.fail_builds.append(RuntimeError('connection to server at "pg-tenant.internal" (10.4.2.17), port 6432'))
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'transport' and 'pg-tenant' not in error['message']
        assert '10.4.2.17' not in error['message']
        assert rig.forgotten == []
        await rig.open()
        assert len(rig.account.dsn_calls) == 1

    asyncio.run(run())


def test_a_connect_failure_with_a_transaction_open_names_the_rollback_next(tmp_path):
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        handle = await rig.open()
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'db.connect_failure', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == CONNECT_FAILURE
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': handle})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'could not be reached' in error['message']
        assert 'rolled the transaction back' in error['message']

    asyncio.run(run())


# ==== A retired database =========================================================

#: The provisioner's answer for a database whose team was deleted, as the account raises it.
RETIRED_409 = 'this RocketRide cloud database has been retired and cannot be used (HTTP 409: dropping)'


def _retire(rig: Rig, key: str) -> None:
    """The team is deleted: the provisioner answers 409 from now on, and the DSN cached for ``key`` is gone."""

    async def retired(client_id: str, scope: str = 'org', owner_id: str = '') -> str:
        raise RuntimeError(RETIRED_409)

    rig.account.resolve_db_dsn = retired
    rig.resolver.forget(key)


def test_a_retired_database_ends_every_handle_open_on_it_not_only_the_next_open(tmp_path):
    # Failing first: the 409 refused only the open that met it; the handles already open on the team's database,
    # in other bindings too, kept their connections and their transactions
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': h1})
        h2 = await rig.open(cid='c2', scope='=team/team-dev')
        mine = await rig.open(cid='c1', instance='i2')
        team1, team2, own = rig.made
        assert team1.target.key == team2.target.key == 'team:team-dev' != own.target.key
        _retire(rig, 'team:team-dev')
        # A new open on the team's database meets the 409, and is refused in its words
        [cid] = rig.admit('e1', 1)
        arguments = {'correlationId': cid, 'door': 'database', 'scope': '=team/team-dev', 'instance': 'i1'}
        body, _ = await rig.ask('e1', 'door.open', arguments)
        assert 'has been retired' in _error(body)['message']
        await rig.settle()
        # Every handle on it is ended: its connection closed, the open transaction rolled back and named
        assert team1.closed and team2.closed and not rig.service._handles.get(h1) and not rig.service._handles.get(h2)
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': h1})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'retired' in error['message']
        assert 'rolled the transaction back' in error['message']
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c2', 'handle': h2})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # The mutation pair: a handle on another database stays open and works
        assert not own.closed
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': mine})
        assert body == {'op': 'read'}

    asyncio.run(run())


def test_a_retirement_met_when_a_handle_is_decided_again_ends_the_other_handles_on_it(tmp_path):
    # The other way the server meets the 409: a busy handle on a team scope decided again (REDECIDE_SECONDS)
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        h2 = await rig.open(cid='c2', scope='=team/team-dev')
        await rig.ask('e1', 'db.begin', {'correlationId': 'c2', 'handle': h2})
        _retire(rig, 'team:team-dev')
        rig.clock.now += service_module.REDECIDE_SECONDS + 1
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': h1})
        assert 'has been retired' in _error(body)['message']
        await rig.settle()
        assert all(backend.closed for backend in rig.made)
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c2', 'handle': h2})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'retired' in error['message']

    asyncio.run(run())


def test_a_retirement_the_account_pushes_drops_the_dsn_and_ends_every_handle_on_the_database(tmp_path):
    # The account says the team's database is retired before any open meets the 409: its cached DSN is dropped
    # from the service's own resolver, and the end on the core's loop closes every handle on it, rolling back
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': h1})
        mine = await rig.open(cid='c1', instance='i2')
        team, own = rig.made

        rig.service.forget_target('team:team-dev')
        rig.service.end_target_now('team:team-dev')
        await rig.settle()

        assert rig.forgotten == ['team:team-dev']
        assert team.closed and not own.closed
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': h1})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'rolled the transaction back' in error['message']
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': mine})
        assert body == {'op': 'read'}

    asyncio.run(run())


def test_an_unknown_command_and_a_second_hello_are_refused(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        for command in ('gw.nothing', 'gw.hello', 'db.', 7):
            body, _ = await rig.ask('e1', command, {})
            assert _error(body)['class'] == 'refused'

    asyncio.run(run())


# ==== The doors' own pools, and an operation's turn on them ======================


def _blocks(rig: Rig, engine: str, cids: List[str], handles: List[str]) -> List['asyncio.Future']:
    """One ``block`` operation per binding, each with a timeout long enough to wait its turn."""
    return [
        asyncio.ensure_future(rig.ask(engine, 'db.block', {'correlationId': cid, 'handle': handle, 'timeout': 30}))
        for cid, handle in zip(cids, handles)
    ]


#: The prefix of each door's commands, for the tests that run on more than one door.
_PREFIX = {'database': 'db', 'vector': 'vec'}


# ==== Commits: a pool of their own, an engine's share of it ======================


async def _in_transaction(rig: Rig, engine: str, count: int, door: str = 'database') -> List[Tuple[str, str, Any]]:
    """``count`` new bindings of an engine, each with a handle of ``door`` in a transaction: (cid, handle, backend)."""
    opened = []
    bindings = rig.engines[engine].bindings
    for _ in range(count):
        cid = f'{engine}-t{len(bindings)}'
        rig.engines[engine].admit(cid, _control(), ALICE)
        handle = await rig.open(engine=engine, cid=cid, door=door)
        backend = rig.made[-1]
        await rig.ask(engine, f'{_PREFIX[door]}.begin', {'correlationId': cid, 'handle': handle})
        opened.append((cid, handle, backend))
    return opened


# ==== One handle per key, and the binding's caps =================================


def test_a_second_open_of_one_binding_door_and_scope_answers_the_handle_already_open(tmp_path):
    # Failing first: every door.open made a new handle and a new backend
    async def run():
        rig = Rig(tmp_path)
        h1 = await rig.open()
        assert await rig.open() == h1
        assert len(rig.made) == 1 and rig.service.open_handles('e1') == 1
        # With no transaction open, the handle answered again keeps its backend (the pair of the test below)
        assert not rig.made[0].closed
        # Another scope word, door or binding is another handle (the pair)
        others = {await rig.open(scope='@team'), await rig.open(door='vector'), await rig.open(cid='c2')}
        assert len(others) == 3 and h1 not in others and len(rig.made) == 4
        # Closed, the next open is a new handle
        await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': h1})
        h2 = await rig.open()
        assert h2 != h1 and len(rig.made) == 5

    asyncio.run(run())


# ==== One handle per door object =================================================


def test_two_nodes_on_the_real_database_door_commit_exactly_their_own_writes(tmp_path):
    # On the real database door over alice's OSS SQLite file (failing first: B's first read opened A's key and
    # rolled A back, so A's INSERT(1) was lost, its INSERT(2) committed alone as a unit of its own, and A's
    # commit failed no_transaction: a partial transaction)
    async def run():
        rig = Rig(tmp_path)
        rig.service._backends.pop('database')
        a = await rig.open(instance='node-a')

        def ask(handle: str, op: str, **args: Any):
            return rig.ask('e1', f'db.{op}', {'correlationId': 'c1', 'handle': handle, **args})

        try:
            await ask(a, 'execute', sql='CREATE TABLE t (x INTEGER)')
            await ask(a, 'begin')
            await ask(a, 'execute', sql='INSERT INTO t VALUES (1)')
            # Node B opens the same binding, door and scope, and reads: it sees nothing of A's open transaction
            b = await rig.open(instance='node-b')
            assert b != a
            body, _ = await ask(b, 'read', sql='SELECT count(*) AS n FROM t')
            assert body['rows'] == [{'n': 0}]
            await ask(a, 'execute', sql='INSERT INTO t VALUES (2)')
            body, _ = await ask(a, 'commit')
            assert 'error' not in body, body
            body, _ = await ask(b, 'read', sql='SELECT x FROM t ORDER BY x')
            assert body['rows'] == [{'x': 1}, {'x': 2}]
        finally:
            await rig.service.aclose()

    asyncio.run(run())


@pytest.mark.parametrize(
    'instance',
    [None, '', 7, ['i1'], 'x' * 65, 'node/a', 'node a', 'nöde', '../i1'],
)
def test_an_open_with_no_instance_or_one_not_of_its_shape_is_refused_naming_it(tmp_path, instance):
    # The key names the door object, so an open that names none is refused before anything is asked
    async def run():
        rig = Rig(tmp_path)
        arguments = {'correlationId': 'c1', 'door': 'database', 'scope': ''}
        if instance is not None:
            arguments['instance'] = instance
        body, _ = await rig.ask('e1', 'door.open', arguments)
        error = _error(body)
        assert error == {'class': 'refused', 'message': INSTANCE_REFUSAL}
        assert 'door.open: instance' in error['message']
        assert rig.made == [] and rig.account.targets == [] and rig.account.limit_calls == []

    asyncio.run(run())


@pytest.mark.parametrize('instance', ['i', 'x' * 64, 'Node_A-1', '0123456789abcdef0123456789abcdef'])
def test_an_instance_of_its_shape_is_accepted(tmp_path, instance):
    # The pair: 1 to 64 of A-Z, a-z, 0-9, _ and -; rocketlib's uuid4().hex among them
    async def run():
        rig = Rig(tmp_path)
        await rig.open(instance=instance)
        assert len(rig.made) == 1

    asyncio.run(run())


def test_the_handle_caps_hold_a_pipeline_of_many_door_nodes(tmp_path):
    # Failing first: MAX_BINDING_HANDLES was 24, three doors by eight words, so with one handle per door object
    # a pipeline of nine nodes using all three doors was refused. Sixteen nodes, each using all three doors
    # on two scopes, open every handle at the default caps
    async def run():
        rig = Rig(tmp_path)
        assert (MAX_BINDING_HANDLES, MAX_INSTANCE_HANDLES) == (96, 6)
        for node in range(16):
            for door in ('database', 'vector', 'graph'):
                for scope in ('', '@org'):
                    await rig.open(door=door, scope=scope, instance=f'n{node}-{door}-{scope[1:] or "own"}')
        assert rig.service.open_handles('e1') == MAX_BINDING_HANDLES
        # One more is refused, naming the binding's cap
        body, _ = await rig.ask(
            'e1', 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'n16'}
        )
        assert 'MAX_BINDING_HANDLES' in _error(body)['message'] and '96' in _error(body)['message']

    asyncio.run(run())


def test_one_door_object_past_max_instance_handles_is_refused_and_another_still_opens(tmp_path):
    # One instance may not take its binding's whole cap
    async def run():
        rig = Rig(tmp_path, max_instance_handles=2)
        first = await rig.open(instance='i1')
        await rig.open(instance='i1', scope='@team')
        body, _ = await rig.ask(
            'e1', 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '@org', 'instance': 'i1'}
        )
        error = _error(body)
        assert error['class'] == 'refused' and 'MAX_INSTANCE_HANDLES' in error['message'] and '2' in error['message']
        assert len(rig.made) == 2
        # The pair: another door object of the binding opens the same key; and a handle closed makes room
        await rig.open(instance='i2', scope='@org')
        await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': first})
        await rig.open(instance='i1', scope='@org')

    asyncio.run(run())


def test_two_opens_of_one_key_at_once_leave_one_handle(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        arguments = {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': ''}
        bodies = await asyncio.gather(rig.ask('e1', 'door.open', arguments), rig.ask('e1', 'door.open', arguments))
        assert bodies[0][0]['handle'] == bodies[1][0]['handle']
        assert rig.service.open_handles('e1') == 1
        # Both were built; the one that lost the race was closed again
        assert len(rig.made) == 2 and [b.closed for b in rig.made].count(True) == 1

    asyncio.run(run())


def test_an_engine_opens_a_handle_for_every_binding_it_serves(tmp_path):
    # Failing first: the per-engine cap, 128, refused the 129th. A shared engine serves
    # unbounded bindings, and no binding's door is refused for the others'
    async def run():
        rig = Rig(tmp_path)
        cids = rig.admit('e1', 129)
        for cid in cids:
            await rig.open(cid=cid)
        assert rig.service.open_handles('e1') == 129

    asyncio.run(run())


#: Scope words of one binding that name scopes of their own, three doors each.
_WORDS = ('', '@me', '@team', '@org')

#: The binding cap these tests set: below the keys _WORDS gives, so the cap is reached with real scopes.
_CAP = 6


def test_a_binding_past_max_binding_handles_is_refused_naming_the_limit(tmp_path):
    # Failing first: the cap was the engine's (128), so one binding could hold any number below it
    async def run():
        rig = Rig(tmp_path, max_binding_handles=_CAP)
        # Each key its own door object, as rocketlib names them: the binding's cap is reached, never an instance's
        keys = [
            (door, word, f'n{n}')
            for n, (word, door) in enumerate(
                (word, door) for word in _WORDS for door in ('database', 'vector', 'graph')
            )
        ]
        keys = keys[: _CAP + 1]
        first = await rig.open(door=keys[0][0], scope=keys[0][1], instance=keys[0][2])
        for door, word, instance in keys[1:-1]:
            await rig.open(door=door, scope=word, instance=instance)
        door, word, instance = keys[-1]
        body, _ = await rig.ask(
            'e1', 'door.open', {'instance': instance, 'correlationId': 'c1', 'door': door, 'scope': word}
        )
        error = _error(body)
        assert error['class'] == 'refused' and 'MAX_BINDING_HANDLES' in error['message']
        assert str(_CAP) in error['message']
        assert len(rig.made) == _CAP
        # The cap is the binding's own: another binding of the engine opens the same key
        await rig.open(cid='c2', door=door, scope=word, instance=instance)
        # A handle closed makes room (the count is given back)
        await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': first})
        await rig.open(door=door, scope=word, instance=instance)

    asyncio.run(run())


def test_a_scope_word_in_another_case_is_the_same_handle(tmp_path):
    # The grammar folds case (@Team is @team), so the key does too: one handle per scope, never per spelling
    async def run():
        rig = Rig(tmp_path)
        first = await rig.open(scope='@team')
        again = await rig.open(scope='@TEAM')
        assert first == again and len(rig.made) == 1

    asyncio.run(run())


def test_engine_level_work_counts_as_one_binding(tmp_path):
    async def run():
        rig = Rig(tmp_path, max_binding_handles=2)
        _self_driven(rig)
        await rig.open(engine='e2', cid='')
        await rig.open(engine='e2', cid='', scope='@team')
        body, _ = await rig.ask('e2', 'door.open', {'instance': 'i1', 'correlationId': '', 'door': 'vector'})
        assert 'MAX_BINDING_HANDLES' in _error(body)['message']
        # The engine's bindings are not held by its engine-level work's cap
        await rig.open(engine='e2', cid='d1')

    asyncio.run(run())


# ==== Paging =====================================================================


def test_rows_within_one_page_are_answered_whole(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        assert len(body['rows']) == 20 and 'cursor' not in body

    asyncio.run(run())


# ==== Closing ====================================================================


def test_gw_close_closes_the_backend_and_answers_again_when_closed(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': handle})
        assert body == {} and rig.made[-1].closed
        body, _ = await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': handle})
        assert body == {}
        # The node closed it itself: the next request is plainly gone
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED

    asyncio.run(run())


@pytest.mark.parametrize('scope', ['=team/team-dev', '@team', '@org'])
def test_a_busy_handle_on_a_scope_the_caller_may_lose_is_decided_again_every_window_of_use(tmp_path, scope):
    # Failing first: decided at the open and at a reopen after 600 s idle only, so a removed member kept a busy
    # handle on the team's database for the binding's life
    from ai.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope=scope)
        decided = len(rig.account.targets)
        op = {'correlationId': 'c1', 'handle': handle}
        # Within the window the decision stands: no account call per operation
        rig.clock.now += REDECIDE_SECONDS - 1
        assert (await rig.ask('e1', 'db.read', op))[0] == {'op': 'read'}
        assert len(rig.account.targets) == decided
        # The member is removed; at the window's end the next operation is decided again, and refused
        rig.account.allowed, rig.account.reason = False, 'not_team_member'
        rig.clock.now += 1
        error = _error((await rig.ask('e1', 'db.read', op))[0])
        assert error['class'] == 'refused' and 'not_team_member' in error['message']
        assert rig.account.audits[-1]['reason'] == 'door_denied'
        # The backend is closed (rolled back) and nothing ran on it; the next operation is refused the same way
        assert rig.made[0].closed and rig.made[0].calls == [('read', {}, None)]
        assert _error((await rig.ask('e1', 'db.read', op))[0])['kind'] == 'handle_gone'
        opening = {'correlationId': 'c1', 'door': 'database', 'scope': scope, 'instance': 'i1'}
        assert 'not_team_member' in _error((await rig.ask('e1', 'door.open', opening))[0])['message']
        assert len(rig.made) == 1

    asyncio.run(run())


def test_a_handle_refused_on_its_new_decision_with_a_transaction_open_names_the_rollback(tmp_path):
    from ai.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope='=team/team-dev')
        op = {'correlationId': 'c1', 'handle': handle}
        await rig.ask('e1', 'db.begin', op)
        rig.account.allowed = False
        rig.clock.now += REDECIDE_SECONDS
        error = _error((await rig.ask('e1', 'db.execute', op))[0])
        assert error['class'] == 'refused' and 'transaction open on this handle was rolled back' in error['message']
        assert rig.made[0].closed and handle not in rig.service._handles
        error = _error((await rig.ask('e1', 'db.execute', op))[0])
        assert error['kind'] == KIND_HANDLE_GONE and 'decided again and refused' in error['message']

    asyncio.run(run())


@pytest.mark.parametrize('scope', ['', '@me'])
def test_the_callers_own_scope_is_not_decided_again_in_use(tmp_path, scope):
    # The pair: the caller's own scope needs no re-check
    from ai.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope=scope)
        decided = len(rig.account.targets)
        rig.account.allowed = False
        rig.clock.now += REDECIDE_SECONDS * 5
        assert (await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': handle}))[0] == {'op': 'read'}
        assert len(rig.account.targets) == decided

    asyncio.run(run())


def test_a_handle_is_not_idle_before_its_bound(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        await rig.open()
        rig.clock.now += 599
        await rig.service.sweep()
        assert not rig.made[0].closed

    asyncio.run(run())


def test_an_idle_handle_with_a_transaction_open_is_gone_naming_the_rollback(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.clock.now += 601
        await rig.service.sweep()
        assert rig.made[0].closed and handle not in rig.service._handles
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'rolled the transaction back' in error['message']
        assert '600 seconds' in error['message']
        # Said once; then plainly gone, so the node's door reopens
        body, _ = await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED
        assert len(rig.made) == 1

    asyncio.run(run())


def test_the_rollback_is_named_to_its_own_binding_only(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e2', 'db.read', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED
        body, _ = await rig.ask('e1', 'db.read', {'correlationId': 'c1', 'handle': handle})
        assert 'when its pipe ended' in _error(body)['message']

    asyncio.run(run())


def test_end_binding_and_end_engine_close_only_their_handles(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e2'].admit('d1', _control(control_id='=control/cccc', key='=control/cccc'), ALICE)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2')
        h3 = await rig.open(engine='e2', cid='d1')
        b1, b2, b3 = rig.made
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        assert b1.closed and not b2.closed and not b3.closed
        assert rig.service.open_handles('e1') == 1
        rig.service.end_engine_now('e1')
        await rig.settle()
        assert b2.closed and not b3.closed
        assert rig.service.open_handles('e1') == 0 and rig.service.open_handles() == 1
        assert h3 in rig.service._handles and h1 not in rig.service._handles and h2 not in rig.service._handles

    asyncio.run(run())


def test_the_servers_end_calls_reach_the_installed_service_from_another_thread(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        loop = asyncio.get_running_loop()
        install(rig.service, loop)
        try:
            await rig.open(cid='c1')
            await rig.open(engine='e1', cid='c2')
            await asyncio.to_thread(end_binding, 'e1', 'c1')
            for _ in range(20):
                await asyncio.sleep(0.01)
                await rig.settle()
            assert rig.made[0].closed and not rig.made[1].closed
            await asyncio.to_thread(end_engine, 'e1')
            for _ in range(20):
                await asyncio.sleep(0.01)
                await rig.settle()
            assert rig.made[1].closed
        finally:
            install(None)

    asyncio.run(run())


def test_the_end_calls_are_quiet_with_no_service_installed():
    install(None)
    end_binding('e1', 'c1')
    end_engine('e1')


def test_aclose_closes_every_handle(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        await rig.open(cid='c1')
        await rig.open(cid='c2')
        await rig.service.aclose()
        assert all(b.closed for b in rig.made) and rig.service.open_handles() == 0

    asyncio.run(run())


def test_the_stop_closes_what_an_end_left_waiting_so_every_transaction_rolls_back(tmp_path):
    # Failing first: the stop cancelled the close an end had started before it ran, and
    # that handle had already left the registry, so its backend was never closed and its slot never given back
    async def run():
        rig = Rig(tmp_path)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2')
        await rig.ask('e1', 'db.begin', {'correlationId': 'c1', 'handle': h1})
        await rig.ask('e1', 'db.begin', {'correlationId': 'c2', 'handle': h2})
        rig.service.end_binding_now('e1', 'c1')
        await rig.service.aclose()
        assert all(b.closed for b in rig.made)
        assert not any(b.in_transaction for b in rig.made)

    asyncio.run(run())


def test_after_the_stop_no_door_opens(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        await rig.service.aclose()
        body, _ = await rig.ask('e1', 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert _error(body)['class'] == 'refused' and 'stopping' in _error(body)['message']
        assert rig.made == []

    asyncio.run(run())


# ==== The in-process entry point =================================================


def test_answer_reaches_the_installed_service_and_says_when_there_is_none(tmp_path):
    async def run():
        install(None)
        body, _ = await answer(
            EngineRef('e1'), 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'}
        )
        assert _error(body)['class'] == 'transport'
        rig = Rig(tmp_path)
        install(rig.service, asyncio.get_running_loop())
        try:
            body, _ = await answer(
                EngineRef('e1'), 'door.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'}
            )
            assert body['dialect'] == 'sqlite'
        finally:
            install(None)

    asyncio.run(run())


# ==== The target the account decides on ==========================================


@pytest.mark.parametrize(
    'owner_kind, caller, word, how, actor',
    [
        ('user', ALICE, '', 'own', 'alice'),
        ('user', ALICE, '@me', 'own', 'alice'),
        ('user', ALICE, '@team', 'default_team', 'alice'),
        ('team', ALICE, '@org', 'org', 'alice'),
        ('org', ALICE, '@development', 'named_team', 'alice'),
        ('user', ALICE, '=team/team-dev', 'named_team', 'alice'),
        ('team', None, '=team/team-dev', 'deployment', ''),
        ('user', None, '', 'own', 'alice'),
        ('user', None, '@team', 'default_team', 'alice'),
        ('team', None, '', 'deployment', ''),
        ('team', None, '@team', 'deployment', ''),
        ('org', None, '', 'deployment', ''),
        ('org', None, '@org', 'org', ''),
    ],
)
def test_door_target_names_how_the_scope_was_reached(owner_kind, caller, word, how, actor):
    control = _control(owner_kind=owner_kind, rung='team' if owner_kind == 'team' else 'me')
    target = door_target(control, caller, DoorScope('org-1', '=team/team-dev'), word, 'graph', {})
    assert (target['how'], target['actor_user_id']) == (how, actor)
    assert set(target) == {
        'org_id',
        'kind',
        'id',
        'how',
        'actor_user_id',
        'door',
        'control_id',
        'rung',
        'limits',
        'owner_kind',
        'owner_id',
    }
    assert target['door'] == 'graph' and target['kind'] == 'team' and target['id'] == 'team-dev'
    assert target['owner_kind'] == owner_kind


@pytest.mark.parametrize(
    'fields, scope, word, owner',
    [
        # A team deployment's listener: the scope's owner is the control's own team
        (
            dict(rung='team', owner_kind='team', teamId='team-dev', userId='', caller_id=''),
            DoorScope('org-1', '=team/team-dev'),
            '',
            ('team', 'team-dev'),
        ),
        # An org deployment's scan: the scope's owner is the org itself
        (
            dict(rung='org', owner_kind='org', teamId='', userId='', caller_id='', env_team=''),
            DoorScope('org-1', '=org/org-1'),
            '',
            ('org', 'org-1'),
        ),
    ],
)
def test_a_deployments_target_carries_its_controls_owner(fields, scope, word, owner):
    # C3 (the account's hook; failing first: the target named the scope's owner only, so the hook had to
    # look the control up to check a 'deployment' target against the control's own owner)
    target = door_target(_control(**fields), None, scope, word, 'database', {})
    assert target['how'] == 'deployment'
    assert (target['owner_kind'], target['owner_id']) == owner
    # What the hook checks with no lookup: a team deployment reaches its own team, an org deployment its org
    if owner[0] == 'team':
        assert (target['kind'], target['id']) == ('team', target['owner_id'])
    else:
        assert (target['kind'], target['id']) == ('org', target['org_id'])


def test_the_targets_owner_is_the_controls_never_the_scopes_and_empty_when_it_names_none():
    # The pair: a caller of a user's control reaching their team names the control's owner (the user), not
    # the team; a control that names no owner kind gives '' for both
    target = door_target(_control(), ALICE, DoorScope('org-1', '=team/team-dev'), '@team', 'database', {})
    assert (target['kind'], target['id']) == ('team', 'team-dev')
    assert (target['owner_kind'], target['owner_id']) == ('user', 'alice')
    bare = SimpleNamespace(control_id='=control/zzzz', rung='me', owner_id='someone')
    target = door_target(bare, ALICE, DoorScope('org-1', '=user/alice'), '', 'database', {})
    assert (target['owner_kind'], target['owner_id']) == ('', '')


# ==== One deadline per operation, a watchdog, and closes that never wait for ever ==========


def _stuck(rig: Rig, handle: str, cid: str = 'c1', **args: Any) -> 'asyncio.Future':
    """A ``stuck`` operation on a handle, as a task: it returns only when its backend's cancel() is called."""
    return asyncio.ensure_future(rig.ask('e1', 'db.stuck', {'correlationId': cid, 'handle': handle, **args}))


@pytest.mark.parametrize('how', ['close', 'end_binding', 'end_engine'])
def test_a_close_during_a_stuck_operation_returns_promptly(tmp_path, how):
    # Failing first: door.close, the binding's end and the engine's end waited on the handle's lock, which the
    # running operation held for ever; now they cancel it, then take the lock
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        stuck = _stuck(rig, handle)
        await rig.until(lambda: rig.blocked)
        backend = rig.made[0]
        if how == 'close':
            body, _ = await asyncio.wait_for(rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': handle}), 5)
            assert body == {}
        elif how == 'end_binding':
            rig.service.end_binding_now('e1', 'c1')
        else:
            rig.service.end_engine_now('e1')
        await rig.until(lambda: backend.closed, seconds=5)
        # Its operation was cancelled (not waited out: the watchdog is minutes away) and answered handle_gone
        body, _ = await asyncio.wait_for(stuck, 5)
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        assert backend.cancels == 1

    asyncio.run(run())


def test_a_close_with_nothing_running_cancels_nothing(tmp_path):
    # The mutation pair: an idle handle's close takes its lock at once and calls no cancel
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'db.execute', {'correlationId': 'c1', 'handle': handle})
        await rig.ask('e1', 'door.close', {'correlationId': 'c1', 'handle': handle})
        assert rig.made[0].closed and rig.made[0].cancels == 0

    asyncio.run(run())


def _stuck_write(rig: Rig, handle: str, **args: Any) -> 'asyncio.Future':
    """A write that runs until cancelled, as a task."""
    arguments = {'correlationId': 'c1', 'handle': handle, 'stuck': True, **args}
    return asyncio.ensure_future(rig.ask('e1', 'db.execute', arguments))


# ==== A backend counts its transactions by its binding ========================


# =============================================================================
# Rows kept as their JSON: framed and paged as they are, never parsed
# =============================================================================

_RAW_ROWS = [
    [1, 'a', None, {'$decimal': '1.10'}],
    {'n': 2, 'text': 'héllo ☃', 'nested': [[], {}, [1, [2]]]},
    {'quote': 'a"b\\c\n', 'e': '\U0001f600'},
]
