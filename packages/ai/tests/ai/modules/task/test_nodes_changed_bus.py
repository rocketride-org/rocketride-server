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

"""A seed's node rows reach the screens open on EVERY server process.

A seed writes the rail's node rows from a process of its own. A screen that
fetched the node list while the seed was writing holds a part of it; the shell
fetches the list again only on the server's ``rrext_servicesChanged``. So the
seed says once, on the server bus, that the nodes changed
(``seed_nodes.announce_nodes_changed``), and every task server that hears it
reads its nodes' credential types again and sends that event to each open
screen (``TaskServer.push_services_changed``). Two task servers on one
in-process bus stand for two server processes; the seed publishes as a third.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from ai.account import seed_nodes
from ai.account.server_bus import TOPIC_NODES_CHANGED, MemoryServerBus, install_server_bus
from ai.modules.task import node_store
from ai.modules.task import task_server as task_server_module
from ai.modules.task.task_server import SERVICES_CHANGED_EVENT, TaskServer

from .test_task_engine_sharing import _server


@pytest.fixture(autouse=True)
def bus():
    """A fresh in-process server bus for every test, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture
def reads(monkeypatch) -> List[int]:
    """Each read of the nodes' credential types, counted; none reaches a rail."""
    done: List[int] = []

    async def refresh_declarations() -> None:
        done.append(1)

    monkeypatch.setattr(node_store, 'refresh_declarations', refresh_declarations)
    return done


class _Screen:
    """One open connection of a server process: the events it was sent."""

    def __init__(self, number: int, signed_in: bool = True) -> None:
        self._account_info = object() if signed_in else None
        self._number = number
        self.events: List[str] = []

    def get_connection_id(self) -> int:
        """Its id, for a log line."""
        return self._number

    async def send_event(self, event: str, body: Dict[str, Any]) -> None:
        """Keep the event's name."""
        self.events.append(event)


async def _process(*screens: _Screen) -> TaskServer:
    """One server process with its open screens, subscribed to the bus as eaas.run subscribes it."""
    ts = _server()
    ts._connections = {screen.get_connection_id(): screen for screen in screens}
    ts.subscribe_server_bus()
    return ts


async def _settle(*servers: TaskServer) -> None:
    """Let the publish (a worker thread), each process's hop to its loop and its pushes run to their end."""
    for _ in range(6):
        await asyncio.sleep(0)
        pending = [task for ts in servers for task in list(ts._release_tasks)]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _seed_of(monkeypatch, outcomes: List[bool]) -> None:
    """A nodes.json of one entry per outcome: True writes the node's rows, False finds it already current."""
    monkeypatch.setattr(seed_nodes, 'load_manifest_entries', lambda: [{'id': f'n{at}'} for at in range(len(outcomes))])

    async def seed_manifest_node(account, org_id, entry, actor):
        return outcomes[int(entry['id'][1:])]

    monkeypatch.setattr(seed_nodes, 'seed_manifest_node', seed_manifest_node)


async def test_a_seed_that_writes_nodes_says_so_once_and_one_that_writes_none_says_nothing(bus, monkeypatch):
    heard: List[Dict[str, str]] = []
    bus.subscribe(TOPIC_NODES_CHANGED, lambda message: heard.append(dict(message.payload)))

    # Three nodes written, one current: one message for the whole walk, never one per node
    _seed_of(monkeypatch, [True, True, False, True])
    summary = await seed_nodes.seed_nodes_from_manifest(object(), 'platform', {})
    assert summary['seeded'] == 3
    assert heard == [{'org_id': 'platform'}]

    # A pass that finds every node current writes nothing and says nothing
    _seed_of(monkeypatch, [False, False])
    await seed_nodes.seed_nodes_from_manifest(object(), 'platform', {})
    assert heard == [{'org_id': 'platform'}]


async def test_every_server_process_reads_the_types_again_and_tells_each_open_screen_once(reads):
    """Failing first: a tab that fetched the list while the seed wrote kept a part of it until it was reloaded."""
    first, second, anonymous = _Screen(1), _Screen(2), _Screen(3, signed_in=False)
    one = await _process(first, anonymous)
    other = await _process(second)

    # The seed, a process of its own, says the nodes changed
    await seed_nodes.announce_nodes_changed('platform')
    await _settle(one, other)

    # Each process read the types again, then told each signed-in screen to fetch the list again
    assert reads == [1, 1]
    assert first.events == [SERVICES_CHANGED_EVENT] and second.events == [SERVICES_CHANGED_EVENT]
    assert anonymous.events == []
    # The event the shell fetches the list again on (packages/shell/src/constants.ts)
    assert SERVICES_CHANGED_EVENT == 'rrext_servicesChanged'


async def test_a_screen_that_cannot_be_reached_does_not_keep_the_others_from_hearing(reads):
    class _Gone(_Screen):
        async def send_event(self, event: str, body: Dict[str, Any]) -> None:
            raise ConnectionError('closed')

    gone, open_ = _Gone(1), _Screen(2)
    ts = await _process(gone, open_)
    await seed_nodes.announce_nodes_changed('platform')
    await _settle(ts)
    assert open_.events == [SERVICES_CHANGED_EVENT]


class _Stalled(_Screen):
    async def send_event(self, event: str, body: Dict[str, Any]) -> None:
        # A client that stopped reading its socket: the send never completes
        await asyncio.Event().wait()


async def _drained(ts: TaskServer) -> None:
    """Wait for every connection's delivery queue to finish (a stalled send ends at CONST_EVENT_SEND_TIMEOUT)."""
    queues = getattr(ts, '_conn_delivery_queues', None) or {}
    tasks = [state.task for state in list(queues.values()) if state.task is not None]
    if tasks:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 2)


async def test_a_screen_that_never_takes_the_event_does_not_hold_back_the_next_one(reads, monkeypatch):
    """CodeRabbit on #4778: each send is bounded, so a stalled first screen loses the event and the second hears it."""
    monkeypatch.setattr(task_server_module, 'CONST_EVENT_SEND_TIMEOUT', 0.05)
    stalled, healthy = _Stalled(1), _Screen(2)
    ts = await _process(stalled, healthy)

    await asyncio.wait_for(ts.push_services_changed(), 2)
    await _drained(ts)

    assert stalled.events == [] and healthy.events == [SERVICES_CHANGED_EVENT]
    dropped = [call.args[0] for call in ts.debug_message.call_args_list if str(call.args[0]).startswith('Dropped')]
    assert len(dropped) == 1 and 'connection 1' in dropped[0]


async def test_the_screens_are_sent_the_event_side_by_side_not_one_after_another(reads):
    """A stalled screen ahead of a healthy one does not make it wait out the send timeout (asclearuc, #4641).

    Sent in turn, the healthy screen heard the event only after the stalled one's CONST_EVENT_SEND_TIMEOUT
    (5 s); on per-connection queues it hears it at once, and the push itself returns at once too.
    """
    stalled, healthy = _Stalled(1), _Screen(2)
    ts = await _process(stalled, healthy)
    try:
        await asyncio.wait_for(ts.push_services_changed(), 1)
        assert healthy.events == [SERVICES_CHANGED_EVENT]
        assert stalled.events == []
    finally:
        for conn_id in list(getattr(ts, '_conn_delivery_queues', None) or {}):
            ts._cancel_conn_delivery(conn_id)


async def test_a_bus_that_reconnects_after_a_gap_tells_the_screens_too(reads):
    """A seed's message lost in the gap: the screens fetch the list again anyway, once."""
    screen = _Screen(1)
    ts = await _process(screen)
    ts._on_bus_nodes_changed(None)
    await _settle(ts)
    assert reads == [1] and screen.events == [SERVICES_CHANGED_EVENT]
