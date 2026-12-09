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
Unit tests for ai.egress.doors.service: the doors listener (R7, plan Appendix K §7.2).

A fake backend, a fake account and a fake task engine stand in for the
database, the account layer and the server; the scope resolver and the OSS
target map are the real ones (the files land in a temporary directory). Most
tests drive :meth:`DoorsService.answer`, the path the listener answers every
request through; the hello is driven over a real loopback socket.
"""

from __future__ import annotations

import asyncio
import gc
import json
import threading
import struct
import time
import tracemalloc
from collections import deque
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from ai.account.base import AccountBase, DbDecision
from ai.account.models import AccountInfo
from ai.egress.doors import RawJSON, decode_message, encode_message, frame_length
from ai.egress.doors.backend import (
    KIND_BUSY,
    MAX_EXECUTE_TIMEOUT,
    MAX_TIMEOUT,
    WRITE_DEADLINE,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from ai.egress.doors import service as service_module
from ai.egress.doors.database import (
    DEFAULT_EXECUTE_TIMEOUT,
    DEFAULT_READ_TIMEOUT,
    EXPLAIN_TIMEOUT,
    SCHEMA_TIMEOUT,
    SCHEMA_TOTAL_SECONDS,
)
from ai.egress.doors.graph import DEFAULT_TIMEOUT as GRAPH_DEFAULT_TIMEOUT
from ai.egress.doors.graph import MAX_GRAPH_TIMEOUT
from ai.egress.doors.service import (
    _CANCEL_THREADS,
    _CLOSE_THREADS,
    _COMMIT_THREADS,
    _WORKER_THREADS,
    COMMIT_WAIT_TIMEOUT,
    DOORS_COMMIT_WORKERS,
    DOORS_WORKERS,
    HANDLE_REFUSED,
    INSTANCE_REFUSAL,
    KIND_HANDLE_GONE,
    LANE_COMMIT,
    LANE_ROLLBACK,
    MAX_BINDING_HANDLES,
    MAX_ENGINE_COMMITS,
    MAX_ENGINE_OPERATIONS,
    MAX_INSTANCE_HANDLES,
    PAGE_TTL,
    TRANSACTION_DOORS,
    DoorsService,
    _run_seconds,
    _wait_seconds,
    answer,
    door_target,
    end_binding,
    end_engine,
    install,
)
from ai.egress.doors.targets import TargetResolver
from ai.egress.doors.vector import MAX_VECTOR_TIMEOUT
from ai.egress.identity import EngineRef, IdentityError
from ai.modules.task.door_scope import DoorScope
from ai.modules.task.task_control import TaskControl

# ==== Fakes ======================================================================

TOKENS = {'token-1': 'e1', 'token-2': 'e2'}

#: The broker's two settings: the targets come from the provisioner, their DSNs cached.
BROKER = {'RR_DB_BROKER_URL': 'https://broker.example/provision', 'RR_DB_BROKER_TOKEN': 'broker-token'}

#: A backend's fixed sentence for a connect or login failure (backend.DoorConnectFailure).
CONNECT_FAILURE = 'the database door could not reach its database or log in to it; the server log names the cause'


class FakeIdentity:
    """Engines by token, from loopback only, as TaskIdentity proves them."""

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        if token not in TOKENS:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef(TOKENS[token])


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
        rung='spec',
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
        page_bytes: int = 1024 * 1024,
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
            identity=FakeIdentity(),
            engine_of=self.engines.get,
            account=self.account,
            resolver=self.resolver,
            backends={'database': factory, 'vector': factory, 'graph': factory},
            clock=self.clock,
            page_bytes=page_bytes,
            **options,
        )

    async def ask(self, engine: str, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None):
        return await self.service.answer(EngineRef(engine), command, arguments, data)

    async def open(
        self, engine: str = 'e1', cid: str = 'c1', door: str = 'database', scope: str = '', instance: str = 'i1'
    ) -> str:
        arguments = {'correlationId': cid, 'door': door, 'scope': scope, 'instance': instance}
        body, _ = await self.ask(engine, 'gw.open', arguments)
        assert 'handle' in body, body
        return body['handle']

    async def settle(self) -> None:
        # Every task the service started, to its end; a finished task leaves _tasks in its done callback, which
        # needs a turn of the loop, so the loop is given one each time round (else the wait spins on Windows)
        while self.service._tasks:
            pending = [task for task in self.service._tasks if not task.done()]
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


async def _exchange(port: int, frames: List[Dict[str, Any]]) -> List[Optional[Dict[str, Any]]]:
    """Send frames on one connection and read a reply to each; None where the connection ended."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    replies: List[Optional[Dict[str, Any]]] = []
    try:
        for frame in frames:
            writer.write(encode_message(frame))
            await writer.drain()
            try:
                length = frame_length(await reader.readexactly(4))
                replies.append(decode_message(await reader.readexactly(length))[0])
            except asyncio.IncompleteReadError:
                replies.append(None)
                break
        if replies and replies[-1] is not None:
            # A closed connection reads as EOF
            try:
                await asyncio.wait_for(reader.readexactly(1), 0.5)
                replies.append({'open': True})
            except (asyncio.IncompleteReadError, asyncio.TimeoutError):
                replies.append(None)
    finally:
        writer.close()
    return replies


def test_a_good_hello_proves_the_engine_and_its_requests_are_answered(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            replies = await _exchange(
                port,
                [
                    {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}},
                    {
                        'seq': 1,
                        'command': 'gw.open',
                        'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
                    },
                ],
            )
        finally:
            server.close()
        assert replies[0] == {'seq': 0, 'success': True, 'message': '', 'body': {}}
        assert replies[1]['seq'] == 1 and replies[1]['success'] is True
        assert replies[1]['body']['dialect'] == 'sqlite' and len(replies[1]['body']['handle']) == 32
        assert replies[1]['body']['inTransaction'] is False

    asyncio.run(run())


@pytest.mark.parametrize(
    'first',
    [
        {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'not-a-token'}},
        {'seq': 0, 'command': 'gw.hello', 'arguments': {}},
        {'seq': 0, 'command': 'gw.open', 'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'}},
    ],
)
def test_a_bad_or_missing_hello_is_refused_and_the_connection_closed(tmp_path, first):
    async def run():
        rig = Rig(tmp_path)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            replies = await _exchange(port, [first])
        finally:
            server.close()
        assert replies[0]['success'] is False
        assert replies[0]['body']['error']['class'] == 'refused'
        assert replies[-1] is None
        assert rig.made == []

    asyncio.run(run())


@pytest.mark.parametrize(
    'shape',
    [
        'small_ints',
        'one_char_strings',
        'empty_strings',
        'floats',
        'nested_lists',
        'small_dicts',
        'one_long_string',
        'empty_containers',
        'astral_strings',
        'one_long_astral_string',
        'bmp_strings',
        'ascii_beside_one_emoji',
        'escaped_astral_strings',
        'escaped_bmp_strings',
    ],
)
def test_what_a_header_decodes_to_is_charged_at_least_at_what_it_holds(shape):
    # json.loads' objects can outweigh the header's text many times over (a list of one-character strings): the
    # charge counted from the text before decoding is at least what decoding holds, for every worst shape
    from ai.egress.doors.service import decoded_charge

    n = 100_000
    values = {
        'small_ints': [1] * n,
        'one_char_strings': ['a'] * n,
        'empty_strings': [''] * n,
        'floats': [0.123456789 + i for i in range(n)],
        'nested_lists': [[[]] for _ in range(n // 2)],
        'small_dicts': [{'a': i} for i in range(n // 4)],
        'one_long_string': 'x' * (8 * n),
        'empty_containers': [{} for _ in range(n // 2)],
        # Wide characters: the decoded str holds 4 (past the BMP) or 2 (past Latin-1) bytes a character
        'astral_strings': ['\U0001f600' * 4] * (n // 4),
        'one_long_astral_string': '\U0001f600' * (2 * n),
        'bmp_strings': ['\u4e2d' * 4] * (n // 4),
        'ascii_beside_one_emoji': 'x' * (8 * n) + '\U0001f600',
        # The same wide characters written as JSON escapes in ASCII text (ensure_ascii)
        'escaped_astral_strings': ['\U0001f600' * 4] * (n // 4),
        'escaped_bmp_strings': ['\u4e2d' * 4] * (n // 4),
    }[shape]
    raw = json.dumps(
        {'command': 'gw.db.execute', 'arguments': {'params': values}},
        separators=(',', ':'),
        ensure_ascii=shape.startswith('escaped'),
    ).encode('utf-8')
    del values
    gc.collect()
    tracemalloc.start()
    try:
        # The decoded text and what json.loads builds from it, at their peak together (decode_message's step)
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        decoded = json.loads(raw.decode('utf-8'))
        peak = tracemalloc.get_traced_memory()[1] - before
        del decoded
    finally:
        tracemalloc.stop()
    assert decoded_charge(raw) >= peak, (shape, decoded_charge(raw), peak)


async def _frame_rig(tmp_path):
    """A rig and its listener on a port: ``(rig, server, port)``."""
    rig = Rig(tmp_path)
    server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
    return rig, server, server.sockets[0].getsockname()[1]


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


def test_a_header_nested_past_the_bound_closes_its_connection_and_gives_its_charge_back(tmp_path):
    # A request whose header nests deeper than json.loads can recurse: refused before it is decoded, the connection
    # closed, the frame's charge given back (it escaped with its charge pinned before)
    from ai.egress.doors import MAX_HEADER_DEPTH

    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        memory = rig.service._memory
        try:
            level = memory.used
            reader, writer = await _linked(port)
            deep = b'{"seq":1,"command":"gw.open","arguments":' + b'[' * 100_000 + b']' * 100_000 + b'}'
            writer.write(struct.pack('>I', len(deep)) + deep)
            await writer.drain()
            assert await _closed(reader)
            assert await _settles(memory, level)
            # Just inside the bound, the frame is decoded and answered
            reader, writer = await _linked(port)
            nested = '[' * (MAX_HEADER_DEPTH - 3) + ']' * (MAX_HEADER_DEPTH - 3)
            frame = {
                'seq': 2,
                'command': 'gw.open',
                'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
            }
            body = json.dumps(frame)[:-2] + ', "x": ' + nested + '}}'
            writer.write(struct.pack('>I', len(body)) + body.encode())
            await writer.drain()
            length = frame_length(await reader.readexactly(4))
            assert decode_message(await reader.readexactly(length))[0]['seq'] == 2
            writer.close()
        finally:
            server.close()

    asyncio.run(run())


def test_the_depth_check_reads_a_long_string_in_flat_memory_and_little_time():
    # A header past the bracket count's early exit, with one long string: the string pattern keeps no backtracking
    # state (the plain alternation held gigabytes for a 60 MiB string, measured): peak and time stay small
    from ai.egress.doors import header_too_deep

    for body in (b'x' * (16 * 1024 * 1024), b'ab\\"' * (4 * 1024 * 1024)):
        # Seventy sibling lists: past the early exit (more than 64 brackets), two levels deep
        header = b'{"a":[' + b'[],' * 70 + b'[]],"s":"' + body + b'"}'
        gc.collect()
        tracemalloc.start()
        try:
            before = tracemalloc.get_traced_memory()[0]
            started = time.perf_counter()
            assert header_too_deep(header) is False
            took = time.perf_counter() - started
            peak = tracemalloc.get_traced_memory()[1] - before
        finally:
            tracemalloc.stop()
        assert peak < len(header), f'{peak / 2**20:.0f} MiB for a {len(header) / 2**20:.0f} MiB header'
        assert took < 5, f'{took:.1f} s'


def test_a_malformed_deep_header_is_refused_by_the_decoder_and_gives_its_charge_back(tmp_path):
    # The depth bound is for well-formed headers: unbalanced brackets are left to json.loads, whose own failure
    # refuses the frame; the connection closes and the pool returns to its level
    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        memory = rig.service._memory
        try:
            level = memory.used
            reader, writer = await _linked(port)
            deep = b'{"seq":1,"command":"gw.open","arguments":' + b'[' * 100_000 + b'}'
            writer.write(struct.pack('>I', len(deep)) + deep)
            await writer.drain()
            assert await _closed(reader)
            assert await _settles(memory, level)
        finally:
            server.close()

    asyncio.run(run())


def test_a_hello_nested_past_the_bound_is_a_clean_close(tmp_path):
    # The hello is decoded before any token is proven: a deep one closes the connection, and the listener's serve
    # returns rather than raising
    async def run():
        rig = Rig(tmp_path)
        served = []

        async def serve(reader, writer):
            try:
                await rig.service.serve(reader, writer)
                served.append('returned')
            except BaseException as error:  # noqa: BLE001 - what the listener let escape is the finding
                served.append(type(error).__name__)

        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection('127.0.0.1', port)
            deep = b'{"seq":0,"command":"gw.hello","arguments":' + b'[' * 20_000 + b']' * 20_000 + b'}'
            writer.write(struct.pack('>I', len(deep)) + deep)
            await writer.drain()
            assert await _closed(reader)
            for _ in range(100):
                if served:
                    break
                await asyncio.sleep(0.01)
            assert served == ['returned']
        finally:
            server.close()

    asyncio.run(run())


def test_a_frame_announced_and_never_sent_gives_its_charge_back_at_its_read_timeout(tmp_path, monkeypatch):
    # Its length is read and its charge taken; the payload never comes: at the read timeout the charge goes back and
    # the connection closes
    import ai.egress.doors.service as doors_service

    monkeypatch.setattr(doors_service, 'FRAME_READ_TIMEOUT', 0.2)

    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        memory = rig.service._memory
        try:
            level = memory.used
            reader, writer = await _linked(port)
            writer.write(struct.pack('>I', 1_000_000))
            await writer.drain()
            for _ in range(100):
                if memory.used > level:
                    break
                await asyncio.sleep(0.01)
            assert memory.used == level + doors_service.FRAME_CHARGE * 1_000_000, 'charged while it waits'
            assert await _closed(reader)
            assert await _settles(memory, level)
        finally:
            server.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    'raised', [ValueError, KeyError, RuntimeError, MemoryError, RecursionError, ZeroDivisionError, OSError, TypeError]
)
def test_whatever_the_decode_step_raises_the_pool_returns_to_its_level(tmp_path, monkeypatch, raised):
    # Property: every exception type out of the decode step, the frame's charges and slots all go back
    import ai.egress.doors.service as doors_service

    def decode(raw):
        raise raised('from the decode step')

    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        memory = rig.service._memory
        try:
            level = memory.used
            reader, writer = await _linked(port)
            monkeypatch.setattr(doors_service, 'decode_message', decode)
            frame = encode_message(_opening(1))
            writer.write(frame)
            await writer.drain()
            assert await _closed(reader)
            assert await _settles(memory, level)
        finally:
            server.close()

    asyncio.run(run())


def test_an_engines_requests_in_flight_are_bounded_across_its_connections(tmp_path, monkeypatch):
    # In flight is bounded per ENGINE, across its connections, a closed one's requests included until they end: an
    # engine that reconnects and sends more never runs past the bound
    import ai.egress.doors.service as doors_service

    monkeypatch.setattr(doors_service, 'MAX_IN_FLIGHT_PER_ENGINE', 2)

    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        links = []
        try:
            reader, writer = await _linked(port)
            links.append(writer)
            # Three handles (a handle runs one call at a time), each blocking in its backend
            handles = []
            for seq, instance in enumerate(('i1', 'i2', 'i3'), start=1):
                opening = {
                    'seq': seq,
                    'command': 'gw.open',
                    'arguments': {'instance': instance, 'correlationId': 'c1', 'door': 'database'},
                }
                handles.append((await _asked(reader, writer, opening))['body']['handle'])

            def block(seq, handle):
                return encode_message(
                    {'seq': seq, 'command': 'gw.db.block', 'arguments': {'correlationId': 'c1', 'handle': handle}}
                )

            writer.write(block(10, handles[0]) + block(11, handles[1]))
            await writer.drain()
            # A second connection of the same engine (the first one dropped, say) sends another
            other_reader, other = await _linked(port)
            links.append(other)
            other.write(block(12, handles[2]))
            await other.drain()
            await asyncio.sleep(0.3)
            assert len(rig.blocked) == 2, 'the third waits for a slot of its engine'
            rig.gate.set()
            for _ in range(300):
                if len(rig.blocked) == 3:
                    break
                await asyncio.sleep(0.01)
            assert len(rig.blocked) == 3
        finally:
            rig.gate.set()
            for writer in links:
                writer.close()
            server.close()

    asyncio.run(run())


def test_past_an_engines_connection_cap_its_oldest_connection_closes_and_the_new_one_is_served(tmp_path):
    # An engine's connections are capped (its client keeps one and reconnects only when it dropped): each holds frames,
    # so their number bounds what the listener holds for the engine. A hello past the cap is never refused, which
    # would fail honest work: the oldest connection closes and the new one is taken and served
    from ai.egress.doors.service import MAX_CONNECTIONS_PER_ENGINE

    hello = {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}
    opening = {
        'seq': 1,
        'command': 'gw.open',
        'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
    }

    async def send(reader, writer, frame):
        writer.write(encode_message(frame))
        await writer.drain()
        length = frame_length(await reader.readexactly(4))
        return decode_message(await reader.readexactly(length))[0]

    async def run():
        rig = Rig(tmp_path)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        held = []
        try:
            for _ in range(MAX_CONNECTIONS_PER_ENGINE + 1):
                reader, writer = await asyncio.open_connection('127.0.0.1', port)
                assert (await send(reader, writer, hello))['success'] is True
                held.append((reader, writer))
            # The oldest was closed by the listener: it reads EOF
            oldest_reader, _ = held[0]
            assert await asyncio.wait_for(oldest_reader.read(1), 5) == b''
            # The newest is served, and the engine holds no more than the cap
            newest_reader, newest_writer = held[-1]
            assert (await send(newest_reader, newest_writer, opening))['success'] is True
            assert len(next(iter(rig.service._connections.values()))) == MAX_CONNECTIONS_PER_ENGINE
        finally:
            for _, writer in held:
                writer.close()
            server.close()

    asyncio.run(run())


async def _linked(port, token='token-1'):
    """A connection with its hello answered: ``(reader, writer)``."""
    reader, writer = await asyncio.open_connection('127.0.0.1', port)
    writer.write(encode_message({'seq': 0, 'command': 'gw.hello', 'arguments': {'token': token}}))
    await writer.drain()
    length = frame_length(await reader.readexactly(4))
    assert decode_message(await reader.readexactly(length))[0]['success'] is True
    return reader, writer


async def _asked(reader, writer, frame):
    writer.write(encode_message(frame))
    await writer.drain()
    length = frame_length(await reader.readexactly(4))
    return decode_message(await reader.readexactly(length))[0]


def _opening(seq=1):
    return {
        'seq': seq,
        'command': 'gw.open',
        'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
    }


def test_an_evicted_connections_request_in_flight_runs_once_and_gives_back_every_charge(tmp_path):
    # A request in flight on the connection a later hello evicts: its backend call runs to its end, once (nothing
    # replays it; the client fails it as a dropped connection and never resends a written request), its reply is
    # undeliverable, and every byte it and its frame held goes back: the pool returns to its level
    from ai.egress.doors.service import MAX_CONNECTIONS_PER_ENGINE

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        links = []
        try:
            reader, writer = await _linked(port)
            links.append(writer)
            handle = (await _asked(reader, writer, _opening()))['body']['handle']
            level = memory.used
            writer.write(
                encode_message(
                    {'seq': 2, 'command': 'gw.db.block', 'arguments': {'correlationId': 'c1', 'handle': handle}}
                )
            )
            await writer.drain()
            for _ in range(200):
                if rig.blocked:
                    break
                await asyncio.sleep(0.01)
            assert rig.blocked, 'the request is in flight'
            for _ in range(MAX_CONNECTIONS_PER_ENGINE):
                links.append((await _linked(port))[1])
            assert await asyncio.wait_for(reader.read(1), 5) == b'', 'the first connection was evicted'
            rig.gate.set()
            for _ in range(500):
                if memory.used == level:
                    break
                await asyncio.sleep(0.01)
            assert memory.used == level
            assert [op for op, _, _ in rig.made[0].calls].count('block') == 1
        finally:
            rig.gate.set()
            for writer in links:
                writer.close()
            server.close()

    asyncio.run(run())


def test_a_hello_evicts_only_its_own_engines_connections(tmp_path):
    # Eviction follows the proven identity: with two engines at the cap, a hello of the first closes the first's
    # oldest connection and none of the second's, which are all still served
    from ai.egress.doors.service import MAX_CONNECTIONS_PER_ENGINE

    async def run():
        rig = Rig(tmp_path)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        first, second = [], []
        try:
            for _ in range(MAX_CONNECTIONS_PER_ENGINE):
                first.append(await _linked(port, 'token-1'))
                second.append(await _linked(port, 'token-2'))
            first.append(await _linked(port, 'token-1'))
            assert await asyncio.wait_for(first[0][0].read(1), 5) == b''
            # Every connection of the second engine still answers (an open it may not make is still an answer)
            for seq, (reader, writer) in enumerate(second, start=1):
                assert (await _asked(reader, writer, _opening(seq)))['seq'] == seq
            assert sorted(len(writers) for writers in rig.service._connections.values()) == [4, 4]
        finally:
            for _, writer in first + second:
                writer.close()
            server.close()

    asyncio.run(run())


def test_two_live_links_of_one_engine_reconnecting_in_turn_evict_nothing(tmp_path):
    # Below the cap a hello evicts nothing, so two links of one engine that reconnect in turn never close each other:
    # no eviction loops between them, and both are served after every round
    async def run():
        rig = Rig(tmp_path)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        links = [await _linked(port), await _linked(port)]
        try:
            for round_ in range(10):
                which = round_ % 2
                links[which][1].close()
                links[which] = await _linked(port)
                for seq, (reader, writer) in enumerate(links, start=1):
                    assert (await _asked(reader, writer, _opening(seq)))['success'] is True
            await asyncio.sleep(0.05)
            assert [len(writers) for writers in rig.service._connections.values()] == [2]
        finally:
            for _, writer in links:
                writer.close()
            server.close()

    asyncio.run(run())


def test_a_request_frame_is_charged_to_the_pool_until_answered_and_one_it_cannot_hold_closes_the_connection(
    tmp_path, monkeypatch
):
    # A frame's bytes are the listener's to hold from its length to its answer: reserved under the engine before its
    # payload is read (twice its length: the frame and what it decodes to) and given back once it is answered; a small
    # one the pool refuses takes the request reserve; one neither holds is answered as memory and the connection
    # closes, its bytes never read
    from ai.egress.doors.service import FRAME_CHARGE, FRAME_TOO_LARGE, RESERVE_REFUSED, decoded_charge

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        calls = []
        reserve, release = memory.reserve_parked, memory.release_parked
        monkeypatch.setattr(
            memory,
            'reserve_parked',
            lambda party, size, **kw: calls.append(('reserve', party, size)) or reserve(party, size, **kw),
        )
        monkeypatch.setattr(
            memory,
            'release_parked',
            lambda party, size, **kw: calls.append(('release', party, size)) or release(party, size, **kw),
        )
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        opening = {
            'seq': 1,
            'command': 'gw.open',
            'arguments': {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'},
        }
        try:
            replies = await _exchange(
                port, [{'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}, opening]
            )
            assert replies[1]['success'] is True
            for _ in range(50):
                if any(call[0] == 'release' for call in calls):
                    break
                await asyncio.sleep(0.01)
            message = encode_message(opening)[4:]
            size, decoded = FRAME_CHARGE * len(message), decoded_charge(message)
            party = calls[0][1]
            assert calls == [('reserve', party, size), ('reserve', party, decoded), ('release', party, size + decoded)]
            assert calls[0][1].startswith('engine:')

            # The pool refuses the next frames: each small one is charged to the request reserve beside it (memory
            # rule 9). A request that would wait on the pool (an open) is answered as memory under its own seq, never
            # run, the connection kept; a request that frees memory (a handle's close) is run; the reserve is given
            # back after each
            reserved = []
            take, give = memory.reserve_request, memory.release_request
            monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
            monkeypatch.setattr(
                memory, 'reserve_request', lambda party, size: reserved.append(('reserve', size)) or take(party, size)
            )
            monkeypatch.setattr(
                memory, 'release_request', lambda party, size: reserved.append(('release', size)) or give(party, size)
            )
            closing = {'seq': 2, 'command': 'gw.close', 'arguments': {'correlationId': 'c1', 'handle': 'no-such'}}
            ran: List[Any] = []
            real_close = rig.service._close

            async def recording_close(engine, arguments):
                ran.append(arguments.get('handle'))
                return await real_close(engine, arguments)

            monkeypatch.setattr(rig.service, '_close', recording_close)
            replies = await _exchange(
                port, [{'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}, opening, closing]
            )
            assert ran == ['no-such'], 'the close was run, the open was not'
            assert replies[1]['seq'] == 1 and replies[1]['success'] is False
            assert replies[1]['body']['error'] == {'class': 'memory', 'message': RESERVE_REFUSED}
            # The close, sent on the same connection after the refusal, was read and run: the connection stayed open
            assert replies[2]['seq'] == 2, 'the connection stayed open after the refusal'
            assert replies[2]['body'].get('error', {}).get('class') != 'memory', 'the close was run'
            for _ in range(50):
                if memory.request_reserve_used == 0:
                    break
                await asyncio.sleep(0.01)
            assert memory.request_reserve_used == 0
            message = encode_message(opening)[4:]
            assert reserved[:3] == [
                ('reserve', FRAME_CHARGE * len(message)),
                ('reserve', decoded_charge(message)),
                ('release', FRAME_CHARGE * len(message) + decoded_charge(message)),
            ]

            # The mutation pair: the reserve refuses it too: answered as memory, the connection closed
            monkeypatch.setattr(memory, 'reserve_request', lambda party, size: False)
            replies = await _exchange(
                port, [{'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}, closing]
            )
            assert replies[1]['success'] is False
            assert replies[1]['body']['error'] == {'class': 'memory', 'message': FRAME_TOO_LARGE}
            assert replies[-1] is None
        finally:
            server.close()

    asyncio.run(run())


def test_a_frame_split_between_the_pool_and_the_request_reserve_gives_each_back_its_own_part(tmp_path, monkeypatch):
    # The pool takes the frame's length charge and refuses its decoded charge, which the reserve takes; once the close
    # is answered, the pool gets back the first part and the reserve the second
    from ai.egress.doors.service import FRAME_CHARGE, decoded_charge

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        given: List[Any] = []
        take, give_pool, give_reserve = memory.reserve_parked, memory.release_parked, memory.release_request
        answers = iter([True, False])
        monkeypatch.setattr(
            memory, 'reserve_parked', lambda party, size, **kw: next(answers, True) and take(party, size, **kw)
        )
        monkeypatch.setattr(
            memory,
            'release_parked',
            lambda party, size, **kw: given.append(('pool', size)) or give_pool(party, size, **kw),
        )
        monkeypatch.setattr(
            memory, 'release_request', lambda party, size: given.append(('reserve', size)) or give_reserve(party, size)
        )
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        hello = {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}
        # The hello is read before the frame loop, so its own frame takes nothing from the pool
        closing = {'seq': 1, 'command': 'gw.close', 'arguments': {'correlationId': 'c1', 'handle': 'no-such'}}
        try:
            level = memory.used
            replies = await _exchange(port, [hello, closing])
            assert replies[1]['seq'] == 1
            for _ in range(50):
                if len(given) == 2:
                    break
                await asyncio.sleep(0.01)
            message = encode_message(closing)[4:]
            assert sorted(given) == [('pool', FRAME_CHARGE * len(message)), ('reserve', decoded_charge(message))]
            assert memory.used == level and memory.request_reserve_used == 0
        finally:
            server.close()

    asyncio.run(run())


def test_one_frames_charge_to_the_request_reserve_is_bounded_as_a_whole_not_per_part(tmp_path, monkeypatch):
    # A close carrying ~20 KB: its length charge (~40 KB) fits the reserve's per-frame bound, its decoded charge on top
    # does not, so the frame is refused, though each part alone is under the bound
    from ai.egress.doors.memory import REQUEST_RESERVE_FRAME_BYTES
    from ai.egress.doors.service import FRAME_CHARGE, FRAME_TOO_LARGE, decoded_charge

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        hello = {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}
        closing = {'seq': 1, 'command': 'gw.close', 'arguments': {'correlationId': 'c1', 'handle': 'x' * 20_000}}
        message = encode_message(closing)[4:]
        first, second = FRAME_CHARGE * len(message), decoded_charge(message)
        assert first <= REQUEST_RESERVE_FRAME_BYTES and second <= REQUEST_RESERVE_FRAME_BYTES
        assert first + second > REQUEST_RESERVE_FRAME_BYTES
        try:
            replies = await _exchange(port, [hello, closing])
            assert replies[1]['body']['error'] == {'class': 'memory', 'message': FRAME_TOO_LARGE}
            assert replies[-1] is None
            assert memory.request_reserve_used == 0
        finally:
            server.close()

    asyncio.run(run())


_HELLO = {'seq': 0, 'command': 'gw.hello', 'arguments': {'token': 'token-1'}}
_CLOSING = {'seq': 1, 'command': 'gw.close', 'arguments': {'correlationId': 'c1', 'handle': 'no-such'}}


def _fill_reserve_part(memory, key: str) -> int:
    """Fill one party's part of the request reserve in the largest pieces one frame may take: the bytes taken."""
    from ai.egress.doors.memory import REQUEST_RESERVE_FRAME_BYTES

    taken = 0
    while memory.reserve_request(key, REQUEST_RESERVE_FRAME_BYTES):
        taken += REQUEST_RESERVE_FRAME_BYTES
    while memory.reserve_request(key, 1024):
        taken += 1024
    return taken


def test_a_frame_read_through_the_request_reserve_gives_it_back_before_its_request_runs(tmp_path, monkeypatch):
    # The reserve pays for reading a frame, not for running it: while the close it carried still runs (held here on
    # an event, as a cursor's fetch waits on the pool for its rows), the reserve holds nothing of it
    async def run():
        rig, server, port = await _frame_rig(tmp_path)
        memory = rig.service._memory
        monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        entered, go = asyncio.Event(), asyncio.Event()

        async def slow_close(engine, arguments):
            entered.set()
            await go.wait()
            return {}

        monkeypatch.setattr(rig.service, '_close', slow_close)
        try:
            reader, writer = await _linked(port)
            writer.write(encode_message(_CLOSING))
            await writer.drain()
            await asyncio.wait_for(entered.wait(), 5)
            assert memory.request_reserve_used == 0, 'the reserve is held while the request runs'
            go.set()
            length = frame_length(await reader.readexactly(4))
            assert decode_message(await reader.readexactly(length))[0]['seq'] == 1
            writer.close()
        finally:
            server.close()

    asyncio.run(run())


@pytest.mark.parametrize('how', ['read_timeout', 'disconnect', 'cancel'])
def test_a_frame_charged_to_the_request_reserve_gives_it_back_on_every_exit_while_it_is_read(
    tmp_path, monkeypatch, how
):
    # Its length read and its charge taken from the reserve, the payload never completes: at the read timeout, at the
    # node's disconnect, or at the connection's cancel, the reserve is given back
    import ai.egress.doors.service as doors_service

    monkeypatch.setattr(doors_service, 'FRAME_READ_TIMEOUT', 0.2 if how == 'read_timeout' else 30.0)

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        handlers: List[Any] = []

        async def serve(reader, writer):
            handlers.append(asyncio.current_task())
            await rig.service.serve(reader, writer)

        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            reader, writer = await _linked(port)
            writer.write(struct.pack('>I', 1000) + b'{"seq"')
            await writer.drain()
            for _ in range(100):
                if memory.request_reserve_used:
                    break
                await asyncio.sleep(0.01)
            assert memory.request_reserve_used == doors_service.FRAME_CHARGE * 1000, 'charged while it is read'
            if how == 'disconnect':
                writer.close()
            elif how == 'cancel':
                handlers[0].cancel()
            for _ in range(300):
                if memory.request_reserve_used == 0:
                    break
                await asyncio.sleep(0.01)
            assert memory.request_reserve_used == 0
            writer.close()
        finally:
            server.close()

    asyncio.run(run())


@pytest.mark.parametrize('org', ['org-x', ''])
def test_the_request_reserves_part_is_the_engines_org_or_the_one_part_of_every_engine_with_no_org(
    tmp_path, monkeypatch, org
):
    # Through the listener: with that part full a small frame is refused (the connection closed); the part given back,
    # the same frame is read and run. An engine with no org (a shared engine) charges the one part all such engines
    # share, never a part of its own
    from ai.egress.doors.service import FRAME_TOO_LARGE, RESERVE_PARTY_NO_ORG

    async def run():
        rig = Rig(tmp_path)
        if org:
            rig.engines['e1'].org_id = org
        memory = rig.service._memory
        monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        key = org or RESERVE_PARTY_NO_ORG
        try:
            taken = _fill_reserve_part(memory, key)
            replies = await _exchange(port, [_HELLO, _CLOSING])
            assert replies[1]['body']['error'] == {'class': 'memory', 'message': FRAME_TOO_LARGE}
            assert replies[-1] is None
            # The mutation pair: the part given back, the same frame is read and run
            memory.release_request(key, taken)
            replies = await _exchange(port, [_HELLO, _CLOSING])
            assert replies[1]['seq'] == 1 and replies[1]['body'].get('error', {}).get('class') != 'memory'
        finally:
            server.close()

    asyncio.run(run())


def test_a_frame_read_through_the_request_reserve_whose_command_is_not_text_is_refused_and_the_connection_kept(
    tmp_path, monkeypatch
):
    # A list as the command (unhashable) is answered as refused under its seq; the close after it is read and run
    from ai.egress.doors.service import COMMAND_NOT_TEXT

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        server = await asyncio.start_server(rig.service.serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        odd = {'seq': 1, 'command': ['gw.close'], 'arguments': {}}
        closing = dict(_CLOSING, seq=2)
        try:
            replies = await _exchange(port, [_HELLO, odd, closing])
            assert replies[1]['seq'] == 1
            assert replies[1]['body']['error'] == {'class': 'refused', 'message': COMMAND_NOT_TEXT}
            assert replies[2]['seq'] == 2, 'the connection stayed open'
            assert memory.request_reserve_used == 0
        finally:
            server.close()

    asyncio.run(run())


@pytest.mark.parametrize('path', ['ran', 'refused'])
def test_a_node_that_stops_reading_has_its_connection_closed_and_everything_its_request_held_given_back(
    tmp_path, monkeypatch, path
):
    # The listener's side of the connection stops draining once the hello is answered (the node stopped reading). A
    # request that RAN (a close) and a refusal written in the read loop (an open the request reserve carried) each end
    # at the write timeout: the connection closes, the pool and the reserve are back where they were, and the
    # engine's slots are free
    import ai.egress.doors.service as doors_service

    # raising=False: the same test runs, and fails, on a listener without the bound
    monkeypatch.setattr(doors_service, 'FRAME_WRITE_TIMEOUT', 0.2, raising=False)

    async def run():
        rig = Rig(tmp_path)
        memory = rig.service._memory
        if path == 'refused':
            monkeypatch.setattr(memory, 'reserve_parked', lambda party, size, **kw: False)
        server_writers: List[Any] = []

        async def serve(reader, writer):
            server_writers.append(writer)
            await rig.service.serve(reader, writer)

        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        level = memory.used
        try:
            reader, writer = await _linked(port)

            async def never() -> None:
                await asyncio.Event().wait()

            server_writers[0].drain = never
            frame = _CLOSING if path == 'ran' else dict(_CLOSING, command='gw.open')
            writer.write(encode_message(frame))
            await writer.drain()
            # The stalled drain is the listener's view only: the bytes it wrote still reach the node, so the node reads
            # them and then the end of the connection; without the bound it never sees the end
            try:
                await asyncio.wait_for(reader.read(), 5)
                closed = True
            except asyncio.TimeoutError:
                closed = False
            assert closed, 'the connection was closed at the write timeout'
            assert await _settles(memory, level)
            assert memory.request_reserve_used == 0
            slots = rig.service._engine_slots['e1']
            for _ in range(100):
                if slots._value == doors_service.MAX_IN_FLIGHT_PER_ENGINE:
                    break
                await asyncio.sleep(0.01)
            assert slots._value == doors_service.MAX_IN_FLIGHT_PER_ENGINE, "the engine's slots are free"
            writer.close()
        finally:
            server.close()

    asyncio.run(run())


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
            'rung': '@spec',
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
        body, _ = await rig.ask('e1', 'gw.open', arguments)
        error = _error(body)
        assert error['class'] == 'refused' and words in error['message']
        assert rig.made == []

    asyncio.run(run())


def test_a_request_binding_with_no_caller_is_refused_on_every_door(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e1'].admit('c3', _control(), None)
        for door in ('database', 'vector', 'graph'):
            body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c3', 'door': door})
            assert 'no caller' in _error(body)['message']
        assert rig.made == []

    asyncio.run(run())


def test_a_shared_controls_request_is_served_as_the_bindings_caller(tmp_path):
    # A shared control (R48) names no one caller; the binding's own caller is the one served (C20)
    async def run():
        rig = Rig(tmp_path)
        rig.engines['e1'].admit('c4', _control(caller_id=''), ALICE)
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c4', 'door': 'database'})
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
        error = _error((await rig.ask('e2', 'gw.open', arguments))[0])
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
        error = _error((await rig.ask('e2', 'gw.open', arguments))[0])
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
            body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': '', 'door': door, 'scope': ''})
            error = _error(body)
            assert error['class'] == 'refused' and 'names no binding' in error['message']
        # No correlationId at all is the same
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'door': 'database', 'scope': '@org'})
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
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'refused' and 'credential limits could not be read' in error['message']
        assert 'rr_secret' not in error['message']
        assert rig.account.targets == [] and rig.made == []

    asyncio.run(run())


def test_a_denial_is_refused_with_its_reason_and_audited(tmp_path):
    async def run():
        rig = Rig(tmp_path, account=FakeAccount(allowed=False, reason='not_member'))
        body, _ = await rig.ask(
            'e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'vector', 'scope': '@org'}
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
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'refused' and 'credential limits could not be read' in error['message']
        assert rig.account.targets == []
        # A callerless run (no credential to read): the decision itself refuses, and is audited
        _self_driven(rig)
        body, _ = await rig.ask('e2', 'gw.open', {'instance': 'i1', 'correlationId': '', 'door': 'graph'})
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
        body, _ = await rig.ask('e2', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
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
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert 'ended while its door was opening' in _error(body)['message']
        assert rig.made[-1].closed and not rig.service._handles

    asyncio.run(run())


# ==== A handle is its binding's alone =============================================


def test_a_handle_is_refused_to_another_binding_another_engine_and_after_its_end(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(cid='c1')
        # This engine's other binding names it
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c2', 'handle': handle})
        assert _error(body) == {'class': 'refused', 'kind': KIND_HANDLE_GONE, 'message': HANDLE_REFUSED}
        # Another engine names it with the right binding
        body, _ = await rig.ask('e2', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # Neither closed it
        body, _ = await rig.ask('e2', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        assert not rig.made[-1].closed and rig.made[-1].calls == []
        # Used after its pipe ended
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # An unknown handle
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': 'f' * 32})
        assert _error(body)['kind'] == KIND_HANDLE_GONE

    asyncio.run(run())


def test_a_handle_serves_only_its_own_door(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(door='vector')
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert 'vector door' in _error(body)['message']
        body, _ = await rig.ask('e1', 'gw.vec.search', {'correlationId': 'c1', 'handle': handle, 'limit': 3})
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
            body, _ = await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
            assert body == {'inTransaction': True}
        assert all(b.calls == [('begin', {}, None)] for b in rig.made)

    asyncio.run(run())


def test_operations_are_counted_per_control_and_payloads_ride_both_ways(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2')
        _, data = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': h1}, b'\x00\x01')
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': h1})
        await rig.ask('e1', 'gw.db.schema', {'correlationId': 'c2', 'handle': h2})
        assert data == b'\x00\x01'
        assert rig.service.operations() == {'=control/aaaa': 2, '=control/bbbb': 1}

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
        await asyncio.gather(
            *[rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle}) for _ in range(4)]
        )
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
        ('bad_argument', {'class': 'refused', 'message': 'gw.db.bad_argument: maxRows is a whole number up to 25000'}),
        ('refuse', {'class': 'refused', 'message': 'the backend refuses this'}),
        ('connect_failure', {'class': 'refused', 'message': CONNECT_FAILURE}),
        # Failing first: an argument error that is not a ValueError was a transport failure
        ('overflow', {'class': 'refused', 'message': 'gw.db.overflow: int too large to convert to float'}),
        (
            'type_error',
            {
                'class': 'refused',
                'message': "gw.db.type_error: '<' not supported between instances of 'NoneType' and 'int'",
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
        body, _ = await rig.ask('e1', f'gw.db.{op}', {'correlationId': 'c1', 'handle': handle})
        assert body == {'error': expected}
        assert 's3cret' not in json.dumps(body)

    asyncio.run(run())


@pytest.mark.parametrize('door, prefix', [('database', 'gw.db.'), ('vector', 'gw.vec.'), ('graph', 'gw.graph.')])
@pytest.mark.parametrize('raised', ['memory', 'query', 'refused', 'argument', 'crash'])
def test_an_answered_failure_keeps_nothing_its_frames_held_with_the_cycle_collector_off(tmp_path, door, prefix, raised):
    """
    A refused graph collect kept its raw row until the cycle collector ran.

    A failure's traceback keeps the frames it passed, with their locals;
    asyncio's future keeps the failure, and _wait_on's frame keeps the
    future: a cycle. Answered, each failure lets its frames' locals go at
    once, on every door and for every class of answer, so with the cycle
    collector off what Python holds returns to where it was.
    """
    held = 32 * 1024 * 1024

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(door=door)
        arguments = {'correlationId': 'c1', 'handle': handle, 'bytes': held, 'raise': raised}
        # One answer first, so whatever the path builds once (a pool's thread, a cached code path) is in the baseline
        await rig.ask('e1', f'{prefix}held_failure', dict(arguments, bytes=0))
        enabled = gc.isenabled()
        gc.collect()
        gc.disable()
        tracemalloc.start()
        try:
            before, _ = tracemalloc.get_traced_memory()
            for _ in range(3):
                body, _ = await rig.ask('e1', f'{prefix}held_failure', arguments)
                assert 'error' in body, body
            after, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
            if enabled:
                gc.enable()
        # Each value was really held while it failed, and none of the three is held now
        assert peak - before >= held
        assert after - before < 4 * 1024 * 1024, f'{(after - before) / 2**20:.1f} MiB still held after 3 answers'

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
        await rig.ask('e1', f'gw.db.{op}', {'correlationId': 'c1', 'handle': handle})
        assert rig.forgotten == ([rig.made[0].target.key] if forgets else [])

    asyncio.run(run())


# ==== A target that cannot be reached ============================================


def test_a_connect_failure_at_open_is_refused_and_the_next_open_resolves_the_dsn_again(tmp_path):
    # Failing first: the DoorConnectFailure was re-raised before the DSN was dropped, so the stale DSN
    # was used for DSN_TTL
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        rig.fail_builds.append(DoorConnectFailure(CONNECT_FAILURE))
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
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
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        error = _error(body)
        assert error['class'] == 'transport' and 'pg-tenant' not in error['message']
        assert '10.4.2.17' not in error['message']
        assert rig.forgotten == []
        await rig.open()
        assert len(rig.account.dsn_calls) == 1

    asyncio.run(run())


def test_a_connect_failure_on_an_operation_drops_the_dsn_and_the_next_operation_reopens(tmp_path):
    # Failing first: the DSN stayed cached and the handle kept the backend that could not connect
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.connect_failure', {'correlationId': 'c1', 'handle': handle})
        assert _error(body) == {'class': 'refused', 'message': CONNECT_FAILURE}
        assert rig.forgotten == ['user:org-1:alice'] and rig.made[0].closed
        assert rig.made[0].threads['close'].startswith(_CLOSE_THREADS)
        # The same handle, a new backend, the DSN resolved again
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert body == {'op': 'read'}
        assert len(rig.made) == 2 and len(rig.account.dsn_calls) == 2

    asyncio.run(run())


def test_a_connect_failure_with_a_transaction_open_names_the_rollback_next(tmp_path):
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'gw.db.connect_failure', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == CONNECT_FAILURE
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'could not be reached' in error['message']
        assert 'rolled the transaction back' in error['message']

    asyncio.run(run())


def test_a_cursors_own_connect_failure_keeps_the_handle_and_its_transaction(tmp_path):
    # Failing first: any DoorConnectFailure unhooked the handle, so a cursor that could not log in, after a
    # rotated password, rolled back the handle's healthy transaction. The test above is
    # its pair: the handle's own connect failure (handle_intact False) still closes it, naming the rollback
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        handle = await rig.open()
        backend = rig.made[0]
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'gw.db.cursor_connect_failure', {'correlationId': 'c1', 'handle': handle})
        # Refused in the fixed sentence, and the DSN is dropped all the same
        assert _error(body) == {'class': 'refused', 'message': CONNECT_FAILURE}
        assert rig.forgotten == ['user:org-1:alice']
        # The handle, its backend and its transaction stay as they were
        assert not backend.closed and backend.in_transaction
        assert rig.service._handles[handle].backend is backend
        body, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': handle})
        assert body == {'inTransaction': False}
        assert [op for op, _, _ in backend.calls] == ['begin', 'execute', 'cursor_connect_failure', 'commit']
        assert len(rig.made) == 1

    asyncio.run(run())


def test_a_connect_failure_on_a_reopen_drops_the_dsn(tmp_path):
    # Failing first: the reopen's build re-raised the DoorConnectFailure before the DSN was dropped
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        handle = await rig.open()
        rig.clock.now += 601
        await rig.service.sweep()
        rig.fail_builds.append(DoorConnectFailure(CONNECT_FAILURE))
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert _error(body) == {'class': 'refused', 'message': CONNECT_FAILURE}
        assert rig.forgotten == ['user:org-1:alice']
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert body == {'op': 'read'} and len(rig.account.dsn_calls) == 2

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
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': h1})
        h2 = await rig.open(cid='c2', scope='=team/team-dev')
        mine = await rig.open(cid='c1', instance='i2')
        team1, team2, own = rig.made
        assert team1.target.key == team2.target.key == 'team:team-dev' != own.target.key
        _retire(rig, 'team:team-dev')
        # A new open on the team's database meets the 409, and is refused in its words
        [cid] = rig.admit('e1', 1)
        arguments = {'correlationId': cid, 'door': 'database', 'scope': '=team/team-dev', 'instance': 'i1'}
        body, _ = await rig.ask('e1', 'gw.open', arguments)
        assert 'has been retired' in _error(body)['message']
        await rig.settle()
        # Every handle on it is ended: its connection closed, the open transaction rolled back and named
        assert team1.closed and team2.closed and not rig.service._handles.get(h1) and not rig.service._handles.get(h2)
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': h1})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'retired' in error['message']
        assert 'rolled the transaction back' in error['message']
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c2', 'handle': h2})
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # The mutation pair: a handle on another database stays open and works
        assert not own.closed
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': mine})
        assert body == {'op': 'read'}

    asyncio.run(run())


def test_a_retirement_met_when_a_handle_is_decided_again_ends_the_other_handles_on_it(tmp_path):
    # The other way the server meets the 409: a busy handle on a team scope decided again (REDECIDE_SECONDS)
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        h2 = await rig.open(cid='c2', scope='=team/team-dev')
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c2', 'handle': h2})
        _retire(rig, 'team:team-dev')
        rig.clock.now += service_module.REDECIDE_SECONDS + 1
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': h1})
        assert 'has been retired' in _error(body)['message']
        await rig.settle()
        assert all(backend.closed for backend in rig.made)
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c2', 'handle': h2})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'retired' in error['message']

    asyncio.run(run())


def test_a_retirement_the_account_pushes_drops_the_dsn_and_ends_every_handle_on_the_database(tmp_path):
    # The account says the team's database is retired before any open meets the 409: its cached DSN is dropped
    # from the service's own resolver, and the end on the core's loop closes every handle on it, rolling back
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': h1})
        mine = await rig.open(cid='c1', instance='i2')
        team, own = rig.made

        rig.service.forget_target('team:team-dev')
        rig.service.end_target_now('team:team-dev')
        await rig.settle()

        assert rig.forgotten == ['team:team-dev']
        assert team.closed and not own.closed
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': h1})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'rolled the transaction back' in error['message']
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': mine})
        assert body == {'op': 'read'}

    asyncio.run(run())


def test_a_retirement_while_a_door_opens_on_the_database_refuses_that_open_as_retired(tmp_path):
    # Failing first: an open past the resolver but not yet registered when the account retired its database was
    # registered after the end had passed it by, and kept its connection to the retired database
    async def run(key: str):
        rig = Rig(tmp_path, environ=BROKER)
        original = rig.service._decide

        async def decide(*args):
            decided = await original(*args)
            rig.service.end_target_now(key)
            return decided

        rig.service._decide = decide
        arguments = {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': '=team/team-dev'}
        body, _ = await rig.ask('e1', 'gw.open', arguments)
        return rig, body

    rig, body = asyncio.run(run('team:team-dev'))
    assert 'has been retired' in _error(body)['message']
    assert rig.made[-1].closed and not rig.service._handles and rig.service._cut_targets == {}
    # The mutation pair: another database's retirement leaves this open alone
    rig, body = asyncio.run(run('team:another'))
    assert 'handle' in body and not rig.made[-1].closed


def test_a_handle_ended_while_its_decision_again_was_awaited_runs_nothing_more(tmp_path):
    # Failing first: the decision again came back yes, but its database was retired while it was awaited; the
    # handle was out of the registry with its close pending, and the COMMIT still ran before the close could roll
    # the transaction back
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': h1})
        backend = rig.made[-1]
        original = rig.service._decide

        async def decide(*args):
            decided = await original(*args)
            rig.service.end_target_now('team:team-dev')
            return decided

        rig.service._decide = decide
        rig.clock.now += service_module.REDECIDE_SECONDS + 1
        seen = len(backend.calls)
        body, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': h1})
        await rig.settle()
        assert _error(body)['kind'] == KIND_HANDLE_GONE
        # Nothing more reached the backend: no commit; its close rolled the transaction back
        assert [op for op, _, _ in backend.calls[seen:]] == [] and backend.closed

    asyncio.run(run())


def test_the_handle_whose_own_decision_meets_the_retirement_names_it_as_its_neighbours_do(tmp_path):
    # Failing first: the busy handle whose decision again met the 409 was remembered as "decided again and
    # refused", while the other handles on the same database were told it was retired
    async def run():
        rig = Rig(tmp_path, environ=BROKER)
        h1 = await rig.open(cid='c1', scope='=team/team-dev')
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': h1})
        h2 = await rig.open(cid='c2', scope='=team/team-dev')
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c2', 'handle': h2})
        _retire(rig, 'team:team-dev')
        rig.clock.now += service_module.REDECIDE_SECONDS + 1
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': h1})
        assert 'has been retired' in _error(body)['message']
        await rig.settle()
        for cid, handle in (('c1', h1), ('c2', h2)):
            body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': cid, 'handle': handle})
            error = _error(body)
            assert error['kind'] == KIND_HANDLE_GONE and 'retired' in error['message'], (cid, error)
            assert 'decided again' not in error['message']

    asyncio.run(run())


def test_an_unknown_command_and_a_second_hello_are_refused(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        for command in ('gw.nothing', 'gw.hello', 'gw.db.', 7):
            body, _ = await rig.ask('e1', command, {})
            assert _error(body)['class'] == 'refused'

    asyncio.run(run())


# ==== The doors' own pools, and an operation's turn on them ======================


def test_door_work_runs_on_the_doors_own_pools_never_the_loops_default_one(tmp_path):
    # Failing first: run_in_executor(None, ...) ran builds, operations and closes on the proxy's default
    # pool, which DNS shares (its threads are asyncio_N)
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        threads = rig.made[0].threads
        assert threads['build'].startswith(_WORKER_THREADS + '_')
        assert threads['call'].startswith(_WORKER_THREADS + '_')
        assert threads['close'].startswith(_CLOSE_THREADS + '_')

    asyncio.run(run())


def test_a_close_runs_while_every_door_worker_is_busy(tmp_path):
    # A close (C13's rollback) never waits behind door work: it has its own pool
    async def run():
        rig = Rig(tmp_path, workers=2, max_operations=2)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2')
        h3 = await rig.open(cid='c1', scope='@team')
        busy = [
            asyncio.ensure_future(rig.ask('e1', 'gw.db.block', {'correlationId': cid, 'handle': handle}))
            for cid, handle in (('c1', h1), ('c2', h2))
        ]
        try:
            await rig.until(lambda: len(rig.blocked) == 2)
            body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': h3}), 5)
            assert body == {} and rig.made[2].closed
        finally:
            rig.gate.set()
            await asyncio.gather(*busy)

    asyncio.run(run())


def test_an_engines_cap_is_half_the_pool(tmp_path):
    # Derived from DOORS_WORKERS, so one engine never holds more than half the pool
    assert MAX_ENGINE_OPERATIONS == DOORS_WORKERS // 2
    assert Rig(tmp_path).service._max_operations == MAX_ENGINE_OPERATIONS
    assert Rig(tmp_path, workers=6).service._max_operations == 3


def _blocks(rig: Rig, engine: str, cids: List[str], handles: List[str]) -> List['asyncio.Future']:
    """One ``block`` operation per binding, each with a timeout long enough to wait its turn."""
    return [
        asyncio.ensure_future(rig.ask(engine, 'gw.db.block', {'correlationId': cid, 'handle': handle, 'timeout': 30}))
        for cid, handle in zip(cids, handles)
    ]


def test_twenty_operations_of_one_engine_all_run_and_none_is_refused(tmp_path):
    # Failing first: past the cap the operation was refused. A shared engine serves
    # unbounded bindings, so an operation past the cap waits its turn
    async def run():
        rig = Rig(tmp_path)
        cids = rig.admit('e1', 20)
        handles = [await rig.open(cid=cid) for cid in cids]
        tasks = _blocks(rig, 'e1', cids, handles)
        try:
            await rig.until(lambda: len(rig.blocked) == MAX_ENGINE_OPERATIONS)
            await asyncio.sleep(0.1)
            # The engine holds half the pool and no more; the rest wait in line
            assert len(rig.blocked) == MAX_ENGINE_OPERATIONS
            assert rig.service.running('e1') == MAX_ENGINE_OPERATIONS
        finally:
            rig.gate.set()
        bodies = await asyncio.gather(*tasks)
        assert [body for body, _ in bodies] == [{'op': 'block'}] * 20
        assert len(rig.blocked) == 20 and rig.service.running() == 0

    asyncio.run(run())


def test_the_operation_past_the_cap_waits_its_turn_then_runs(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        cids = rig.admit('e1', MAX_ENGINE_OPERATIONS + 1)
        handles = [await rig.open(cid=cid) for cid in cids]
        last = rig.made[-1]
        running = _blocks(rig, 'e1', cids[:-1], handles[:-1])
        arguments = {'correlationId': cids[-1], 'handle': handles[-1], 'timeout': 30}
        try:
            await rig.until(lambda: len(rig.blocked) == MAX_ENGINE_OPERATIONS)
            waiting = asyncio.ensure_future(rig.ask('e1', 'gw.db.read', arguments))
            await asyncio.sleep(0.2)
            assert not waiting.done() and last.calls == []
        finally:
            rig.gate.set()
        await asyncio.gather(*running)
        body, _ = await asyncio.wait_for(waiting, 5)
        assert body == {'op': 'read'} and last.calls == [('read', {'timeout': 30}, None)]

    asyncio.run(run())


def test_another_engine_runs_while_one_engine_sits_at_its_cap(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        cids = rig.admit('e1', MAX_ENGINE_OPERATIONS)
        handles = [await rig.open(cid=cid) for cid in cids]
        rig.engines['e2'].admit('d1', _control(control_id='=control/cccc', key='=control/cccc'), ALICE)
        other = await rig.open(engine='e2', cid='d1')
        running = _blocks(rig, 'e1', cids, handles)
        try:
            await rig.until(lambda: len(rig.blocked) == MAX_ENGINE_OPERATIONS)
            body, _ = await asyncio.wait_for(
                rig.ask('e2', 'gw.db.read', {'correlationId': 'd1', 'handle': other, 'timeout': 30}), 5
            )
            assert body == {'op': 'read'}
            assert rig.service.running('e1') == MAX_ENGINE_OPERATIONS
        finally:
            rig.gate.set()
        await asyncio.gather(*running)

    asyncio.run(run())


def test_a_waiter_of_an_engine_at_its_cap_never_holds_up_another_engines(tmp_path):
    # The line is first come first served, but a waiter whose engine is at its cap lets the next engine's
    # operation take a free worker
    async def run():
        rig = Rig(tmp_path, workers=3, max_operations=2)
        cids = rig.admit('e1', 3)
        handles = [await rig.open(cid=cid) for cid in cids]
        rig.engines['e2'].admit('d1', _control(control_id='=control/cccc', key='=control/cccc'), ALICE)
        other = await rig.open(engine='e2', cid='d1')
        running = _blocks(rig, 'e1', cids[:2], handles[:2])
        try:
            await rig.until(lambda: len(rig.blocked) == 2)
            # e1's third waits for e1's cap, ahead of e2's in line
            behind = asyncio.ensure_future(
                rig.ask('e1', 'gw.db.read', {'correlationId': cids[2], 'handle': handles[2], 'timeout': 30})
            )
            await asyncio.sleep(0.05)
            body, _ = await asyncio.wait_for(
                rig.ask('e2', 'gw.db.read', {'correlationId': 'd1', 'handle': other, 'timeout': 30}), 5
            )
            assert body == {'op': 'read'} and not behind.done()
        finally:
            rig.gate.set()
        await asyncio.gather(*running)
        assert (await asyncio.wait_for(behind, 5))[0] == {'op': 'read'}

    asyncio.run(run())


def test_a_wait_past_its_timeout_is_busy_and_never_runs_late(tmp_path):
    # Failing first twice: the operation past the cap was refused; then one that waited its whole timeout was
    # answered KIND_TIMEOUT, which the node's door reads as ending its transaction though nothing ran.
    # Now it is KIND_BUSY ('busy'): it never ran, and the handle's transaction is unchanged
    async def run():
        rig = Rig(tmp_path)
        cids = rig.admit('e1', MAX_ENGINE_OPERATIONS + 1)
        handles = [await rig.open(cid=cid) for cid in cids]
        last = rig.made[-1]
        await rig.ask('e1', 'gw.db.begin', {'correlationId': cids[-1], 'handle': handles[-1]})
        running = _blocks(rig, 'e1', cids[:-1], handles[:-1])
        try:
            await rig.until(lambda: len(rig.blocked) == MAX_ENGINE_OPERATIONS)
            body, _ = await rig.ask(
                'e1', 'gw.db.execute', {'correlationId': cids[-1], 'handle': handles[-1], 'timeout': 0.2}
            )
            error = _error(body)
            assert error['class'] == 'query' and error['kind'] == KIND_BUSY == 'busy'
            assert 'door workers' in error['message'] and 'MAX_ENGINE_OPERATIONS' in error['message']
            assert 'transaction' in error['message'] and 'unchanged' in error['message']
        finally:
            rig.gate.set()
        await asyncio.gather(*running)
        await asyncio.sleep(0.1)
        # It never ran, not even once workers came free, and it left the line; the transaction is still open
        assert [op for op, _, _ in last.calls] == ['begin']
        assert last.in_transaction and not last.closed
        assert rig.service.running() == 0 and not rig.service._waiting

    asyncio.run(run())


#: The prefix of each door's commands, for the tests that run on more than one door.
_PREFIX = {'database': 'gw.db', 'vector': 'gw.vec'}


@pytest.mark.parametrize(
    'door, op, args, pool',
    [
        ('database', 'commit', {}, _COMMIT_THREADS),
        ('database', 'rollback', {}, _CLOSE_THREADS),
        # A bare COMMIT or ROLLBACK through execute is the backend's own commit or rollback
        ('database', 'execute', {'sql': 'COMMIT'}, _COMMIT_THREADS),
        ('database', 'execute', {'sql': 'rollback work;'}, _CLOSE_THREADS),
        # The vector door holds a transaction too
        ('vector', 'commit', {}, _COMMIT_THREADS),
        ('vector', 'rollback', {}, _CLOSE_THREADS),
    ],
)
def test_a_commit_or_rollback_runs_at_once_while_its_engine_sits_at_its_cap(tmp_path, door, op, args, pool):
    # Failing first: a commit or rollback took its turn behind the engine's cap, and one that waited it out was
    # answered as a timeout, which the node's door reads as the transaction's end while the server's stayed
    # open; then, for the vector door, its commit and rollback still did: only the database door's were judged
    # ending. It frees what it holds, so it never takes a turn in the work line: a rollback runs on the
    # close pool, a commit on the commit pool, neither counted against the engine's work cap
    async def run():
        rig = Rig(tmp_path, workers=4, max_operations=1)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2', door=door)
        backend = rig.made[1]
        prefix = _PREFIX[door]
        await rig.ask('e1', f'{prefix}.begin', {'correlationId': 'c2', 'handle': h2})
        busy = asyncio.ensure_future(rig.ask('e1', 'gw.db.block', {'correlationId': 'c1', 'handle': h1}))
        try:
            await rig.until(lambda: len(rig.blocked) == 1)
            assert rig.service.running('e1') == 1
            body, _ = await asyncio.wait_for(
                rig.ask('e1', f'{prefix}.{op}', {'correlationId': 'c2', 'handle': h2, **args}), 2
            )
            assert 'error' not in body
            assert backend.threads['call'].startswith(pool + '_')
            # It took no worker and no slot of its engine
            assert rig.service.running('e1') == 1 and not rig.service._waiting
            # The pair: any other operation of the engine still waits its turn, and waited out is busy; on the
            # database door an execute that is no bare COMMIT or ROLLBACK among them
            for other in ('read', 'execute') if door == 'database' else ('search', 'info'):
                body, _ = await rig.ask(
                    'e1',
                    f'{prefix}.{other}',
                    {'correlationId': 'c2', 'handle': h2, 'sql': 'COMMIT; DELETE', 'timeout': 0.2},
                )
                assert _error(body)['kind'] == 'busy'
        finally:
            rig.gate.set()
            await busy
        assert [op_ for op_, _, _ in backend.calls] == ['begin', op]

    asyncio.run(run())


@pytest.mark.parametrize(
    'op, sql, lane',
    [
        ('commit', None, LANE_COMMIT),
        ('rollback', None, LANE_ROLLBACK),
        ('execute', 'COMMIT', LANE_COMMIT),
        ('execute', ' end transaction ; ', LANE_COMMIT),
        ('execute', 'ABORT', LANE_ROLLBACK),
        ('execute', 'ROLLBACK', LANE_ROLLBACK),
        ('execute', 'BEGIN', ''),
        ('execute', 'COMMIT AND CHAIN', ''),
        ('execute', 'COMMIT; DELETE FROM t', ''),
        ('execute', 'SELECT 1', ''),
        ('execute', 'COMMIT' + ' ' * 300, ''),
        ('read', 'COMMIT', ''),
        ('begin', None, ''),
    ],
)
def test_which_operations_end_a_transaction(op, sql, lane):
    from ai.egress.doors.service import _ending

    args = {} if sql is None else {'sql': sql}
    assert _ending('database', op, args, 'postgresql') == lane
    # The vector door's own commit and rollback end its transaction; it runs no SQL text
    assert _ending('vector', op, args, 'postgresql') == (lane if sql is None else '')
    # The graph door has no transaction to end (C9)
    assert _ending('graph', op, args, 'postgresql') == ''
    assert TRANSACTION_DOORS == {'database', 'vector'}


def test_a_close_takes_its_handles_waiting_operation_out_of_the_line(tmp_path):
    # Failing first: gw.close waited for the handle's lock, held by its operation waiting its turn behind the
    # engine's cap, so the close, and its rollback, waited up to that operation's whole timeout
    async def run():
        rig = Rig(tmp_path, workers=4, max_operations=1)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c2')
        backend = rig.made[1]
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c2', 'handle': h2})
        busy = asyncio.ensure_future(rig.ask('e1', 'gw.db.block', {'correlationId': 'c1', 'handle': h1}))
        try:
            await rig.until(lambda: len(rig.blocked) == 1)
            waiting = asyncio.ensure_future(
                rig.ask('e1', 'gw.db.execute', {'correlationId': 'c2', 'handle': h2, 'timeout': 30})
            )
            await rig.until(lambda: len(rig.service._waiting) == 1)
            body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.close', {'correlationId': 'c2', 'handle': h2}), 2)
            assert body == {} and backend.closed and not backend.in_transaction
            # The operation it took out of the line never ran, and says its handle is gone
            body, _ = await asyncio.wait_for(waiting, 2)
            assert _error(body)['kind'] == KIND_HANDLE_GONE
            assert [op for op, _, _ in backend.calls] == ['begin'] and not rig.service._waiting
        finally:
            rig.gate.set()
            await busy
        assert rig.service.running() == 0

    asyncio.run(run())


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


def test_slow_commits_of_one_engine_never_hold_another_engines_commit_or_anyones_rollback_or_close(tmp_path):
    # Failing first: commits ran on the close pool, DOORS_CLOSE_WORKERS = 4, with no engine's share, so four
    # slow commits of one engine held every engine's commits, rollbacks, closes and sweeps until they ended
    async def run():
        rig = Rig(tmp_path)
        assert rig.service._max_commits == MAX_ENGINE_COMMITS == 2 and DOORS_COMMIT_WORKERS == 16
        slow = await _in_transaction(rig, 'e1', MAX_ENGINE_COMMITS + 1)
        undo, shut = await _in_transaction(rig, 'e1', 2)
        [(other_cid, other_handle, other)] = await _in_transaction(rig, 'e2', 1)
        rig.slow.update(backend for _, _, backend in slow)
        commits = [
            asyncio.ensure_future(rig.ask('e1', 'gw.db.commit', {'correlationId': cid, 'handle': handle}))
            for cid, handle, _ in slow
        ]
        try:
            # Its share of the commit pool runs; the one past it waits for a slot and has not run
            await rig.until(lambda: len(rig.committing) == MAX_ENGINE_COMMITS)
            await rig.until(lambda: len(rig.service._commit_line.waiting) == 1)
            assert rig.service.committing('e1') == MAX_ENGINE_COMMITS
            assert [op for op, _, _ in slow[-1][2].calls] == ['begin'] and slow[-1][2].in_transaction

            # Another engine's commit runs at once, on the commit pool
            body, _ = await asyncio.wait_for(
                rig.ask('e2', 'gw.db.commit', {'correlationId': other_cid, 'handle': other_handle}), 2
            )
            assert body == {'inTransaction': False} and other.threads['call'].startswith(_COMMIT_THREADS + '_')

            # The slow engine's own rollback and close run at once, on the close pool
            body, _ = await asyncio.wait_for(
                rig.ask('e1', 'gw.db.rollback', {'correlationId': undo[0], 'handle': undo[1]}), 2
            )
            assert body == {'inTransaction': False} and undo[2].threads['call'].startswith(_CLOSE_THREADS + '_')
            body, _ = await asyncio.wait_for(
                rig.ask('e1', 'gw.close', {'correlationId': shut[0], 'handle': shut[1]}), 2
            )
            assert body == {} and shut[2].closed and not shut[2].in_transaction
        finally:
            rig.commit_gate.set()
        # The commit past the share waited, then RAN: never refused, never answered busy
        for body, _ in await asyncio.gather(*commits):
            assert body == {'inTransaction': False}
        assert [op for op, _, _ in slow[-1][2].calls] == ['begin', 'commit']
        assert rig.service.committing() == 0 and not rig.service._commit_line.waiting

    asyncio.run(run())


@pytest.mark.parametrize(
    'options, third_runs',
    [
        # The commit pool as it is: two engines' slow commits leave the third's a slot
        ({}, True),
        # The pair, the old constants (eight threads, a share of four): two engines filled the pool, and the third's
        # commit waited behind slow commits it had no part in
        ({'commit_workers': 8, 'max_commits': 4}, False),
    ],
)
def test_two_engines_slow_commits_never_starve_a_third_engines_commit(tmp_path, options, third_runs):
    # Failing first: E1 and E2 each sent four deferred-constraint commits that ran for minutes; at eight threads
    # and a share of four they held the whole commit pool, and E3's commit was answered busy when its own timeout
    # ran out
    async def run():
        rig = Rig(tmp_path, **options)
        rig.engines['e3'] = FakeEngine()
        slow = await _in_transaction(rig, 'e1', 4) + await _in_transaction(rig, 'e2', 4)
        [(cid, handle, third)] = await _in_transaction(rig, 'e3', 1)
        rig.slow.update(backend for _, _, backend in slow)
        rig.slow.add(third)
        engines = ['e1'] * 4 + ['e2'] * 4
        commits = [
            asyncio.ensure_future(rig.ask(engine, 'gw.db.commit', {'correlationId': c, 'handle': h}))
            for engine, (c, h, _) in zip(engines, slow)
        ]
        share = rig.service._max_commits
        try:
            # Each of the two engines runs its share of slow commits; the rest of theirs wait
            await rig.until(lambda: len(rig.committing) == 2 * share)
            assert rig.service.committing('e1') == rig.service.committing('e2') == share
            # The third engine's (slow) commit: it starts at once, or it waits behind the other two's
            commit = asyncio.ensure_future(rig.ask('e3', 'gw.db.commit', {'correlationId': cid, 'handle': handle}))
            if third_runs:
                await rig.until(lambda: third in rig.committing)
                assert rig.service.committing('e3') == 1
            else:
                await asyncio.sleep(0.3)
                assert third not in rig.committing and rig.service.committing('e3') == 0
                assert [op for op, _, _ in third.calls] == ['begin']
        finally:
            rig.commit_gate.set()
        body, _ = await commit
        assert body == {'inTransaction': False}
        assert all(body == {'inTransaction': False} for body, _ in await asyncio.gather(*commits))

    asyncio.run(run())


def test_an_engines_commits_past_its_share_leave_the_rest_of_the_commit_pool_to_other_engines(tmp_path):
    # The share (the pair of the test above's other engine: with a pool of four and no share, four slow
    # commits of e1 took every commit worker, and e2's commit waited behind them)
    async def run():
        rig = Rig(tmp_path, commit_workers=4)
        assert rig.service._max_commits == 2
        slow = await _in_transaction(rig, 'e1', 4)
        [(cid, handle, other)] = await _in_transaction(rig, 'e2', 1)
        rig.slow.update(backend for _, _, backend in slow)
        commits = [
            asyncio.ensure_future(rig.ask('e1', 'gw.db.commit', {'correlationId': c, 'handle': h})) for c, h, _ in slow
        ]
        try:
            await rig.until(lambda: len(rig.committing) == 2 and len(rig.service._commit_line.waiting) == 2)
            body, _ = await asyncio.wait_for(rig.ask('e2', 'gw.db.commit', {'correlationId': cid, 'handle': handle}), 2)
            assert body == {'inTransaction': False}
        finally:
            rig.commit_gate.set()
        assert all(body == {'inTransaction': False} for body, _ in await asyncio.gather(*commits))

    asyncio.run(run())


def test_a_commit_that_waits_out_its_timeout_for_a_slot_is_busy_never_ran_and_its_transaction_stays_open(tmp_path):
    # A commit's wait for a slot is bounded only by its own timeout; past it the commit never ran, and it
    # is answered busy, the one kind rocketlib reads as ending nothing, in words saying the transaction is still
    # open (the pair: answered as anything else, rocketlib would take the transaction for ended)
    async def run():
        rig = Rig(tmp_path, commit_workers=2, max_commits=1)
        [slow] = await _in_transaction(rig, 'e1', 1)
        [(cid, handle, waiting)] = await _in_transaction(rig, 'e1', 1)
        rig.slow.add(slow[2])
        held = asyncio.ensure_future(rig.ask('e1', 'gw.db.commit', {'correlationId': slow[0], 'handle': slow[1]}))
        try:
            await rig.until(lambda: len(rig.committing) == 1)
            body, _ = await rig.ask(
                'e1', 'gw.db.execute', {'correlationId': cid, 'handle': handle, 'sql': 'COMMIT', 'timeout': 0.2}
            )
            error = _error(body)
            assert error['class'] == 'query' and error['kind'] == 'busy' and error['kind'] != 'timeout'
            assert error['message'] == COMMIT_WAIT_TIMEOUT.format(door='database', limit=1)
            assert 'nothing was committed, and the transaction is still open' in error['message']
            # It never ran: the transaction is open on the server, as the node's door still records it
            assert [op for op, _, _ in waiting.calls] == ['begin'] and waiting.in_transaction
            assert not rig.service._commit_line.waiting
        finally:
            rig.commit_gate.set()
            await held
        # Committed again, it runs
        body, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': cid, 'handle': handle})
        assert body == {'inTransaction': False} and not waiting.in_transaction

    asyncio.run(run())


def test_a_close_takes_its_handles_commit_out_of_the_commit_line(tmp_path):
    # A commit waiting for a slot holds its handle's lock; the handle's close takes it out of the
    # line (answered handle_gone, never run) and rolls back at once, never waiting behind the slow commits
    async def run():
        rig = Rig(tmp_path, commit_workers=2, max_commits=1)
        [slow] = await _in_transaction(rig, 'e1', 1)
        [(cid, handle, waiting)] = await _in_transaction(rig, 'e1', 1)
        rig.slow.add(slow[2])
        held = asyncio.ensure_future(rig.ask('e1', 'gw.db.commit', {'correlationId': slow[0], 'handle': slow[1]}))
        try:
            await rig.until(lambda: len(rig.committing) == 1)
            commit = asyncio.ensure_future(rig.ask('e1', 'gw.db.commit', {'correlationId': cid, 'handle': handle}))
            await rig.until(lambda: len(rig.service._commit_line.waiting) == 1)
            body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.close', {'correlationId': cid, 'handle': handle}), 2)
            assert body == {} and waiting.closed and not waiting.in_transaction
            body, _ = await asyncio.wait_for(commit, 2)
            assert _error(body)['kind'] == KIND_HANDLE_GONE
            assert [op for op, _, _ in waiting.calls] == ['begin'] and not rig.service._commit_line.waiting
        finally:
            rig.commit_gate.set()
            await held

    asyncio.run(run())


@pytest.mark.parametrize(
    'door, op, args, seconds',
    [
        ('database', 'read', {}, DEFAULT_READ_TIMEOUT),
        ('database', 'read', {'timeout': 5}, 5.0),
        ('database', 'read', {'timeout': 'soon'}, DEFAULT_READ_TIMEOUT),
        ('database', 'read', {'timeout': -1}, DEFAULT_READ_TIMEOUT),
        ('database', 'read', {'timeout': True}, DEFAULT_READ_TIMEOUT),
        ('database', 'execute', {}, DEFAULT_EXECUTE_TIMEOUT),
        ('database', 'execute', {'timeout': 10**400}, MAX_EXECUTE_TIMEOUT),
        ('database', 'cursor_open', {}, DEFAULT_READ_TIMEOUT),
        ('database', 'explain', {}, EXPLAIN_TIMEOUT),
        ('database', 'schema', {}, SCHEMA_TIMEOUT),
        ('database', 'commit', {}, max(MAX_TIMEOUT, MAX_EXECUTE_TIMEOUT)),
        ('database', '', {}, DEFAULT_READ_TIMEOUT),
        ('graph', 'query', {}, GRAPH_DEFAULT_TIMEOUT),
        ('graph', 'query', {'timeout': 10**6}, MAX_GRAPH_TIMEOUT),
        ('vector', 'search', {}, MAX_VECTOR_TIMEOUT),
        ('vector', '', {}, MAX_VECTOR_TIMEOUT),
    ],
)
def test_an_operation_waits_its_own_timeout_or_its_doors_default(door, op, args, seconds):
    assert _wait_seconds(door, op, args) == seconds


# ==== One handle per key, and the binding's caps =================================


def test_a_second_open_of_one_binding_door_and_scope_answers_the_handle_already_open(tmp_path):
    # Failing first: every gw.open made a new handle and a new backend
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
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': h1})
        h2 = await rig.open()
        assert h2 != h1 and len(rig.made) == 5

    asyncio.run(run())


def test_an_open_of_a_key_whose_handle_holds_a_transaction_rolls_it_back_and_answers_a_fresh_state(tmp_path):
    # Failing first: the second gw.open answered the same handle with its transaction still open, and its reply
    # carried no inTransaction, so after a lost begin reply and a lost close the node's next execute joined the
    # stale transaction. The node opens a key again only when it lost its handle
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        stale = rig.made[0]
        # A begin whose reply the node never saw, and a write inside it
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert stale.in_transaction
        body, _ = await rig.ask(
            'e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': ''}
        )
        assert body == {'handle': handle, 'dialect': 'sqlite', 'inTransaction': False}
        # The transaction was rolled back by the backend's close, and nothing of it was committed
        assert stale.closed and not stale.in_transaction
        assert stale.threads['close'].startswith(_CLOSE_THREADS + '_')
        assert [op for op, _, _ in stale.calls] == ['begin', 'execute']
        # The handle stays the key's; its next operation reopens on a new backend with no transaction
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert body == {'op': 'read'}
        assert len(rig.made) == 2 and not rig.made[1].in_transaction
        assert rig.made[1].calls == [('read', {}, None)]

    asyncio.run(run())


def test_a_reopen_of_a_stale_transaction_commits_nothing_on_the_real_database_door(tmp_path):
    # The same on the real database door over alice's OSS SQLite file: the write inside the transaction the
    # opener lost is rolled back, never committed (failing first: the old handle answered with it still open,
    # and the next commit through the handle committed the stale write)
    async def run():
        rig = Rig(tmp_path)
        rig.service._backends.pop('database')
        handle = await rig.open()

        def ask(op: str, **args: Any):
            return rig.ask('e1', f'gw.db.{op}', {'correlationId': 'c1', 'handle': handle, **args})

        try:
            await ask('execute', sql='CREATE TABLE t (x INTEGER)')
            await ask('begin')
            await ask('execute', sql='INSERT INTO t VALUES (1)')
            body, _ = await rig.ask(
                'e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': ''}
            )
            assert body == {'handle': handle, 'dialect': 'sqlite', 'inTransaction': False}
            # The next commit has no transaction to commit, and the stale row is not there
            body, _ = await ask('commit')
            assert _error(body)['class'] == 'query'
            body, _ = await ask('read', sql='SELECT count(*) AS n FROM t')
            assert body['rows'] == [{'n': 0}]
        finally:
            await rig.service.aclose()

    asyncio.run(run())


# ==== One handle per door object =================================================


def test_two_door_objects_of_one_binding_door_and_scope_hold_two_handles_and_keep_their_own_transactions(tmp_path):
    # Failing first: the key had no instance, so node B's first open of the same binding, door and scope
    # answered node A's handle and, as a reopen of a key does, rolled A's open transaction back
    async def run():
        rig = Rig(tmp_path)
        a = await rig.open(instance='node-a')
        a_backend = rig.made[-1]
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': a})
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': a})

        # B's open is a handle of its own, on a backend of its own; A's transaction is untouched by it and by B's read
        b = await rig.open(instance='node-b')
        assert b != a and len(rig.made) == 2 and rig.service.open_handles('e1') == 2
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': b})
        assert body == {'op': 'read'}
        assert not a_backend.closed and a_backend.in_transaction

        # A's commit commits A's transaction
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': a})
        body, _ = await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': a})
        assert body == {'inTransaction': False}
        assert [op for op, _, _ in a_backend.calls] == ['begin', 'execute', 'execute', 'commit']

        # The pair (a reopen still rolls back): A's OWN reopen of its key, having lost its handle, still rolls its
        # transaction back
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': a})
        assert await rig.open(instance='node-a') == a
        assert a_backend.closed and not a_backend.in_transaction
        assert [op for op, _, _ in a_backend.calls][-1] == 'begin'

    asyncio.run(run())


def test_two_nodes_on_the_real_database_door_commit_exactly_their_own_writes(tmp_path):
    # On the real database door over alice's OSS SQLite file (failing first: B's first read opened A's key and
    # rolled A back, so A's INSERT(1) was lost, its INSERT(2) committed alone as a unit of its own, and A's
    # commit failed no_transaction: a partial transaction)
    async def run():
        rig = Rig(tmp_path)
        rig.service._backends.pop('database')
        a = await rig.open(instance='node-a')

        def ask(handle: str, op: str, **args: Any):
            return rig.ask('e1', f'gw.db.{op}', {'correlationId': 'c1', 'handle': handle, **args})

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
        body, _ = await rig.ask('e1', 'gw.open', arguments)
        error = _error(body)
        assert error == {'class': 'refused', 'message': INSTANCE_REFUSAL}
        assert 'gw.open: instance' in error['message']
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
            'e1', 'gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'n16'}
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
            'e1', 'gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': '@org', 'instance': 'i1'}
        )
        error = _error(body)
        assert error['class'] == 'refused' and 'MAX_INSTANCE_HANDLES' in error['message'] and '2' in error['message']
        assert len(rig.made) == 2
        # The pair: another door object of the binding opens the same key; and a handle closed makes room
        await rig.open(instance='i2', scope='@org')
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': first})
        await rig.open(instance='i1', scope='@org')

    asyncio.run(run())


def test_engine_level_handles_are_one_per_door_object_too(tmp_path):
    # The engine-level work ('') of a self-driven engine keys on the instance as a binding does
    async def run():
        rig = Rig(tmp_path)
        _self_driven(rig)
        a = await rig.open(engine='e2', cid='', instance='node-a')
        await rig.ask('e2', 'gw.db.begin', {'correlationId': '', 'handle': a})
        b = await rig.open(engine='e2', cid='', instance='node-b')
        assert a != b and rig.made[0].in_transaction and not rig.made[0].closed
        assert await rig.open(engine='e2', cid='', instance='node-a') == a
        assert rig.made[0].closed and not rig.made[0].in_transaction

    asyncio.run(run())


def test_two_opens_of_one_key_at_once_leave_one_handle(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        arguments = {'instance': 'i1', 'correlationId': 'c1', 'door': 'database', 'scope': ''}
        bodies = await asyncio.gather(rig.ask('e1', 'gw.open', arguments), rig.ask('e1', 'gw.open', arguments))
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
            'e1', 'gw.open', {'instance': instance, 'correlationId': 'c1', 'door': door, 'scope': word}
        )
        error = _error(body)
        assert error['class'] == 'refused' and 'MAX_BINDING_HANDLES' in error['message']
        assert str(_CAP) in error['message']
        assert len(rig.made) == _CAP
        # The cap is the binding's own: another binding of the engine opens the same key
        await rig.open(cid='c2', door=door, scope=word, instance=instance)
        # A handle closed makes room (the count is given back)
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': first})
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
        body, _ = await rig.ask('e2', 'gw.open', {'instance': 'i1', 'correlationId': '', 'door': 'vector'})
        assert 'MAX_BINDING_HANDLES' in _error(body)['message']
        # The engine's bindings are not held by its engine-level work's cap
        await rig.open(engine='e2', cid='d1')

    asyncio.run(run())


def test_a_result_past_max_binding_parked_bytes_is_refused_naming_the_limit(tmp_path):
    # Failing first: the cap was the engine's, so one binding's pages held up every other binding's
    async def run():
        rig = Rig(tmp_path, page_bytes=200, max_binding_parked_bytes=500)
        h1 = await rig.open(cid='c1')
        h2 = await rig.open(cid='c1', scope='@team')
        other = await rig.open(cid='c2')
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': h1, 'count': 20})
        cursor = body['cursor']
        held = rig.service.parked_bytes('e1', 'c1')
        assert 0 < held <= 500
        # The binding's second result would take it past its cap
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': h2, 'count': 20})
        error = _error(body)
        assert error['class'] == 'refused' and 'MAX_BINDING_PARKED_BYTES' in error['message']
        assert '500' in error['message'] and rig.service.parked_bytes('e1', 'c1') == held
        # Another binding of the same engine keeps its own pages (the pair)
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c2', 'handle': other, 'count': 20})
        assert 'cursor' in body and rig.service.parked_bytes('e1', 'c2') > 0
        assert rig.service.parked_bytes('e1') == held + rig.service.parked_bytes('e1', 'c2')
        # The first result read to its end gives its bytes back, and the binding's next is kept
        while cursor:
            page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': h1, 'cursor': cursor})
            cursor = page.get('cursor')
        assert rig.service.parked_bytes('e1', 'c1') == 0
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': h2, 'count': 20})
        assert 'cursor' in body and rig.service.parked_bytes('e1', 'c1') > 0
        # The handle's next operation drops its unread pages and their bytes
        await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': h2})
        assert rig.service.parked_bytes('e1', 'c1') == 0
        # The other binding's unread pages go with the service's stop: nothing stays counted in the process's byte
        # pool after the test (otherwise 374 bytes stayed behind)
        await rig.service.aclose()
        assert rig.service.parked_bytes('e1') == 0

    asyncio.run(run())


def test_unread_pages_expire_page_ttl_after_they_were_kept_whatever_reads_come(tmp_path):
    # Failing first: a page read every few minutes kept a result's pages for hours
    async def run():
        rig = Rig(tmp_path, page_bytes=100)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        rig.clock.now += PAGE_TTL - 20
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': body['cursor']})
        assert page['rows'] and page['cursor']
        # 21 seconds after that read, PAGE_TTL + 1 after the pages were kept
        rig.clock.now += 21
        late, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': page['cursor']})
        error = _error(late)
        assert error['class'] == 'refused' and 'PAGE_TTL' in error['message']
        assert rig.service.parked_bytes('e1') == 0

    asyncio.run(run())


def test_the_sweep_drops_pages_kept_past_page_ttl_on_a_handle_still_in_use(tmp_path):
    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        assert rig.service.parked_bytes('e1') > 0
        rig.clock.now += PAGE_TTL + 1
        await rig.service.sweep()
        assert rig.service.parked_bytes('e1') == 0
        # The handle itself is not idle: it stays open
        assert not rig.made[0].closed and handle in rig.service._handles
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': body['cursor']})
        assert _error(page)['class'] == 'refused'

    asyncio.run(run())


# ==== Paging =====================================================================


def test_rows_over_one_page_are_answered_page_by_page_in_order(tmp_path):
    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        assert body['columns'] == ['n', 'text'] and 'cursor' in body
        pages = [body['rows']]
        assert 0 < len(pages[0]) < 20
        cursor = body['cursor']
        while cursor:
            page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': cursor})
            assert set(page) <= {'rows', 'cursor'}
            pages.append(page['rows'])
            cursor = page.get('cursor')
        rows = [row for page in pages for row in page]
        assert [r['n'] for r in rows] == list(range(20)) and len(pages) > 2
        # Each page holds at most page_bytes of rows, each row as its JSON and a comma
        for page in pages:
            assert sum(len(json.dumps(r, separators=(',', ':'), ensure_ascii=False)) + 1 for r in page) <= 200

    asyncio.run(run())


def test_a_wrong_cursor_and_a_page_after_the_next_operation_are_refused(tmp_path):
    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        cursor = body['cursor']
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': 'x'})
        assert 'cursor' in _error(page)['message']
        await rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': handle})
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': cursor})
        assert _error(page)['class'] == 'refused'

    asyncio.run(run())


def test_rows_within_one_page_are_answered_whole(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'count': 20})
        assert len(body['rows']) == 20 and 'cursor' not in body

    asyncio.run(run())


def test_a_single_row_over_one_page_is_answered_whole_with_no_cursor(tmp_path):
    # Failing first: the row was its own only page, answered with a cursor to a page that did
    # not exist, which gw.page then refused, so every read of one row over PAGE_BYTES failed
    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        handle = await rig.open()
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'width': 300})
        assert len(body['rows']) == 1 and body['rows'][0]['text'] == 'x' * 300
        assert 'cursor' not in body
        assert rig.service._handles[handle].pages is None and rig.service.parked_bytes('e1') == 0

    asyncio.run(run())


def test_gw_page_on_the_handles_own_cursor_with_nothing_behind_it_answers_the_end(tmp_path):
    # The reader's side (failing first: refused, so a reader following a cursor with nothing
    # behind it failed the whole operation): the end of the result, once; a wrong cursor is still refused
    async def run():
        rig = Rig(tmp_path, page_bytes=200)
        handle = await rig.open()
        held = rig.service._handles[handle]
        held.pages, held.parked_at = ('end', deque()), rig.clock()
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': 'x'})
        assert 'cursor' in _error(page)['message'] and held.pages is not None
        page, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': 'end'})
        assert page == {'rows': []}
        assert held.pages is None and rig.service.parked_bytes('e1') == 0
        again, _ = await rig.ask('e1', 'gw.page', {'correlationId': 'c1', 'handle': handle, 'cursor': 'end'})
        assert _error(again)['class'] == 'refused'

    asyncio.run(run())


# ==== Closing ====================================================================


def test_gw_close_closes_the_backend_and_answers_again_when_closed(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert body == {} and rig.made[-1].closed
        body, _ = await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert body == {}
        # The node closed it itself: the next request is plainly gone
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED

    asyncio.run(run())


def test_an_idle_handle_with_no_transaction_reopens_transparently(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        rig.clock.now += 601
        await rig.service.sweep()
        assert rig.made[0].closed and handle in rig.service._handles
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert body == {'op': 'read'}
        assert len(rig.made) == 2 and rig.made[1].calls == [('read', {}, None)]

    asyncio.run(run())


@pytest.mark.parametrize('scope', ['=team/team-dev', '@team', '@org'])
def test_a_busy_handle_on_a_scope_the_caller_may_lose_is_decided_again_every_window_of_use(tmp_path, scope):
    # Failing first: decided at the open and at a reopen after 600 s idle only, so a removed member kept a busy
    # handle on the team's database for the binding's life
    from ai.egress.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope=scope)
        decided = len(rig.account.targets)
        op = {'correlationId': 'c1', 'handle': handle}
        # Within the window the decision stands: no account call per operation
        rig.clock.now += REDECIDE_SECONDS - 1
        assert (await rig.ask('e1', 'gw.db.read', op))[0] == {'op': 'read'}
        assert len(rig.account.targets) == decided
        # The member is removed; at the window's end the next operation is decided again, and refused
        rig.account.allowed, rig.account.reason = False, 'not_team_member'
        rig.clock.now += 1
        error = _error((await rig.ask('e1', 'gw.db.read', op))[0])
        assert error['class'] == 'refused' and 'not_team_member' in error['message']
        assert rig.account.audits[-1]['reason'] == 'door_denied'
        # The backend is closed (rolled back) and nothing ran on it; the next operation is refused the same way
        assert rig.made[0].closed and rig.made[0].calls == [('read', {}, None)]
        error = _error((await rig.ask('e1', 'gw.db.read', op))[0])
        assert 'not_team_member' in error['message']
        assert len(rig.made) == 1

    asyncio.run(run())


def test_a_handle_refused_on_its_new_decision_with_a_transaction_open_names_the_rollback(tmp_path):
    from ai.egress.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope='=team/team-dev')
        op = {'correlationId': 'c1', 'handle': handle}
        await rig.ask('e1', 'gw.db.begin', op)
        rig.account.allowed = False
        rig.clock.now += REDECIDE_SECONDS
        error = _error((await rig.ask('e1', 'gw.db.execute', op))[0])
        assert error['class'] == 'refused' and 'transaction open on this handle was rolled back' in error['message']
        assert rig.made[0].closed and handle not in rig.service._handles
        error = _error((await rig.ask('e1', 'gw.db.execute', op))[0])
        assert error['kind'] == KIND_HANDLE_GONE and 'decided again and refused' in error['message']

    asyncio.run(run())


@pytest.mark.parametrize('scope', ['', '@me'])
def test_the_callers_own_scope_is_not_decided_again_in_use(tmp_path, scope):
    # The pair: the caller's own scope needs no re-check
    from ai.egress.doors.service import REDECIDE_SECONDS

    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open(scope=scope)
        decided = len(rig.account.targets)
        rig.account.allowed = False
        rig.clock.now += REDECIDE_SECONDS * 5
        assert (await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle}))[0] == {'op': 'read'}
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
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.clock.now += 601
        await rig.service.sweep()
        assert rig.made[0].closed and handle not in rig.service._handles
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        error = _error(body)
        assert error['kind'] == KIND_HANDLE_GONE and 'rolled the transaction back' in error['message']
        assert '600 seconds' in error['message']
        # Said once; then plainly gone, so the node's door reopens
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED
        assert len(rig.made) == 1

    asyncio.run(run())


def test_the_rollback_is_named_to_its_own_binding_only(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.service.end_binding_now('e1', 'c1')
        await rig.settle()
        body, _ = await rig.ask('e2', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['message'] == HANDLE_REFUSED
        body, _ = await rig.ask('e1', 'gw.db.read', {'correlationId': 'c1', 'handle': handle})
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
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': h1})
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c2', 'handle': h2})
        rig.service.end_binding_now('e1', 'c1')
        await rig.service.aclose()
        assert all(b.closed for b in rig.made)
        assert not any(b.in_transaction for b in rig.made)

    asyncio.run(run())


def test_the_stop_closes_a_handle_whose_operation_still_runs_once_its_bound_passes(tmp_path):
    # Failing first: the stop waited on the handle's lock for as long as its operation ran
    async def run():
        rig = Rig(tmp_path, shutdown_seconds=0.2)
        handle = await rig.open()
        backend = rig.made[0]
        running = asyncio.ensure_future(rig.ask('e1', 'gw.db.block', {'correlationId': 'c1', 'handle': handle}))
        try:
            await rig.until(lambda: rig.blocked)
            await asyncio.wait_for(rig.service.aclose(), 5)
            assert backend.closed and backend.threads['close'].startswith(_CLOSE_THREADS + '_')
            assert rig.service.open_handles() == 0
        finally:
            rig.gate.set()
            await running

    asyncio.run(run())


def test_after_the_stop_no_door_opens(tmp_path):
    async def run():
        rig = Rig(tmp_path)
        await rig.service.aclose()
        body, _ = await rig.ask('e1', 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'})
        assert _error(body)['class'] == 'refused' and 'stopping' in _error(body)['message']
        assert rig.made == []

    asyncio.run(run())


# ==== The in-process entry point =================================================


def test_answer_reaches_the_installed_service_and_says_when_there_is_none(tmp_path):
    async def run():
        install(None)
        body, _ = await answer(
            EngineRef('e1'), 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'}
        )
        assert _error(body)['class'] == 'transport'
        rig = Rig(tmp_path)
        install(rig.service, asyncio.get_running_loop())
        try:
            body, _ = await answer(
                EngineRef('e1'), 'gw.open', {'instance': 'i1', 'correlationId': 'c1', 'door': 'database'}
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
    bare = SimpleNamespace(control_id='=control/zzzz', rung='spec', owner_id='someone')
    target = door_target(bare, ALICE, DoorScope('org-1', '=user/alice'), '', 'database', {})
    assert (target['owner_kind'], target['owner_id']) == ('', '')


@pytest.mark.parametrize(
    'fields, caller, person',
    [
        # A binding with a caller: the caller, whoever owns the control (a team's deployment called by alice)
        (dict(), ALICE, 'user/alice'),
        (dict(rung='team', owner_kind='team', userId='', caller_id='alice'), ALICE, 'user/alice'),
        # A callerless run of a person (a schedule, a listener, a scan, a person's deployment): its owner
        (dict(caller_id=''), None, 'user/alice'),
        # A team's deployment, an org's: its own id, which has no person
        (dict(rung='team', owner_kind='team', userId='', caller_id=''), None, 'team/team-dev'),
        (dict(rung='org', owner_kind='org', teamId='', userId='', caller_id='', env_team=''), None, 'org/org-1'),
    ],
)
def test_the_target_names_the_person_the_binding_acts_for_by_kind(fields, caller, person):
    # The byte pool's share binds per person as well as per org, so one person acting in many
    # orgs gets one share; the person is a kinded id, so a user, a team and an org never share one by accident
    assert service_module.door_person(_control(**fields), caller) == person


def test_a_binding_that_names_no_one_is_its_controls_own_person_never_empty():
    # Anything else (a control naming no owner, a caller with no user id): the control's own id, never ''
    bare = SimpleNamespace(control_id='=control/zzzz', key='=control/zzzz')
    assert service_module.door_person(bare, None) == 'control/=control/zzzz'
    assert service_module.door_person(bare, SimpleNamespace(userId='')) == 'control/=control/zzzz'
    nameless = SimpleNamespace()
    assert service_module.door_person(nameless, None).startswith('control/unnamed-')
    # The mutation pair: a control that names its owner is that owner's
    assert service_module.door_person(SimpleNamespace(owner_type='user', owner_id='bob'), None) == 'user/bob'


@pytest.mark.parametrize(
    'fields, caller, owner',
    [
        # A person's control: that person, whoever calls it (bob calling alice's pipeline is alice's pipeline)
        (dict(), ALICE, 'user/alice'),
        (dict(caller_id=''), None, 'user/alice'),
        # A team's deployment, an org's: its own id, whoever calls it
        (dict(rung='team', owner_kind='team', userId='', caller_id='alice'), ALICE, 'team/team-dev'),
        (dict(rung='org', owner_kind='org', teamId='', userId='', caller_id='', env_team=''), None, 'org/org-1'),
    ],
)
def test_the_target_names_the_pipelines_owner_by_kind(fields, caller, owner):
    # The byte pool caps the pipeline's owner too, so one node's code called from many orgs is
    # bounded as one; the owner is the control's, never the caller's
    assert service_module.door_owner(_control(**fields)) == owner


def test_a_control_that_names_no_owner_is_its_own_owner_never_empty():
    bare = SimpleNamespace(control_id='=control/zzzz', key='=control/zzzz')
    assert service_module.door_owner(bare) == 'control/=control/zzzz'
    assert service_module.door_owner(SimpleNamespace()).startswith('control/unnamed-')
    # The mutation pair: a control that names its owner is that owner's, even with no caller
    assert service_module.door_owner(SimpleNamespace(owner_type='team', owner_id='t9')) == 'team/t9'


def test_the_watchdogs_cancel_names_the_operation_running_when_it_fired():
    # The watchdog's cancel runs on a thread of its own and could land on the next operation;
    # a backend that numbers its operations is asked which runs when the watchdog fires, and only that one is cut
    calls: List[Any] = []
    done = threading.Event()

    class Numbered:
        def __init__(self, seq: Optional[int]) -> None:
            self.seq = seq

        def running_seq(self) -> Optional[int]:
            return self.seq

        def cancel_running(self, seq: Optional[int] = None) -> None:
            calls.append(seq)
            done.set()

        def cancel(self) -> None:
            calls.append('cancel')
            done.set()

    service_module._cancel_detached(Numbered(9), running_only=True)
    assert done.wait(5) and calls == [9]
    # The mutation pair: nothing runs when it fires, so nothing is cut and nothing is kept for the next
    calls.clear()
    done.clear()
    service_module._cancel_detached(Numbered(None), running_only=True)
    assert not done.wait(0.2) and calls == []


# ==== One deadline per operation, a watchdog, and closes that never wait for ever ==========


def _stuck(rig: Rig, handle: str, cid: str = 'c1', **args: Any) -> 'asyncio.Future':
    """A ``stuck`` operation on a handle, as a task: it returns only when its backend's cancel() is called."""
    return asyncio.ensure_future(rig.ask('e1', 'gw.db.stuck', {'correlationId': cid, 'handle': handle, **args}))


def test_an_operation_past_its_deadline_is_cancelled_and_answered_as_a_timeout(tmp_path):
    # Failing first: a statement that lifted its own statement_timeout held its door worker with no bound, and
    # nothing could take it back; now the watchdog cancels it at its deadline
    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.0)
        handle = await rig.open()
        body, _ = await asyncio.wait_for(_stuck(rig, handle, timeout=0.2), 5)
        error = _error(body)
        assert (error['class'], error['kind']) == ('query', 'timeout')
        assert '0.2 s timeout' in error['message'] and 'opens again on its next call' in error['message']
        first = rig.made[0]
        assert first.cancels == 1 and first.threads['cancel'].startswith(_CANCEL_THREADS)
        # The connection the cancel reached is let go; the handle reopens on its next operation
        await rig.until(lambda: first.closed)
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert body['rows'] and len(rig.made) == 2
        # The mutation pair: a fast operation is untouched: never cancelled, its backend kept
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle, 'timeout': 0.2})
        await asyncio.sleep(0.4)
        assert body['rows'] and rig.made[1].cancels == 0 and not rig.made[1].closed and len(rig.made) == 2

    asyncio.run(run())


def test_an_operation_cancelled_inside_a_transaction_names_the_rollback(tmp_path):
    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.0)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        body, _ = await asyncio.wait_for(_stuck(rig, handle, timeout=0.2), 5)
        error = _error(body)
        assert error['kind'] == 'timeout' and 'rolled back, and nothing of it was committed' in error['message']
        # The handle left with its transaction, and its next request names the rollback
        body, _ = await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        assert _error(body)['kind'] == KIND_HANDLE_GONE and 'rolled' in _error(body)['message']

    asyncio.run(run())


def test_a_commit_that_never_returns_is_cancelled(tmp_path, monkeypatch):
    # A COMMIT whose deferred trigger lifted its bound: a commit names no timeout, so its deadline is the commit's
    # own bound (database.COMMIT_TIMEOUT), shortened here
    monkeypatch.setattr('ai.egress.doors.database.COMMIT_TIMEOUT', 0.2)

    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.0)
        handle = await rig.open()
        await rig.ask('e1', 'gw.db.begin', {'correlationId': 'c1', 'handle': handle})
        rig.stuck.add(rig.made[0])
        body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.db.commit', {'correlationId': 'c1', 'handle': handle}), 5)
        error = _error(body)
        assert error['kind'] == 'timeout' and 'whether the commit was applied is not known' in error['message']
        assert rig.made[0].cancels == 1 and rig.made[0].threads['call'].startswith(_COMMIT_THREADS)
        await rig.until(lambda: rig.made[0].closed)

    asyncio.run(run())


@pytest.mark.parametrize('how', ['close', 'end_binding', 'end_engine'])
def test_a_close_during_a_stuck_operation_returns_promptly(tmp_path, how):
    # Failing first: gw.close, the binding's end and the engine's end waited on the handle's lock, which the
    # running operation held for ever; now they cancel it, then take the lock
    async def run():
        rig = Rig(tmp_path)
        handle = await rig.open()
        stuck = _stuck(rig, handle)
        await rig.until(lambda: rig.blocked)
        backend = rig.made[0]
        if how == 'close':
            body, _ = await asyncio.wait_for(rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle}), 5)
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
        await rig.ask('e1', 'gw.db.execute', {'correlationId': 'c1', 'handle': handle})
        await rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle})
        assert rig.made[0].closed and rig.made[0].cancels == 0

    asyncio.run(run())


def test_the_run_deadline_is_the_operations_own_timeout_and_a_reflections_whole_bound(monkeypatch):
    assert _run_seconds('database', 'read', {'timeout': 7}) == 7.0
    assert _run_seconds('database', 'commit', {}, LANE_COMMIT) == max(MAX_TIMEOUT, MAX_EXECUTE_TIMEOUT)
    assert _run_seconds('database', 'schema', {}) == SCHEMA_TOTAL_SECONDS
    assert _wait_seconds('database', 'schema', {}) == SCHEMA_TIMEOUT
    # A write (every database execute but a bare transaction verb) has none of the door's, by decision
    assert WRITE_DEADLINE is None
    assert _run_seconds('database', 'execute', {'timeout': 7}) is None
    assert _run_seconds('database', 'execute', {'sql': 'COMMIT'}, LANE_COMMIT) == max(MAX_TIMEOUT, MAX_EXECUTE_TIMEOUT)
    assert _run_seconds('vector', 'execute', {}) == MAX_VECTOR_TIMEOUT
    # The mutation pair: WRITE_DEADLINE named holds a write to it, its own shorter timeout kept
    monkeypatch.setattr(service_module, 'WRITE_DEADLINE', 60.0)
    assert _run_seconds('database', 'execute', {'timeout': 7}) == 7.0
    assert _run_seconds('database', 'execute', {'timeout': 3600}) == 60.0
    assert _run_seconds('database', 'execute', {'timeout': 10**400}) == 60.0
    assert _run_seconds('database', 'execute', {}) == min(DEFAULT_EXECUTE_TIMEOUT, 60.0)


def _stuck_write(rig: Rig, handle: str, **args: Any) -> 'asyncio.Future':
    """A write that runs until cancelled, as a task."""
    arguments = {'correlationId': 'c1', 'handle': handle, 'stuck': True, **args}
    return asyncio.ensure_future(rig.ask('e1', 'gw.db.execute', arguments))


@pytest.mark.parametrize('how', ['close', 'end_binding'])
def test_a_write_has_no_deadline_of_the_doors_own_and_ends_with_its_request(tmp_path, how):
    # A write runs past the read deadline (and its own timeout's watchdog: none), and
    # lives exactly as long as its request: gw.close and its binding's end cancel it, promptly
    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.0)
        handle = await rig.open()
        write = _stuck_write(rig, handle, timeout=0.2)
        await rig.until(lambda: rig.blocked)
        await asyncio.sleep(0.6)
        backend = rig.made[0]
        assert not write.done() and backend.cancels == 0
        if how == 'close':
            await asyncio.wait_for(rig.ask('e1', 'gw.close', {'correlationId': 'c1', 'handle': handle}), 5)
        else:
            rig.service.end_binding_now('e1', 'c1')
        body, _ = await asyncio.wait_for(write, 5)
        assert _error(body)['kind'] == KIND_HANDLE_GONE and backend.cancels == 1
        await rig.until(lambda: backend.closed)

    asyncio.run(run())


def test_a_write_is_cut_at_the_write_deadline_when_one_is_named(tmp_path, monkeypatch):
    # The mutation pair of the above: WRITE_DEADLINE set gives a write what every other operation has
    monkeypatch.setattr(service_module, 'WRITE_DEADLINE', 0.2)

    async def run():
        rig = Rig(tmp_path, watchdog_grace=0.0)
        handle = await rig.open()
        body, _ = await asyncio.wait_for(_stuck_write(rig, handle, timeout=30), 5)
        error = _error(body)
        assert error['kind'] == 'timeout' and '0.2 s timeout' in error['message']
        assert rig.made[0].cancels == 1

    asyncio.run(run())


# ==== A backend counts its transactions by its binding ========================


def test_a_backend_is_built_for_its_binding(tmp_path):
    # Failing first: the backend got the target alone, so the open-transaction cap was the target's, one for a
    # whole org on @org; now it is built with the binding as Target.holder, and its slots are the binding's
    async def run():
        rig = Rig(tmp_path)
        await rig.open(cid='c1', scope='@org')
        await rig.open(cid='c2', scope='@org')
        first, second = rig.made
        assert first.target.key == second.target.key
        assert (first.target.holder, second.target.holder) == ('e1:c1', 'e1:c2')
        assert first.target.slot_key == 'binding:e1:c1' and second.target.slot_key != first.target.slot_key
        # The backend's target names who the binding acts for (its caller, alice), never ''
        assert first.target.person == second.target.person == 'user/alice'

    asyncio.run(run())


# =============================================================================
# Rows kept as their JSON: framed and paged as they are, never parsed
# =============================================================================

_RAW_ROWS = [
    [1, 'a', None, {'$decimal': '1.10'}],
    {'n': 2, 'text': 'héllo ☃', 'nested': [[], {}, [1, [2]]]},
    {'quote': 'a"b\\c\n', 'e': '\U0001f600'},
]


@pytest.mark.parametrize(
    'header',
    [
        {'seq': 1, 'success': True, 'body': {'columns': ['a'], 'rows': _RAW_ROWS, 'cursor': 'c'}},
        {
            'seq': 2,
            'success': True,
            'body': {'rows': _RAW_ROWS[:1], 'meta': {1: 'int key', 2.5: 'float key', None: 'none key'}},
        },
    ],
)
def test_a_row_kept_as_its_json_is_framed_byte_for_byte_as_the_parsed_row_would_be(header):
    raw = {**header, 'body': {**header['body'], 'rows': [_raw(row) for row in header['body']['rows']]}}

    assert encode_message(raw) == encode_message(header)
    assert encode_message(raw, b'payload') == encode_message(header, b'payload')
    # and it decodes to the rows the node reads
    assert decode_message(encode_message(raw)[4:])[0]['body']['rows'] == json.loads(json.dumps(header['body']['rows']))


def test_a_header_with_no_row_kept_as_json_is_framed_a_member_at_a_time_as_json_dumps_writes_it():
    # A plain reply (a vector door's list) was one json.dumps of the whole header, its str and its bytes
    # held at once; it is written a member at a time now, to the same bytes, and no piece is the whole body
    from ai.egress.doors import encode_parts

    header = {
        'seq': 1,
        'success': True,
        'body': {'items': [{'objectId': f'o{n}', 'parent': 'p' * 50} for n in range(200)]},
    }
    parts = encode_parts(header)
    whole = json.dumps(header, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
    assert b''.join(parts[1:]) == whole and encode_message(header) == b''.join(parts)
    assert max(len(part) for part in parts) < len(whole) // 100
    assert decode_message(encode_message(header)[4:])[0] == header
    # The mutation pair: keys json.dumps converts (an int, a bool, a float) are written as it writes them
    odd = {'seq': 2, 'body': {1: 'a', False: [1, 2], 2.5: None, 'x': {}}}
    assert encode_message(odd)[4:] == json.dumps(odd, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def test_a_row_kept_as_its_json_is_paged_by_its_length():
    for row in _RAW_ROWS:
        assert service_module._row_bytes(_raw(row)) == service_module._row_bytes(row) == len(_raw(row)) + 1


def _raw(row):
    return RawJSON(json.dumps(row, separators=(',', ':'), ensure_ascii=False).encode('utf-8'))
