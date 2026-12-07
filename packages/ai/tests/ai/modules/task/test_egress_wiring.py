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

"""The egress proxy wired into the task server (egress proxy plan §2, §3).

The server starts one proxy with itself and stops it on shutdown. Every
engine launch under spawn registers with it: the proxy mints a per-launch
token, which the server writes on the launch line the engine reads from its
stdin, and nowhere else; the task file's ``egress`` block keeps the proxy's
addresses without it (R294). The launch is known by its engine id,
minted at every start. Every end of the run revokes the token, a start that
fails after registering included, and every release of a hold tells the proxy
to drop what it cached for that control. The proxy's ``holds`` question is
answered from the engine's live holds.

Most tests drive a recording stand-in for ``EgressService``; the last drives
the real proxy over loopback, with an engine-side client built from the
launch line's block as rocketlib builds one.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, create_autospec

import httpx
import pytest
from fastapi import Request
from rocketride import TASK_STATE

import ai.egress.service
from ai.account.server_bus import (
    TOPIC_EGRESS_FORGET_ROW,
    MemoryServerBus,
    ServerBus,
    Subscribers,
    encode_message,
    install_server_bus,
)
from ai.egress.http_relay import Traffic
from ai.egress.identity import Grant
from ai.egress.keyring import keyring_backend, set_keyring_backend
from ai.egress.task_identity import KeyringAccountStore
from ai.egress.usage import Usage
from ai.modules.task.task_engine import TaskEngine
from ai.modules.task.task_metrics import TaskMetrics
from ai.modules.task import task_credentials
from ai.modules.task.commands.cmd_credentials import CredentialsCommands
from ai.modules.task.task_server import ControlRegistry, EgressStartError, TaskServer

from . import test_task_engine as engine_tests

CONTROL_ID = '=control/' + 'a' * 32
OTHER_CONTROL_ID = '=control/' + 'b' * 32


@pytest.fixture(autouse=True)
def bus():
    """
    A fresh in-process server bus for every test (R320).

    ``start_egress`` subscribes the server to the process's bus, so a test
    that starts a proxy and never shuts it down would otherwise leave its
    subscription for every later test in the process to deliver to.
    """
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


class _LaunchStop(Exception):
    """Raised by the stand-in runtime to end a start once it has the launch."""


class _Service:
    """A recording stand-in for ``EgressService``: tokens by engine id, and every call the server made."""

    def __init__(self, *, fail_revoke: bool = False) -> None:
        self.tokens: Dict[str, str] = {}
        self.registered: List[str] = []
        self.revoked: List[str] = []
        self.forgotten: List[str] = []
        self.fail_revoke = fail_revoke
        self._minted = itertools.count(1)

    def register_engine(self, engine_id: str) -> str:
        token = f'token-{engine_id}-{next(self._minted)}'
        self.tokens[engine_id] = token
        self.registered.append(engine_id)
        return token

    def revoke_engine(self, engine_id: str) -> None:
        self.revoked.append(engine_id)
        if self.fail_revoke:
            raise RuntimeError('the proxy loop is gone')
        self.tokens.pop(engine_id, None)

    def forget_control(self, control_id: str) -> None:
        self.forgotten.append(control_id)

    def task_file_block(self, token: str, runtime: str = 'spawn') -> Dict[str, Any]:
        if runtime != 'spawn':
            raise ValueError(f'The {runtime} runtime is not wired to the egress proxy yet; only spawn is')
        return {'runtime': runtime, 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}, 'token': token}

    def recognises(self, token: str) -> Optional[str]:
        """The engine id a live token proves, or None."""
        return next((engine_id for engine_id, live in self.tokens.items() if live == token), None)


def _server(service: Optional[_Service] = None, config: Optional[Dict[str, Any]] = None) -> TaskServer:
    """A TaskServer shell with what a launch and the egress proxy consult; ``service`` as its running proxy."""
    ts = TaskServer.__new__(TaskServer)
    ts._config = config or {}
    ts._engine_ids = itertools.count(1)
    ts._node_id = 1
    ts._egress_engines = {}
    # The proxy's account question reads the live controls
    ts._task_control = ControlRegistry()
    if service is not None:
        ts._egress = service
    return ts


def _launchable(ts: TaskServer, *, runtime: str = 'spawn', start=None):
    """
    An engine that start_task drives to its runtime, served by ``ts``.

    The runtime is a stand-in: it records the ``LaunchSpec`` and ends the start
    with ``_LaunchStop`` (or runs ``start``). The run's end is the real
    ``_terminated``; the teardown behind it is stubbed.

    Args:
        ts: The server.
        runtime: The runtime's name.
        start: The runtime's start, if not the recording one.

    Returns:
        ``(engine, launches)``: ``launches`` collects each ``LaunchSpec``.
    """
    t = engine_tests._task(pipeline={'source': 'src-id', 'components': []})
    t._server = ts
    t._holds = {CONTROL_ID: True}
    t._status = SimpleNamespace(state=TASK_STATE.NONE.value, completed=False, startTime=None)
    t._launch_args = {}
    t._check_pipeline = MagicMock()
    t._is_debugging = MagicMock(return_value=False)
    t._send_status_update = AsyncMock()
    t._build_subprocess_env = AsyncMock(return_value={'PATH': '/usr/bin'})
    t._teardown = AsyncMock()
    launches: List[Any] = []

    async def record(spec):
        launches.append(spec)
        raise _LaunchStop()

    # A runtime that delivers the launch line (as spawn does): it rides the spec
    t._launcher = SimpleNamespace(
        name=runtime, task_data_path=tempfile.gettempdir(), start=start or record, delivers_launch_line=True
    )
    return t, launches


def _line_egress(spec: Any) -> Dict[str, Any]:
    """The egress block a launch's line carries, token included (the engine merges it in memory)."""
    return json.loads(spec.launch_line)['egress']


# ---------------------------------------------------------------------------
# The task file of a launch
# ---------------------------------------------------------------------------


async def test_a_spawn_launch_carries_the_proxys_block_with_the_token_it_registered():
    """The block sits beside the task file's own keys, and its token is the one the proxy minted for this launch."""
    service = _Service()
    t, launches = _launchable(_server(service))

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    (spec,) = launches
    task = json.loads(spec.task_file)
    assert set(task) == {'config', 'paths', 'nodeId', 'taskId', 'type', 'egress', 'launchLine'}
    block = _line_egress(spec)
    assert block['runtime'] == 'spawn' and block['host'] == '127.0.0.1'
    # The file keeps the addresses, the line the token (R294)
    assert task['egress'] == {key: value for key, value in block.items() if key != 'token'}
    # The launch is known by its engine id, minted at this start
    assert service.registered == [str(t.engine_id)]
    assert block['token'] == f'token-{t.engine_id}-1'
    # Only on the launch line: not in the task file, on the command line, in the environment, or on the engine
    assert block['token'].encode('utf-8') not in spec.task_file
    assert not any(block['token'] in arg for arg in spec.args)
    assert not any(block['token'] in value for value in spec.env.values())
    assert not any(block['token'] in repr(value) for value in vars(t).values())


async def test_every_launch_registers_under_its_own_engine_id():
    """A relaunch is a new engine id and a new token, so the end of one launch never revokes the next."""
    service = _Service()
    ts = _server(service)
    tokens = []
    for _ in range(2):
        t, launches = _launchable(ts)
        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)
        tokens.append(_line_egress(launches[0])['token'])

    assert service.registered == ['1', '2']
    assert tokens[0] != tokens[1]


@pytest.mark.parametrize(
    'case',
    ['no proxy started', 'turned off by the config', 'docker runtime', 'k8s runtime'],
)
async def test_no_block_without_a_proxy_or_under_a_runtime_not_wired_yet(monkeypatch, case):
    """No proxy, or a runtime the proxy does not serve yet: the task file has no egress key and nothing registers."""
    service = _Service()
    if case == 'no proxy started':
        ts = _server()
    elif case == 'turned off by the config':
        ts = _server(config={'egress': {'enabled': False}})
        built = MagicMock()
        monkeypatch.setattr(ai.egress.service, 'EgressService', built)
        ts.start_egress()
        built.assert_not_called()
    else:
        ts = _server(service)
    t, launches = _launchable(ts, runtime=case.split()[0] if case.endswith('runtime') else 'spawn')

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    assert 'egress' not in json.loads(launches[0].task_file)
    # Nothing secret to carry either: no launch line
    assert launches[0].launch_line is None
    assert service.registered == [] and service.revoked == []
    assert ts._egress_engines == {}


# ---------------------------------------------------------------------------
# Revocation: every end of the run
# ---------------------------------------------------------------------------


async def test_a_start_that_fails_after_registering_revokes_the_token():
    """The runtime refused the launch: the start ends the run, and the proxy no longer knows the token."""
    service = _Service()
    ts = _server(service)
    t, launches = _launchable(ts)

    with pytest.raises(_LaunchStop):
        await TaskEngine.start_task(t)

    token = _line_egress(launches[0])['token']
    assert service.revoked == [str(t.engine_id)]
    assert service.recognises(token) is None
    assert ts._egress_engines == {}
    t._teardown.assert_awaited_once()


async def test_a_start_that_fails_before_the_runtime_revokes_the_token():
    """A step between the registration and the runtime fails (the environment): the token goes all the same."""
    service = _Service()
    ts = _server(service)
    t, launches = _launchable(ts)
    t._build_subprocess_env = AsyncMock(side_effect=RuntimeError('the broker is down'))

    with pytest.raises(RuntimeError, match='broker'):
        await TaskEngine.start_task(t)

    assert launches == []
    assert service.registered == service.revoked == [str(t.engine_id)]
    assert service.tokens == {} and ts._egress_engines == {}


async def test_the_engines_end_revokes_its_token_once():
    """The process ended (an exit, a crash or a kill all close its output): the token is revoked, once."""
    service = _Service()
    ts = _server(service)
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    token = ts.egress_admit(t, 'spawn')['token']
    t._terminated_called = False
    t._teardown_done = asyncio.Event()

    # What the stdout reader calls when the task's output closes
    await TaskEngine.TaskDbgStdio.on_disconnected(SimpleNamespace(_parent_task=t))
    await TaskEngine._terminated(t)

    assert service.revoked == [str(t.engine_id)]
    assert service.recognises(token) is None
    assert ts._egress_engines == {}
    t._teardown.assert_awaited_once()
    assert t._teardown_done.is_set()


async def test_a_revoke_that_fails_does_not_stop_the_teardown():
    """The proxy could not be told: the run still ends, and the server stops asking about the launch."""
    service = _Service(fail_revoke=True)
    ts = _server(service)
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    t._terminated_called = False
    t._teardown_done = asyncio.Event()

    await TaskEngine._terminated(t)

    assert service.revoked == [str(t.engine_id)]
    assert ts._egress_engines == {}
    assert not ts._egress_holds(str(t.engine_id), CONTROL_ID)
    t._teardown.assert_awaited_once()


def test_forgetting_a_keyring_row_with_no_proxy_running_does_nothing():
    """OSS without a proxy: a deleted or changed connection has nothing to tell."""
    _server().egress_forget_row('row-1')


def test_forgetting_a_keyring_row_reaches_the_proxy_and_a_failure_is_logged_naming_the_row_and_swallowed(
    monkeypatch,
):
    """The proxy is told the row's id; one that cannot be told is a warning, never a failure of the caller."""
    told = []
    service = SimpleNamespace(forget_row=told.append)
    _server(service).egress_forget_row('row-1')
    assert told == ['row-1']

    said = []
    monkeypatch.setattr('ai.modules.task.task_server.warning', said.append)

    def failing(row_id):
        raise TimeoutError('the proxy loop is busy: sk-SECRET-in-text')  # gitleaks:allow (a fixture)

    _server(SimpleNamespace(forget_row=failing)).egress_forget_row('row-2')
    # its type alone: an error's text could quote what the row held
    assert len(said) == 1 and 'row-2' in said[0] and 'TimeoutError' in said[0]
    assert 'sk-SECRET' not in said[0] and 'busy' not in said[0]


# ---------------------------------------------------------------------------
# A keyring row's forget reaches every server process (R320)
# ---------------------------------------------------------------------------


class _RowService:
    """A stand-in for ``EgressService`` that records, in one order shared by every process, each row it forgot."""

    ports = {'http': 7480}

    def __init__(self, name: str, order: List[Any]) -> None:
        self.name = name
        self.order = order

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def forget_row(self, row_id: str) -> None:
        self.order.append((self.name, row_id))


class _WireBus(ServerBus):
    """
    A networked bus as the SaaS one behaves, in one test process.

    Every publish goes out as its encoded envelope and comes back through
    ``Subscribers.deliver_encoded`` to every subscriber, the publisher's own
    process included, as Redis pub/sub does. ``order`` records each publish
    in the same list the services write, so a test reads what happened
    first; ``reconnect`` is the transport getting its connection back.
    """

    def __init__(self, order: List[Any]) -> None:
        self.order = order
        self.subscribers = Subscribers()

    def publish(self, topic, payload, *, sender):
        self.order.append(('published', dict(payload)['row_id']))
        self.subscribers.deliver_encoded(encode_message(topic, payload, sender))

    def subscribe(self, topic, handler, *, on_gap=None):
        return self.subscribers.add(topic, handler, on_gap)

    def reconnect(self) -> None:
        self.subscribers.gap()


def _process(monkeypatch, name: str, order: List[Any], config: Optional[Dict[str, Any]] = None) -> TaskServer:
    """
    One server process, booted as eaas.run boots it: start_egress built ``_RowService(name)``, then subscribe_egress_bus.

    The bus the test installed before calling this stands for the one
    ``account.init_account`` installs between the two.
    """
    service = _RowService(name, order)
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: service)
    ts = _server(config={} if config is None else config)
    ts.start_egress()
    ts.subscribe_egress_bus()
    return ts


async def _command_forgets(ts: TaskServer, row_id: str) -> None:
    """The keyring command's step, as ``rrext_credentials`` runs it after an update or a delete: done when it returns."""
    await CredentialsCommands._egress_forget_row(SimpleNamespace(_server=ts), row_id)


async def test_the_proxy_hears_the_bus_installed_after_it_started_and_before_subscribe_egress_bus(monkeypatch, bus):
    """
    The boot's order: the proxy starts with the task module, init_account then installs the deployment's bus.

    The subscription must be on that later bus, the one every process
    shares, and not on the in-process one that was current when the proxy
    started.
    """
    order: List[Any] = []
    service = _RowService('B', order)
    monkeypatch.setattr(ai.egress.service, 'EgressService', lambda **kwargs: service)
    b = _server(config={})

    # server.use('task'): the proxy starts while the in-process bus is current, and subscribes to nothing
    b.start_egress()
    assert b._bus_unsubscribe is None

    # account.init_account installs the deployment's bus; eaas.run then subscribes
    shared = _WireBus(order)
    install_server_bus(shared)
    b.subscribe_egress_bus()

    shared.publish(TOPIC_EGRESS_FORGET_ROW, {'row_id': 'row-1'}, sender='another-server-process')
    bus.publish(TOPIC_EGRESS_FORGET_ROW, {'row_id': 'row-0'}, sender='another-server-process')

    # heard on the shared bus; nothing left on the in-process one
    assert order == [('published', 'row-1'), ('B', 'row-1')]


async def test_a_rows_forget_on_one_server_process_drops_its_grants_on_every_other(monkeypatch):
    """
    Process A forgets the row in its own proxy before the command answers, then publishes it; B drops it too.

    And A, hearing its own message back from the bus, does not forget it a
    second time.
    """
    order: List[Any] = []
    install_server_bus(_WireBus(order))
    a = _process(monkeypatch, 'A', order)
    _process(monkeypatch, 'B', order)
    _process(monkeypatch, 'C', order)

    await _command_forgets(a, 'row-1')

    # A's own proxy first, then the publish, then every other process, once each
    assert order == [('A', 'row-1'), ('published', 'row-1'), ('B', 'row-1'), ('C', 'row-1')]


def test_threads_that_reach_the_bus_sender_id_together_all_get_the_one_id_it_keeps(monkeypatch):
    """
    Forgets publish from worker threads: two at first use must not each mint an id.

    A message sent under an id a second mint replaced would come back from
    the bus as another process's, and its forget would be applied again.
    """
    ts = _server()
    minted = itertools.count()

    def slow_uuid4():
        # A mint slow enough that every thread reaches it before the first one returns
        time.sleep(0.05)
        return SimpleNamespace(hex=f'sender-{next(minted)}')

    monkeypatch.setattr('ai.modules.task.task_server.uuid', SimpleNamespace(uuid4=slow_uuid4))
    start = threading.Barrier(4)
    got: List[str] = []

    def first_use() -> None:
        start.wait()
        got.append(ts._bus_sender_id())

    threads = [threading.Thread(target=first_use) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert got == [ts._bus_sender] * 4


async def test_a_server_process_alone_forgets_once_and_hears_another_processs_forget(monkeypatch, bus):
    """The OSS case (one process, the in-process bus): its own message is skipped; one from another sender is applied."""
    order: List[Any] = []
    a = _process(monkeypatch, 'A', order)

    a.egress_forget_row('row-1')
    assert order == [('A', 'row-1')]

    bus.publish(TOPIC_EGRESS_FORGET_ROW, {'row_id': 'row-2'}, sender='another-server-process')
    assert order == [('A', 'row-1'), ('A', 'row-2')]


async def test_a_publish_that_fails_does_not_fail_the_command_and_is_a_loud_error_by_its_type(monkeypatch):
    """The local forget stands and the command answers; the error names the failure and the TTL, never the payload."""

    class _DownBus(MemoryServerBus):
        def publish(self, topic, payload, *, sender):
            raise ConnectionError(
                f'the bus is down while sending {dict(payload)["row_id"]}: sk-SECRET'
            )  # gitleaks:allow

    loud: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.error', loud.append)
    install_server_bus(_DownBus())
    order: List[Any] = []
    a = _process(monkeypatch, 'A', order)

    await _command_forgets(a, 'row-9f1')

    assert order == [('A', 'row-9f1')]
    assert len(loud) == 1 and 'ConnectionError' in loud[0] and '60 s grant TTL' in loud[0]
    assert 'row-9f1' not in loud[0] and 'sk-SECRET' not in loud[0] and 'down' not in loud[0]


async def test_a_bad_message_from_the_bus_never_reaches_a_proxy(monkeypatch):
    """What the bus carries is data: a payload with another field, or no row id, is dropped before any forget."""
    order: List[Any] = []
    wire = _WireBus(order)
    install_server_bus(wire)
    _process(monkeypatch, 'B', order)

    wire.subscribers.deliver_encoded(
        json.dumps({'topic': TOPIC_EGRESS_FORGET_ROW, 'sender': 'x', 'payload': {'row_id': 'r', 'secret': 'sk'}})
    )
    wire.subscribers.deliver_encoded(
        json.dumps({'topic': TOPIC_EGRESS_FORGET_ROW, 'sender': 'x', 'payload': {'row_id': ''}})
    )
    assert order == []

    # and a good one does, so the two above were refused for their shape
    wire.subscribers.deliver_encoded(encode_message(TOPIC_EGRESS_FORGET_ROW, {'row_id': 'row-1'}, 'x'))
    assert order == [('B', 'row-1')]


async def test_a_forget_a_proxy_fails_to_apply_from_the_bus_is_a_warning_by_its_type(monkeypatch, bus):
    order: List[Any] = []
    b = _process(monkeypatch, 'B', order)
    said: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.warning', said.append)

    def failing(row_id):
        raise TimeoutError(f'the proxy loop is busy with {row_id}: sk-SECRET')  # gitleaks:allow (a fixture)

    b._egress.forget_row = failing

    bus.publish(TOPIC_EGRESS_FORGET_ROW, {'row_id': 'row-7'}, sender='another-server-process')

    assert len(said) == 1 and 'TimeoutError' in said[0]
    assert 'row-7' not in said[0] and 'sk-SECRET' not in said[0]


async def test_a_bus_that_reconnects_after_a_gap_says_forgets_may_be_lost_within_the_grant_ttl(monkeypatch):
    order: List[Any] = []
    wire = _WireBus(order)
    install_server_bus(wire)
    _process(monkeypatch, 'B', order)
    said: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.warning', said.append)

    wire.reconnect()

    assert len(said) == 1
    assert TOPIC_EGRESS_FORGET_ROW in said[0] and 'gap' in said[0] and '60 s grant TTL' in said[0]


async def test_a_stopped_proxy_leaves_the_bus(monkeypatch):
    """Before its shutdown B hears A's forget; after it, B is off the bus and only A forgets."""
    order: List[Any] = []
    install_server_bus(_WireBus(order))
    a = _process(monkeypatch, 'A', order)
    b = _process(monkeypatch, 'B', order)

    await _command_forgets(a, 'row-1')
    await b.shutdown()
    await _command_forgets(a, 'row-2')

    assert order == [
        ('A', 'row-1'),
        ('published', 'row-1'),
        ('B', 'row-1'),
        ('A', 'row-2'),
        ('published', 'row-2'),
    ]
    assert b._bus_unsubscribe is None


async def test_a_server_with_its_proxy_turned_off_subscribes_to_nothing_and_still_tells_the_others(monkeypatch):
    """No proxy here, nothing to forget here; the processes that run one still hear the row."""
    order: List[Any] = []
    install_server_bus(_WireBus(order))
    off = _process(monkeypatch, 'OFF', order, config={'egress': {'enabled': False}})
    _process(monkeypatch, 'B', order)

    await _command_forgets(off, 'row-1')

    assert off._bus_unsubscribe is None
    assert order == [('published', 'row-1'), ('B', 'row-1')]


async def test_a_bus_that_cannot_subscribe_is_a_loud_error_and_the_server_still_boots(monkeypatch):
    """The proxy runs; it hears no other process's forget, which the error says is bounded by the grant TTL."""

    class _Refusing(MemoryServerBus):
        def subscribe(self, topic, handler, *, on_gap=None):
            raise ConnectionError('the bus is down: sk-SECRET')  # gitleaks:allow (a fixture)

    loud: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.error', loud.append)
    install_server_bus(_Refusing())

    ts = _process(monkeypatch, 'A', [])

    assert isinstance(ts._egress, _RowService)
    assert ts._bus_unsubscribe is None
    assert len(loud) == 1 and 'ConnectionError' in loud[0] and '60 s grant TTL' in loud[0]
    assert 'sk-SECRET' not in loud[0]


# ---------------------------------------------------------------------------
# holds, and the release of a hold
# ---------------------------------------------------------------------------


async def test_holds_answers_from_the_engines_live_holds():
    """True for a control the launch's engine holds; false for another control, an unknown launch, and after release."""
    service = _Service()
    ts = _server(service)
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    engine_id = str(t.engine_id)

    assert ts._egress_holds(engine_id, CONTROL_ID)
    assert not ts._egress_holds(engine_id, OTHER_CONTROL_ID)
    assert not ts._egress_holds('999', CONTROL_ID)

    # A control that holds nothing here tells the proxy nothing
    TaskEngine.release(t, OTHER_CONTROL_ID)
    assert service.forgotten == []

    # The release drops the hold, then the proxy's cache for that control
    assert TaskEngine.release(t, CONTROL_ID) == 0
    assert not ts._egress_holds(engine_id, CONTROL_ID)
    assert service.forgotten == [CONTROL_ID]


# ---------------------------------------------------------------------------
# The binding (R396): a label is used only inside a request of its own control
# ---------------------------------------------------------------------------

#: Two requests' correlationIds, as EaaS mints them (uuid4 hex)
BINDING_A = 'c' * 32
BINDING_B = 'd' * 32


def _two_holders(ts: TaskServer, *, shared: bool = True) -> str:
    """A running launch two controls hold (a shared engine by default), each with one open binding; its engine id."""
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    t.shared = shared
    t._holds = {CONTROL_ID: True, OTHER_CONTROL_ID: True}
    t._bindings = {}
    t.admit_binding(BINDING_A, CONTROL_ID, None)
    t.admit_binding(BINDING_B, OTHER_CONTROL_ID, None)
    return str(t.engine_id)


def _task_identity(ts: TaskServer):
    """The proxy's real identity, asking this server's holds and bindings as the service wires them."""
    from ai.egress.task_identity import TaskIdentity

    return TaskIdentity(holds=ts._egress_holds, binding=ts._egress_binding)


async def test_binding_answers_the_control_of_each_open_binding_from_the_servers_record():
    """Each open binding names its own control; one never minted there, or ended, names none on a shared engine."""
    ts = _server(_Service())
    engine_id = _two_holders(ts)
    engine = ts._egress_engines[engine_id]

    assert ts._egress_binding(engine_id, BINDING_A) == CONTROL_ID
    assert ts._egress_binding(engine_id, BINDING_B) == OTHER_CONTROL_ID
    # engine-level work, a binding never minted here, and an unknown launch: nobody's
    assert ts._egress_binding(engine_id, '') is None
    assert ts._egress_binding(engine_id, 'e' * 32) is None
    assert ts._egress_binding('999', BINDING_A) is None
    # an ended binding is read as engine-level work: nobody's on a shared engine
    engine.end_binding(BINDING_A)
    assert ts._egress_binding(engine_id, BINDING_A) is None


async def test_engine_level_work_speaks_for_the_one_holder_of_a_private_engine_and_for_nobody_with_two():
    """'' (a listener's loop, a scan, a global being built) names a private engine's only holder; with two, neither."""
    ts = _server(_Service())
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    t._bindings = {}
    t.self_driven = True
    engine_id = str(t.engine_id)
    assert ts._egress_binding(engine_id, '') == CONTROL_ID
    # a binding kept past its request reads as engine-level work, no stronger than naming none
    assert ts._egress_binding(engine_id, 'e' * 32) == CONTROL_ID

    two = _two_holders(ts, shared=False)
    assert ts._egress_binding(two, '') is None


async def test_node_code_inside_one_holders_request_cannot_use_another_holders_label(monkeypatch):
    """
    R396, failing first: on one engine two controls hold, holder A's request naming holder B's control is refused.

    Before, the proxy asked only whether the engine held the label's control,
    which it does for both holders, so A's request spent B's credential.
    """
    from ai.egress import task_identity
    from ai.egress.identity import EngineRef, IdentityError
    from ai.egress.label import Label
    from ai.egress.task_identity import NO_BINDING_REFUSAL, NOT_BOUND_REFUSAL

    ts = _server(_Service())
    engine_id = _two_holders(ts)
    identity = _task_identity(ts)
    label_a = Label.for_control(CONTROL_ID, 'work')
    label_b = Label.for_control(OTHER_CONTROL_ID, 'work')

    # The pair: each holder's own label passes inside its own request
    await identity.admits(EngineRef(engine_id, BINDING_A), label_a)
    await identity.admits(EngineRef(engine_id, BINDING_B), label_b)

    # A's request naming B's control: refused, naming the rule
    with pytest.raises(IdentityError) as refused:
        await identity.admits(EngineRef(engine_id, BINDING_A), label_b)
    assert (refused.value.status, refused.value.code, str(refused.value)) == (403, 'not_bound', NOT_BOUND_REFUSAL)
    assert 'its own control' in str(refused.value)

    # An ended binding names nobody's request on a shared engine: refused as another holder's is
    ts._egress_engines[engine_id].end_binding(BINDING_A)
    with pytest.raises(IdentityError) as ended:
        await identity.admits(EngineRef(engine_id, BINDING_A), label_a)
    assert ended.value.code == 'not_bound'

    # The explicit none on a shared engine: served on the hold by default (the widened ruling), refused
    # with the switch on, naming the rule
    await identity.admits(EngineRef(engine_id, ''), label_b)
    monkeypatch.setattr(task_identity, 'NONE_REFUSED', True)
    with pytest.raises(IdentityError) as unbound:
        await identity.admits(EngineRef(engine_id, ''), label_b)
    assert (unbound.value.status, unbound.value.code, str(unbound.value)) == (403, 'no_binding', NO_BINDING_REFUSAL)

    # The grant asks the same before any account is looked up
    with pytest.raises(IdentityError) as granted:
        await identity.grant(EngineRef(engine_id, BINDING_A), label_b, 'openai')
    assert granted.value.code == 'not_bound'


async def test_an_exempt_carrier_keeps_its_hold_only_check_on_a_shared_engine_with_the_switches_on(monkeypatch):
    """R396: with both switches on, an exempt carrier's request with no binding is served and counted; openai's is refused.

    The test puts a carrier in the table, as a later one would be.
    """
    from ai.egress import task_identity
    from ai.egress.identity import EngineRef, IdentityError
    from ai.egress.label import Label
    from ai.egress.task_identity import STATE_NONE, STATE_UNHOOKED, UNBOUND_CARRIERS, unbound_accepted

    monkeypatch.setitem(UNBOUND_CARRIERS, 'test_unbound_carrier', 'a carrier the test names')
    monkeypatch.setattr(task_identity, 'NONE_REFUSED', True)
    monkeypatch.setattr(task_identity, 'UNHOOKED_REFUSED', True)

    ts = _server(_Service())
    engine_id = _two_holders(ts)
    identity = _task_identity(ts)
    label_b = Label.for_control(OTHER_CONTROL_ID, 'store')
    none_key = (STATE_NONE, 'test_unbound_carrier', engine_id)
    unhooked_key = (STATE_UNHOOKED, 'test_unbound_carrier', engine_id)
    before = unbound_accepted()

    await identity.admits(EngineRef(engine_id).with_binding('', 'test_unbound_carrier'), label_b)
    await identity.admits(EngineRef(engine_id).with_binding(None, 'test_unbound_carrier'), label_b)
    assert unbound_accepted()[none_key] == before.get(none_key, 0) + 1
    assert unbound_accepted()[unhooked_key] == before.get(unhooked_key, 0) + 1

    # the pair: a carrier that is not exempt is refused in either state
    for binding in ('', None):
        with pytest.raises(IdentityError) as refused:
            await identity.admits(EngineRef(engine_id).with_binding(binding, 'openai'), label_b)
        assert refused.value.code == 'no_binding'

    # and an exempt carrier that names a binding is held to it: A's request naming B's control is refused
    with pytest.raises(IdentityError) as wrong:
        await identity.admits(EngineRef(engine_id, BINDING_A, 'test_unbound_carrier'), label_b)
    assert wrong.value.code == 'not_bound'
    assert unbound_accepted()[none_key] == before.get(none_key, 0) + 1


async def test_with_the_switches_off_no_binding_is_served_on_a_shared_engine_and_counted_per_engine():
    """R396, the widened ruling: the explicit none and no part are both served on the hold on a shared engine, counted apart."""
    from ai.egress.identity import EngineRef
    from ai.egress.label import Label
    from ai.egress.task_identity import STATE_NONE, STATE_UNHOOKED, unbound_accepted

    ts = _server(_Service())
    engine_id = _two_holders(ts)
    identity = _task_identity(ts)
    label_b = Label.for_control(OTHER_CONTROL_ID, 'store')
    before = unbound_accepted()

    await identity.admits(EngineRef(engine_id).with_binding('', 'openai'), label_b)
    await identity.admits(EngineRef(engine_id).with_binding(None, 'openai'), label_b)
    after = unbound_accepted()
    for state in (STATE_NONE, STATE_UNHOOKED):
        assert after[(state, 'openai', engine_id)] == before.get((state, 'openai', engine_id), 0) + 1


class _TwoAccounts:
    """An account store with one openai account per holder, each with its own key."""

    KEYS = {CONTROL_ID: 'sk-REAL-holder-a', OTHER_CONTROL_ID: 'sk-REAL-holder-b'}

    def __init__(self, origin: str) -> None:
        self.origin = origin

    async def lookup(self, control_id, account, provider, scopes=()):
        key = self.KEYS.get(control_id)
        if key is None or account != 'work':
            return None
        return Grant(control_id, account, provider, self.origin, {'apikey': key})


def test_two_holders_through_the_real_relay_and_the_real_identity():
    """
    R396 end to end: one shared engine two controls hold, the HTTP relay, the real TaskIdentity and the server's record.

    Holder A's request spends A's key; naming B's binding with A's label is
    refused before the provider; a stream opened inside A's binding runs on
    after the binding ends (it was checked as it opened); a late request
    naming the ended binding is refused, and one naming the explicit none is
    served on the hold and counted.
    """
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse, StreamingResponse

    from ai.connections.upstream import create_upstream_client
    from ai.egress.core import ProxyCore
    from ai.egress.http_relay import create_http_app
    from ai.egress.identity import CachedIdentity
    from ai.egress.label import Label
    from ai.egress.task_identity import STATE_NONE, TaskIdentity, binding_refusals, unbound_accepted

    from ...egress.types_fixture import bearer, types_of

    ts = _server(_Service())
    engine_id = _two_holders(ts)
    core = ProxyCore(workers=2, name='egress-two-holders-test')
    core.start()
    try:

        async def make_event():
            return asyncio.Event()

        release = core.call(make_event(), 5)
        upstream = FastAPI()

        @upstream.get('/echo')
        async def echo(request: Request):
            return JSONResponse({'authorization': request.headers.get('authorization')})

        @upstream.get('/sse')
        async def sse():
            async def events():
                yield b'data: first\n\n'
                await release.wait()
                yield b'data: second\n\n'

            return StreamingResponse(events(), media_type='text/event-stream')

        origin = f'http://127.0.0.1:{core.add_http_app("upstream", upstream, "127.0.0.1").port}'
        identity = TaskIdentity(holds=ts._egress_holds, binding=ts._egress_binding, accounts=_TwoAccounts(origin))
        identity.register(engine_id, 'engine-token')

        async def make_client():
            return create_upstream_client(http2=False)

        client = core.call(make_client(), 5)
        app = create_http_app(identity=CachedIdentity(identity), types=types_of(openai=bearer()), client=client)
        proxy = f'http://127.0.0.1:{core.add_http_app("http", app, "127.0.0.1").port}'

        def hooks(binding):
            label = str(Label.for_control(CONTROL_ID, 'work'))
            return {'x-rr-credential': label, 'x-rr-engine': 'engine-token', 'x-rr-binding': binding}

        # A's request inside A's binding: A's key
        own = httpx.get(f'{proxy}/h/openai/echo', headers=hooks(BINDING_A), timeout=10)
        assert own.status_code == 200 and own.json()['authorization'] == 'Bearer sk-REAL-holder-a'

        # A's label inside B's request: refused before the provider, and counted
        refused_before = binding_refusals().get(('not_bound', 'openai', engine_id), 0)
        foreign = httpx.get(f'{proxy}/h/openai/echo', headers=hooks(BINDING_B), timeout=10)
        assert (foreign.status_code, foreign.json()['error']) == (403, 'not_bound')
        assert binding_refusals()[('not_bound', 'openai', engine_id)] == refused_before + 1

        # A stream opened inside A's binding runs on after the binding ends: it was checked as it opened
        with httpx.stream('GET', f'{proxy}/h/openai/sse', headers=hooks(BINDING_A), timeout=10) as stream:
            chunks = stream.iter_bytes()
            assert b'first' in next(chunks)
            ts._egress_engines[engine_id].end_binding(BINDING_A)
            core.call(_set(release), 5)
            assert b'second' in b''.join(chunks)

        # A late request naming the ended binding: refused; one naming the explicit none: served on the hold, counted
        late = httpx.get(f'{proxy}/h/openai/echo', headers=hooks(BINDING_A), timeout=10)
        assert (late.status_code, late.json()['error']) == (403, 'not_bound')
        served_before = unbound_accepted().get((STATE_NONE, 'openai', engine_id), 0)
        none = httpx.get(f'{proxy}/h/openai/echo', headers=hooks('-'), timeout=10)
        assert none.status_code == 200 and none.json()['authorization'] == 'Bearer sk-REAL-holder-a'
        assert unbound_accepted()[(STATE_NONE, 'openai', engine_id)] == served_before + 1
        core.call(client.aclose(), 5)
    finally:
        core.stop()


async def _set(event: asyncio.Event) -> None:
    """Set an event on the loop that owns it."""
    event.set()


async def test_no_binding_is_served_on_a_self_driven_engine_one_control_holds():
    """A listener's own loop names no binding: its one holder's label passes there, and no other control's."""
    from ai.egress.identity import EngineRef, IdentityError
    from ai.egress.label import Label

    ts = _server(_Service())
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    t._bindings = {}
    t.self_driven = True
    identity = _task_identity(ts)

    await identity.admits(EngineRef(str(t.engine_id), ''), Label.for_control(CONTROL_ID, 'work'))
    with pytest.raises(IdentityError) as refused:
        await identity.admits(EngineRef(str(t.engine_id), ''), Label.for_control(OTHER_CONTROL_ID, 'work'))
    assert refused.value.code == 'not_held'


async def test_holds_is_false_once_the_launch_ended():
    """An ended launch is no engine's: even a hold that stays (a dormant engine's holders) answers false."""
    service = _Service()
    ts = _server(service)
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    t._terminated_called = False
    t._teardown_done = asyncio.Event()

    await TaskEngine._terminated(t)

    assert CONTROL_ID in t.holds
    assert not ts._egress_holds(str(t.engine_id), CONTROL_ID)


# ---------------------------------------------------------------------------
# Start and stop with the server
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('config', 'host', 'ports'),
    [
        ({}, '127.0.0.1', None),
        ({'egress': {'enabled': True, 'host': '0.0.0.0', 'ports': {'http': 7480}}}, '0.0.0.0', {'http': 7480}),
    ],
)
async def test_the_proxy_starts_with_the_server_and_stops_on_shutdown(monkeypatch, config, host, ports):
    """Started from the config's egress section (defaults: loopback, ports the system picks) and stopped on shutdown."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config=config)

    ts.start_egress()

    built.assert_called_once()
    assert built.call_args.kwargs['host'] == host and built.call_args.kwargs['ports'] == ports
    # holds answers from this server's launches; the meter books on the loop the server started it from
    assert built.call_args.kwargs['holds'] == ts._egress_holds
    # and binding from the bindings this server sent them (R396)
    assert built.call_args.kwargs['binding'] == ts._egress_binding
    assert built.call_args.kwargs['meter'] == ts._egress_meter
    assert ts._egress_loop is asyncio.get_running_loop()
    service = built.return_value
    service.start.assert_called_once_with()
    assert ts._egress is service

    ts._egress_engines['1'] = MagicMock()
    await ts.shutdown()
    service.stop.assert_called_once_with()
    assert ts._egress is None and ts._egress_engines == {}


@pytest.mark.parametrize(
    ('config', 'hosted', 'allowed'),
    [
        # Unset, it follows where the server runs: its operator's own network, or the provider's
        ({}, False, True),
        ({}, True, False),
        ({'egress': {'enabled': True}}, False, True),
        # The operator's setting wins either way
        ({'egress': {'allow_private': False}}, False, False),
        ({'egress': {'allow_private': True}}, True, True),
    ],
)
async def test_private_addresses_are_reachable_off_the_hosted_server_and_by_the_operators_setting(
    monkeypatch, config, hosted, allowed
):
    """A local model server or a Qdrant on the LAN is reachable on OSS, never on the hosted server unless set so."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.setattr('ai.modules.task.task_server._is_saas_engine', lambda: hosted)
    ts = _server(config=config)

    ts.start_egress()

    assert built.call_args.kwargs['allow_private'] is allowed
    await ts.shutdown()


@pytest.mark.parametrize('value', ['yes', 1, 0, 'false', []])
async def test_an_allow_private_setting_that_is_no_boolean_stops_the_boot(monkeypatch, value):
    """A typo must not open the provider's network, nor close an operator's without saying: the server does not boot (R344 L11)."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config={'egress': {'allow_private': value}})

    with pytest.raises(EgressStartError, match=r'"egress\.allow_private" setting must be true or false'):
        ts.start_egress()

    built.assert_not_called()
    assert ts._egress is None


@pytest.mark.parametrize(
    ('config', 'ranges'),
    [
        ({}, []),
        ({'egress': {'refused_ranges': ['10.0.0.0/8', 'fd00::/8']}}, ['10.0.0.0/8', 'fd00::/8']),
        ({'egress': {'refused_ranges': None}}, []),
    ],
)
async def test_the_operators_refused_ranges_reach_the_service(monkeypatch, config, ranges):
    """R98 item 32: the cluster's pod and service ranges, from the operator's config, refused on every lane."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config=config)

    ts.start_egress()

    assert built.call_args.kwargs['extra_refused'] == ranges
    await ts.shutdown()


@pytest.mark.parametrize('value', ['10.0.0.0/8', {'a': 1}, 8, '', {}, 0, False])
async def test_refused_ranges_that_are_no_list_stop_the_boot(monkeypatch, value):
    """A typo must not leave the cluster reachable without saying: the server does not boot (R344 L11)."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config={'egress': {'refused_ranges': value}})

    with pytest.raises(EgressStartError, match=r'"egress\.refused_ranges" setting must be a list of CIDR blocks'):
        ts.start_egress()

    built.assert_not_called()
    assert ts._egress is None


@pytest.mark.parametrize(
    ('config', 'cause'),
    [
        ({'egress': 'on'}, 'the "egress" setting must be an object, not str'),
        ({'egress': []}, 'the "egress" setting must be an object, not list'),
        ({'egress': {'enabled': 'false'}}, 'the "egress.enabled" setting must be true or false'),
        ({'egress': {'enabled': 0}}, 'the "egress.enabled" setting must be true or false'),
    ],
)
async def test_a_malformed_egress_setting_stops_the_boot_naming_it(monkeypatch, config, cause):
    # R344 L11: never a log line and a server that refuses every credentialed node
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config=config)

    with pytest.raises(EgressStartError) as stopped:
        ts.start_egress()

    assert str(stopped.value).startswith(f'The egress proxy cannot start: {cause}.')
    assert '"egress": {"enabled": false}' in str(stopped.value)
    built.assert_not_called()


async def test_a_proxy_that_fails_to_build_or_start_stops_the_boot_with_its_error(monkeypatch):
    # A port in use, a library missing: the error's kind and text, never "engines run without it"
    class _PortInUse:
        def __init__(self, **kwargs):
            pass

        def start(self):
            raise OSError(10048, 'only one usage of each socket address is normally permitted')

    monkeypatch.setattr(ai.egress.service, 'EgressService', _PortInUse)
    ts = _server(config={})

    with pytest.raises(
        EgressStartError, match=r'cannot start: OSError: .*only one usage of each socket address'
    ) as stopped:
        ts.start_egress()

    assert isinstance(stopped.value.__cause__, OSError)
    assert ts._egress is None


async def test_turned_off_by_its_operator_the_server_boots_and_a_credentialed_node_is_refused_naming_the_setting(
    monkeypatch,
):
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server(config={'egress': {'enabled': False}})

    ts.start_egress()  # no error: the operator chose it

    built.assert_not_called()
    assert ts._egress is None and ts._credential_value_of() is None
    assert task_credentials.EGRESS_OFF == 'egress_off'
    assert task_credentials.EGRESS_OFF_MESSAGE == (
        "this server's egress proxy is turned off (egress.enabled is false); nodes that need a credential cannot run here"
    )


async def test_the_hosted_server_without_refused_ranges_says_so(monkeypatch):
    """The proxy still starts, but the warning names the setting the hosted server must give."""
    built = MagicMock()
    said = []
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.setattr('ai.modules.task.task_server._is_saas_engine', lambda: True)
    monkeypatch.setattr('ai.modules.task.task_server.warning', said.append)
    ts = _server(config={})

    ts.start_egress()

    built.assert_called_once()
    assert any('egress.refused_ranges' in line for line in said)
    await ts.shutdown()


async def test_a_proxy_whose_listeners_cannot_bind_stops_the_boot(monkeypatch):
    """The listeners could not bind: the server does not boot, naming the error (R344 L11; it used to run on without one)."""
    built = MagicMock()
    built.return_value.start.side_effect = OSError('address already in use')
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server()

    with pytest.raises(EgressStartError, match='cannot start: OSError: address already in use'):
        ts.start_egress()

    assert ts._egress is None
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The meter: usage booked on the calling engine's metrics, on the server's loop
# ---------------------------------------------------------------------------

GRANT = Grant(CONTROL_ID, 'work', 'openai', 'https://api.openai.com', {'apikey': 'sk-REAL-wiring'})


def _metered_launch(ts: TaskServer) -> TaskEngine:
    """A running launch the proxy knows, holding CONTROL_ID, with recording metrics that note the thread they run on."""
    t, _ = _launchable(ts)
    t.engine_id = ts.next_engine_id()
    ts.egress_admit(t, 'spawn')
    metrics = create_autospec(TaskMetrics, instance=True)
    metrics.threads = []
    metrics.add_control_usage.side_effect = lambda *args, **kwargs: metrics.threads.append(threading.get_ident())
    t._task_metrics = metrics
    return t


def _traffic(engine: TaskEngine, control_id: str = CONTROL_ID) -> Traffic:
    """One request of ``control_id`` from ``engine``'s launch, as the relay hands it to the meter."""
    return Traffic(
        'openai',
        200,
        bytes_out=11,
        bytes_in=22,
        usage=Usage('openai', 'gpt-4o', input=7, output=3),
        engine_id=str(engine.engine_id),
        control_id=control_id,
        node_id='work',
        method='POST',
        origin='https://api.openai.com',
        path='/v1/chat/completions',
        started=time.time(),
        duration=0.25,
    )


def _from_the_proxy_thread(ts: TaskServer, traffic: Traffic) -> int:
    """Call the server's meter as the proxy does, on a thread of its own; returns that thread's id once the call returned."""
    thread = threading.Thread(target=ts._egress_meter, args=(GRANT, traffic))
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    return thread.ident


async def _settle() -> None:
    """Let the server's loop run what the proxy thread scheduled."""
    for _ in range(3):
        await asyncio.sleep(0)


async def test_the_meter_books_on_the_calling_engines_metrics_from_the_servers_loop():
    """Two launches hold the control: the one that made the request is booked, on the loop, never on the proxy thread."""
    ts = _server(_Service())
    ts._egress_loop = asyncio.get_running_loop()
    first, second = _metered_launch(ts), _metered_launch(ts)
    traffic = _traffic(second)

    proxy_thread = _from_the_proxy_thread(ts, traffic)

    # The proxy's call only scheduled the booking: nothing is booked until the loop runs it
    second._task_metrics.add_control_usage.assert_not_called()
    await _settle()
    second._task_metrics.add_control_usage.assert_called_once_with(CONTROL_ID, timers=None, counters=traffic.counters())
    assert second._task_metrics.threads == [threading.get_ident()]
    assert proxy_thread != threading.get_ident()
    first._task_metrics.add_control_usage.assert_not_called()

    # The plan's names reach the metrics as the relay counted them
    assert traffic.counters() == {
        'llm.input:openai:gpt-4o': 7,
        'llm.output:openai:gpt-4o': 3,
        'egress.bytes_out:openai': 11,
        'egress.bytes_in:openai': 22,
    }


@pytest.mark.parametrize(
    ('case', 'reason'),
    [
        ('released', 'no longer holds'),
        ('another control', 'no longer holds'),
        ('ended launch', 'no longer holds'),
        ('no metrics', 'has no metrics'),
    ],
)
async def test_usage_the_calling_engine_cannot_take_is_dropped_with_a_debug_line(monkeypatch, case, reason):
    """A control that let go of the engine, a launch that ended, or an engine with no metrics: nothing booked, one debug line."""
    lines: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.debug', lines.append)
    ts = _server(_Service())
    ts._egress_loop = asyncio.get_running_loop()
    t = _metered_launch(ts)
    metrics = t._task_metrics
    traffic = _traffic(t, OTHER_CONTROL_ID if case == 'another control' else CONTROL_ID)
    if case == 'released':
        TaskEngine.release(t, CONTROL_ID)
    elif case == 'ended launch':
        ts.egress_revoke(t)
    elif case == 'no metrics':
        t._task_metrics = None

    _from_the_proxy_thread(ts, traffic)
    await _settle()

    metrics.add_control_usage.assert_not_called()
    dropped = [line for line in lines if 'dropped' in line]
    assert len(dropped) == 1 and traffic.control_id in dropped[0] and reason in dropped[0]


async def test_each_request_writes_one_audit_line_with_no_key(monkeypatch):
    """The audit line is written on the server's loop, once per request, booked or not, and never holds the key."""
    lines: List[str] = []
    monkeypatch.setattr('ai.modules.task.task_server.debug', lines.append)
    ts = _server(_Service())
    ts._egress_loop = asyncio.get_running_loop()
    t = _metered_launch(ts)

    _from_the_proxy_thread(ts, _traffic(t))
    _from_the_proxy_thread(ts, _traffic(t, OTHER_CONTROL_ID))
    await _settle()

    audit = [line for line in lines if line.startswith('[egress] time=')]
    assert len(audit) == 2
    assert all(GRANT.secrets['apikey'] not in line for line in lines)
    fields = audit[0].split(' ')
    for field in (f'control={CONTROL_ID}', 'node=work', 'provider=openai', 'status=200', 'duration_ms=250'):
        assert field in fields


async def test_a_meter_with_no_loop_left_returns_quietly():
    """Before start_egress took the loop, or once the loop has closed: the proxy thread's call returns and books nothing."""
    ts = _server(_Service())
    t = _metered_launch(ts)
    ts._egress_meter(GRANT, _traffic(t))

    closed = asyncio.new_event_loop()
    closed.close()
    ts._egress_loop = closed
    ts._egress_meter(GRANT, _traffic(t))

    t._task_metrics.add_control_usage.assert_not_called()


# ---------------------------------------------------------------------------
# The keyring: the OSS file unless one is registered
# ---------------------------------------------------------------------------


class _FileKeyring:
    """A stand-in for the OSS keyring file's backend: records the path it was built on."""

    def __init__(self, path: str) -> None:
        self.path = path


@pytest.fixture
def file_keyring(monkeypatch):
    """``ai.egress.credentials_file`` replaced by the stand-in; no keyring registered after."""
    monkeypatch.setitem(sys.modules, 'ai.egress.credentials_file', SimpleNamespace(FileKeyringBackend=_FileKeyring))
    yield
    set_keyring_backend(None)


async def test_the_server_registers_the_keyring_file_beside_its_own_state_and_drops_it_on_shutdown(
    monkeypatch, file_keyring
):
    """No keyring yet: credentials.json in the engine's directory, beside the .env; the proxy's store reads it."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    ts = _server()

    ts.start_egress()

    backend = keyring_backend()
    assert isinstance(backend, _FileKeyring)
    assert backend.path == os.path.join(os.path.dirname(sys.executable), 'credentials.json')
    assert isinstance(built.call_args.kwargs['accounts'], KeyringAccountStore)
    await ts.shutdown()
    assert keyring_backend() is None


async def test_a_keyring_already_registered_is_kept_and_outlives_the_shutdown(monkeypatch, file_keyring):
    """The SaaS extension's keyring is theirs: the server neither replaces it nor removes it."""
    monkeypatch.setattr(ai.egress.service, 'EgressService', MagicMock())
    theirs = object()
    set_keyring_backend(theirs)
    ts = _server()

    ts.start_egress()
    assert keyring_backend() is theirs
    await ts.shutdown()
    assert keyring_backend() is theirs


async def test_a_keyring_module_that_cannot_load_is_a_server_with_no_keyring(monkeypatch):
    """Every credential then fails closed; the proxy still starts."""
    built = MagicMock()
    monkeypatch.setattr(ai.egress.service, 'EgressService', built)
    monkeypatch.setitem(sys.modules, 'ai.egress.credentials_file', None)
    ts = _server()

    ts.start_egress()

    assert keyring_backend() is None and ts._egress is built.return_value
    await ts.shutdown()


# ---------------------------------------------------------------------------
# The real proxy
# ---------------------------------------------------------------------------


async def test_the_real_proxy_knows_a_launch_while_it_runs_and_refuses_it_after():
    """
    The real proxy, started by the server, over loopback with a client built from the task file's block.

    While the launch runs: the token is recognised and the held control passes,
    so the only refusal left is that no live control has a credential for
    the label's node (403 ``no_account``); once the control releases the
    engine, ``not_held``. Once
    the run has ended, the token is unknown (401 ``unknown_engine``).
    """
    from ai.egress.client import ProxyEndpoints, credential, http_client

    ts = _server()
    ts.start_egress()
    assert ts._egress is not None
    try:
        answers = []
        blocks = []

        def ask(block):
            """One request through the proxy as a node's client makes it; the refusal it gets."""
            endpoints = ProxyEndpoints.from_task_file(block)
            value = {'node': 'work', 'control': CONTROL_ID, 'url': f'http://{endpoints.address("http")}/h/openai'}
            with http_client(credential(endpoints, value), timeout=10) as client:
                response = client.get('/models')
            return response.status_code, response.json()['error']

        async def running(spec):
            """The engine runs: it asks while held, then after its control let go."""
            block = _line_egress(spec)
            blocks.append(block)
            answers.append(ask(block))
            TaskEngine.release(t, CONTROL_ID)
            answers.append(ask(block))
            raise _LaunchStop()

        t, _ = _launchable(ts, start=running)
        with pytest.raises(_LaunchStop):
            await TaskEngine.start_task(t)
        answers.append(ask(blocks[0]))

        assert answers == [(403, 'no_account'), (403, 'not_held'), (401, 'unknown_engine')]
    finally:
        await ts.shutdown()
    assert ts._egress is None
