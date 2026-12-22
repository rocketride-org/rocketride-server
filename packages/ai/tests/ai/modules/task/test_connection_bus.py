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

"""A connection's write reaches the controls on it in EVERY server process.

The process that takes the write reaches its own controls at once
(``TaskServer.connection_changed``), then says so on the server bus; every
other process's task server hears it and reaches its controls on the row the
same way. Two task servers on one in-process bus stand for two processes of
one server: each has its own registry, its own engines and its own id on the
bus, so each skips only its own message. The write is driven through the
command's own step (``CredentialsCommands._reach_live_controls``), which every
keyring write runs once it has committed.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, Optional

import pytest

import ai.account
from ai.account.server_bus import MemoryServerBus, install_server_bus
from ai.modules.task.commands.cmd_credentials import CredentialsCommands
from ai.modules.task.task_server import TaskServer
from ai.modules.task.types import EngineState, TaskError

from . import test_global_key as global_key
from . import test_task_engine_sharing as sharing
from .test_global_key import HOLDS, _hold_old_global, _on_row, _stops
from .test_task_engine_sharing import _pipeline, _server, _start

# The runtime-model fixtures, shared with the engine-sharing and global-key tests
catalog = sharing.catalog
engines = sharing.engines
released = global_key.released


@pytest.fixture(autouse=True)
def bus():
    """A fresh in-process server bus for every test, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.fixture(autouse=True)
def nothing_gone(monkeypatch):
    """A gap's hold re-checks find every team, org and deployment still there, so they release nothing here."""

    async def scopes_gone(scopes):
        return set()

    async def deployments_get(org_id, team_id, project_id):
        return {'state': 'active'}

    monkeypatch.setattr(ai.account.account, 'scopes_gone', scopes_gone, raising=False)
    monkeypatch.setattr(ai.account.account, 'deployments_get', deployments_get, raising=False)


# =============================================================================
# HELPERS
# =============================================================================


async def _process() -> TaskServer:
    """One server process: a task server subscribed to the bus, as eaas.run subscribes it after init_account."""
    ts = _server()
    ts.subscribe_server_bus()
    return ts


def _write(ts: TaskServer, row_id: str = 'row-1', *, revoked: bool = False) -> Optional[Dict[str, Any]]:
    """A keyring write on ``row_id`` committed in ``ts``'s process: the step every write command runs after it."""
    command = SimpleNamespace(_server=ts, _account_info=None)
    return CredentialsCommands._reach_live_controls(command, row_id, revoked=revoked)


async def _settle(*servers: TaskServer) -> None:
    """Let the publish (a worker thread), each other process's hop to its loop and its releases run to their end."""
    for _ in range(6):
        await asyncio.sleep(0)
        pending = [task for ts in servers for task in list(ts._release_tasks)]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


#: The reply of a write in a process that runs no control on the row: its counts are its own.
NOTHING_HERE = {'released': 0, 'stillHeld': 0, 'ended': 0, 'controls': []}


# =============================================================================
# ANOTHER PROCESS'S WRITE
# =============================================================================


async def test_an_edit_on_one_process_releases_the_control_another_process_runs_on_the_row(catalog, engines, released):
    """Failing first: only the writing process's controls were reached; another's kept the old secret's IGlobal."""
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    engine = control.task

    reply = _write(writer)
    await _settle(writer, other)

    # The reply counts what the writing process reached: the other process's controls are not in it
    assert reply == NOTHING_HERE
    assert released == [(engine, control.key)]
    # Released, not stopped: its next request fetches the row as it is now
    assert other._task_control[control.key] is control


@pytest.mark.parametrize('how', HOLDS)
async def test_a_revocation_on_one_process_stops_another_processs_control_still_holding_the_secret(
    catalog, engines, released, monkeypatch, how
):
    """Failing first: a disabled or deleted key went on being used by a control another process runs."""
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, how)
    stopped = _stops(other, monkeypatch)

    reply = _write(writer, revoked=True)
    await _settle(writer, other)

    assert reply == NOTHING_HERE
    assert stopped == [(control.key, 'connection revoked')]


class _Keyring:
    """A keyring stand-in answering ``get`` as the row is now: active rows by id (of ``provider``), every other gone."""

    def __init__(self, *active: str, provider: str = 'milvus') -> None:
        self.active = set(active)
        self.provider = provider
        self.asked: list = []

    def get(self, row_id):
        self.asked.append(row_id)
        return SimpleNamespace(provider=self.provider) if row_id in self.active else None


@pytest.mark.parametrize('how', HOLDS)
async def test_a_late_revocation_of_a_row_active_again_releases_and_stops_nothing(
    catalog, engines, released, monkeypatch, how
):
    """Failing first: a revocation heard after the row was enabled again stopped a control running on it.

    The bus keeps no order and may deliver late or twice, so the receiving process reads the row as it is now: an
    active row's controls are released, as for an edit, and none is stopped.
    """
    import ai.credentials.keyring

    keyring = _Keyring('row-1')
    monkeypatch.setattr(ai.credentials.keyring, 'keyring_backend', lambda: keyring)
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    engine = control.task
    _hold_old_global(control, monkeypatch, how)
    stopped = _stops(other, monkeypatch)

    _write(writer, revoked=True)
    await _settle(writer, other)

    assert stopped == []
    assert released == [(engine, control.key)]


async def test_a_revocation_of_a_row_still_revoked_stops_as_before(catalog, engines, released, monkeypatch):
    """The row read as it is now is gone (or disabled): the revocation stops the held control, as on the writer."""
    import ai.credentials.keyring

    keyring = _Keyring()
    monkeypatch.setattr(ai.credentials.keyring, 'keyring_backend', lambda: keyring)
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, 'request')
    stopped = _stops(other, monkeypatch)

    _write(writer, revoked=True)
    await _settle(writer, other)

    assert stopped == [(control.key, 'connection revoked')]


async def test_a_revocation_naming_a_row_of_the_internal_type_is_not_read_as_an_active_connection(
    catalog, engines, released, monkeypatch
):
    """Failing first: an active row of the server's internal type was read as an active connection, so the revocation
    was dropped. Such a row is never a connection (``is_internal_type``): it is read as gone and the revocation stands.
    """
    import ai.credentials.keyring

    keyring = _Keyring('row-1', provider=ai.credentials.keyring.RUN_LOG_KEY_TYPE)
    monkeypatch.setattr(ai.credentials.keyring, 'keyring_backend', lambda: keyring)
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    _hold_old_global(control, monkeypatch, 'request')
    stopped = _stops(other, monkeypatch)

    _write(writer, revoked=True)
    await _settle(writer, other)

    assert keyring.asked == ['row-1']
    assert stopped == [(control.key, 'connection revoked')]


async def test_a_write_on_another_row_reaches_nothing_on_the_other_process(catalog, engines, released, monkeypatch):
    """The message names the row: a control on another row is neither released nor stopped."""
    writer, other = await _process(), await _process()
    control = await _start(other, _pipeline())
    _on_row(control, 'row-2')
    stopped = _stops(other, monkeypatch)

    _write(writer, 'row-1', revoked=True)
    await _settle(writer, other)

    assert released == [] and stopped == []


# =============================================================================
# THE WRITER'S OWN MESSAGE
# =============================================================================


async def test_the_writing_process_reaches_its_own_control_once_and_skips_its_own_message(
    catalog, engines, released, monkeypatch
):
    """The bus delivers to the publisher too: its own message is skipped, so its control is released and ended once."""
    writer = await _process()
    control = await _start(writer, _pipeline())
    _on_row(control)
    engine = control.task
    stopped = _stops(writer, monkeypatch)

    reply = _write(writer, revoked=True)
    await _settle(writer)

    assert reply['released'] == 1 and reply['ended'] == 1
    assert released == [(engine, control.key)]
    assert stopped == [(control.key, 'connection revoked')]


# =============================================================================
# A GAP
# =============================================================================


async def test_after_a_gap_every_control_holding_a_connection_releases_its_iglobals(
    catalog, engines, released, bus, monkeypatch
):
    """Failing first: a write whose message was lost while the bus was away left the old secret's IGlobals here."""
    other = await _process()
    on_a_row = await _start(other, _pipeline())
    _on_row(on_a_row)
    engine = on_a_row.task
    no_connection = await _start(other, _pipeline(project_id='other'), user='user-b')
    stopped = _stops(other, monkeypatch)

    bus._subscribers.gap()
    await _settle(other)

    # Which row changed is not known: every control holding a connection is released, none is stopped
    assert released == [(engine, on_a_row.key)]
    assert stopped == []
    assert other._task_control[no_connection.key] is no_connection


async def test_after_a_gap_a_control_whose_engine_is_not_running_is_left_alone(
    catalog, engines, released, bus, monkeypatch
):
    """An engine that is not running holds no IGlobal (it ended them as it stopped): nothing is sent to it."""
    other = await _process()
    control = await _start(other, _pipeline())
    _on_row(control)
    monkeypatch.setattr(control.task, 'state', EngineState.STOPPING)

    bus._subscribers.gap()
    await _settle(other)

    assert released == []


# =============================================================================
# A PERSON WHO CAN NO LONGER REACH A CONNECTION
# =============================================================================

#: The reason a run of a person who can no longer reach its connection ends with.
UNREACHABLE = 'connection no longer reachable'


async def test_a_person_who_lost_reach_on_one_process_has_their_control_on_another_process_ended(
    catalog, engines, released, monkeypatch
):
    """Failing first: only the process that took the event ended the person's runs; another's went on using the row.

    The other person's control on the same row in that process runs on.
    """
    taker, other = await _process(), await _process()
    mine = await _start(other, _pipeline())
    theirs = await _start(other, _pipeline(), user='user-b')
    _on_row(mine)
    _on_row(theirs)
    engine = mine.task
    stopped = _stops(other, monkeypatch)

    # The taking process runs none of them: its count is its own
    assert taker.reach_lost('user-a', ['row-1']) == 0
    await _settle(taker, other)

    assert stopped == [(mine.key, UNREACHABLE)]
    assert released == [(engine, mine.key)]


async def test_the_process_that_took_the_event_ends_its_control_once_and_skips_its_own_message(
    catalog, engines, released, monkeypatch
):
    """The bus delivers to the publisher too: its own message is skipped, so its control is ended once."""
    taker = await _process()
    control = await _start(taker, _pipeline())
    _on_row(control)
    stopped = _stops(taker, monkeypatch)

    assert taker.reach_lost('user-a', ['row-1']) == 1
    await _settle(taker)

    assert stopped == [(control.key, UNREACHABLE)]
    assert len(released) == 1


async def test_a_message_ends_a_run_begun_before_it_was_heard_and_keeps_one_begun_after(
    catalog, engines, released, bus, monkeypatch
):
    """The message carries no time: it is stamped when heard. A control whose check began before that ends; a start
    of the person on the row whose check begins after it (added back meanwhile) is registered and kept.
    """
    other = await _process()
    before = await _start(other, _pipeline())
    _on_row(before)
    stopped = _stops(other, monkeypatch)

    payload = {'user_id': 'user-a', 'row_id': 'row-1'}
    await asyncio.to_thread(bus.publish, 'credentials.unreachable', payload, sender='p' * 32)
    await _settle(other)
    assert stopped == [(before.key, UNREACHABLE)]

    # Added back, the person starts again: its start finds the row after the message was heard
    limit_of = other._concurrency_limit_of

    async def found_the_row(control):
        _on_row(control)
        return await limit_of(control)

    other._concurrency_limit_of = found_the_row
    # A later tick of the monotonic clock than the stamp (it ticks every 15.6 ms on Windows)
    await asyncio.sleep(0.05)
    try:
        after = await _start(other, _pipeline(project_id='after'))
    except TaskError as refused:
        after = refused
    await _settle(other)

    assert not isinstance(after, TaskError), after
    assert other._task_control[after.key] is after
    assert (after.key, UNREACHABLE) not in stopped


async def test_a_duplicate_message_ends_only_what_the_first_ended_and_a_late_one_ends_a_run_begun_before_it(
    catalog, engines, released, bus, monkeypatch
):
    """A second copy heard at once ends nothing new: the person's control already ended, another person's control
    on the row runs on. A copy heard after the person, added back, started again ends that run too, since it began
    before the copy was heard: the accepted cost of a message with no time, and the run starts again.
    """
    other = await _process()
    control = await _start(other, _pipeline())
    theirs = await _start(other, _pipeline(), user='user-b')
    _on_row(control)
    _on_row(theirs)
    stopped = _stops(other, monkeypatch)
    payload = {'user_id': 'user-a', 'row_id': 'row-1'}

    for _ in range(2):
        await asyncio.to_thread(bus.publish, 'credentials.unreachable', payload, sender='p' * 32)
        await _settle(other)

    assert {key for key, _ in stopped} == {control.key}
    assert other._task_control[theirs.key] is theirs

    # Added back, the person starts again; a late copy is heard after that start began
    again = await _start(other, _pipeline(project_id='again'))
    _on_row(again)
    await asyncio.to_thread(bus.publish, 'credentials.unreachable', payload, sender='p' * 32)
    await _settle(other)

    assert (again.key, UNREACHABLE) in stopped
    assert (theirs.key, UNREACHABLE) not in stopped
