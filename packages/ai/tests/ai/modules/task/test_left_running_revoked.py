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

"""A disabled or deleted connection reaches an engine a stop gave up on and left running.

Such an engine takes no release (it is not running), its controls may be gone, and it may have lost its key to a
newer engine; it still holds what its nodes were handed. On a revocation of a row it was handed, its stop is
signalled again, and the reply counts it once as held and ended. The rows an engine was handed are set on it
directly here (``handed_rows``), as the credential fetch records them (test_node_credentials).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from ai.modules.task import task_engine
from ai.modules.task.task_credentials import CredentialDecl
from ai.modules.task.types import EngineState

from . import test_task_engine_sharing as sharing
from .test_task_engine_sharing import _listener, _pipeline, _server, _start, _stop_left_running

# The engine fixtures, shared with the engine-sharing tests: a catalog, and a runtime that refuses every stop signal
catalog = sharing.catalog
unkillable = sharing.unkillable


def _revoke(ts, row_id: str = 'row-1', *, revoked: bool = True) -> dict:
    """A write of ``row_id`` in this process: the reply ``connection_changed`` gives the command."""
    return ts.connection_changed(row_id, revoked=revoked, may_see=lambda control: True)


async def _settle(ts) -> None:
    """Let every background stop the write started run to its end (each gives up again: the runtime refuses it)."""
    for _ in range(3):
        await asyncio.sleep(0)
        pending = list(ts._release_tasks)
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=5)


@pytest.mark.asyncio
async def test_a_revocation_signals_again_the_stop_of_an_engine_left_running_under_its_key(catalog, unkillable):
    """Failing first: the engine was not running, so the revocation skipped it and it kept the revoked secret."""
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)
    engine.handed_rows = {'row-1'}

    reply = _revoke(ts)
    await _settle(ts)

    assert (reply['stillHeld'], reply['ended']) == (1, 1)
    assert engine._launch.terminate.call_count == 2
    # It keeps its key while it runs, as any stop it gives up on leaves it
    assert ts._engines.get(engine.engine_key) is engine


@pytest.mark.asyncio
async def test_a_revocation_reaches_an_engine_left_running_beside_a_newer_engine_of_its_key(catalog, unkillable):
    """Failing first: a newer engine took the key, so the left-running one was in no pool and nothing reached it."""
    ts = _server()
    first = await _start(ts, _pipeline(), user='user-a')
    engine = await _stop_left_running(ts, first)
    again = await _start(ts, _pipeline(), user='user-a')
    newer = again.task
    assert newer is not engine and ts._engines[engine.engine_key] is newer
    engine.handed_rows = {'row-1'}

    reply = _revoke(ts)
    await _settle(ts)

    assert (reply['stillHeld'], reply['ended']) == (1, 1)
    assert engine._launch.terminate.call_count == 2
    # The newer engine was handed nothing of the row: it serves on, and keeps the key
    assert newer._launch.terminate.call_count == 0
    assert ts._engines[engine.engine_key] is newer


@pytest.mark.asyncio
async def test_an_engine_left_running_that_was_not_handed_the_row_is_left_alone(catalog, unkillable):
    """Only the engines handed the revoked row are signalled: another row's engine is not, and nothing is counted."""
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)
    engine.handed_rows = {'row-2'}

    reply = _revoke(ts)
    await _settle(ts)

    assert (reply['stillHeld'], reply['ended']) == (0, 0)
    assert engine._launch.terminate.call_count == 1


@pytest.mark.asyncio
async def test_an_edit_signals_no_engine_left_running(catalog, unkillable):
    """An edit is not a revocation: the engine was asked to stop already, and an edit stops nothing more."""
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = await _stop_left_running(ts, first)
    engine.handed_rows = {'row-1'}

    reply = _revoke(ts, revoked=False)
    await _settle(ts)

    assert (reply['stillHeld'], reply['ended']) == (0, 0)
    assert engine._launch.terminate.call_count == 1


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_revocation_reaches_an_engine_whose_stop_is_still_waiting(catalog, unkillable, monkeypatch):
    """Failing first: mid-stop the engine was out of the pool and not yet left running, so a revocation passed it by.

    A listener is stopped and its connection disabled while the stop still waits on the runtime: had that stop given
    up later, the engine would have run on with the revoked secret.
    """
    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = first.task
    engine.handed_rows = {'row-1'}
    monkeypatch.setattr(task_engine, 'CONST_STOP_WAIT_TIMEOUT', 60)
    stop = asyncio.ensure_future(ts.stop_task(first.key))
    for _ in range(200):
        if engine._launch.kill.call_count:
            break
        await asyncio.sleep(0.01)
    assert engine.state is EngineState.STOPPING and not engine.left_running

    reply = _revoke(ts)

    assert (reply['stillHeld'], reply['ended']) == (1, 1)
    engine._launch.returncode = 137  # the signals are taken at last
    await asyncio.wait_for(engine._terminated(), timeout=5)
    await asyncio.wait_for(stop, timeout=5)
    await _settle(ts)


@pytest.mark.asyncio
async def test_a_row_a_real_fetch_handed_the_engine_reaches_it_once_its_stop_gave_up(catalog, unkillable, monkeypatch):
    """The whole road, no record set by hand: the engine's own __init__, the real fetch handler, a stop given up."""
    from ai.modules.task import credential_scrub, node_credentials

    ts = _server()
    first = await _start(ts, _listener(), user='user-a')
    engine = first.task
    first.credentials = {
        'local_1': SimpleNamespace(account=SimpleNamespace(row_id='row-1', provider='postgres'), scopes=None)
    }
    monkeypatch.setattr(node_credentials, '_control_of', lambda task, arguments: (first, None))
    monkeypatch.setattr(
        node_credentials, '_declaration', lambda control, node_id, type_name: (CredentialDecl(type_name), {})
    )
    monkeypatch.setattr(
        node_credentials,
        '_read_row',
        lambda row_id, type_name, hosted=False: (
            {'password': 'placeholder-password-9'},
            frozenset({'password'}),
            {'scopes': {}, 'name': 'Prod', 'level': 'user'},
        ),
    )
    try:
        await node_credentials._answer(engine, {'node': 'local_1', 'type': 'postgres', 'correlationId': 'c1'})
    finally:
        credential_scrub.release_control(first.key)
    await _stop_left_running(ts, first)

    reply = _revoke(ts)
    await _settle(ts)

    assert (reply['stillHeld'], reply['ended']) == (1, 1)
    assert engine._launch.terminate.call_count == 2
