# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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

"""Every way a pipe ends closes its database connection and rolls its open transaction back.

The data connection (``DataConn``) is driven through its real frames: open, tool calls that name the pipe, close,
cancel, the 60-second idle reap, the client's disconnect, a failed open, and a standalone tool call that borrows a
pipe of its own. The engine underneath is a stand-in that keeps the engine's contract and nothing more:

- a tool call reaches the node's instance of the pipe's CURRENT binding, built on the binding's first touch
  (``pyInstance``), so the calls that name one pipe all reach one instance;
- the head of the chain holds the object ``open`` opened until ``close`` (``currentObject``);
- ``putPipe`` closes an object still open and then ends the binding: ``endInstance`` on every instance it built.

That last point is the engine's own behaviour (``IServiceEndpoint::putPipe`` in endpoint.pipes.cpp runs
``releaseBinding`` on every instance of the chain, and ``IPythonInstanceBase::endBinding`` calls ``endInstance``);
tests/rocketlib/test_bindings.py proves it against the real engine. What this file proves is that every exit of the
data connection reaches ``putPipe``, and that the database node's ``endInstance`` then leaves nothing behind. It also
proves that the two exits no client closes (the idle reap and the disconnect) fail the object and cancel the request
before ``putPipe`` closes it, so no close hook commits a partial object and the engine skips the flush pass (no node
produces output nobody will receive); the stand-in's cancel answers as the engine's does, accepted until the close
pass begins, and its close runs the flush pass only for a request that was not cancelled.
"""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from rocketlib import Ec

from ai.modules.data import data_conn as data_conn_module
from ai.modules.data.data_conn import DataConn, RequestCancelled

from ._pipe_harness import Instance, committed, make_global


# ---------------------------------------------------------------------------
# The engine stand-in
# ---------------------------------------------------------------------------


class _NodeFilter:
    """The database node's filter on one pipe slot: builds the node's instance on the binding's first touch."""

    def __init__(self, head, glb):
        """No binding touched the node yet.

        Args:
            head: The head of the chain this filter is on.
            glb: The node's shared IGlobal.
        """
        self.head = head
        self.glb = glb
        self.pipeType = SimpleNamespace(id='db_1')
        self.next = None
        self.built = None

    @property
    def pipe(self):
        """The head of the chain, as the engine's ``instance.pipe`` returns it."""
        return self.head

    @property
    def pyInstance(self):
        """The node's instance for the current binding, constructed on its first touch."""
        # One instance per binding: every tool call that names the pipe gets this one
        if self.built is None:
            inst = Instance.__new__(Instance)
            inst.IGlobal = self.glb
            inst.instance = self
            self.built = inst
        return self.built


class _PipeHead:
    """The head of one pipe's chain: the object open on it, the caller, and the request's cancel state."""

    def __init__(self, pipe_id, glb):
        """A fresh binding with nothing open.

        Args:
            pipe_id: The slot.
            glb: The database node's IGlobal.
        """
        self.pipeId = pipe_id
        self.traceId = pipe_id
        self.caller = None
        self.currentObject = None
        self.cancelled = False
        self.close_begun = False
        self.closed_failed = []  # whether each object had failed when its close hooks ran
        self.flushed = []  # whether each close ran the flush pass (the engine skips it for a cancelled request)
        self.pipeType = SimpleNamespace(id='source_1')
        self.pyInstance = None  # the source is not a Python node; the tool dispatch skips it
        self.next = _NodeFilter(self, glb)

    def open(self, entry):
        """Open an object on the pipe, as pipe::IFilterInstance::open does."""
        self.currentObject = entry

    def close(self):
        """Close the open object: the flush pass unless the request was cancelled, then the close pass, whose hooks see whether the object failed."""
        # The flush pass runs for a request that was not cancelled, and only then
        self.flushed.append(not self.cancelled)

        # From here a cancel is too late, as the engine's close pass start makes it
        self.close_begun = True

        # What a close hook that commits unless the object failed would see
        if self.currentObject is not None:
            self.closed_failed.append(self.currentObject.objectFailed)
        self.currentObject = None

    def cancel(self):
        """Cancel the request, as cb_cancel does: accepted until the close pass begins, refused after."""
        # An accepted cancel stands; once the close pass began it is too late
        if self.cancelled:
            return True
        if self.close_begun:
            return False
        self.cancelled = True
        return True


class _Object:
    """The object a pipe opens: it fails when a completion code is set, as the engine's Entry does."""

    def __init__(self):
        """A whole object, not failed, with an empty response."""
        self.hasSize = False
        self.size = 0
        self.objectId = 'obj-1'
        self.objectFailed = False
        self.codes = []
        self.response = SimpleNamespace(toDict=dict)

    def completionCode(self, code, message=''):
        """Fail the object with a code, recording it.

        Args:
            code: The engine error code.
            message: The object's error message.
        """
        self.codes.append((code, message))
        self.objectFailed = True


class _Engine:
    """getPipe and putPipe with the engine's binding contract; records every put."""

    def __init__(self, glb, *, fail_open=False):
        """No pipe handed out yet; built on the test's event loop, which ``returned`` is set on.

        Args:
            glb: The database node's IGlobal.
            fail_open: Make every pipe's open raise, as a node refusing the object would.
        """
        # The node's global and whether every open is refused
        self.glb = glb
        self.fail_open = fail_open

        # The bindings handed out and the order they came back in
        self.handed = 0
        self.heads = []
        self.put = []

        # Set on the test's loop when a binding comes back: putPipe runs on a worker thread,
        # so a test waits on this event for a put instead of polling the list
        self._loop = asyncio.get_running_loop()
        self.returned = asyncio.Event()

    def getPipe(self, trace_level=None, caller=None, fetchToken=None):
        """Hand out a new binding.

        Args:
            trace_level: The binding's trace level; not used.
            caller: The caller context the opener names, which the engine
                stamps on the pipe as it hands it out; not used here.
            fetchToken: The binding's fetch token, which the engine keeps in
                C++ and nothing in Python reads back; not used here.

        Returns:
            The pipe head.
        """
        # A new head on the next slot, kept so a test can look at it after it goes back
        self.handed += 1
        head = _PipeHead(self.handed, self.glb)
        self.heads.append(head)
        if self.fail_open:
            head.open = MagicMock(side_effect=RuntimeError('the object was refused'))
        return head

    def putPipe(self, head):
        """Give a binding back: close an object still open, end every instance it built, and tell the test's loop.

        Args:
            head: The pipe head.
        """
        # Step 1: an object the caller left open is closed first, as the engine does
        if head.currentObject is not None:
            head.close()
        # Step 2: the binding ends on every instance it built: endInstance
        node = head.next
        if node.built is not None:
            node.built.endInstance()
            node.built = None

        # Step 3: record the put, then tell the test's loop; this runs on a worker thread,
        # where an asyncio.Event may only be set through the loop
        self.put.append(head.pipeId)
        self._loop.call_soon_threadsafe(self.returned.set)


def _connection(engine, monkeypatch):
    """Return a DataConn bound to the engine stand-in, its I/O and bookkeeping hooks quieted.

    Args:
        engine: The engine stand-in.
        monkeypatch: pytest's monkeypatch, for the module-level hooks.

    Returns:
        The DataConn.
    """
    # Monitoring, the object factory and the metrics flush belong to the real engine
    monkeypatch.setattr(data_conn_module, 'monitorCompleted', lambda size: None)
    monkeypatch.setattr(data_conn_module, 'monitorFailed', lambda size: None)
    monkeypatch.setattr(data_conn_module, 'getObject', lambda obj: _Object())

    # The connection's own state, as __init__ leaves it, without the socket and the monitor task
    conn = DataConn.__new__(DataConn)
    conn._server = SimpleNamespace(_target=engine)
    conn.debug_message = lambda message: None
    conn._pipe_map = {}
    conn._open_by_correlation = {}
    conn._closing = {}
    conn._reclaimed = {}
    conn._pipe_timeout = data_conn_module.CONST_DATA_PIPE_TIMEOUT
    conn._shutdown_event = asyncio.Event()
    conn._monitor_task = None
    conn._thread_count = 4
    conn._pipe_sem = asyncio.Semaphore(4)
    conn._ensure_pipe_sem = AsyncMock(return_value=conn._pipe_sem)

    # Lane routing, tracing, billing and the DAP envelope are not what these tests are about
    conn._determine_lane = lambda mime_type, pipe: 'questions'
    conn._warn_on_unconsumed_lane = lambda *args: None
    conn._emit_tool_trace = lambda *args, **kwargs: None
    conn._record_hold = lambda *args, **kwargs: None
    conn.build_response = lambda request, body=None: body
    return conn


async def _open(conn):
    """Open a pipe the way a client does.

    Args:
        conn: The DataConn.

    Returns:
        The pipe id.
    """
    body = await conn._open({}, {'object': {'name': 'q'}, 'mimeType': 'text/plain', '_caller': {}})
    return body['pipeId']


async def _tool(conn, tool, pipe_id=None, **tool_input):
    """Send one tool call to the database node, on the pipe when one is named.

    Args:
        conn: The DataConn.
        tool: The tool name.
        pipe_id: The open pipe the call names, or None for a standalone call.
        **tool_input: The tool's input.

    Returns:
        The tool's result.
    """
    args = {'tool': tool, 'nodeId': 'db_1', 'input': tool_input, '_caller': {}}
    if pipe_id is not None:
        args['pipeId'] = pipe_id
    body = await conn._tool({}, args)
    return body['result']


async def _begin_with_a_row(conn, pipe_id):
    """begin, then an INSERT, as two tool calls on the pipe.

    Args:
        conn: The DataConn.
        pipe_id: The open pipe.
    """
    assert await _tool(conn, 'begin', pipe_id) == {'ok': True, 'nodeId': 'db_1'}
    await _tool(conn, 'execute', pipe_id, sql="INSERT INTO t (v) VALUES ('uncommitted')")


@pytest.fixture
def glb(tmp_path):
    """The database node's shared IGlobal over a SQLite file with table t.

    Returns:
        The global, counting its connections.
    """
    return make_global(tmp_path)


# ---------------------------------------------------------------------------
# The exits
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_committed_transaction_spans_tool_calls_and_survives_the_close(glb, monkeypatch):
    """Open pipe; begin; insert; commit; close: separate frames, one instance, one connection, one transaction."""
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)

    # The statements are tool calls naming the pipe; the transaction carries from one to the next
    await _begin_with_a_row(conn, pipe_id)
    assert committed(glb) == []
    assert await _tool(conn, 'commit', pipe_id) == {'ok': True}
    await conn._close({}, {'pipeId': pipe_id})

    assert committed(glb) == ['uncommitted']
    assert engine.put == [pipe_id]
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_the_close_rolls_an_uncommitted_transaction_back(glb, monkeypatch):
    """The client closes the pipe without a commit: putPipe ends the instance and the transaction is gone."""
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    await _begin_with_a_row(conn, pipe_id)

    await conn._close({}, {'pipeId': pipe_id})

    assert committed(glb) == []
    assert engine.put == [pipe_id]
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_a_cancel_then_the_close_rolls_back(glb, monkeypatch):
    """Cancel flags the request: the next tool call is refused, and the close that follows rolls the work back.

    The close of a cancelled request answers with the request's own code instead of a result, and still puts the
    pipe back: the binding ends, and with it the node's connection and transaction.
    """
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    await _begin_with_a_row(conn, pipe_id)

    # The cancel stops the next call on the pipe before it reaches the node
    await conn._cancel({}, {'pipeId': pipe_id})
    with pytest.raises(RequestCancelled):
        await _tool(conn, 'commit', pipe_id)

    # The close raises the cancel, and the pipe is put back all the same
    with pytest.raises(RequestCancelled):
        await conn._close({}, {'pipeId': pipe_id})

    assert engine.put == [pipe_id]
    assert committed(glb) == []
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_a_failed_call_then_the_close_rolls_back(glb, monkeypatch):
    """A statement that fails leaves the transaction open; the pipe's end after the failure rolls it all back."""
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    await _begin_with_a_row(conn, pipe_id)

    # The failing call reports the database's words; the pipe is still usable, and then it ends
    with pytest.raises(RuntimeError, match='SQL execution failed'):
        await _tool(conn, 'execute', pipe_id, sql='INSERT INTO missing (v) VALUES (1)')
    await conn._close({}, {'pipeId': pipe_id})

    assert committed(glb) == []
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_the_idle_reap_of_a_vanished_client_rolls_back(glb, monkeypatch):
    """A client that vanishes leaves its pipe idle; the reap returns it, and the transaction and connection go."""
    # A pipe with an uncommitted row on it
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    await _begin_with_a_row(conn, pipe_id)

    # The client goes quiet past the idle timeout and the reaper takes the pipe
    await _reap_idle(conn, engine, monkeypatch)

    # Put back and forgotten, its row rolled back and its connection closed
    assert engine.put == [pipe_id]
    assert pipe_id not in conn._pipe_map
    assert committed(glb) == []
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_the_disconnect_of_the_client_rolls_back(glb, monkeypatch):
    """The data connection closing returns every pipe it still holds."""
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    await _begin_with_a_row(conn, pipe_id)

    await conn.disconnect()

    assert engine.put == [pipe_id]
    assert committed(glb) == []
    assert glb.connections.open == 0


async def _reap_idle(conn, engine, monkeypatch):
    """Run the idle reaper until it has put a pipe back, then stop it.

    Every open binding's last activity is moved back past the idle timeout, so the monitor's first pass finds it
    idle; a binding a test marks ``in_use`` is passed by, as the monitor passes a busy one. The wait is for the
    put itself. Neither the clock nor a count of sleeps decides it: on Windows ``time.time()`` moves in 15.6 ms
    steps, and asyncio runs any timer due within its clock's resolution (15.6 ms there) at once, so a poll of short
    sleeps against a monitor of short waits can finish in a few milliseconds of real time without the clock moving.

    Args:
        conn: The DataConn.
        engine: The engine stand-in.
        monkeypatch: pytest's monkeypatch, for the monitor's period.
    """
    # Step 1: each open binding last did something longer ago than the idle timeout, so it is idle now,
    # whether or not the wall clock has moved since it was opened
    for binding in conn._pipe_map.values():
        binding.last_activity_time -= conn._pipe_timeout + 1

    # Step 2: the monitor checks every few milliseconds instead of every 30 seconds
    monkeypatch.setattr(data_conn_module, 'CONST_DATA_SHUTDOWN_TIMEOUT', 0.01)
    monitor = asyncio.create_task(conn._monitor_pipes())

    # Step 3: wait for the reap's put, then stop the monitor (also when the put never comes, so no task outlives
    # the test)
    try:
        await asyncio.wait_for(engine.returned.wait(), timeout=5)
    finally:
        conn._shutdown_event.set()
        await asyncio.wait_for(monitor, timeout=5)


@pytest.mark.asyncio
async def test_the_client_close_closes_its_object_whole(glb, monkeypatch):
    """The other side of the two exits below: a client's own close hands its object to the close hooks unfailed."""
    # A pipe opened and closed by its client
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    head = engine.heads[0]
    entry = head.currentObject

    await conn._close({}, {'pipeId': pipe_id})

    # The close hooks saw a whole object, nothing failed it, and the nodes flushed it
    assert head.closed_failed == [False]
    assert entry.codes == []
    assert head.flushed == [True] and not head.cancelled


@pytest.mark.asyncio
async def test_the_idle_reap_fails_the_object_before_its_close_hooks_run(glb, monkeypatch):
    """A pipe whose client went quiet holds a partial object: failed before putPipe closes it, so no close hook commits it."""
    # A pipe opened, its object left open by a client that went quiet
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    head = engine.heads[0]
    entry = head.currentObject

    await _reap_idle(conn, engine, monkeypatch)

    # Put back once, its object already failed when the close hooks ran, and
    # failed for the reason it was reclaimed
    assert engine.put == [pipe_id]
    assert head.closed_failed == [True]
    assert [code for code, _ in entry.codes] == [Ec.Failed]
    assert 'idle' in entry.codes[0][1]

    # Cancelled before it went back, so the engine skipped the flush pass: no
    # node produced output nobody would receive, and every close hook still ran
    assert head.cancelled and head.flushed == [False]


@pytest.mark.asyncio
async def test_the_disconnect_fails_the_object_before_its_close_hooks_run(glb, monkeypatch):
    """A pipe still open when the connection goes holds a partial object: failed before putPipe closes it."""
    # A pipe opened, its object still open when the connection goes
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    pipe_id = await _open(conn)
    head = engine.heads[0]
    entry = head.currentObject

    await conn.disconnect()

    # Put back once, its object already failed when the close hooks ran, and
    # failed for the reason it was dropped
    assert engine.put == [pipe_id]
    assert head.closed_failed == [True]
    assert [code for code, _ in entry.codes] == [Ec.Failed]
    assert 'connection closed' in entry.codes[0][1]

    # Cancelled before it went back: the flush pass skipped, the close pass run
    assert head.cancelled and head.flushed == [False]


@pytest.mark.asyncio
async def test_an_exit_whose_close_pass_had_begun_still_puts_the_pipe_back(glb, monkeypatch):
    """The engine refuses a cancel once the close pass began; the reap and the disconnect put the pipe back all the same."""
    # Two pipes left open, each with its close pass already begun (a cancel now is too late)
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    reaped, dropped = await _open(conn), await _open(conn)
    for head in engine.heads:
        head.close_begun = True

    # The idle reap takes the first, the disconnect the second
    conn._pipe_map[dropped].in_use = True
    await _reap_idle(conn, engine, monkeypatch)
    conn._pipe_map[dropped].in_use = False
    await conn.disconnect()

    # Neither cancel was accepted, both went back failed and counted failed
    assert engine.put == [reaped, dropped]
    assert [head.cancelled for head in engine.heads] == [False, False]
    assert [head.closed_failed for head in engine.heads] == [[True], [True]]


@pytest.mark.asyncio
async def test_a_failed_object_keeps_its_first_error_through_the_reap(glb, monkeypatch):
    """An object the pipeline already failed keeps that error: the reap fails nothing a second time."""
    # A pipe whose object a node already failed, then left idle
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    await _open(conn)
    head = engine.heads[0]
    entry = head.currentObject
    entry.completionCode(Ec.InvalidParam, 'a node refused the object')

    await _reap_idle(conn, engine, monkeypatch)

    # Only the first error is on the object
    assert head.closed_failed == [True]
    assert [code for code, _ in entry.codes] == [Ec.InvalidParam]


@pytest.mark.asyncio
async def test_a_failed_open_returns_the_pipe_before_the_node_is_built(glb, monkeypatch):
    """An open that fails puts its pipe back; the node was never touched, so it never connected."""
    engine = _Engine(glb, fail_open=True)
    conn = _connection(engine, monkeypatch)

    with pytest.raises(RuntimeError, match='the object was refused'):
        await _open(conn)

    assert engine.put == [1]
    assert glb.connections.opened == 0


@pytest.mark.asyncio
async def test_a_standalone_tool_call_is_one_committed_unit_on_a_binding_of_its_own(glb, monkeypatch):
    """No pipe: the call borrows one, runs as a committed unit, and its put closes the connection; begin is refused."""
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)

    # The statement commits; its borrowed pipe is put back at once
    await _tool(conn, 'execute', sql="INSERT INTO t (v) VALUES ('standalone')")
    assert committed(glb) == ['standalone']
    assert engine.put == [1]

    # begin on a binding that ends with the call is refused, and that binding is put back too
    with pytest.raises(ValueError, match='begin needs an open pipe'):
        await _tool(conn, 'begin')
    assert engine.put == [1, 2]
    assert glb.connections.open == 0


@pytest.mark.asyncio
async def test_two_pipes_on_one_connection_end_independently(glb, monkeypatch):
    """Two pipes on one IGlobal and one data connection: one is reaped idle and rolls back, the other commits and closes."""
    # Two pipes of one connection; the node keeps a connection per pipe, so who calls takes no part here
    engine = _Engine(glb)
    conn = _connection(engine, monkeypatch)
    first, second = await _open(conn), await _open(conn)

    # The first pipe writes and goes quiet; the second waits for it to be reaped, then writes and commits
    await _begin_with_a_row(conn, first)
    conn._pipe_map[second].in_use = True  # the second caller is busy, so the reap passes it by
    await _reap_idle(conn, engine, monkeypatch)
    conn._pipe_map[second].in_use = False

    # The second caller's own transaction, untouched by the first's end
    assert await _tool(conn, 'begin', second) == {'ok': True, 'nodeId': 'db_1'}
    await _tool(conn, 'execute', second, sql="INSERT INTO t (v) VALUES ('second')")
    await _tool(conn, 'commit', second)
    await conn._close({}, {'pipeId': second})

    # The reaped pipe went back first; only the second caller's row was committed
    assert engine.put == [first, second]
    assert committed(glb) == ['second']
    assert glb.connections.open == 0


# =============================================================================
# ONE-FRAME REQUESTS: THE SAME EXITS, WITH NO STEP STOOD IN FOR
# =============================================================================


def _one_frame_connection(engine, monkeypatch, write=None):
    """Return a DataConn for one-frame requests on the text lane, its pipe heads taking text.

    Args:
        engine: The engine stand-in.
        monkeypatch: pytest's monkeypatch.
        write: What a head's writeText does with the text; the default records it on the head.

    Returns:
        The DataConn.
    """

    def record(head, text):
        head.written = getattr(head, 'written', []) + [text]

    monkeypatch.setattr(_PipeHead, 'writeText', write or record, raising=False)
    conn = _connection(engine, monkeypatch)
    conn._processing = set()
    conn._one_frame = {}
    conn._one_frame_lock = threading.Lock()
    conn._determine_lane = lambda mime_type, pipe: 'text'
    return conn


async def _process(conn, correlation_id=None):
    """Send one whole request in one frame, the way the server forwards it.

    Args:
        conn: The DataConn.
        correlation_id: The request's id, or None.

    Returns:
        The close body.
    """
    arguments = {'object': {'name': 'q'}, 'mimeType': 'text/plain', 'data': b'hello', '_caller': {}}
    if correlation_id is not None:
        arguments['correlationId'] = correlation_id
    return await conn._process({}, arguments)


@pytest.mark.asyncio
async def test_a_one_frame_request_closes_its_object_whole_and_puts_its_pipe_back(glb, monkeypatch):
    """Open, write and close on a real chain: the close hooks see a whole object, and the pipe is back when it answers."""
    engine = _Engine(glb)
    conn = _one_frame_connection(engine, monkeypatch)

    body = await _process(conn)

    head = engine.heads[0]
    assert head.written == ['hello']
    assert head.closed_failed == [False] and head.flushed == [True]
    assert engine.put == [1]
    assert (body['objectId'], body['traceId']) == ('obj-1', 1)
    # No later frame can name the pipe, and its slot is free
    assert conn._pipe_map == {} and conn._open_by_correlation == {} and conn._pipe_sem._value == 4


@pytest.mark.asyncio
async def test_a_one_frame_request_whose_write_fails_fails_the_object_before_its_close_hooks_run(glb, monkeypatch):
    """A node that refuses the data: nothing commits the half-written object, and the pipe still goes back."""

    def refuse(head, text):
        raise RuntimeError('the node refused the text')

    engine = _Engine(glb)
    conn = _one_frame_connection(engine, monkeypatch, write=refuse)

    with pytest.raises(RuntimeError, match='the node refused the text'):
        await _process(conn)

    head = engine.heads[0]
    assert head.closed_failed == [True]
    assert engine.put == [1]
    assert conn._pipe_sem._value == 4 and conn._processing == set()


@pytest.mark.asyncio
async def test_a_one_frame_request_whose_open_fails_returns_the_pipe(glb, monkeypatch):
    engine = _Engine(glb, fail_open=True)
    conn = _one_frame_connection(engine, monkeypatch)

    with pytest.raises(RuntimeError, match='the object was refused'):
        await _process(conn)

    assert engine.put == [1]
    assert conn._pipe_sem._value == 4 and conn._processing == set()


@pytest.mark.asyncio
async def test_a_one_frame_request_keeps_its_slot_and_its_id_until_its_worker_job_has_put_the_pipe_back(
    glb, monkeypatch
):
    """
    The request ends when its one worker job returns, never before.

    While the node still works, the slot is taken, the pipe is out, and a second frame for the same request,
    one that arrives while the first runs and one that would queue for a slot, is refused and never run.
    """
    import threading

    working = threading.Event()
    release = threading.Event()

    def work(head, text):
        working.set()
        release.wait(10)
        head.written = [text]

    engine = _Engine(glb)
    conn = _one_frame_connection(engine, monkeypatch, write=work)
    request_id = 'f' * 32
    try:
        first = asyncio.ensure_future(_process(conn, request_id))
        await asyncio.to_thread(working.wait, 10)

        assert conn._pipe_sem._value == 3 and engine.put == [] and conn._processing == {request_id}
        with pytest.raises(ValueError, match='already running'):
            await _process(conn, request_id)

        release.set()
        await first
    finally:
        release.set()

    assert engine.handed == 1 and engine.put == [1]
    assert conn._pipe_sem._value == 4 and conn._processing == set()


@pytest.mark.asyncio
async def test_a_second_frame_that_arrives_while_the_first_waits_for_a_slot_is_refused(glb, monkeypatch):
    """The id is taken before the wait for a slot, so two frames of one request never both queue and both run."""
    engine = _Engine(glb)
    conn = _one_frame_connection(engine, monkeypatch)
    request_id = 'a' * 32

    # Every slot is taken: the first frame waits
    for _ in range(4):
        await conn._pipe_sem.acquire()
    first = asyncio.ensure_future(_process(conn, request_id))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not first.done() and engine.handed == 0

    with pytest.raises(ValueError, match='already running'):
        await _process(conn, request_id)

    # A slot frees: the one request runs, once
    conn._pipe_sem.release()
    await first
    assert engine.handed == 1 and engine.put == [1] and conn._processing == set()
