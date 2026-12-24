"""
The task's channel to the engine, end to end over a loopback socket (T1a).

The task side is a real ``WebServer`` with the ``data`` module, served on
its own loop thread the way ``node.py`` does it; the engine side is a real
``TaskEngine.TaskData`` opened with ``TaskEngine._dial``. Requests go from the task
through ``task_channel`` (from another thread, as in production) to a
handler registered on the engine side, and back.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import time
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import ai.account
from ai.account.base import OutOfCreditsError
from ai.common.dap import TransportWebSocket
from ai.modules.data import channel as channel_module
from ai.modules.data import data_server
from ai.modules.data.channel import ChannelError, ChannelUnavailable, TaskChannel, task_channel
from ai.modules.data.data_conn import DataConn
from ai.modules.task import task_channel as registry
from ai.modules.task import task_engine
from ai.modules.task.task_channel import (
    ChannelRefused,
    ChannelReply,
    register_channel_command,
    unregister_channel_command,
)
from ai.modules.task.task_engine import TaskEngine
from ai.node import _channel_authenticator

TOKEN = 'run-token'
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
CHUNK = channel_module.CONST_CHANNEL_CHUNK


# ---------------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------------


class TaskSide:
    """A task's web server on a real port, served on its own loop thread."""

    def __init__(self):
        """Build the server; ``start`` binds it."""
        from ai.web import WebServer

        self.closed: list = []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.server = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False, standardEndpoints=False)
        self.server.add_authenticator(_channel_authenticator(HASH))
        self.server.use('data', {'token_sha256': HASH, 'on_closed': self.closed.append})
        self.port = None
        self.future = None

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def start(self):
        """Serve and wait for a bound listener; bind ``task_channel`` to the loop."""
        self.thread.start()
        self.future = asyncio.run_coroutine_threadsafe(self.server.serve(), self.loop)
        deadline = time.monotonic() + 10
        while not getattr(self.server.server, 'started', False):
            if self.future.done():
                self.future.result()
            assert time.monotonic() < deadline, 'listener never came up'
            time.sleep(0.01)
        self.port = self.server.server.servers[0].sockets[0].getsockname()[1]
        task_channel.bind(self.loop)
        return self

    def stop(self):
        """Stop serving and the loop; unbind ``task_channel``."""
        self.server.stop()
        try:
            self.future.result(timeout=5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        task_channel.reset()

    def on_loop(self, coro):
        """Run ``coro`` on the task's loop, blocking this thread; for sync tests only."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(10)

    def run(self, coro):
        """Run ``coro`` on the task's loop; awaitable, so the engine's loop keeps turning."""
        return asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, self.loop))

    def http(self, path, bearer=None):
        """GET ``path`` on the task's server; return the status code."""
        request = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}')
        if bearer is not None:
            request.add_header('Authorization', f'Bearer {bearer}')
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status
        except urllib.error.HTTPError as e:
            return e.code


@pytest.fixture
def task_side():
    """The task's server, started and stopped around a test."""
    side = TaskSide().start()
    yield side
    side.stop()


def _engine_task(port):
    """The engine-side ``Task`` with what ``_dial`` and the request path consult."""
    t = TaskEngine.__new__(TaskEngine)
    t.id = 'task-1'
    t.shared = False
    # No control holds it: a caller-less binding is nobody's (binding_control)
    t._holds = {}
    t._is_terminating = False
    t._data_lock = asyncio.Lock()
    t._data_client = None
    t._data_token = TOKEN
    t._launch = SimpleNamespace(address=f'127.0.0.1:{port}', returncode=None)
    t.debug_message = MagicMock()
    TaskEngine._reset_channel_state(t)
    return t


async def _connect(task_side, task=None):
    """Dial the task from the engine side and return ``(task, client)`` once the task holds the connection."""
    task = task or _engine_task(task_side.port)
    old = task_channel._conn
    client = await TaskEngine._dial(task)
    task._data_client = client
    task._data_connected.set()
    # The handshake completes before the task's on_connected attaches the connection
    for _ in range(500):
        if task_channel._conn is not None and task_channel._conn is not old:
            break
        await asyncio.sleep(0.01)
    return task, client


@pytest.fixture
def commands():
    """Register handlers for a test and restore the registry after."""
    saved = {}

    def add(name, handler, phase='run', **options):
        if name not in saved:
            saved[name] = registry._commands.get(name)
        register_channel_command(name, handler, phase, **options)

    yield add
    for name, prior in saved.items():
        if prior is None:
            unregister_channel_command(name)
        else:
            registry._commands[name] = prior


async def echo(task, arguments, data):
    """Return the arguments and payload as sent."""
    return ChannelReply(body={'echo': arguments, 'task': task.id}, data=data)


async def until(condition, timeout=5):
    """Wait for ``condition()`` to hold, polling, never for a fixed delay."""
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, 'the condition never held'
        await asyncio.sleep(0.01)


def ask(*args, **kwargs):
    """Call ``task_channel.request_sync`` from a worker thread, as a node would."""
    return asyncio.to_thread(task_channel.request_sync, *args, **kwargs)


# ---------------------------------------------------------------------------
# Round trips
# ---------------------------------------------------------------------------


async def test_round_trip_with_body_and_bytes_both_ways(task_side, commands):
    commands('echo', echo)
    task, client = await _connect(task_side)

    reply = await ask('echo', {'x': 1}, data=b'ping')

    assert reply.body == {'echo': {'x': 1}, 'task': 'task-1'}
    assert reply.data == b'ping'
    await client.disconnect()


async def test_request_before_the_engine_connects_waits_for_it(task_side, commands):
    commands('echo', echo)
    pending = asyncio.ensure_future(ask('echo', {'n': 2}))
    await until(lambda: task_channel._connected._waiters)  # the request waits for the connection
    assert not pending.done()

    task, client = await _connect(task_side)
    reply = await pending
    assert reply.body['echo'] == {'n': 2}
    await client.disconnect()


async def test_request_without_a_connection_times_out(task_side, monkeypatch):
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_CONNECT_TIMEOUT', 0.1)
    with pytest.raises(ChannelUnavailable, match='has not connected'):
        await ask('echo')


async def test_request_without_a_server_fails_at_once():
    unbound = TaskChannel()
    with pytest.raises(ChannelUnavailable, match='no data channel'):
        await unbound.request('echo')
    with pytest.raises(ChannelUnavailable):
        unbound.request_sync('echo')


@pytest.mark.full
def test_request_sync_gives_up_when_the_server_loop_never_runs_it(monkeypatch):
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_CONNECT_TIMEOUT', 0.05)
    stalled = TaskChannel()
    loop = asyncio.new_event_loop()
    stalled.bind(loop)

    try:
        started = time.monotonic()
        with pytest.raises(ChannelError, match='timeout'):
            stalled.request_sync('echo', timeout=0.05)
        # The call gives up after the patched 0.05 s; 15 s is half the unpatched 30 s a wrong wait would take
        assert time.monotonic() - started < 15
    finally:
        # The loop was handed the request and never ran it. Let it take the
        # queued call now: it finds the request cancelled and drops it, so the
        # request's coroutine is closed here instead of being collected
        # unawaited during a later test.
        loop.run_until_complete(asyncio.sleep(0.01))
        loop.close()


def test_request_sync_on_the_servers_own_loop_is_refused(task_side):
    async def on_loop():
        return task_channel.request_sync('echo')

    with pytest.raises(RuntimeError, match='deadlock'):
        task_side.on_loop(on_loop())


async def test_request_data_larger_than_a_chunk_is_refused_locally(task_side):
    with pytest.raises(ValueError, match='one chunk'):
        await task_channel.request('echo', data=b'x' * (CHUNK + 1))


# ---------------------------------------------------------------------------
# The engine's rules
# ---------------------------------------------------------------------------


async def test_unregistered_command_is_refused_without_a_handler(task_side, commands):
    called = []

    async def handler(task, arguments, data):
        called.append(arguments)
        return ChannelReply()

    commands('allowed', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError, match='not allowed'):
        await ask('on_disconnected')
    assert called == []
    await client.disconnect()


async def test_startup_command_is_refused_once_startup_is_over(task_side, commands):
    commands('node.resolve', echo, 'startup')
    task, client = await _connect(task_side)

    assert (await ask('node.resolve', {'names': []})).body['echo'] == {'names': []}
    TaskEngine._on_channel_signal(task, '2', None)
    with pytest.raises(ChannelError, match='closed'):
        await ask('node.resolve', {'names': []})
    # Only a new run reopens it
    TaskEngine._on_channel_signal(task, '1', None)
    with pytest.raises(ChannelError, match='closed'):
        await ask('node.resolve', {'names': []})
    await client.disconnect()


async def test_handler_exception_reaches_the_task_without_details(task_side, commands):
    async def handler(task, arguments, data):
        raise ValueError('the secret path')

    commands('boom', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError) as info:
        await ask('boom')
    assert info.value.message == 'internal error'
    assert 'secret' not in str(info.value)
    await client.disconnect()


async def test_handler_refusal_reaches_the_task_verbatim(task_side, commands):
    async def handler(task, arguments, data):
        raise ChannelRefused('forbidden')

    commands('node.fetch', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError, match='forbidden'):
        await ask('node.fetch', {'id': 'x'})
    await client.disconnect()


async def test_handler_refusal_already_prefixed_with_command_is_not_doubled(task_side, commands):
    async def handler(task, arguments, data):
        raise ChannelRefused('credential.get: not_declared: the node does not declare this credential type')

    commands('credential.get', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError) as info:
        await ask('credential.get', {'node': 'n1', 'type': 'openai'})
    assert str(info.value) == 'credential.get: not_declared: the node does not declare this credential type'
    await client.disconnect()


async def test_hung_handler_is_cut_by_the_timeout(task_side, commands, monkeypatch):
    monkeypatch.setattr(registry, 'CONST_CHANNEL_HANDLER_TIMEOUT', 0.1)

    async def handler(task, arguments, data):
        await asyncio.sleep(5)

    commands('slow', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError, match='timeout'):
        await ask('slow')
    await client.disconnect()


def _stalled_store_handler(lock, entered, release):
    """A handler that, holding ``lock``, waits in an operation that must finish (``run_to_end``) until ``release``; the operation then fails."""
    from ai.account.store import run_to_end

    async def operation():
        # A commit the backend stalls on, failing once it moves
        entered.set()
        await release.wait()
        raise OSError('the backend failed after the deadline')

    async def handler(task, arguments, data):
        async with lock:
            await run_to_end(operation())
        return ChannelReply(body={'ok': True})

    return handler


@pytest.mark.full
async def test_by_default_a_handler_past_its_deadline_is_answered_once_it_has_ended(task_side, commands, monkeypatch):
    """Every command not registered outlives_deadline: the timeout comes only after the handler's cleanup, as always."""
    monkeypatch.setattr(registry, 'CONST_CHANNEL_HANDLER_TIMEOUT', 0.1)
    lock, entered, release = asyncio.Lock(), threading.Event(), asyncio.Event()
    commands('stall', _stalled_store_handler(lock, entered, release))
    task, client = await _connect(task_side)

    asking = asyncio.ensure_future(ask('stall', timeout=10))
    await until(entered.is_set)
    await asyncio.sleep(0.5)
    # Past the deadline, but the handler is still in its operation: no answer yet
    assert not asking.done() and lock.locked()
    release.set()
    with pytest.raises(ChannelError, match='timeout'):
        await asking
    assert not lock.locked()
    await client.disconnect()


@pytest.mark.full
async def test_a_handler_past_its_deadline_in_an_operation_that_must_finish_frees_its_request(
    task_side, commands, monkeypatch
):
    """An outlives_deadline command: the task gets its timeout at the deadline and the in-flight slot is free; the operation runs on holding its lock, and its failure is logged."""
    import rocketlib

    monkeypatch.setattr(registry, 'CONST_CHANNEL_HANDLER_TIMEOUT', 0.1)
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_MAX_INFLIGHT', 1)
    logged = []
    monkeypatch.setattr(rocketlib, 'debug', lambda *message: logged.append(message))
    lock, entered, release = asyncio.Lock(), threading.Event(), asyncio.Event()
    commands('stall', _stalled_store_handler(lock, entered, release), outlives_deadline=True)
    commands('echo', echo)
    task, client = await _connect(task_side)

    # 1. Answered at the deadline, not when the backend returns
    started = time.monotonic()
    with pytest.raises(ChannelError, match='timeout'):
        await ask('stall', timeout=60)
    # The reply came at the 0.1 s deadline, far below the client's own 60 s timeout
    assert time.monotonic() - started < 30
    assert entered.is_set() and lock.locked()

    # 2. The only in-flight slot is free: the next request is answered, while the operation still holds its lock
    reply = await ask('echo', {'x': 1})
    assert reply.body['echo'] == {'x': 1}
    assert lock.locked()

    # 3. The operation ends: its lock goes, and its failure is in the log
    release.set()
    await until(lambda: not lock.locked())
    await until(lambda: any('the backend failed after the deadline' in str(line) for line in logged))
    await client.disconnect()


async def test_a_task_with_as_many_handlers_finishing_as_allowed_is_told_busy(task_side, commands, monkeypatch):
    """CONST_CHANNEL_MAX_OUTLIVING per task: past it an outlives_deadline command is refused busy, in words; other commands are answered; once one ends, room again."""
    monkeypatch.setattr(registry, 'CONST_CHANNEL_HANDLER_TIMEOUT', 0.1)
    monkeypatch.setattr(registry, 'CONST_CHANNEL_MAX_OUTLIVING', 2)
    locks = [asyncio.Lock() for _ in range(3)]
    entered = [threading.Event() for _ in range(3)]
    release = asyncio.Event()
    for n in range(3):
        commands(f'stall{n}', _stalled_store_handler(locks[n], entered[n], release), outlives_deadline=True)
    commands('echo', echo)
    task, client = await _connect(task_side)

    # 1. Two answered timeout, both still finishing
    for n in range(2):
        with pytest.raises(ChannelError, match='timeout'):
            await ask(f'stall{n}', timeout=10)
    assert len(registry._outliving[task]) == 2

    # 2. A third is refused before it starts, in words; a command that cannot outlive its request is still answered
    with pytest.raises(ChannelError, match=r'busy: 2 earlier file operations of this task are still finishing'):
        await ask('stall2', timeout=10)
    assert not entered[2].is_set()
    assert (await ask('echo', {'x': 1})).body['echo'] == {'x': 1}

    # 3. They end: room again (the third runs now; its operation, released, fails at once)
    release.set()
    await until(lambda: not registry._outliving[task])
    with pytest.raises(ChannelError, match='internal error'):
        await ask('stall2', timeout=10)
    assert entered[2].is_set()
    await client.disconnect()


async def test_requests_over_the_in_flight_cap_get_busy(task_side, commands, monkeypatch):
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_MAX_INFLIGHT', 1)
    entered, release = threading.Event(), asyncio.Event()

    async def handler(task, arguments, data):
        entered.set()
        await release.wait()
        return ChannelReply(body={'ok': True})

    commands('hold', handler)
    task, client = await _connect(task_side)

    first = asyncio.ensure_future(ask('hold'))
    await until(entered.is_set)
    with pytest.raises(ChannelError, match='busy'):
        await ask('hold')
    release.set()
    assert (await first).body == {'ok': True}
    await client.disconnect()


async def test_concurrent_requests_queue_behind_the_in_flight_cap(task_side, commands, monkeypatch):
    """When both sides share CONST_CHANNEL_MAX_INFLIGHT, bursts queue instead of failing busy."""
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_MAX_INFLIGHT', 2)
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_MAX_INFLIGHT', 2)
    active = 0
    peak = 0

    async def slow(task, arguments, data):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return ChannelReply(body={'n': arguments['n']})

    commands('slow', slow)
    task, client = await _connect(task_side)

    replies = await asyncio.gather(*(ask('slow', {'n': i}) for i in range(12)))
    assert [r.body['n'] for r in replies] == list(range(12))
    assert peak <= 2
    await client.disconnect()


async def test_request_waiting_past_timeout_for_a_slot_gets_busy(task_side, commands, monkeypatch):
    """A queued caller that waits its whole timeout without getting a slot fails busy."""
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_MAX_INFLIGHT', 1)
    monkeypatch.setattr(task_engine, 'CONST_CHANNEL_MAX_INFLIGHT', 1)
    entered, release = threading.Event(), asyncio.Event()

    async def handler(task, arguments, data):
        entered.set()
        await release.wait()
        return ChannelReply(body={'ok': True})

    commands('hold', handler)
    task, client = await _connect(task_side)

    first = asyncio.ensure_future(ask('hold'))
    await until(entered.is_set)
    with pytest.raises(ChannelError, match='busy'):
        await ask('hold', timeout=0.05)
    release.set()
    assert (await first).body == {'ok': True}
    assert (await ask('hold')).body == {'ok': True}
    await client.disconnect()


async def test_requests_after_termination_are_refused(task_side, commands):
    commands('echo', echo)
    task, client = await _connect(task_side)
    task._is_terminating = True

    with pytest.raises(ChannelError, match='closed'):
        await ask('echo')
    await client.disconnect()


async def test_engine_and_task_requests_with_the_same_seq_both_get_answered(task_side, commands):
    """Both sides start their seq at 1; neither response may land on the other's future."""
    engine_reply = {}

    async def handler(task, arguments, data):
        # The task's request (seq 1) is in flight while the engine sends its own seq 1
        engine_reply['response'] = await client.dap_request('rrext_whoami', {})
        return ChannelReply(body={'answered': True})

    commands('nested', handler)
    task, client = await _connect(task_side)

    reply = await ask('nested')

    assert reply.body == {'answered': True}
    assert engine_reply['response']['success'] is True
    assert not client.did_fail(engine_reply['response'])
    await client.disconnect()


# ---------------------------------------------------------------------------
# Chunks
# ---------------------------------------------------------------------------


PAYLOAD = bytes(range(256)) * (2 * CHUNK // 256 + 1234)


def _spy_frames(client):
    """Record the binary size of every frame the engine sends on ``client``."""
    sizes = []
    original = client._transport.send

    async def send(message):
        sizes.append(len((message.get('arguments') or {}).get('data') or b''))
        await original(message)

    client._transport.send = send
    return sizes


@pytest.mark.parametrize('kind', ['bytes', 'path', 'iterator'])
async def test_large_reply_arrives_in_chunks_byte_for_byte(task_side, commands, tmp_path, kind):
    path = tmp_path / 'bundle.bin'
    path.write_bytes(PAYLOAD)

    async def pieces():
        for start in range(0, len(PAYLOAD), 700_001):
            yield PAYLOAD[start : start + 700_001]

    sources = {'bytes': lambda: PAYLOAD, 'path': lambda: str(path), 'iterator': pieces}

    async def handler(task, arguments, data):
        return ChannelReply(body={'kind': kind}, data=sources[kind]())

    commands('big', handler)
    task, client = await _connect(task_side)
    sizes = _spy_frames(client)

    reply = await ask('big')
    assert reply.data == PAYLOAD
    assert reply.body['kind'] == kind
    assert max(sizes) <= CHUNK
    assert len([s for s in sizes if s]) >= 3

    sink = io.BytesIO()
    reply = await ask('big', sink=sink)
    assert reply.data is None
    assert sink.getvalue() == PAYLOAD
    await client.disconnect()


async def test_small_reply_goes_to_the_sink_too(task_side, commands):
    commands('echo', echo)
    task, client = await _connect(task_side)
    sink = io.BytesIO()

    reply = await ask('echo', data=b'tiny', sink=sink)
    assert reply.data is None
    assert sink.getvalue() == b'tiny'
    await client.disconnect()


async def test_reply_too_large_for_memory_needs_a_sink(task_side, commands, monkeypatch):
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_MAX_INLINE', 10)

    async def handler(task, arguments, data):
        return ChannelReply(data=PAYLOAD)

    commands('big', handler)
    task, client = await _connect(task_side)

    with pytest.raises(ChannelError, match='use sink'):
        await ask('big')
    sink = io.BytesIO()
    await ask('big', sink=sink)
    assert sink.getvalue() == PAYLOAD
    await client.disconnect()


async def test_engine_request_completes_while_a_transfer_is_running(task_side, commands):
    flowing, gate = threading.Event(), asyncio.Event()

    async def trickle():
        yield b'z' * CHUNK
        flowing.set()
        await gate.wait()
        yield b'z' * CHUNK

    async def handler(task, arguments, data):
        return ChannelReply(data=trickle())

    commands('big', handler)
    task, client = await _connect(task_side)

    transfer = asyncio.ensure_future(ask('big', sink=io.BytesIO()))
    await until(flowing.is_set)
    # The transfer is parked on `gate`, so this answers only if the request is not queued behind it
    response = await asyncio.wait_for(client.dap_request('rrext_whoami', {}), timeout=60)
    assert response['success'] is True
    assert not transfer.done()
    gate.set()
    await transfer
    await client.disconnect()


@pytest.mark.full
async def test_a_transfer_longer_than_one_timeout_completes_when_each_chunk_is_on_time(
    task_side, commands, monkeypatch
):
    # Room for request_sync to start on a loaded runner; the 3 s transfer still outlasts connect + exchange (2.5 s).
    monkeypatch.setattr(channel_module, 'CONST_CHANNEL_CONNECT_TIMEOUT', 0.5)
    chunk = 4096
    monkeypatch.setattr(registry, 'CONST_CHANNEL_CHUNK', chunk)

    async def trickle():
        for _ in range(3):
            await asyncio.sleep(1.0)
            yield b'z' * chunk

    async def handler(task, arguments, data):
        return ChannelReply(data=trickle())

    commands('big', handler)
    task, client = await _connect(task_side)

    sink = io.BytesIO()
    await ask('big', sink=sink, timeout=2.0)
    assert len(sink.getvalue()) == 3 * chunk
    await client.disconnect()


@pytest.mark.full
async def test_a_reply_that_cannot_be_read_is_refused_at_once(task_side, commands, tmp_path):
    async def handler(task, arguments, data):
        return ChannelReply(data=str(tmp_path / 'gone.bin'))

    commands('gone', handler)
    task, client = await _connect(task_side)

    started = time.monotonic()
    with pytest.raises(ChannelError, match='internal error'):
        await ask('gone', timeout=60)
    # Refused at once, not by the client's 60 s timeout
    assert time.monotonic() - started < 30
    await client.disconnect()


async def test_unknown_or_foreign_stream_is_refused(task_side, commands):
    async def handler(task, arguments, data):
        return ChannelReply(data=PAYLOAD)

    commands('big', handler)
    task, client = await _connect(task_side)
    conn = task_channel._conn

    async def read(stream):
        return await conn.send_request('channel.read', {'stream': stream}, timeout=5)

    response = await task_side.run(read('nope'))
    assert response['success'] is False
    assert response['message'] == 'unknown stream'

    # A stream opened on one connection is gone with it
    opened = await task_side.run(conn.send_request('big', {}, timeout=5))
    stream = opened['body']['stream']
    await client.disconnect()
    await until(lambda: task_channel._conn is None)
    task, client = await _connect(task_side)
    conn = task_channel._conn
    response = await task_side.run(read(stream))
    assert response['message'] == 'unknown stream'
    await client.disconnect()


# ---------------------------------------------------------------------------
# Closing and the signal
# ---------------------------------------------------------------------------


async def test_closed_connection_is_signalled_by_id_and_pending_requests_fail(task_side, commands):
    entered, release = threading.Event(), asyncio.Event()

    async def handler(task, arguments, data):
        entered.set()
        await release.wait()
        return ChannelReply()

    commands('hold', handler)
    task, client = await _connect(task_side)

    pending = asyncio.ensure_future(ask('hold'))
    await until(entered.is_set)
    await client.disconnect()

    with pytest.raises(ChannelUnavailable):
        await pending
    await until(lambda: task_side.closed)
    assert task_side.closed == [client.channel_id]
    release.set()

    # The next connection serves requests again
    task, client = await _connect(task_side)
    commands('echo', echo)
    assert (await ask('echo', {'again': 1})).body['echo'] == {'again': 1}
    await client.disconnect()


async def test_long_handler_in_the_task_does_not_delay_the_signal(task_side, commands):
    """The engine's own request is still running when the socket closes; the signal must not wait for it."""
    task, client = await _connect(task_side)
    conn = task_channel._conn
    entered, release = threading.Event(), asyncio.Event()

    async def on_rrext_slow(message):
        entered.set()
        await release.wait()
        return conn.build_response(message)

    conn.on_rrext_slow = on_rrext_slow
    engine_request = asyncio.ensure_future(client.dap_request('rrext_slow', {}))
    await until(entered.is_set)

    client._transport.disconnect()
    await until(lambda: task_side.closed)  # while the handler still runs
    assert task_side.closed == [client.channel_id]
    task_side.loop.call_soon_threadsafe(release.set)
    with pytest.raises(Exception):
        await engine_request


@pytest.mark.full
async def test_refused_handshakes_do_not_signal(task_side):
    for headers in ({}, {'Authorization': 'Bearer nope'}):
        with pytest.raises(ConnectionError):
            await TransportWebSocket(f'ws://127.0.0.1:{task_side.port}/task/data', headers=headers).connect()
    task, client = await _connect(task_side)
    with pytest.raises(ConnectionError):
        await _connect(task_side, task)  # busy
    await asyncio.sleep(0.05)  # no signal must follow: there is nothing to wait for
    assert task_side.closed == []
    await client.disconnect()


async def test_a_stopping_server_does_not_signal(task_side):
    task, client = await _connect(task_side)
    task_side.server.server.should_exit = True
    await client.disconnect()
    await until(lambda: task_channel._conn is None)  # the task saw the close
    assert task_side.closed == []


@pytest.mark.full
async def test_new_connection_during_the_old_ones_drain_serves_requests(task_side, commands):
    commands('echo', echo)
    task, client = await _connect(task_side)
    old_conn = task_channel._conn
    entered, returned, release = threading.Event(), threading.Event(), asyncio.Event()

    async def on_rrext_slow(message):
        entered.set()
        await release.wait()
        returned.set()
        return old_conn.build_response(message)

    old_conn.on_rrext_slow = on_rrext_slow
    slow = asyncio.ensure_future(client.dap_request('rrext_slow', {}))
    await until(entered.is_set)
    client._transport.disconnect()
    await until(lambda: task_side.closed)

    task, client = await _connect(task_side)
    assert task_channel._conn is not old_conn
    assert (await ask('echo', {'new': 1})).body['echo'] == {'new': 1}
    task_side.loop.call_soon_threadsafe(release.set)
    await until(returned.is_set)
    await asyncio.sleep(0.05)  # the old connection's drain ends; it must not detach the new one
    assert task_channel._conn is not None
    with pytest.raises(Exception):
        await slow
    await client.disconnect()


# ---------------------------------------------------------------------------
# The credit check a hosted task's pipe gate asks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('refusal', [None, 'Out of credits'], ids=['allowed', 'refused'])
async def test_the_pipe_gate_asks_eaas_for_the_tasks_own_org(task_side, monkeypatch, refusal):
    check = AsyncMock(return_value=refusal)
    monkeypatch.setattr(ai.account.account, 'check_spend', check)
    monkeypatch.setattr(data_server, '_allowed_until', 0.0)
    task = _engine_task(task_side.port)
    task.org_id = 'org-1'
    task, client = await _connect(task_side, task)

    if refusal:
        with pytest.raises(OutOfCreditsError, match=refusal):
            await asyncio.to_thread(data_server.require_credit)
    else:
        await asyncio.to_thread(data_server.require_credit)

    check.assert_awaited_once_with('org-1')
    await client.disconnect()


# ---------------------------------------------------------------------------
# HTTP on the task's server
# ---------------------------------------------------------------------------


def test_status_accepts_only_the_channel_token(task_side, monkeypatch):
    monkeypatch.setenv('RR_APIKEY', 'enginekey')
    assert task_side.http('/status', 'enginekey') == 401
    monkeypatch.delenv('RR_APIKEY')
    assert task_side.http('/status', 'anything') == 401
    assert task_side.http('/status') == 401
    assert task_side.http('/status', TOKEN) == 200


# ---------------------------------------------------------------------------
# DataConn correlation, in isolation
# ---------------------------------------------------------------------------


def _conn():
    conn = DataConn.__new__(DataConn)
    conn._server = SimpleNamespace(_target=None)
    conn._pending = {}
    conn.debug_message = MagicMock()
    return conn


async def test_dataconn_resolves_a_response_to_its_request():
    conn = _conn()
    future = asyncio.get_running_loop().create_future()
    conn._pending[7] = future
    await conn.on_receive({'type': 'response', 'request_seq': 7, 'success': True})
    assert (await future)['success'] is True
    assert conn._pending == {}


async def test_dataconn_fails_pending_requests():
    conn = _conn()
    future = asyncio.get_running_loop().create_future()
    conn._pending[1] = future
    conn.fail_pending(ConnectionError('gone'))
    with pytest.raises(ConnectionError, match='gone'):
        await future
    assert conn._pending == {}


async def test_dataconn_reports_a_socket_closed_under_the_send_as_a_lost_connection():
    conn = _conn()
    conn.build_request = lambda command, arguments: {'seq': 1, 'command': command, 'arguments': arguments}
    conn.send = AsyncMock(side_effect=RuntimeError('WebSocket is not connected. Need to call "accept" first.'))

    with pytest.raises(ConnectionError, match='closed'):
        await conn.send_request('spend.check', {}, timeout=1)
    assert conn._pending == {}
