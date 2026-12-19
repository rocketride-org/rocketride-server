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

"""A retired database's door handles end in EVERY server process, at the moment the account retires it.

The account calls ``deploy_events.retire_door_targets`` once a team is
deleted or a user leaves an org. The process that handled it drops each
database's cached DSN and ends the handles open on it; then one message per
database on the server bus tells every other process to do the same. Each
task server here has a real doors service on a loop of its own thread (the
server's loop, in a server), its two retirement calls recorded, so the end is
seen to run on the doors' loop and not on the caller's.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Dict, Iterator, List

import pytest

from ai.account.server_bus import TOPIC_DOORS_RETIRE_TARGET, MemoryServerBus, install_server_bus
from ai.doors.service import DoorsService
from ai.modules.task import deploy_events, task_server
from ai.modules.task.task_server import TaskServer

from .test_task_engine_sharing import _server

#: One retired database of each kind, as the account names them, and the key each is ended by.
TEAM = {'scope': 'team', 'org_id': 'org-1', 'owner_id': 'team-1'}
USER = {'scope': 'user', 'org_id': 'org-1', 'owner_id': 'user-1'}
ORG = {'scope': 'org', 'org_id': 'org-1', 'owner_id': ''}
KEYS = ['team:team-1', 'user:org-1:user-1', 'org-1']


@pytest.fixture(autouse=True)
def bus():
    """A fresh in-process server bus for every test, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


class _Loop:
    """A running loop on a thread of its own: where the doors live."""

    def __init__(self, name: str) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name=f'{name}-loop', daemon=True)
        self._thread.start()

    def call(self, coro, timeout: float):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(10)
        self.loop.close()


@pytest.fixture
def core() -> Iterator[_Loop]:
    """The thread and loop the doors live on."""
    started = _Loop('doors-retire-test')
    yield started
    started.stop()


# =============================================================================
# HELPERS
# =============================================================================


class _Doors:
    """The doors service's two retirement calls, recorded with the thread each ran on."""

    def __init__(self, fail: bool = False) -> None:
        self.forgotten: List[str] = []
        self.ended: List[str] = []
        self.end_threads: List[str] = []
        self.fail = fail

    def forget_target(self, target_key: str) -> None:
        if self.fail:
            raise RuntimeError('the resolver is away')
        self.forgotten.append(target_key)

    def end_target_now(self, target_key: str) -> None:
        self.ended.append(target_key)
        self.end_threads.append(threading.current_thread().name)


def _with_doors(ts: TaskServer, core: _Loop, doors: _Doors) -> TaskServer:
    """
    Give a task server doors of its own on ``core``'s loop, their two retirement calls recorded by ``doors``.

    A process has one doors service (``ai.doors.service``); these tests stand two processes side by side,
    so each server's retirement is pointed at its own service here.
    """
    service = DoorsService(engine_of=lambda engine: None, server_loop=core.loop)
    service.forget_target = doors.forget_target  # type: ignore[method-assign]
    service.end_target_now = doors.end_target_now  # type: ignore[method-assign]
    ts.retire_door_target = service.retire_door_target  # type: ignore[method-assign]
    return ts


def _drain(core: _Loop) -> None:
    """Wait until every call already posted to the core's loop has run (they run in order)."""
    core.call(asyncio.sleep(0), 5)


# =============================================================================
# THE PROCESS THAT RETIRES
# =============================================================================


async def test_a_retirement_drops_each_dsn_and_ends_each_databases_handles_on_the_doors_loop(core, bus):
    """Each key is forgotten at once and ended on the core's own loop; one bus message goes out per database."""
    doors = _Doors()
    ts = _with_doors(_server(), core, doors)
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, lambda message: heard.append(dict(message.payload)))

    assert await deploy_events.retire_door_targets(ts, [TEAM, USER, ORG]) is None
    _drain(core)

    assert doors.forgotten == KEYS
    assert doors.ended == KEYS
    assert doors.end_threads == ['doors-retire-test-loop'] * 3
    assert heard == [{'target_key': key} for key in KEYS]


@pytest.mark.parametrize(
    'target',
    [
        pytest.param({'scope': 'group', 'org_id': 'org-1', 'owner_id': 'g1'}, id='unknown-scope'),
        pytest.param({'scope': 'team', 'org_id': 'org-1', 'owner_id': ''}, id='team-without-its-id'),
        pytest.param({'scope': 'user', 'org_id': '', 'owner_id': 'user-1'}, id='user-without-its-org'),
        pytest.param({'scope': 'org', 'org_id': '', 'owner_id': ''}, id='org-without-its-id'),
        pytest.param({'scope': 'team', 'org_id': 'org-1', 'owner_id': 7}, id='id-not-a-string'),
        pytest.param('team:team-1', id='not-a-mapping'),
    ],
)
async def test_a_target_the_doors_cannot_name_is_skipped_and_logged_and_the_others_still_go(
    core, bus, monkeypatch, target
):
    """A bad target ends nothing and publishes nothing; the good one beside it is retired as usual."""
    warned: List[str] = []
    monkeypatch.setattr(deploy_events, 'warning', warned.append)
    doors = _Doors()
    ts = _with_doors(_server(), core, doors)
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, lambda message: heard.append(dict(message.payload)))

    await deploy_events.retire_door_targets(ts, [target, TEAM])
    _drain(core)

    assert doors.forgotten == doors.ended == ['team:team-1']
    assert heard == [{'target_key': 'team:team-1'}]
    assert len(warned) == 1 and 'skipped' in warned[0]


async def test_a_process_without_doors_still_tells_the_others(bus):
    """No egress service runs here (the doors are off): nothing to end, and the bus still carries the retirement."""
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, lambda message: heard.append(dict(message.payload)))

    await deploy_events.retire_door_targets(_server(), [TEAM])

    assert heard == [{'target_key': 'team:team-1'}]


async def test_a_retirement_with_no_task_server_is_still_published(bus):
    """A process with no task server holds no handle; the other processes are told all the same."""
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, lambda message: heard.append(dict(message.payload)))

    await deploy_events.retire_door_targets(None, [TEAM, ORG])

    assert heard == [{'target_key': 'team:team-1'}, {'target_key': 'org-1'}]


async def test_a_doors_failure_is_logged_and_the_retirement_is_still_published(core, bus, monkeypatch):
    """The local half raises: the call returns, the failure is one error per database, and the bus still carries it."""
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)
    ts = _with_doors(_server(), core, _Doors(fail=True))
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_DOORS_RETIRE_TARGET, lambda message: heard.append(dict(message.payload)))

    assert await deploy_events.retire_door_targets(ts, [TEAM, USER]) is None

    assert len(logged) == 2 and all('ending the handles' in line for line in logged)
    assert heard == [{'target_key': 'team:team-1'}, {'target_key': 'user:org-1:user-1'}]


class _DownBus(MemoryServerBus):
    """A networked bus whose transport is down: every publish raises, its text naming the transport."""

    def publish(self, topic, payload, *, sender):
        raise ConnectionError('redis://secret-host:6379 refused the connection')


async def test_a_publish_failure_leaves_the_local_end_done_and_the_call_unbroken(core, monkeypatch):
    """The bus is down: this process's handles still end, and the failure is one error naming its type only."""
    install_server_bus(_DownBus())
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)
    # The publish is retried: without waiting between its sends here
    monkeypatch.setattr(deploy_events, 'CONST_RELEASE_PUBLISH_BACKOFF', 0)
    doors = _Doors()
    ts = _with_doors(_server(), core, doors)

    assert await deploy_events.retire_door_targets(ts, [TEAM]) is None
    _drain(core)

    assert doors.ended == ['team:team-1']
    assert len(logged) == 1
    assert 'ConnectionError' in logged[0] and 'secret-host' not in logged[0]


async def test_a_list_that_cannot_be_read_ends_nothing_and_is_logged(monkeypatch):
    """The account hands something that is not a list of targets: one error, nothing ended or published."""
    logged: List[str] = []
    monkeypatch.setattr(deploy_events, 'error', logged.append)

    assert await deploy_events.retire_door_targets(None, None) is None  # type: ignore[arg-type]

    assert len(logged) == 1 and 'TypeError' in logged[0]


# =============================================================================
# THE OTHER PROCESSES
# =============================================================================


async def test_another_process_ends_its_handles_on_the_retired_database_and_the_publisher_only_once(core):
    """Two processes on one bus: the retirement handled by A ends B's handles too; A's own message is skipped."""
    a_doors, b_doors = _Doors(), _Doors()
    a = _with_doors(_server(), core, a_doors)
    b = _with_doors(_server(), core, b_doors)
    a.subscribe_server_bus()
    b.subscribe_server_bus()

    await deploy_events.retire_door_targets(a, [TEAM])
    _drain(core)

    assert a_doors.forgotten == a_doors.ended == ['team:team-1']
    assert b_doors.forgotten == b_doors.ended == ['team:team-1']
    assert b_doors.end_threads == ['doors-retire-test-loop']


async def test_a_retirement_message_ends_that_database_locally(core, bus):
    """What another process publishes reaches this process's doors; a message under its own sender does not."""
    doors = _Doors()
    ts = _with_doors(_server(), core, doors)
    ts.subscribe_server_bus()

    bus.publish(TOPIC_DOORS_RETIRE_TARGET, {'target_key': 'user:org-1:user-1'}, sender='another-process')
    bus.publish(TOPIC_DOORS_RETIRE_TARGET, {'target_key': 'org-1'}, sender=ts.bus_sender_id())
    _drain(core)

    assert doors.forgotten == doors.ended == ['user:org-1:user-1']

    ts.unsubscribe_server_bus()
    bus.publish(TOPIC_DOORS_RETIRE_TARGET, {'target_key': 'team:team-1'}, sender='another-process')
    _drain(core)
    assert doors.ended == ['user:org-1:user-1']


async def test_a_gap_on_the_retirement_topic_is_said(bus, monkeypatch):
    """A retirement missed while the bus was away cannot be replayed: the log says what stays open."""
    warned: List[str] = []
    monkeypatch.setattr(task_server, 'warning', warned.append)
    ts = _server()
    ts.subscribe_server_bus()

    bus._subscribers.gap()
    # The hold topics' gap hook starts a re-check of the held deployments (none here): let it end
    await asyncio.sleep(0)
    await asyncio.gather(*list(ts._release_tasks), return_exceptions=True)

    assert any(TOPIC_DOORS_RETIRE_TARGET in line and 'door handle' in line for line in warned)
