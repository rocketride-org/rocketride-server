"""
Unit tests for ai.modules.task_http.task_data.

``task_Data`` is the FastAPI handler that uploads bytes / files /
multipart form data through a ``RocketRideClient`` pipe. The most
interesting logic lives in the ``RequestProcessing`` helper:

- ``_getMimeType`` / ``_getMimeRequestType`` — header normalisation
- ``_processSingleResult`` — exception vs dict result handling
- ``_send_bytes`` — happy path + exception capture (pipe context manager
  failures show up as ``Exception`` results, not raised exceptions)
- ``_processSingle`` — wraps ``_send_stream`` and merges its result
- ``process`` — picks multipart vs single based on Content-Type
- ``task_Data`` — top-level handler error path (client connect failure)
- a caller who disconnects — mid-body, or while the pipeline works on
  what it sent — has its request aborted (its pipes cancelled)

The pipe is faked with a small async context-manager stand-in so the
test never touches a real ``RocketRideClient``.
"""

from __future__ import annotations

import asyncio
import io
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from starlette.datastructures import Headers, QueryParams, UploadFile
from starlette.requests import ClientDisconnect

from rocketride.core.exceptions import CommandException

from ai.modules.task_http.task_data import (
    DataResult,
    RequestProcessing,
    task_Data,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FakePipe:
    """A fake DAP pipe that records writes and returns a canned close-result."""

    def __init__(self, result=None, *, raise_on=None):
        """Capture write calls and store the close-result and optional failure."""
        self.pipe_id = 'pipe-1'
        self.writes = []
        # Every frame the request sent, in order: write, cancel, close
        self.calls = []
        self._result = result if result is not None else {'data': b'ok'}
        self._raise_on = raise_on

    async def write(self, chunk):
        """Record the chunk and optionally raise to exercise the error path."""
        if self._raise_on == 'write':
            raise RuntimeError('write failed')
        self.writes.append(chunk)
        self.calls.append('write')

    async def _write_part(self, chunk, last):
        """Record one piece of a streamed write as a write; the empty one that only ends it is not data."""
        if chunk:
            await self.write(chunk)

    async def close(self):
        """Return the canned result (or raise if configured to)."""
        self.calls.append('close')
        if self._raise_on == 'close':
            raise RuntimeError('close failed')
        return self._result

    async def cancel(self):
        """Record the cancel an abandoned request sends."""
        self.calls.append('cancel')


class _SlowPipe(_FakePipe):
    """A pipe whose engine takes its time over each write: a write ends when the request is cancelled, or after 5 seconds."""

    def __init__(self):
        """Start with nothing written and the request not cancelled."""
        # `writing` tells the test a write is in flight; `_cancelled` ends it
        super().__init__()
        self.writing = asyncio.Event()
        self._cancelled = asyncio.Event()

    async def write(self, chunk):
        """Record the chunk, then wait for the cancel, at most 5 seconds."""
        await super().write(chunk)
        self.writing.set()
        try:
            await asyncio.wait_for(self._cancelled.wait(), 5)
        except asyncio.TimeoutError:
            pass

    async def cancel(self):
        """Record the cancel and end the write in flight."""
        await super().cancel()
        self._cancelled.set()


class _FakePipeCM:
    """An async context-manager wrapper around a ``_FakePipe`` instance."""

    def __init__(self, pipe):
        """Store the pipe that ``__aenter__`` should yield."""
        self._pipe = pipe

    async def __aenter__(self):
        """Yield the underlying pipe."""
        return self._pipe

    async def __aexit__(self, exc_type, exc, tb):
        """No-op; the pipe is fully owned by the test."""
        return None


class _SdkPipeCM(_FakePipeCM):
    """A pipe context manager that closes the pipe on the way out, as the SDK's ``DataPipe`` does."""

    async def __aexit__(self, exc_type, exc, tb):
        """Close the pipe unless the block already did (the SDK's close runs once)."""
        if 'close' not in self._pipe.calls:
            await self._pipe.close()
        return None


class _WorkingPipe(_FakePipe):
    """A pipe whose close runs the pipeline until the request is cancelled, as a text body's close does."""

    def __init__(self):
        """Start with the pipeline idle and the request not cancelled."""
        # `working` tells the test the close is running; `_cancelled` ends it
        super().__init__()
        self.working = asyncio.Event()
        self._cancelled = asyncio.Event()

    async def close(self):
        """Run until cancelled, then fail the way the engine answers a cancelled request."""
        # Record the close and say the pipeline is working on the body
        self.calls.append('close')
        self.working.set()

        # Only a cancel ends the work, and it ends as the request's own failure
        await self._cancelled.wait()
        raise RuntimeError('TASK_CANCELLED: the request was cancelled')

    async def cancel(self):
        """Record the cancel and stop the work in flight."""
        self.calls.append('cancel')
        self._cancelled.set()


class _Request:
    """An HTTP request as the door reads it: its body (a stream or a form), then the connection's next message."""

    def __init__(
        self, chunks=(), *, fields=(), content_type='text/plain', disconnect_mid_body=False, leaves=None, length=None
    ):
        """
        Describe the caller.

        Args:
            chunks: The body as it arrives, chunk by chunk.
            fields: The form's ``(name, value)`` items, for a multipart request.
            content_type: The request's Content-Type.
            disconnect_mid_body: The caller goes away after the chunks, before the body ends.
            leaves: Awaited before the caller goes away once the body is read;
                None for a caller who stays connected.
            length: The Content-Length the caller declares; None for that of
                the chunks, or for none when the caller goes away mid-body.
        """
        # What the door reads (headers, then a body stream or a form), and how the caller behaves
        self.headers = {'Content-Type': content_type}
        self._chunks = list(chunks)
        if length is not None:
            self.headers['Content-Length'] = str(length)
        elif self._chunks and not disconnect_mid_body:
            self.headers['Content-Length'] = str(sum(map(len, self._chunks)))
        self._fields = list(fields)
        self._disconnect_mid_body = disconnect_mid_body
        self._leaves = leaves
        # Where the door notes that the body was read to its end, as on a real request
        self.state = SimpleNamespace()

    async def stream(self):
        """Yield the body as Starlette does: a disconnect mid-body raises ClientDisconnect."""
        # The chunks that arrived, then either the end of the body or the disconnect
        for chunk in self._chunks:
            yield chunk
        if self._disconnect_mid_body:
            raise ClientDisconnect()
        yield b''

    async def form(self):
        """The form, read whole, as Starlette's parser hands it over."""
        return SimpleNamespace(multi_items=lambda: list(self._fields))

    async def receive(self):
        """The message after the body: the disconnect when the caller leaves; nothing while it stays."""
        # A caller who stays sends nothing more; one who leaves does so when the test says
        if self._leaves is None:
            await asyncio.Event().wait()
        await self._leaves()
        return {'type': 'http.disconnect'}


@pytest.fixture(autouse=True)
def _a_stand_in_hands_its_form_over(monkeypatch):
    """A stand-in request (``_Request``) hands its form over whole; a real one is parsed (``body.read_form``)."""
    from ai.modules.task_http import task_data as task_data_mod

    read_form = task_data_mod.read_form

    async def form_of(request):
        """The stand-in's form, or the real parse."""
        return await request.form() if isinstance(request, _Request) else await read_form(request)

    monkeypatch.setattr(task_data_mod, 'read_form', form_of)


class _GatedEnginePipe:
    """The engine's pipe as the binder runs it: every lane but close is refused once the request is cancelled.

    What reached a lane is recorded, so a test sees exactly what the pipeline
    was given. The close runs the engine's two passes: the flush pass, which a
    cancel still stops, then the close pass, from whose start a cancel is
    refused as too late; a cancel accepted by then fails the object as the
    close pass begins. ``lane_work``, ``flush_work`` and ``close_work`` stand
    for a node's work on a text lane call, in its flush hook and in its close
    hook; each runs on the data connection's worker thread. The close pass
    ends with a node that commits the object unless it failed, as a store
    does in its close hook, so ``committed`` says what became of the object.
    """

    def __init__(self, *, lane_work=None, flush_work=None, close_work=None):
        """
        Start with nothing sent, the object open and the request neither cancelled nor closing.

        Args:
            lane_work: Run when text reaches the lane, before the binder's
                check at the next node boundary.
            flush_work: Run in the flush pass, as a node's flush hook is.
            close_work: Run in the close pass, as a node's close hook is.
        """
        # What the pipeline received, and the cancel flag the binder reads
        self.lanes = []
        self.cancelled = threading.Event()
        self._lane_work = lane_work
        self._flush_work = flush_work
        self._close_work = close_work

        # The engine's one state word: a cancel and the start of the close
        # pass are decided under this lock, so each lands wholly on one side
        self._state = threading.Lock()
        self._closing = False

        # The object open on the pipe (its Entry is attached by _engine_pipe),
        # and whether its close committed it: None until it closes
        self.entry = None
        self.object_open = True
        self.committed = None

    def cancel(self):
        """Accept the cancel until the close pass begins, as the engine's does; refuse it after, changing nothing."""
        # An earlier accepted cancel stands; once the close pass began it is too late
        with self._state:
            if self.cancelled.is_set():
                return True
            if self._closing:
                return False
            self.cancelled.set()
            return True

    def _refuse_if_cancelled(self):
        """Refuse a lane call on a cancelled request with Ec.Cancelled, failing the object first, as the binder's gate does."""
        from rocketlib import Ec

        # The gate fails the open object with its code (unless it already
        # failed), then refuses the call
        if self.cancelled.is_set():
            if self.entry is not None and not self.entry.objectFailed:
                self.entry.completionCode(Ec.Cancelled, 'Pipeline request cancelled')
            refused = Exception('Cancelled: Pipeline request cancelled')
            refused.code = int(Ec.Cancelled)
            raise refused

    def writeText(self, text):
        """The text lane: refused when cancelled, else received by the pipeline."""
        # The gate before the first node, then the node's work, then the gate at the next node
        self._refuse_if_cancelled()
        self.lanes.append(('text', text))
        if self._lane_work is not None:
            self._lane_work()
        self._refuse_if_cancelled()

    def close(self):
        """Close the object once: the flush pass, skipped for a cancelled request, then the close pass, which always runs."""
        # An object already closed is not closed again (putPipe closes only one still open)
        if not self.object_open:
            return
        self.object_open = False

        # The flush pass: refused at its first node for a request cancelled before it
        if not self.cancelled.is_set() and self._flush_work is not None:
            self._flush_work()

        # The close pass begins: from here a cancel is too late, and one
        # accepted before now fails the object before any close hook
        with self._state:
            self._closing = True
        if self.cancelled.is_set():
            self._refuse_if_cancelled_at_close()

        # The close hooks always run: the close work, then a store committing
        # the object unless it failed
        if self._close_work is not None:
            self._close_work()
        self.committed = not self.entry.objectFailed

        # The engine answers a cancelled request's close with the request's code
        if self.cancelled.is_set():
            self._refuse_if_cancelled()

    def _refuse_if_cancelled_at_close(self):
        """Fail the object of a cancelled request as the close pass begins, as the engine does (the first error stands)."""
        from rocketlib import Ec

        # Only an object not already failed takes the request's code
        if not self.entry.objectFailed:
            self.entry.completionCode(Ec.Cancelled, 'Pipeline request cancelled')


class _EnginePipe:
    """An SDK pipe whose frames reach a real data connection (``DataConn``), as the SDK's frames reach the engine."""

    def __init__(self, conn, pipe_id):
        """
        Hold the connection and the slot the frames name.

        Args:
            conn: The data connection holding the open pipe.
            pipe_id: The open pipe's slot.
        """
        # The frames sent, and whether a cancel has been answered (accepted or
        # refused), for a node's work that waits on it from a worker thread
        self.pipe_id = pipe_id
        self.calls = []
        self.cancel_answered = threading.Event()
        self._conn = conn
        self._place = 0

    async def write(self, chunk):
        """Send a write frame."""
        self.calls.append('write')
        await self._conn._write({}, {'pipeId': self.pipe_id, 'data': chunk})

    async def _write_part(self, chunk, last):
        """Send one frame of a streamed write, with its place and whether it ends the write."""
        self.calls.append('write')
        place, self._place = self._place, self._place + 1
        await self._conn._write({}, {'pipeId': self.pipe_id, 'data': chunk, 'streamSeq': place, 'streamEnd': last})

    async def cancel(self):
        """Send a cancel frame; its refusal is the error the SDK raises."""
        # Recorded, sent, and marked answered whether it was accepted or refused
        self.calls.append('cancel')
        try:
            await self._conn._cancel({}, {'pipeId': self.pipe_id})
        finally:
            self.cancel_answered.set()

    async def close(self):
        """Send a close frame; its error is the one the SDK raises."""
        self.calls.append('close')
        return await self._conn._close({}, {'pipeId': self.pipe_id})


def _engine_pipe(monkeypatch, engine):
    """
    Open one text-lane pipe on a real data connection over ``engine``, and record what the monitor is told.

    Args:
        monkeypatch: pytest fixture, used to replace the monitoring hooks.
        engine: The engine pipe stand-in.

    Returns:
        The SDK-shaped pipe, the sizes reported completed, and the sizes reported failed.
    """
    from ai.modules.data import data_conn as data_conn_mod
    from ai.modules.data.data_conn import DataConn, DataConnPipe

    # The engine's two counters for a pipe that ends
    completed, failed = [], []
    monkeypatch.setattr(data_conn_mod, 'monitorCompleted', completed.append)
    monkeypatch.setattr(data_conn_mod, 'monitorFailed', failed.append)

    # The connection as __init__ leaves it, without its socket and monitor
    # task. Its endpoint's putPipe closes an object still open, as the
    # engine's does
    conn = DataConn.__new__(DataConn)
    conn._server = SimpleNamespace(_target=SimpleNamespace(putPipe=lambda pipe: pipe.close()))
    conn.debug_message = lambda message: None
    conn._open_by_correlation = {}
    conn._closing = {}
    conn._reclaimed = {}
    conn.build_response = lambda request, body=None: body

    # One open text-lane pipe, its object answering with an empty result; a
    # completion code fails the object and carries its error, as the
    # engine's Entry does
    entry = SimpleNamespace(
        objectId='obj-1', objectFailed=False, completionError=None, response=SimpleNamespace(toDict=dict)
    )

    def completion_code(code, message=''):
        """Fail the object with its code and message."""
        entry.objectFailed = True
        entry.completionError = {'code': code, 'message': message}

    entry.completionCode = completion_code
    engine.entry = entry
    conn._pipe_map = {
        1: DataConnPipe(pipe_id=1, pipe=engine, mime_type='text/plain', lane='text', is_open=True, entry=entry)
    }
    return _EnginePipe(conn, 1), completed, failed


def _stub_objects(monkeypatch):
    """Replace rocketlib's object factory with a plain record the door can size and describe."""
    from ai.modules.task_http import task_data as task_data_mod

    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: SimpleNamespace(
            objectId='oid', size=None, storeSize=None, toDict=lambda: {'objectId': 'oid'}
        ),
    )


def _make_client(pipe=None):
    """
    Build a fake ``RocketRideClient`` whose ``pipe()`` returns an async CM.

    Args:
        pipe: optional pre-constructed ``_FakePipe`` to wrap. Defaults to a
            fresh one with a generic OK result.

    Returns:
        MagicMock: client stand-in with ``pipe`` / ``debug_message`` /
        ``connect`` / ``disconnect`` configured.
    """
    pipe = pipe if pipe is not None else _FakePipe()
    client = MagicMock()
    client.debug_message = MagicMock()
    client.connect = AsyncMock()
    client.disconnect = AsyncMock()
    # client.pipe(...) is called with `await`, then used as `async with` — so it
    # must be an AsyncMock that returns the context manager.
    client.pipe = AsyncMock(return_value=_FakePipeCM(pipe))
    return client


# ---------------------------------------------------------------------------
# DataResult — Pydantic shape
# ---------------------------------------------------------------------------


def test_data_result_defaults():
    """DataResult initialises with zero counts and empty maps."""
    r = DataResult()
    assert r.objectsRequested == 0
    assert r.objectsCompleted == 0
    assert r.resultTypes == {}
    assert r.objects == {}


# ---------------------------------------------------------------------------
# _getMimeType / _getMimeRequestType
# ---------------------------------------------------------------------------


def test_get_mime_type_strips_params_and_lowercases():
    """_getMimeType drops anything after ';' and returns lowercase."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    assert proc._getMimeType('Application/JSON; charset=utf-8') == 'application/json'
    assert proc._getMimeType('text/plain') == 'text/plain'


def test_get_mime_request_type_reads_header():
    """_getMimeRequestType pulls Content-Type from the request and normalises."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    req = MagicMock()
    req.headers = {'Content-Type': 'TEXT/CSV; charset=utf-8'}
    assert proc._getMimeRequestType(req) == 'text/csv'


def test_get_mime_request_type_defaults_when_header_missing():
    """If the request has no Content-Type, the default is application/octet-stream."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    req = MagicMock()
    req.headers = {}
    assert proc._getMimeRequestType(req) == 'application/octet-stream'


# ---------------------------------------------------------------------------
# _processSingleResult
# ---------------------------------------------------------------------------


def test_process_single_result_records_exception_envelope():
    """When the per-item result is an Exception, the envelope is stored under unique_key."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    obj = SimpleNamespace(objectId='oid', size=10)
    results = DataResult()
    proc._processSingleResult(RuntimeError('boom'), obj, results, 'file-1')
    assert 'file-1' in results.objects
    # objectsCompleted is NOT incremented for failures.
    assert results.objectsCompleted == 0


@pytest.mark.parametrize('code', ['SUBSCRIPTION_REQUIRED', 'OUT_OF_CREDITS'])
def test_a_refused_pipe_keeps_its_code_in_the_http_envelope(code):
    """/webhook and /task/data open through the DAP resolver; the refusal's code reaches the HTTP caller (plan 8.4)."""
    from rocketride.core.exceptions import PipeException

    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    obj = SimpleNamespace(objectId='oid', size=10)
    results = DataResult()
    refused = PipeException({'success': False, 'message': 'acme.docBrain needs a subscription', 'code': code})

    proc._processSingleResult(refused, obj, results, 'body')

    envelope = results.objects['body']
    assert envelope['status'] == 'Error'
    assert envelope['error']['code'] == code
    assert 'needs a subscription' in envelope['error']['message']
    assert results.objectsCompleted == 0


@pytest.mark.parametrize(
    ('sent', 'told'),
    [({'mayHaveRun': True}, {'mayHaveRun': True}), ({}, {}), ({'mayHaveRun': False}, {}), ({'mayHaveRun': 'yes'}, {})],
)
def test_a_cut_request_says_at_the_http_door_that_it_may_have_run(sent, told):
    """The field the WebSocket carries is in the envelope too, and only when the server said so."""
    from rocketride.core.exceptions import PipeException

    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    results = DataResult()
    cut = PipeException({'success': False, 'message': 'The engine stopped', 'code': 'TASK_STOPPED', **sent})

    proc._processSingleResult(cut, SimpleNamespace(objectId='oid'), results, 'body')

    error = results.objects['body']['error']
    assert error['code'] == 'TASK_STOPPED'
    assert {name: value for name, value in error.items() if name == 'mayHaveRun'} == told


def test_an_uncoded_failure_carries_no_code():
    """A failure without a code is reported as before."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    results = DataResult()
    proc._processSingleResult(RuntimeError('boom'), SimpleNamespace(objectId='oid'), results, 'body')
    assert 'code' not in results.objects['body']['error']


def test_process_single_result_records_ok_dict():
    """A dict result is stored with status='OK' and objectsCompleted is bumped."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    obj = SimpleNamespace(objectId='oid', size=10)
    results = DataResult()
    proc._processSingleResult({'data': b'something'}, obj, results, 'file-1')
    assert results.objects['file-1']['status'] == 'OK'
    assert results.objectsCompleted == 1


def test_process_single_result_merges_result_types():
    """A result with 'result_types' key has those types merged into DataResult.resultTypes."""
    proc = RequestProcessing(_make_client(), 'acme.docBrain.parsePDF')
    obj = SimpleNamespace(objectId='oid', size=10)
    results = DataResult()
    proc._processSingleResult(
        {'data': b'x', 'result_types': {'tA': 'binary', 'tB': 'text'}},
        obj,
        results,
        'file-1',
    )
    assert results.resultTypes == {'tA': 'binary', 'tB': 'text'}
    # The 'result_types' key was popped before storage.
    assert 'result_types' not in results.objects['file-1']


# ---------------------------------------------------------------------------
# _send_bytes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_send_bytes_writes_content_and_returns_result(monkeypatch):
    """The happy path writes the content through the pipe and returns the dict result."""
    from ai.modules.task_http import task_data as task_data_mod

    # Stub ``getObject`` so we don't depend on the real rocketlib factory.
    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: SimpleNamespace(objectId='oid', size=0, storeSize=0, toDict=lambda: {'objectId': 'oid'}),
    )

    pipe = _FakePipe(result={'data': b'OK'})
    client = _make_client(pipe=pipe)
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    key, result, obj = await proc._send_bytes(b'hello', 'text/plain', 'a.txt', 'a')
    assert key == 'a'
    assert result == {'data': b'OK'}
    assert pipe.writes == [b'hello']


@pytest.mark.asyncio
async def test_send_bytes_returns_exception_on_pipe_failure(monkeypatch):
    """When the pipe write raises, _send_bytes returns the exception, not raises it."""
    from ai.modules.task_http import task_data as task_data_mod

    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: SimpleNamespace(objectId='oid', size=0, storeSize=0, toDict=lambda: {'objectId': 'oid'}),
    )

    pipe = _FakePipe(raise_on='write')
    client = _make_client(pipe=pipe)
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    key, result, obj = await proc._send_bytes(b'hello', 'text/plain', 'b.txt', 'b')
    assert key == 'b'
    assert isinstance(result, Exception)


@pytest.mark.asyncio
async def test_send_bytes_defaults_filename_when_missing(monkeypatch):
    """A missing filename argument is replaced with a uuid-based default."""
    from ai.modules.task_http import task_data as task_data_mod

    captured = {}
    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: (
            captured.setdefault('filename', filename)
            or SimpleNamespace(objectId='oid', size=0, storeSize=0, toDict=lambda: {'objectId': 'oid'})
        ),
    )

    pipe = _FakePipe(result={})
    client = _make_client(pipe=pipe)
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    await proc._send_bytes(b'x', 'text/plain', None, 'k')
    # The source unconditionally replaces a None filename with
    # 'content-<uuid>' before calling getObject — so the captured name MUST
    # be a string, never None.
    assert isinstance(captured['filename'], str)
    assert captured['filename'].startswith('content-')


# ---------------------------------------------------------------------------
# process — dispatch by MIME type
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_process_routes_multipart_to_processMultipart():
    """A multipart/form-data MIME triggers _processMultipart."""
    client = _make_client()
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')
    proc._processMultipart = AsyncMock(return_value=DataResult(objectsRequested=2, objectsCompleted=2))
    proc._processSingle = AsyncMock()

    req = MagicMock()
    req.headers = {'Content-Type': 'multipart/form-data; boundary=xyz'}

    result = await proc.process(req)
    proc._processMultipart.assert_awaited_once_with(req)
    proc._processSingle.assert_not_called()
    # Result is a JSONResponse-ish object.
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body


@pytest.mark.asyncio
async def test_process_routes_other_mime_to_processSingle():
    """Anything other than multipart/form-data triggers _processSingle."""
    client = _make_client()
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')
    proc._processSingle = AsyncMock(return_value=DataResult(objectsRequested=1, objectsCompleted=1))
    proc._processMultipart = AsyncMock()

    req = MagicMock()
    req.headers = {'Content-Type': 'application/octet-stream'}

    await proc.process(req)
    proc._processSingle.assert_awaited_once_with(req)
    proc._processMultipart.assert_not_called()


@pytest.mark.asyncio
async def test_process_wraps_exception():
    """A raised exception inside the processing routine becomes the error envelope."""
    client = _make_client()
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')
    proc._processSingle = AsyncMock(side_effect=RuntimeError('boom'))

    req = MagicMock()
    req.headers = {'Content-Type': 'application/octet-stream'}

    result = await proc.process(req)
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'Error' in body


# ---------------------------------------------------------------------------
# task_Data — top-level handler error paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_task_data_returns_error_on_client_connect_failure(monkeypatch):
    """If the RocketRideClient cannot connect, the endpoint returns the error envelope."""
    from ai.modules.task_http import task_data as task_data_mod

    fake_client_cls = MagicMock()
    fake_client = MagicMock()
    fake_client.connect = AsyncMock(side_effect=RuntimeError('connect refused'))
    fake_client.disconnect = AsyncMock()
    fake_client_cls.return_value = fake_client
    monkeypatch.setattr(task_data_mod, 'RocketRideClient', fake_client_cls)

    req = MagicMock()
    req.app.state.server.get_port = MagicMock(return_value=9999)
    req.state.account = SimpleNamespace(auth='ak_x', endpoints=None)
    req.path_params = {'address': 'acme.docBrain.parsePDF'}
    req.query_params = QueryParams('')
    req.headers = {'Content-Type': 'application/octet-stream'}

    result = await task_Data(req, authorization='Bearer ak_x')
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'Error' in body
    # disconnect runs even when connect failed.
    fake_client.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_task_data_runs_full_request_processing(monkeypatch):
    """A connected client drives RequestProcessing.process and returns its result."""
    from ai.modules.task_http import task_data as task_data_mod

    fake_client_cls = MagicMock()
    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.debug_message = MagicMock()
    # The pipeline declares `question` as text, so the query value goes on as sent
    fake_client.interfaces = AsyncMock(return_value={'parameters': [{'name': 'question', 'type': 'string'}]})
    fake_client_cls.return_value = fake_client
    monkeypatch.setattr(task_data_mod, 'RocketRideClient', fake_client_cls)

    captured = {}

    class _CaptureProc(RequestProcessing):
        """RequestProcessing stand-in that records the .process() call."""

        async def process(self, request):
            """Record the request and return a stub response."""
            captured['request'] = request
            return task_data_mod.response({'objectsCompleted': 0, 'objectsRequested': 0})

    monkeypatch.setattr(task_data_mod, 'RequestProcessing', _CaptureProc)

    req = MagicMock()
    req.app.state.server.get_port = MagicMock(return_value=9999)
    req.state.account = SimpleNamespace(auth='ak_x', endpoints=None)
    req.path_params = {'address': 'acme.docBrain.parsePDF'}
    req.query_params = QueryParams('question=hi')
    req.headers = {'Content-Type': 'application/octet-stream'}

    result = await task_Data(req, authorization='Bearer ak_x')
    assert captured['request'] is req
    fake_client.disconnect.assert_awaited_once()
    body = result.body.decode() if hasattr(result, 'body') else str(result)
    assert 'OK' in body


# ---------------------------------------------------------------------------
# Rooted addresses through both doors (plan 3.5, C.32)
# ---------------------------------------------------------------------------


def _data_routes():
    """The data routes ``initModule`` registers, as Starlette matches them."""
    from starlette.routing import Route

    from ai.modules import task_http

    registered = []
    server = SimpleNamespace(add_route=lambda path, handler, methods, **kw: registered.append((path, handler)))
    task_http.initModule(server, {})
    return [Route(path, endpoint=handler, methods=['POST']) for path, handler in registered if handler is task_Data]


@pytest.mark.parametrize(
    'path',
    [
        '/webhook/acme.docBrain.parsePDF',
        '/webhook/@Production/acme.billing.webhook_1',
        '/webhook/=team/1234abcd/acme.billing.webhook_1:12',
        '/task/data/@me/acme.docBrain',
        '/task/data/=team/1234abcd/acme.docBrain.parsePDF',
    ],
)
def test_both_doors_carry_the_whole_target_in_the_path(path):
    """``{address:path}``: a root's ``/`` and the ``@``/``=`` sigils reach the handler whole."""
    from starlette.routing import Match

    door, _, target = path.lstrip('/').partition('/')
    if door == 'task':
        target = target[len('data/') :]
    scope = {'type': 'http', 'path': path, 'method': 'POST'}
    matches = [route.matches(scope) for route in _data_routes()]
    full = [child for match, child in matches if match == Match.FULL]
    assert len(full) == 1, path
    assert full[0]['path_params'] == {'address': target}


def _door_request(path_address, account):
    """A request the door receives for ``path_address`` (None: the bare door)."""
    req = MagicMock()
    req.app.state.server.get_port = MagicMock(return_value=9999)
    req.state.account = account
    req.path_params = {} if path_address is None else {'address': path_address}
    req.query_params = QueryParams('')
    req.headers = {'Content-Type': 'application/octet-stream'}
    return req


async def _through_door(monkeypatch, path_address, account):
    """Drive ``task_Data``; return (the target the SDK pipe was handed or None, the response body)."""
    from ai.modules.task_http import task_data as task_data_mod

    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.debug_message = MagicMock()
    monkeypatch.setattr(task_data_mod, 'RocketRideClient', MagicMock(return_value=fake_client))
    handed = {}

    class _CaptureProc(RequestProcessing):
        """Records the target the door hands the SDK."""

        def __init__(self, client, address, params=None):
            super().__init__(client, address, params)
            handed['target'] = address

        async def process(self, request):
            return task_data_mod.response({'objectsCompleted': 0, 'objectsRequested': 0})

    monkeypatch.setattr(task_data_mod, 'RequestProcessing', _CaptureProc)
    result = await task_Data(_door_request(path_address, account), authorization='Bearer rr_x')
    return handed.get('target'), result.body.decode()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('path_address', 'handed'),
    [
        ('@Production/acme.billing.webhook_1', '@Production/acme.billing.webhook_1'),
        ('@production/acme.billing.webhook_1', '@production/acme.billing.webhook_1'),
        ('=team/1234abcd/acme.billing.webhook_1', '=team/1234abcd/acme.billing.webhook_1'),
        ('@me/acme.billing.webhook_1', '@me/acme.billing.webhook_1'),
        ('@public/acme.billing', '@public/acme.billing'),
        ('acme.billing.webhook_1', 'acme.billing.webhook_1'),
    ],
)
async def test_a_rooted_address_rides_the_door_to_the_resolver(monkeypatch, path_address, handed):
    """The door validates the target and hands it, root included, to the DAP side that resolves it."""
    target, body = await _through_door(monkeypatch, path_address, SimpleNamespace(auth='rr_x', endpoints=None))
    assert target == handed and 'OK' in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'path_address',
    ['@team/Production/acme.billing.webhook_1', '@user/acme.billing', '=user/u1/acme.billing', '@me', 'acme'],
)
async def test_a_refused_or_retired_root_never_opens_a_connection(monkeypatch, path_address):
    """Grammar refusals answer at the door, before any client connects."""
    target, body = await _through_door(monkeypatch, path_address, SimpleNamespace(auth='rr_x', endpoints=None))
    assert target is None and 'Error' in body


@pytest.mark.asyncio
async def test_a_scoped_key_is_held_to_the_dotted_address_under_any_root(monkeypatch):
    """The endpoints scope sees the address alone: a root is a selector, never a way out of the scope."""
    scoped = SimpleNamespace(auth='rr_x', endpoints=['acme.billing.webhook_1'])
    target, _ = await _through_door(monkeypatch, '=team/1234abcd/acme.billing.webhook_1', scoped)
    assert target == '=team/1234abcd/acme.billing.webhook_1'
    target, body = await _through_door(monkeypatch, '=team/1234abcd/acme.other.webhook_1', scoped)
    assert target is None and 'Error' in body


# ---------------------------------------------------------------------------
# A request this door refuses itself leaves one line in the server's log
# ---------------------------------------------------------------------------

_SCOPED = ['acme.billing.webhook_1']


async def _door_lines(monkeypatch, path_address, *, endpoints=None, query='', connect=None, known=()):
    """What the door writes to the server's log for one request, and its answer."""
    from ai.modules.task import refusal_log
    from ai.modules.task_http import task_data as task_data_mod

    lines = []
    monkeypatch.setattr(refusal_log, 'warning', lines.append)
    client = MagicMock(connect=AsyncMock(side_effect=connect), disconnect=AsyncMock())
    client.interfaces = AsyncMock(return_value={'parameters': [{'name': 'size', 'type': 'integer'}]})
    monkeypatch.setattr(task_data_mod, 'RocketRideClient', MagicMock(return_value=client))
    account = SimpleNamespace(
        auth='rr_x', endpoints=endpoints, userId='user-a', organization={'id': 'org-1', 'developerId': 'acme'}
    )
    request = _door_request(path_address, account)
    request.app.state.task._task_control.sources_of = MagicMock(return_value=list(known))
    request.query_params = QueryParams(query)
    result = await task_Data(request, authorization='Bearer rr_x')
    return lines, result.body.decode()


@pytest.mark.parametrize(
    ('path_address', 'how', 'said'),
    [
        ('@me/acme.other.webhook_1', {'endpoints': _SCOPED}, 'TASK_PERMISSION_DENIED, acme.other.webhook_1'),
        ('globex.other.webhook_1', {'endpoints': _SCOPED}, 'TASK_PERMISSION_DENIED, address not shown'),
        (
            'globex.other.webhook_1',
            {'endpoints': _SCOPED, 'known': ['webhook_1']},
            'TASK_PERMISSION_DENIED, globex.other.webhook_1',
        ),
        ('acme', {}, 'TASK_INVALID_ARGUMENT, address not shown'),
        (None, {}, 'TASK_INVALID_ARGUMENT, address not shown'),
        ('acme.billing:' + '9' * 5000, {}, None),
        ('acme.billing', {'query': 'token=rr_secret'}, 'TASK_INVALID_ARGUMENT, acme.billing'),
        ('acme.billing', {'query': 'size=1&size=2'}, 'TASK_PARAM_REJECTED, acme.billing'),
        # No address in the path: the one the key is scoped to was called
        (None, {'endpoints': _SCOPED, 'query': 'auth=x'}, 'TASK_INVALID_ARGUMENT, acme.billing.webhook_1'),
        (None, {'endpoints': _SCOPED, 'query': 'size=1&size=2'}, 'TASK_PARAM_REJECTED, acme.billing.webhook_1'),
        (
            None,
            {'endpoints': ['globex.other.webhook_1'], 'query': 'auth=x'},
            'TASK_INVALID_ARGUMENT, address not shown',
        ),
        (None, {'endpoints': ['acme.billing.*'], 'query': 'auth=x'}, 'TASK_INVALID_ARGUMENT, address not shown'),
        ('acme.rr_aB3dE5fG7hJ9kL1mN3', {'query': 'auth=x'}, 'TASK_INVALID_ARGUMENT, acme.(not shown)'),
    ],
)
async def test_a_request_the_door_refuses_leaves_one_line(monkeypatch, path_address, how, said):
    lines, body = await _door_lines(monkeypatch, path_address, **how)
    assert 'Error' in body
    assert lines == ([] if said is None else [f'Refused: webhook {said}, user user-a, org org-1, connection http'])


async def test_what_the_server_refused_the_doors_connection_has_its_line_there(monkeypatch):
    """The SDK raises the server's refusal with its code; the connection wrote the line already."""
    for code in ('TASK_PERMISSION_DENIED', 'SUBSCRIPTION_REQUIRED', None):
        refused = CommandException({'message': 'refused', 'code': code})
        lines, body = await _door_lines(monkeypatch, 'acme.billing', connect=refused)
        assert 'refused' in body and lines == []


async def test_a_line_the_door_cannot_write_changes_nothing(monkeypatch):
    """No task server beside the door, and a request with no account on it."""
    from ai.modules.task import refusal_log

    request = _door_request('acme', None)
    request.app, request.state = SimpleNamespace(state=SimpleNamespace()), SimpleNamespace()
    said = []
    monkeypatch.setattr(refusal_log, 'debug', said.append)
    assert 'address' in (await task_Data(request, authorization='Bearer rr_x')).body.decode()
    assert len(said) == 1


# ---------------------------------------------------------------------------
# A caller who disconnects has its request aborted, not finished for nobody
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_caller_who_disconnects_mid_body_aborts_the_object_instead_of_completing_it(monkeypatch):
    """What arrived before the disconnect is not the object: no lane receives it, and it ends as a cancelled request."""
    # A pipe that closes on the way out like the SDK's, its frames reaching a
    # real data connection: without the abort, that close would hand the
    # partial body to the pipeline as complete
    _stub_objects(monkeypatch)
    engine = _GatedEnginePipe()
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    results = await proc._processSingle(
        _Request([b'half of the '], disconnect_mid_body=True, length=len(b'half of the whole body'))
    )

    # Cancelled first, so the close only released the pipe: the pipeline never saw the partial body
    assert pipe.calls == ['write', 'cancel', 'close']
    assert engine.lanes == []

    # A cancelled request everywhere: the object was not committed, and the
    # engine's counters, the close's answer and the door's result agree
    assert engine.committed is False
    assert failed == [len(b'half of the ')] and completed == []
    assert results.objectsCompleted == 0
    assert results.objects['body']['status'] == 'Error'
    assert results.objects['body']['error']['code'] == 'TASK_CANCELLED'


@pytest.mark.asyncio
async def test_a_caller_who_leaves_while_a_body_without_a_length_arrives_opens_nothing(monkeypatch):
    """Such a body is kept until it ends, so its object opens with its size: one that never ends opens nothing."""
    _stub_objects(monkeypatch)
    client = _make_client()
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    results = await proc._processSingle(_Request([b'half of the '], disconnect_mid_body=True))

    client.pipe.assert_not_called()
    assert results.objectsCompleted == 0
    assert results.objects['body']['status'] == 'Error'


@pytest.mark.asyncio
async def test_a_caller_who_leaves_while_a_kept_body_is_written_cancels_the_object(monkeypatch):
    """A body without a length is kept until it ends, then written from where it was kept: a caller who leaves meanwhile cancels it."""
    _stub_objects(monkeypatch)
    pipe = _SlowPipe()
    proc = RequestProcessing(_make_client(pipe), 'acme.docBrain.parsePDF')

    # The body arrives in chunks, whole; the caller leaves while it is written to the pipe
    request = _Request([b'a body ', b'in chunks'], leaves=pipe.writing.wait)
    request.headers['Transfer-Encoding'] = 'chunked'
    await asyncio.wait_for(proc._processSingle(request), 15)

    # Cancelled while it was written, before the close
    assert pipe.writes == [b'a body in chunks']
    assert pipe.calls == ['write', 'cancel', 'close']


@pytest.mark.asyncio
async def test_a_caller_who_leaves_while_the_text_is_worked_on_cancels_the_object(monkeypatch):
    """The body arrived whole and the caller left while the pipeline took the text: the object is not committed, and the close says cancelled."""
    # A node works on the text until the request is cancelled; the caller
    # leaves once it is working. The binder refuses the request at the next
    # node boundary
    _stub_objects(monkeypatch)
    working = threading.Event()

    def lane_work():
        """The node's work on the text: it runs until the cancel lands."""
        working.set()
        assert engine.cancelled.wait(10), 'the abort never cancelled the request'

    engine = _GatedEnginePipe(lane_work=lane_work)
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    # Without the abort the close would run on for nobody: bounded, so the
    # test fails instead of hanging
    request = _Request([b'summarise this'], leaves=lambda: asyncio.to_thread(working.wait, 10))
    results = await asyncio.wait_for(proc._processSingle(request), 15)

    # The whole body reached the lane once, and the work in flight was cancelled
    assert pipe.calls == ['write', 'close', 'cancel']
    assert engine.lanes == [('text', 'summarise this')]

    # The object closed failed, so nothing committed it, and nothing counts it done
    assert engine.committed is False
    assert failed == [len(b'summarise this')] and completed == []
    assert results.objectsCompleted == 0
    assert results.objects['body']['error']['code'] == 'TASK_CANCELLED'


@pytest.mark.asyncio
async def test_a_caller_who_leaves_while_the_nodes_flush_cancels_the_object(monkeypatch):
    """The caller left while a node was still finishing its output: the cancel is accepted, nothing commits the object, and the close says cancelled."""
    # The pipeline has taken the whole text; a node's flush hook runs,
    # without a lane call, until the abort's cancel has been answered
    _stub_objects(monkeypatch)
    working = threading.Event()

    def flush_work():
        """A node's flush hook: it runs until the abort's cancel was answered, then returns."""
        working.set()
        assert pipe.cancel_answered.wait(10), 'the abort never tried to cancel'

    engine = _GatedEnginePipe(flush_work=flush_work)
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    # Bounded, so a close that never ends fails the test instead of hanging it
    request = _Request([b'summarise this'], leaves=lambda: asyncio.to_thread(working.wait, 10))
    results = await asyncio.wait_for(proc._processSingle(request), 15)

    # The abort's cancel landed in the flush pass and was accepted
    assert pipe.calls == ['write', 'close', 'cancel']
    assert engine.cancelled.is_set()

    # The object failed before the close hooks, so nothing committed it, and
    # every count and the door's result say cancelled
    assert engine.committed is False
    assert failed == [len(b'summarise this')] and completed == []
    assert results.objectsCompleted == 0
    assert results.objects['body']['error']['code'] == 'TASK_CANCELLED'


@pytest.mark.asyncio
async def test_a_caller_who_leaves_once_the_close_pass_has_begun_gets_its_result(monkeypatch):
    """The caller left while the nodes' close hooks ran, which may commit the object: the cancel is too late, and the object completes."""
    # Every node has flushed; a node's close hook runs until the abort's
    # cancel has been answered, and the close then commits the object
    # unless it failed
    _stub_objects(monkeypatch)
    working = threading.Event()

    def close_work():
        """A node's close hook: it runs until the abort's cancel was answered, then returns."""
        working.set()
        assert pipe.cancel_answered.wait(10), 'the abort never tried to cancel'

    engine = _GatedEnginePipe(close_work=close_work)
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    # Bounded, so a close that never ends fails the test instead of hanging it
    request = _Request([b'summarise this'], leaves=lambda: asyncio.to_thread(working.wait, 10))
    results = await asyncio.wait_for(proc._processSingle(request), 15)

    # The abort tried to cancel, and the engine refused it: never flagged
    assert pipe.calls == ['write', 'close', 'cancel']
    assert not engine.cancelled.is_set()

    # The object was committed, and every count and the door's result say completed
    assert engine.committed is True
    assert completed == [len(b'summarise this')] and failed == []
    assert results.objectsCompleted == 1
    assert results.objects['body']['status'] == 'OK'


@pytest.mark.asyncio
async def test_a_caller_who_stays_connected_is_never_aborted(monkeypatch):
    """The watch ends with the work: a request whose caller is still there completes and nothing is cancelled."""
    # A caller who never leaves: the connection delivers nothing after the body
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'answer'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    results = await asyncio.wait_for(proc._processSingle(_Request([b'hello'])), 5)

    # Written and closed as usual; no cancel, and the object completed
    assert pipe.calls == ['write', 'close']
    assert results.objectsCompleted == 1
    assert results.objects['body']['status'] == 'OK'


@pytest.mark.asyncio
async def test_a_caller_who_disconnects_during_a_form_aborts_every_field_still_running(monkeypatch):
    """Each form field runs on its own pipe; the caller leaving while they run cancels all of them."""
    # Two text fields, each on a pipe whose close runs until cancelled; the
    # caller leaves once both are running
    _stub_objects(monkeypatch)
    pipes = [_WorkingPipe(), _WorkingPipe()]
    client = _make_client()
    client.pipe = AsyncMock(side_effect=[_SdkPipeCM(pipe) for pipe in pipes])
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')
    request = _Request(
        fields=[('question', 'What is this?'), ('context', 'A contract')],
        content_type='multipart/form-data; boundary=x',
        leaves=lambda: asyncio.gather(*(pipe.working.wait() for pipe in pipes)),
    )

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    # Both pipes were cancelled while they worked; neither field is counted as done
    assert [pipe.calls for pipe in pipes] == [['write', 'close', 'cancel']] * 2
    assert results.objectsRequested == 2
    assert results.objectsCompleted == 0


@pytest.mark.asyncio
async def test_processMultipart_avoids_generated_key_colliding_with_submitted_field(monkeypatch):
    """Repeated fields like (file, file, file_0) allocate file_1, file_2, file_0 so no result is dropped."""
    _stub_objects(monkeypatch)
    pipes = [
        _FakePipe({'text': ['alpha']}),
        _FakePipe({'text': ['bravo']}),
        _FakePipe({'text': ['charlie']}),
    ]
    client = _make_client()
    client.pipe = AsyncMock(side_effect=[_SdkPipeCM(pipe) for pipe in pipes])
    proc = RequestProcessing(client, 'acme.docBrain.webhook_1')
    request = _Request(
        fields=[
            ('file', UploadFile(io.BytesIO(b'alpha'), filename='a.txt')),
            ('file', UploadFile(io.BytesIO(b'bravo'), filename='b.txt')),
            ('file_0', UploadFile(io.BytesIO(b'charlie'), filename='c.txt')),
        ],
        content_type='multipart/form-data; boundary=x',
    )

    results = await asyncio.wait_for(proc._processMultipart(request), 5)

    assert results.objectsRequested == 3
    assert results.objectsCompleted == 3
    assert set(results.objects.keys()) == {'file_1', 'file_2', 'file_0'}
    assert results.objects['file_1']['text'] == ['alpha']
    assert results.objects['file_2']['text'] == ['bravo']
    assert results.objects['file_0']['text'] == ['charlie']


@pytest.mark.asyncio
async def test_a_pipe_that_opens_after_the_caller_left_is_cancelled_at_once():
    """An open still in flight when the caller left was not there to cancel: it is cancelled as it opens and sends nothing."""
    # The caller has already gone when this pipe finishes opening
    pipe = _FakePipe()
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')
    await proc._abort()

    # The block never runs: the pipe is cancelled, then closed on the way out
    with pytest.raises(ClientDisconnect):
        async with proc._pipe({'name': 'late'}, 'text/plain'):
            pytest.fail('nothing is sent for a caller who has gone')
    assert pipe.calls == ['cancel', 'close']


class _UploadThatBreaksOff(UploadFile):
    """A form's text file whose upload breaks off after its first chunk, as a multipart read can fail."""

    def __init__(self, first_chunk, size):
        """
        Hold the one chunk that arrives before the read fails.

        Args:
            first_chunk: The bytes the first read returns.
            size: The size the form says the file has.
        """
        # A plain-text upload with nothing behind it but the one chunk
        headers = Headers({'content-type': 'text/plain'})
        super().__init__(io.BytesIO(b''), filename='notes.txt', headers=headers, size=size)
        self._first_chunk = first_chunk

    async def read(self, size=-1):
        """Return the first chunk, then fail the way a broken upload does."""
        # The chunk that arrived, once; every later read is the failure
        if self._first_chunk is not None:
            chunk, self._first_chunk = self._first_chunk, None
            return chunk
        raise OSError('the upload broke off')


@pytest.mark.asyncio
async def test_a_pipe_stays_held_until_the_sdk_exit_has_closed_it():
    """The abort can reach the pipe while the SDK's exit closes it, after a normal close or a failed block, and the pipe is let go once that exit is over."""

    class _ObservedSdkPipeCM(_SdkPipeCM):
        """The SDK's pipe context manager, noting whether the request still holds the pipe as its exit runs."""

        async def __aexit__(self, exc_type, exc, tb):
            """Note whether the pipe is held, then close it as the SDK does."""
            held.append(self._pipe in proc._pipes)
            return await super().__aexit__(exc_type, exc, tb)

    # One request; what each exit saw is recorded
    held = []
    client = _make_client()
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    # A block that closes its pipe itself, as every send does
    closed_by_the_block = _FakePipe()
    client.pipe = AsyncMock(return_value=_ObservedSdkPipeCM(closed_by_the_block))
    async with proc._pipe({'name': 'whole'}, 'text/plain') as pipe:
        await pipe.close()

    # A block that fails before its close, left to the SDK's exit to close
    closed_on_the_way_out = _FakePipe()
    client.pipe = AsyncMock(return_value=_ObservedSdkPipeCM(closed_on_the_way_out))
    with pytest.raises(OSError):
        async with proc._pipe({'name': 'broken'}, 'text/plain'):
            raise OSError('the upload broke off')

    # Held through both exits, closed once each, and neither is held now
    assert held == [True, True]
    assert closed_by_the_block.calls == ['close'] and closed_on_the_way_out.calls == ['close']
    assert proc._pipes == set()


@pytest.mark.asyncio
async def test_a_caller_who_leaves_while_a_broken_upload_is_closed_on_the_way_out_cancels_it(monkeypatch):
    """A form's file read fails once the text body is in: the SDK's exit closes the pipe and the text is worked on there, and a caller who leaves then still cancels it."""
    # The node works on the text until the abort has run; the caller leaves
    # once it is working. Its frames reach a real data connection
    _stub_objects(monkeypatch)
    working, aborted = threading.Event(), threading.Event()

    def lane_work():
        """The node's work on the text: it runs until the caller's leaving has been handled."""
        working.set()
        assert aborted.wait(10), 'the caller never left'

    engine = _GatedEnginePipe(lane_work=lane_work)
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    # The abort, observed: the node's work ends once the abort has run,
    # whether or not it reached the pipe
    abort = proc._abort

    async def abort_and_say_so():
        """Run the request's abort, then let the node's work end."""
        try:
            await abort()
        finally:
            aborted.set()

    proc._abort = abort_and_say_so

    # Bounded, so a close that never ends fails the test instead of hanging it
    request = _Request(
        fields=[('notes', _UploadThatBreaksOff(b'summarise this', size=14))],
        content_type='multipart/form-data; boundary=x',
        leaves=lambda: asyncio.to_thread(working.wait, 10),
    )
    results = await asyncio.wait_for(proc._processMultipart(request), 15)

    # The SDK's exit closed the pipe, the body reached the lane, and the abort cancelled it there
    assert pipe.calls == ['write', 'close', 'cancel']
    assert engine.lanes == [('text', 'summarise this')]

    # Not committed, counted failed, answered cancelled, and no longer held
    assert engine.committed is False
    assert failed == [len(b'summarise this')] and completed == []
    assert results.objectsCompleted == 0
    assert results.objects['notes']['error']['code'] == 'TASK_CANCELLED'
    assert proc._pipes == set()


@pytest.mark.asyncio
async def test_an_upload_that_breaks_off_is_not_worked_on_as_if_it_were_whole(monkeypatch):
    """A form's file read fails after part of a text body: that part never reaches the lane, and the object fails."""
    _stub_objects(monkeypatch)
    engine = _GatedEnginePipe()
    pipe, completed, failed = _engine_pipe(monkeypatch, engine)
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.docBrain.parsePDF')

    upload = _UploadThatBreaksOff(b'summarise this', size=900)
    request = _Request(fields=[('notes', upload)], content_type='multipart/form-data; boundary=x')
    results = await asyncio.wait_for(proc._processMultipart(request), 15)

    assert pipe.calls == ['write', 'close']
    assert engine.lanes == [] and engine.committed is False
    assert failed == [len(b'summarise this')] and completed == []
    assert results.objectsCompleted == 0
    assert 'incomplete' in results.objects['notes']['error']['message']


# ---------------------------------------------------------------------------
# The caller's query-string params reach every pipe the request opens
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_raw_body_hands_its_query_params_to_the_pipe(monkeypatch):
    """POST /webhook/<address>?laneName=x: the pipe the raw body opens carries params={'laneName': 'x'}."""
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'answer'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'ame.parser.dropper_1', params={'laneName': 'transcription'})

    await asyncio.wait_for(proc._processSingle(_Request([b'hello'])), 5)

    client.pipe.assert_awaited_once()
    assert client.pipe.await_args.kwargs['params'] == {'laneName': 'transcription'}


@pytest.mark.asyncio
async def test_every_field_of_a_form_hands_the_query_params_to_its_pipe(monkeypatch):
    """A multipart request opens one pipe per field, and every one of them carries the call's params."""
    _stub_objects(monkeypatch)
    pipes = [_FakePipe(result={'data': b'a'}), _FakePipe(result={'data': b'b'})]
    client = _make_client()
    client.pipe = AsyncMock(side_effect=[_SdkPipeCM(pipe) for pipe in pipes])
    proc = RequestProcessing(client, 'ame.parser.dropper_1', params={'laneName': 'transcription'})
    request = _Request(
        fields=[('question', 'What is this?'), ('context', 'A contract')],
        content_type='multipart/form-data; boundary=x',
    )

    await asyncio.wait_for(proc._processMultipart(request), 5)

    assert client.pipe.await_count == 2
    assert [call.kwargs['params'] for call in client.pipe.await_args_list] == [{'laneName': 'transcription'}] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'content_type, opened',
    [
        # A declared charset rides with the type, so the data path can decode the body in it
        ('text/plain; charset=ISO-8859-1', 'text/plain; charset=ISO-8859-1'),
        ('Text/Plain;charset=utf-8', 'text/plain; charset=utf-8'),
        # A ';' and a 'charset=' inside another parameter's quotes declare nothing. Failing first: the
        # header was split at every ';', so iso-8859-1 was read out of the note and UTF-8 text mis-decoded
        ('text/plain; note="a;charset=iso-8859-1"; charset=utf-8', 'text/plain; charset=utf-8'),
        ('text/plain; note="a;charset=iso-8859-1"', 'text/plain'),
        ('text/plain; charset="utf-8"', 'text/plain; charset=utf-8'),
        # None declared: the type alone
        ('text/plain', 'text/plain'),
        ('APPLICATION/PDF', 'application/pdf'),
    ],
)
async def test_a_raw_body_opens_its_pipe_with_the_declared_charset(monkeypatch, content_type, opened):
    """The pipe a raw body opens carries its lowercased type and the charset it declared, and no other parameter."""
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'answer'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'ame.parser.dropper_1')

    await asyncio.wait_for(proc._processSingle(_Request([b'caf\xe9'], content_type=content_type)), 5)

    assert client.pipe.await_args.args[2] == opened


@pytest.mark.asyncio
async def test_a_form_file_opens_its_pipe_with_its_declared_charset(monkeypatch):
    """A form file's pipe carries the charset its own part declared."""
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'a'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'ame.parser.dropper_1')
    upload = UploadFile(
        io.BytesIO(b'caf\xe9'),
        filename='notes.txt',
        headers=Headers({'content-type': 'text/plain; charset=windows-1252'}),
    )

    await asyncio.wait_for(proc._send_file(upload, 'notes'), 5)

    assert client.pipe.await_args.args[2] == 'text/plain; charset=windows-1252'


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'content_type, lane',
    [
        # A charset on a lane or tag type rides to the data path, which routes on the bare type
        ('lane/text; charset=utf-8', 'text'),
        ('application/rocketlib-tag; charset=utf-8', 'tag'),
        ('text/plain; charset=ISO-8859-1', 'text'),
    ],
)
async def test_a_declared_charset_never_changes_the_lane_the_body_reaches(monkeypatch, content_type, lane):
    """The type the door opens the pipe with routes to the same lane as the type with no charset."""
    from ai.modules.data.data_conn import DataConn

    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'answer'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'ame.parser.dropper_1')

    await asyncio.wait_for(proc._processSingle(_Request([b'body'], content_type=content_type)), 5)

    # The data path routes the type the pipe was opened with, on a pipeline that reads text
    engine_pipe = MagicMock()
    engine_pipe.getListeners = MagicMock(return_value={'text'})
    assert DataConn._determine_lane(DataConn.__new__(DataConn), client.pipe.await_args.args[2], engine_pipe) == lane


@pytest.mark.asyncio
async def test_a_call_with_no_query_string_hands_no_params(monkeypatch):
    """No query string: the pipe opens with params=None."""
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'answer'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'ame.parser.dropper_1')

    await asyncio.wait_for(proc._processSingle(_Request([b'hello'])), 5)

    assert client.pipe.await_args.kwargs['params'] is None


# ---------------------------------------------------------------------------
# Query-string params take the type their public parameter declares
# ---------------------------------------------------------------------------

#: A node with one parameter of each declared shape, as the engine resolves it:
#: the params descriptors flag the leaves, the leaves carry the item types.
_KNOBS_SCHEMA = {
    'properties': [
        {'name': 'count', 'path': 'count', 'type': 'integer', 'default': 1, 'minimum': 0},
        {'name': 'ratio', 'path': 'ratio', 'type': 'number', 'default': 0.5},
        {'name': 'flag', 'path': 'flag', 'type': 'boolean', 'default': False},
        {'name': 'code', 'path': 'code', 'type': 'string', 'default': 'x'},
        {
            'name': 'tags',
            'path': 'tags',
            'type': 'array',
            'default': [],
            'item': {'name': 'tag', 'path': 'tags[].tag', 'type': 'string'},
        },
        {
            'name': 'ids',
            'path': 'ids',
            'type': 'array',
            'default': [],
            'items': {'type': 'integer', 'minimum': 0},
        },
    ],
    'params': [
        {'field': 'count', 'type': 'integer', 'default': 1, 'minimum': 0, 'tool': True},
        {'field': 'ratio', 'type': 'number', 'default': 0.5, 'tool': True},
        {'field': 'flag', 'type': 'boolean', 'default': False, 'tool': True},
        {'field': 'code', 'type': 'string', 'default': 'x', 'tool': True},
        {'field': 'tags', 'type': 'array', 'default': [], 'tool': True},
        {'field': 'ids', 'type': 'array', 'default': [], 'tool': True},
    ],
}

#: The pipeline's parameters map: public name -> nodeId.configKey.
_KNOBS_MAP = {name: f'knobs_1.{name}' for name in ('count', 'ratio', 'flag', 'code', 'tags', 'ids')}


@pytest.fixture
def knobs(monkeypatch):
    """A pipeline exposing the knobs node's parameters, resolved through the real config resolver."""
    import rocketlib

    from ai.common import node_config

    # The resolver answers from the knobs schema, as the engine's catalog would
    monkeypatch.setattr(
        node_config, 'resolve_node_config', lambda provider, config: rocketlib.resolveConfig(_KNOBS_SCHEMA, config)
    )
    return {
        'schema': 2,
        'components': [{'id': 'knobs_1', 'provider': 'knobs', 'config': {}}],
        'parameters': dict(_KNOBS_MAP),
    }


async def _door_params(monkeypatch, pipeline, query):
    """
    Drive ``task_Data`` with ``query`` against ``pipeline``.

    The loopback client answers ``interfaces()`` with the pipeline's declared
    parameters (``describe_parameters``, what the server answers), so the door
    reads the same declaration the server holds.

    Returns:
        ``(params handed to the request or None, response body, fake client)``.
    """
    from ai.common.parameters import describe_parameters
    from ai.modules.task_http import task_data as task_data_mod

    # A connected loopback client whose interfaces() is the server's answer
    fake_client = MagicMock()
    fake_client.connect = AsyncMock()
    fake_client.disconnect = AsyncMock()
    fake_client.debug_message = MagicMock()
    fake_client.interfaces = AsyncMock(return_value={'parameters': describe_parameters(pipeline)})
    monkeypatch.setattr(task_data_mod, 'RocketRideClient', MagicMock(return_value=fake_client))
    handed = {}

    class _CaptureProc(RequestProcessing):
        """Records the params the door hands the request."""

        def __init__(self, client, address, params=None):
            super().__init__(client, address, params)
            handed['params'] = params

        async def process(self, request):
            return task_data_mod.response({'objectsCompleted': 0, 'objectsRequested': 0})

    # The request the door receives: the knobs address, the query under test
    monkeypatch.setattr(task_data_mod, 'RequestProcessing', _CaptureProc)
    request = _door_request('acme.knobs.webhook_1', SimpleNamespace(auth='rr_x', endpoints=None))
    request.query_params = QueryParams(query)
    result = await task_Data(request, authorization='Bearer rr_x')
    return handed.get('params'), result.body.decode(), fake_client


def _admitted(pipeline, params):
    """What the data open's value check makes of ``params`` (the DAP side's own validation)."""
    from ai.common.parameters import resolve_call_params

    return resolve_call_params(pipeline, pipeline['parameters'], params)


@pytest.mark.asyncio
async def test_query_text_takes_the_declared_scalar_type(monkeypatch, knobs):
    """?count=5&ratio=0.25&flag=true&code=007: integer, number and boolean convert; text stays text."""
    params, _, _ = await _door_params(monkeypatch, knobs, 'count=5&ratio=0.25&flag=true&code=007')
    assert params == {'count': 5, 'ratio': 0.25, 'flag': True, 'code': '007'}
    # The open's value check admits every one of them
    per_node, errors = _admitted(knobs, params)
    assert errors == [] and per_node == {'knobs_1': {'count': 5, 'ratio': 0.25, 'flag': True, 'code': '007'}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('text', 'value'),
    [('true', True), ('TRUE', True), ('1', True), ('yes', True), ('on', True)]
    + [('false', False), ('0', False), ('no', False), ('off', False)],
)
async def test_a_boolean_parameter_reads_every_form_of_true_and_false(monkeypatch, knobs, text, value):
    """The forms rocketlib's coercion reads as a boolean, in any case."""
    params, _, _ = await _door_params(monkeypatch, knobs, f'flag={text}')
    assert params == {'flag': value}


@pytest.mark.asyncio
async def test_a_whole_number_on_a_number_parameter_is_a_number(monkeypatch, knobs):
    """?ratio=2 is the number 2, which the number leaf admits."""
    params, _, _ = await _door_params(monkeypatch, knobs, 'ratio=2')
    assert params == {'ratio': 2}
    assert _admitted(knobs, params)[1] == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('query', 'expected'),
    [
        ('tags=a&tags=b', {'tags': ['a', 'b']}),
        ('tags=a', {'tags': ['a']}),
        ('ids=3&ids=1&ids=2', {'ids': [3, 1, 2]}),
        ('ids=7', {'ids': [7]}),
    ],
)
async def test_every_occurrence_of_a_list_parameter_is_one_item_in_order(monkeypatch, knobs, query, expected):
    """A repeated key forms the list; each item takes the list's declared item type."""
    params, _, _ = await _door_params(monkeypatch, knobs, query)
    assert params == expected
    assert _admitted(knobs, params)[1] == []


@pytest.mark.asyncio
async def test_text_that_does_not_parse_stays_text_and_the_value_check_refuses_it(monkeypatch, knobs):
    """?count=five reaches the open as text, which refuses it with the validator's own message."""
    params, _, _ = await _door_params(monkeypatch, knobs, 'count=five&ids=1&ids=x')
    assert params == {'count': 'five', 'ids': [1, 'x']}
    _, errors = _admitted(knobs, params)
    reasons = {error['name']: error['reason'] for error in errors}
    assert reasons['count'] == '"count" expects integer, got str'
    assert reasons['ids'] == '"ids[1]" expects integer, got str'


@pytest.mark.asyncio
async def test_a_repeated_key_on_a_single_value_parameter_is_refused_by_name(monkeypatch, knobs):
    """?count=1&count=2 is refused at the door, naming the parameter; no value silently wins."""
    params, body, _ = await _door_params(monkeypatch, knobs, 'count=1&count=2')
    assert params is None
    assert 'Error' in body and "'count'" in body and 'list' in body


@pytest.mark.asyncio
async def test_an_empty_value_on_a_typed_parameter_is_no_value(monkeypatch, knobs):
    """?flag=&count=&ids=: no value for a number or a boolean; text keeps the empty string."""
    params, _, _ = await _door_params(monkeypatch, knobs, 'flag=&count=&ids=&code=&tags=')
    assert params == {'ids': [], 'code': '', 'tags': ['']}


@pytest.mark.asyncio
async def test_a_name_that_is_not_a_declared_parameter_goes_to_the_open_as_text(monkeypatch, knobs):
    """An undeclared name is handed on as text; the open's name check is the one that refuses it."""
    params, _, _ = await _door_params(monkeypatch, knobs, 'nope=5&count=2')
    assert params == {'nope': '5', 'count': 2}


@pytest.mark.asyncio
async def test_a_call_without_a_query_string_never_asks_for_the_declaration(monkeypatch, knobs):
    """No query string: no interfaces() round trip, and no params."""
    params, _, client = await _door_params(monkeypatch, knobs, '')
    assert params == {}
    client.interfaces.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['teamId', 'runKind', 'auth', 'token'])
async def test_a_reserved_name_is_refused_before_any_connection(monkeypatch, knobs, name):
    """The reserved names are never parameters, whatever the pipeline declares."""
    params, body, client = await _door_params(monkeypatch, knobs, f'{name}=x&count=1')
    assert params is None and 'Error' in body and name in body
    client.connect.assert_not_awaited()


def test_the_dap_path_still_refuses_a_string_for_an_integer(knobs):
    """An SDK caller sends typed values: '5' for an integer is refused there, never converted."""
    per_node, errors = _admitted(knobs, {'count': '5'})
    assert per_node == {}
    assert errors == [{'name': 'count', 'reason': '"count" expects integer, got str'}]


@pytest.mark.asyncio
async def test_send_stream_sizes_a_chunked_or_negative_length_body_by_its_bytes(monkeypatch):
    """A body with no usable Content-Length (absent or negative) opens with its real size, never Entry's 0."""
    from ai.modules.task_http import task_data as task_data_mod

    monkeypatch.setattr(
        task_data_mod,
        'getObject',
        lambda filename=None: SimpleNamespace(objectId='oid', size=0, storeSize=0, toDict=lambda: {'objectId': 'oid'}),
    )

    pipe = _FakePipe(result={'data': b'ok'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.media.webhook_1')

    req_chunked = _Request([b'abc', b'de'], content_type='image/png')
    req_chunked.headers['Transfer-Encoding'] = 'chunked'
    _, _, obj = await asyncio.wait_for(proc._send_stream(req_chunked), 5)
    assert client.pipe.await_args.args[1]['size'] == 5
    assert obj.size == 5
    assert obj.storeSize == 5

    req_negative = _Request([b'abc'], content_type='image/png')
    req_negative.headers['Content-Length'] = '-1'
    _, _, obj = await asyncio.wait_for(proc._send_stream(req_negative), 5)
    assert client.pipe.await_args.args[1]['size'] == 3
    assert obj.size == 3

    # Explicit Content-Length (including 0) is still forwarded
    req_zero = _Request([], content_type='image/png')
    req_zero.headers['Content-Length'] = '0'
    await asyncio.wait_for(proc._send_stream(req_zero), 5)
    assert client.pipe.await_args.args[1]['size'] == 0


@pytest.mark.asyncio
async def test_send_file_omits_size_when_upload_size_is_none(monkeypatch):
    """Multipart uploads with unknown UploadFile.size omit size instead of passing None."""
    _stub_objects(monkeypatch)
    pipe = _FakePipe(result={'data': b'a'})
    client = _make_client()
    client.pipe = AsyncMock(return_value=_SdkPipeCM(pipe))
    proc = RequestProcessing(client, 'acme.media.webhook_1')
    upload = UploadFile(io.BytesIO(b'abc'), filename='dot.png', size=None)

    await asyncio.wait_for(proc._send_file(upload, 'f'), 5)
    assert 'size' not in client.pipe.await_args.args[1]


@pytest.mark.asyncio
async def test_oss_authenticate_headless_skips_registry_scans(monkeypatch):
    """R02-C07-01-b1: headless HTTP auth validates credentials without assembling apps or desktop tiles."""
    from ai.account.oss import Account

    monkeypatch.setenv('RR_APIKEY', 'rr_secret')
    acct = Account.__new__(Account)
    acct._assemble_apps = AsyncMock(side_effect=AssertionError('must not scan apps'))
    acct.desktop_pipe_tiles = AsyncMock(side_effect=AssertionError('must not scan desktop tiles'))

    info = await acct.authenticate_headless('rr_secret')
    assert info.userId == 'local'
    assert info.apps == []
    acct._assemble_apps.assert_not_awaited()
    acct.desktop_pipe_tiles.assert_not_awaited()
    assert await acct.authenticate_headless('wrong') == (401, 'Invalid API key')


@pytest.mark.asyncio
async def test_loopback_auth_handoff_is_single_use_and_rejects_forged_tokens(monkeypatch):
    """R02-C07-01-b1: WebServer loopback handoff avoids double auth, cannot be replayed, and rejects forged prefixes."""
    from ai.web.server import WebServer

    server = WebServer.__new__(WebServer)
    server._authenticators = []
    server._loopback_tokens = {}
    server.account = SimpleNamespace(authenticate=AsyncMock(side_effect=AssertionError('must not re-authenticate')))

    info = SimpleNamespace(userId='u1', auth='rr_real_key', endpoints=['acme.bot.*'])
    token = server.mint_loopback_auth(info)
    assert token.startswith(WebServer._LOOPBACK_AUTH_PREFIX)

    # First consumption returns the exact AccountInfo without re-authenticating
    assert await server.authenticate_credential(token) is info
    # Replay is rejected with 401
    assert await server.authenticate_credential(token) == (401, 'Invalid authorization provided')
    # Forged loopback-prefixed token is rejected with 401 (never falls through to keyless OSS)
    assert await server.authenticate_credential(f'{WebServer._LOOPBACK_AUTH_PREFIX}forged') == (
        401,
        'Invalid authorization provided',
    )
    # Revoked token cannot be consumed
    token2 = server.mint_loopback_auth(info)
    server.revoke_loopback_auth(token2)
    assert await server.authenticate_credential(token2) == (401, 'Invalid authorization provided')
    # Expired token cannot be consumed
    token3 = server.mint_loopback_auth(info)
    server._loopback_tokens[token3] = (info, 0.0)
    assert await server.authenticate_credential(token3) == (401, 'Invalid authorization provided')

    # task_Data mints a loopback token for a WebServer and revokes it in finally if connect() fails
    from ai.modules.task_http import task_data as task_data_mod

    seen_auths = []

    def fake_client_cls(uri, auth):
        seen_auths.append(auth)
        c = MagicMock()
        c.connect = AsyncMock(side_effect=RuntimeError('boom'))
        c.disconnect = AsyncMock()
        return c

    monkeypatch.setattr(task_data_mod, 'RocketRideClient', fake_client_cls)
    server.get_port = MagicMock(return_value=9999)
    req = MagicMock()
    req.app.state.server = server
    req.state.account = info
    req.path_params = {'address': 'acme.bot'}
    req.query_params = QueryParams('')
    req.headers = {'Content-Type': 'text/plain'}
    await task_Data(req, authorization='Bearer rr_real_key')
    assert len(seen_auths) == 1 and seen_auths[0].startswith(WebServer._LOOPBACK_AUTH_PREFIX)
    assert seen_auths[0] not in server._loopback_tokens


@pytest.mark.asyncio
async def test_concurrent_task_data_burst_stays_below_unauthed_cap(monkeypatch):
    """A burst of HTTP-door calls queues connect/disconnect handshakes below the per-IP unauthenticated cap."""
    from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP
    from ai.modules.task_http import task_data as task_data_mod

    in_flight = 0
    peak = 0

    async def _hold_slot() -> None:
        nonlocal in_flight, peak
        if in_flight >= CONST_MAX_UNAUTHED_CONNS_PER_IP:
            raise ConnectionError('server rejected WebSocket connection: HTTP 403')
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            for _ in range(3):
                await asyncio.sleep(0)
        finally:
            in_flight -= 1

    def _make_client(**_kwargs):
        client = MagicMock()
        client.connect = AsyncMock(side_effect=_hold_slot)
        client.disconnect = AsyncMock(side_effect=_hold_slot)
        return client

    class _OkProc(RequestProcessing):
        async def process(self, request):
            return task_data_mod.response({'objectsCompleted': 1, 'objectsRequested': 1})

    monkeypatch.setattr(task_data_mod, 'RocketRideClient', _make_client)
    monkeypatch.setattr(task_data_mod, 'RequestProcessing', _OkProc)

    def _req():
        req = MagicMock()
        req.app.state.server.get_port = MagicMock(return_value=9999)
        req.state.account = SimpleNamespace(auth='ak_x', endpoints=None)
        req.path_params = {'address': 'acme.docBrain.parsePDF'}
        req.query_params = QueryParams('')
        req.headers = {'Content-Type': 'text/plain'}
        return req

    total = CONST_MAX_UNAUTHED_CONNS_PER_IP + 5
    results = await asyncio.gather(*(task_Data(_req(), authorization='Bearer ak_x') for _ in range(total)))

    assert all('OK' in (r.body.decode() if hasattr(r, 'body') else str(r)) for r in results)
    from ai.common.handshake_gate import MAX_CONCURRENT_HANDSHAKES

    assert peak <= MAX_CONCURRENT_HANDSHAKES < CONST_MAX_UNAUTHED_CONNS_PER_IP


@pytest.mark.asyncio
async def test_handshake_gate_is_shared_with_mcp():
    """HTTP-door and MCP share the exact same per-loop handshake semaphore."""
    from ai.modules.mcp import engine as mcp_engine
    from ai.modules.task_http import task_data as task_data_mod

    assert task_data_mod.handshake_gate() is mcp_engine.handshake_gate()


@pytest.mark.asyncio
@pytest.mark.parametrize('exc_cls', [ConnectionError, asyncio.CancelledError])
async def test_connected_client_disconnects_inside_gate_on_connect_error(monkeypatch, exc_cls):
    """Failed or cancelled connect() disconnects once before releasing the gate slot."""
    from ai.modules.task_http import task_data as task_data_mod

    gate = asyncio.Semaphore(1)
    monkeypatch.setattr(task_data_mod, 'handshake_gate', lambda: gate)
    events: list[str] = []
    client = MagicMock()

    async def _connect():
        events.append('connect')
        raise exc_cls('boom')

    async def _disconnect():
        assert gate.locked()
        events.append('disconnect')

    client.connect = AsyncMock(side_effect=_connect)
    client.disconnect = AsyncMock(side_effect=_disconnect)

    async def _run():
        async with task_data_mod._connected_client(client):
            events.append('body')

    with pytest.raises(exc_cls):
        await _run()

    assert events == ['connect', 'disconnect']
    assert not gate.locked()


@pytest.mark.asyncio
async def test_connected_client_cancel_while_waiting_on_gate(monkeypatch):
    """Cancelling before connect's gate skips disconnect; cancelling on exit still closes without over-releasing."""
    from ai.modules.task_http import task_data as task_data_mod

    gate = asyncio.Semaphore(1)
    monkeypatch.setattr(task_data_mod, 'handshake_gate', lambda: gate)

    # 1. Cancelled while waiting to enter connect's gate -> no connect/disconnect.
    c1 = MagicMock(connect=AsyncMock(), disconnect=AsyncMock())
    async with gate:

        async def _enter():
            async with task_data_mod._connected_client(c1):
                pass

        t1 = asyncio.create_task(_enter())
        await asyncio.sleep(0)
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
    c1.connect.assert_not_awaited()
    c1.disconnect.assert_not_awaited()

    # 2. Cancelled while waiting to enter disconnect's gate -> still closes, gate stays locked.
    c2 = MagicMock(connect=AsyncMock(), disconnect=AsyncMock())
    entered = asyncio.Event()
    release_body = asyncio.Event()

    async def _use():
        async with task_data_mod._connected_client(c2):
            entered.set()
            await release_body.wait()

    t2 = asyncio.create_task(_use())
    await entered.wait()
    async with gate:
        release_body.set()
        await asyncio.sleep(0)
        t2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t2
        assert gate.locked()
    c2.disconnect.assert_awaited_once()
