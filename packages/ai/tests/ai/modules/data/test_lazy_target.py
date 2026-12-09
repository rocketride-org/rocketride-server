"""
Unit tests for the lazy-target contract in ai.modules.data.

After the shared-subprocess-web-server refactor (see plan), the `data`
module is eager-loaded by `node.py` before any source node has run.
That means `server.app.state.target` may be absent or `None` at module
init time and only become non-None later, when a source node (webhook
or telegram) executes its `_run()`.

This file pins down that contract:

- ``DataServer`` must expose ``_target`` lazily — reading the current
  ``state.target`` at access time, not capturing a snapshot at __init__.
- ``DataConn`` waits for a late-bound target, and fails cleanly when
  it never binds or the task stops.

These tests are characterization tests: they describe the NEW
contract introduced by the shared-webserver PR. Before the production
patch lands they fail; after it lands they pass.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_server_mock(target=None, *, omit_target_attr=False):
    """Build a WebServer-shaped mock with a controllable ``app.state.target``.

    Args:
        target: The value to assign to ``app.state.target``. Ignored when
            ``omit_target_attr`` is True.
        omit_target_attr: When True, ``app.state`` has no ``target``
            attribute at all (simulates the very-early-init case where
            no source has touched state).

    Returns:
        A SimpleNamespace standing in for WebServer with the attributes
        the data module touches at init / listen time.
    """
    state = SimpleNamespace()
    if not omit_target_attr:
        state.target = target

    app = SimpleNamespace(state=state)
    server = SimpleNamespace(
        app=app,
        add_socket=MagicMock(),
    )
    return server


# ---------------------------------------------------------------------------
# DataServer._target — must read state.target lazily, not capture at init
# ---------------------------------------------------------------------------


def test_dataserver_target_is_None_when_state_target_absent():
    """DataServer._target returns None when state has no target attribute."""
    from ai.modules.data.data_server import DataServer

    server = _make_server_mock(omit_target_attr=True)
    ds = DataServer(server=server)

    assert ds._target is None


def test_dataserver_target_picks_up_later_state_writes():
    """DataServer._target reads lazily — picks up state.target set AFTER init.

    This is the key new behavior: node.py constructs the DataServer with
    state.target=None, then a source node (webhook/telegram) writes
    state.target later, and DataServer must see the new value without
    needing an explicit setter call.
    """
    from ai.modules.data.data_server import DataServer

    server = _make_server_mock(target=None)
    ds = DataServer(server=server)
    assert ds._target is None  # baseline

    # Simulate a source node assigning state.target later.
    late_target = MagicMock(name='late-target')
    server.app.state.target = late_target

    # DataServer's view of the target must update.
    assert ds._target is late_target


async def test_dataconn_target_picks_up_state_writes_after_construction():
    """DataConn._target is lazy too — reflects state.target writes AFTER __init__.

    This pins the fix for the Ubuntu CI race: previously DataConn captured
    target as a snapshot at WebSocket-connect time, locking in None whenever
    the connection opened before the source node bound state.target. Now
    DataConn._target delegates through DataServer._target to state.target,
    so a late source-node bind is visible to every subsequent data
    operation on that connection.

    Async because DataConn.__init__ schedules an asyncio task internally
    (the zombie-pipe monitor).
    """
    from ai.modules.data.data_conn import DataConn
    from ai.modules.data.data_server import DataServer

    transport_mock = MagicMock()

    # Construct with state.target=None — the broken race condition.
    server = _make_server_mock(target=None)
    ds = DataServer(server=server)
    conn = DataConn(server=ds, transport=transport_mock)
    try:
        assert conn._target is None  # baseline at construction

        # Source node binds state.target AFTER the WebSocket has already connected.
        late_target = MagicMock(name='source-bound-late')
        server.app.state.target = late_target

        # Without the lazy property this assertion would fail — the snapshot
        # would still report None for the connection's lifetime.
        assert conn._target is late_target
    finally:
        # `DataConn.__init__` schedules `_monitor_task` via asyncio.create_task;
        # `disconnect()` signals shutdown and awaits the task, preventing the
        # pending-task warnings + flaky teardown CodeRabbit flagged.
        await conn.disconnect()


# ---------------------------------------------------------------------------
# DataConn.__init__ — tolerate target=None
# ---------------------------------------------------------------------------


async def test_dataconn_ensure_pipe_sem_fails_when_target_never_bound(monkeypatch):
    """A source that never binds `state.target` ends the wait with a clear error and no semaphore."""
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConn

    # Dial down the bound so the test does not wait the real time.
    monkeypatch.setattr(data_conn_mod, 'CONST_DATA_OPEN_TARGET_WAIT', 0.2)
    monkeypatch.setattr(data_conn_mod, 'isCancelled', lambda: False)

    server_mock = MagicMock()
    server_mock._target = None
    conn = DataConn(server=server_mock, transport=MagicMock())
    try:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match='did not become ready'):
            await conn._ensure_pipe_sem()
        assert time.monotonic() - started >= 0.2
        assert conn._pipe_sem is None
    finally:
        await conn.disconnect()


async def test_dataconn_wait_for_target_fails_fast_when_task_is_cancelled(monkeypatch):
    """A task that stops while the open waits ends the wait at once, well before the bound."""
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConn

    monkeypatch.setattr(data_conn_mod, 'CONST_DATA_OPEN_TARGET_WAIT', 30.0)
    cancelled = {'value': False}
    monkeypatch.setattr(data_conn_mod, 'isCancelled', lambda: cancelled['value'])

    server_mock = MagicMock()
    server_mock._target = None
    conn = DataConn(server=server_mock, transport=MagicMock())
    try:

        async def _cancel_soon():
            await asyncio.sleep(0.1)
            cancelled['value'] = True

        canceller = asyncio.create_task(_cancel_soon())
        started = time.monotonic()
        with pytest.raises(RuntimeError, match='task stopped'):
            await conn._wait_for_target()
        assert time.monotonic() - started < 5
        await canceller
    finally:
        await conn.disconnect()


async def test_dataconn_wait_for_target_fails_fast_when_connection_closes(monkeypatch):
    """A connection that closes while the open waits ends the wait at once."""
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConn

    monkeypatch.setattr(data_conn_mod, 'CONST_DATA_OPEN_TARGET_WAIT', 30.0)
    monkeypatch.setattr(data_conn_mod, 'isCancelled', lambda: False)

    server_mock = MagicMock()
    server_mock._target = None
    conn = DataConn(server=server_mock, transport=MagicMock())
    try:
        asyncio.get_running_loop().call_later(0.1, conn._shutdown_event.set)
        started = time.monotonic()
        with pytest.raises(RuntimeError, match='task stopped'):
            await conn._wait_for_target()
        assert time.monotonic() - started < 5
    finally:
        await conn.disconnect()


async def test_dataconn_concurrent_opens_wait_side_by_side_for_late_target(monkeypatch):
    """Several opens that arrive before the target is bound all succeed once it binds."""
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConn

    monkeypatch.setattr(data_conn_mod, 'isCancelled', lambda: False)

    server_mock = MagicMock()
    server_mock._target = None
    conn = DataConn(server=server_mock, transport=MagicMock())
    try:
        target = MagicMock()
        target.taskConfig = {'threadCount': 3}
        asyncio.get_running_loop().call_later(0.2, lambda: setattr(server_mock, '_target', target))

        sems = await asyncio.wait_for(asyncio.gather(*(conn._ensure_pipe_sem() for _ in range(3))), timeout=5)
        assert sems[0] is sems[1] is sems[2]
        assert conn._thread_count == 3
    finally:
        await conn.disconnect()


async def test_dataconn_ensure_pipe_sem_defaults_when_threadCount_missing():
    """When target exists but lacks a 'threadCount' entry, default to 4."""
    from ai.modules.data.data_conn import DataConn

    target = MagicMock()
    target.taskConfig = {}  # no 'threadCount' key
    server_mock = MagicMock()
    server_mock._target = target
    transport_mock = MagicMock()

    conn = DataConn(server=server_mock, transport=transport_mock)
    try:
        await conn._ensure_pipe_sem()
        assert conn._thread_count == 4
    finally:
        await conn.disconnect()


# ---------------------------------------------------------------------------
# DataConn._tool — the borrowed-pipe path must lazy-init the semaphore too
# ---------------------------------------------------------------------------


def _stub_to_thread(result):
    """Return an ``asyncio.to_thread`` stand-in that skips the worker body.

    ``_tool`` runs its real work in a thread, which needs a whole node
    chain and an endpoint pool. These tests pin the semaphore handling
    around that call, so the body itself is replaced.

    Args:
        result: Value the fake ``to_thread`` resolves to.

    Returns:
        An async callable with ``asyncio.to_thread``'s signature.
    """

    async def _to_thread(func, /, *args, **kwargs):
        return result

    return _to_thread


async def test_tool_standalone_call_initializes_pipe_semaphore(monkeypatch):
    """A standalone tool call (no ``pipe_id``) must lazy-init ``_pipe_sem``.

    Regression: ``_pipe_sem`` moved from eager init in ``__init__`` to lazy
    init via ``_ensure_pipe_sem``, but ``_tool`` still acquired
    ``self._pipe_sem`` directly. A standalone tool call borrows a pipe
    instead of opening one, so ``_open`` — then the only caller of
    ``_ensure_pipe_sem`` — never ran and the field was still ``None``,
    failing with ``'NoneType' object has no attribute 'acquire'``.
    """
    from ai.modules.data.data_conn import DataConn

    target = MagicMock()
    target.taskConfig = {'threadCount': 2}
    server_mock = MagicMock()
    server_mock._target = target

    conn = DataConn(server=server_mock, transport=MagicMock())
    try:
        monkeypatch.setattr(asyncio, 'to_thread', _stub_to_thread(('tool-result', 0)))
        try:
            response = await conn._tool(
                {'seq': 1, 'type': 'request', 'command': 'rrext_process'},
                {'tool': 'my_tool'},
            )
        finally:
            monkeypatch.undo()

        assert conn._pipe_sem is not None
        assert conn._thread_count == 2
        assert isinstance(response, dict)
    finally:
        await conn.disconnect()


async def test_tool_standalone_call_releases_semaphore(monkeypatch):
    """Every standalone tool call must hand its permit back.

    With ``threadCount=1`` a leaked permit makes the second call wait
    forever, so ``wait_for`` turns that deadlock into a failure instead
    of a hanging test.
    """
    from ai.modules.data.data_conn import DataConn

    target = MagicMock()
    target.taskConfig = {'threadCount': 1}
    server_mock = MagicMock()
    server_mock._target = target

    conn = DataConn(server=server_mock, transport=MagicMock())
    try:
        monkeypatch.setattr(asyncio, 'to_thread', _stub_to_thread(('tool-result', 0)))
        try:
            request = {'seq': 1, 'type': 'request', 'command': 'rrext_process'}
            await asyncio.wait_for(conn._tool(request, {'tool': 'my_tool'}), timeout=5)
            await asyncio.wait_for(conn._tool(request, {'tool': 'my_tool'}), timeout=5)
        finally:
            monkeypatch.undo()
    finally:
        await conn.disconnect()
