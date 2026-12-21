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
from ai.modules.task.types import EngineState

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
