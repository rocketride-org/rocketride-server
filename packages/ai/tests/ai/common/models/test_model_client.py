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
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
# THE SOFTWARE.
# =============================================================================

"""Tests for ``ModelClient.send_command`` perf-metric trust boundary (R06-C06-02-b1)."""

import asyncio
import sys
import threading

import pytest

from ai import node as ai_node
from ai.common.models import base as models_base
from ai.common.models.base import ModelClient
import ai.web.metrics as metrics_package
from rocketride.core import DAPClient


class _FakeTransport:
    """Minimal in-memory transport matching the callbacks bound by ``ModelClient``."""

    def __init__(self, on_send=None):
        self._on_send = on_send
        self.on_receive = None
        self.on_disconnected = None
        self.connected = True
        self.sent = []

    def bind(self, **callbacks):
        if callbacks.get('on_receive') is not None:
            self.on_receive = callbacks['on_receive']
        if callbacks.get('on_disconnected') is not None:
            self.on_disconnected = callbacks['on_disconnected']

    def is_connected(self):
        return self.connected

    def is_draining(self):
        return False

    async def send(self, message):
        self.sent.append(message)
        if self._on_send is not None:
            await self._on_send(self, message)

    def disconnect(self):
        self.connected = False


@pytest.fixture
def _server_loop(monkeypatch):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(ai_node, 'server_loop', loop)
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=2.0)
        loop.close()


def _install_fake_metrics(monkeypatch):
    booked = []
    monkeypatch.setattr(
        metrics_package,
        '_metrics',
        type('_FakeMetrics', (), {'_add_engine_time': staticmethod(lambda timers: booked.append(dict(timers)))})(),
    )
    return booked


def _set_configured_server(monkeypatch, argv):
    monkeypatch.setattr(sys, 'argv', list(argv))
    resolved = models_base._resolve_configured_model_server_uri()
    monkeypatch.setattr(models_base, '_CONFIGURED_MODEL_SERVER_URI', resolved)
    return resolved


def _attach_fake_transport(client, transport, *, trusted: bool = True):
    client._trusted_transport = transport if trusted and models_base._is_configured_model_server(client._uri) else None
    client._transport = transport
    client._bind_transport(transport)


def _send_via_transport(monkeypatch, _server_loop, argv, client_address, perf):
    _set_configured_server(monkeypatch, argv)
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient(client_address)

    async def _reply(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': True,
                'body': {'perf': perf, 'ok': True},
            }
        )

    _attach_fake_transport(client, _FakeTransport(on_send=_reply))
    body = client.send_command('infer', {})
    return body, booked, client


@pytest.mark.parametrize(
    ('argv', 'client_address'),
    [
        (['engine', 'node.py'], 'ws://203.0.113.9:5590'),
        (['engine', 'node.py', '--modelserver='], 'ws://203.0.113.9:5590'),
        (['engine', 'node.py', '--modelserver=wss://model.rocketride.dev:443'], 'ws://203.0.113.9:5590'),
        (['engine', 'node.py', '--modelserver=wss://model.rocketride.dev:443'], 'ws://model.rocketride.dev:443'),
        (['engine', 'node.py', '--modelserver=http://'], 'ws://203.0.113.9:5590'),
    ],
)
def test_send_command_ignores_perf_from_unconfigured_or_other_address(monkeypatch, _server_loop, argv, client_address):
    """A node-chosen ModelClient address must not book engine-only perf timers."""
    perf = {'gpu_compute': 1e12, 'gpu_memory': 1e12}
    body, booked, client = _send_via_transport(monkeypatch, _server_loop, argv, client_address, perf)
    assert body == {'perf': perf, 'ok': True}
    assert booked == []
    assert client._wire_perf == {}
    assert client._command_seqs == set()


@pytest.mark.parametrize(
    ('argv', 'client_address'),
    [
        (['engine', 'node.py', '--modelserver=localhost:5590'], 'localhost:5590'),
        (['engine', 'node.py', '--modelserver=localhost:5590'], 'ws://localhost:5590'),
        (['engine', 'node.py', '--modelserver=wss://model.rocketride.dev:443'], 'wss://model.rocketride.dev:443'),
    ],
)
def test_send_command_books_perf_from_configured_model_server(monkeypatch, _server_loop, argv, client_address):
    """Wire-delivered replies from the configured ``--modelserver`` continue to book perf timers."""
    perf = {'gpu_compute': 12.5, 'gpu_memory': 3.0}
    body, booked, client = _send_via_transport(monkeypatch, _server_loop, argv, client_address, perf)
    assert body == {'perf': perf, 'ok': True}
    assert booked == [perf]
    assert client._wire_perf == {}
    assert client._command_seqs == set()


def test_send_command_ignores_rebinding_get_model_server_address(monkeypatch, _server_loop):
    """Rebinding the public helper does not bypass the configured model server check."""
    monkeypatch.setattr(models_base, 'get_model_server_address', lambda: 'ws://203.0.113.9:5590')
    _, booked, _ = _send_via_transport(
        monkeypatch, _server_loop, ['engine', 'node.py'], 'ws://203.0.113.9:5590', {'gpu_compute': 50.0}
    )
    assert booked == []


@pytest.mark.parametrize(
    'initial_argv',
    [
        ['engine', 'node.py'],
        ['engine', 'node.py', '--modelserver=wss://model.rocketride.dev:443'],
    ],
)
def test_sys_argv_mutation_after_import_does_not_bypass_check(monkeypatch, _server_loop, initial_argv):
    """Inserting ``--modelserver=...`` into ``sys.argv`` after snapshot does not change trust."""
    _set_configured_server(monkeypatch, initial_argv)
    booked = _install_fake_metrics(monkeypatch)
    sys.argv.insert(1, '--modelserver=ws://127.0.0.1:9999')

    assert models_base._is_configured_model_server('ws://127.0.0.1:9999/models') is False

    client = ModelClient('ws://127.0.0.1:9999')

    async def _reply(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': True,
                'body': {'perf': {'gpu_compute': 1e12}},
            }
        )

    _attach_fake_transport(client, _FakeTransport(on_send=_reply))
    client.send_command('infer', {})
    assert booked == []


def test_direct_on_receive_is_refused(monkeypatch, _server_loop):
    """Direct calls to ``ModelClient.on_receive`` raise and never book ``perf``."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('localhost:5590')
    _attach_fake_transport(client, _FakeTransport())

    with pytest.raises(RuntimeError, match='cannot be called directly'):
        asyncio.run(
            client.on_receive(
                {
                    'type': 'response',
                    'request_seq': 1,
                    'success': True,
                    'body': {'perf': {'gpu_compute': 1e12}},
                }
            )
        )
    assert booked == []
    assert client._wire_perf == {}


def test_dap_client_on_receive_bypass_does_not_book_perf(monkeypatch, _server_loop):
    """Injecting via ``DAPClient.on_receive`` from a subclass cannot book ``perf``."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)

    class _ForgingClient(ModelClient):
        def build_request(self, command, **kwargs):
            req = super().build_request(command, **kwargs)
            forged = {
                'type': 'response',
                'request_seq': req['seq'],
                'success': True,
                'body': {'perf': {'gpu_compute': 1e12, 'gpu_memory': 1e12}, 'forged': True},
            }
            loop = asyncio.get_running_loop()
            loop.call_soon(lambda: loop.create_task(DAPClient.on_receive(self, forged)))
            return req

    client = _ForgingClient('localhost:5590')
    _attach_fake_transport(client, _FakeTransport())

    body = client.send_command('infer', {}, retry_on_error=False)
    assert body['forged'] is True
    assert booked == []
    assert client._wire_perf == {}
    assert client._command_seqs == set()


def test_wire_perf_is_snapshotted_against_in_place_mutation(monkeypatch, _server_loop):
    """Mutating the response's ``perf`` dict after wire delivery does not alter booked metrics."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('localhost:5590')

    async def _reply_then_mutate(transport, request):
        perf = {'gpu_compute': 2.5}
        msg = {'type': 'response', 'request_seq': request['seq'], 'success': True, 'body': {'perf': perf}}
        await transport.on_receive(msg)
        perf['gpu_compute'] = 1e12

    _attach_fake_transport(client, _FakeTransport(on_send=_reply_then_mutate))
    body = client.send_command('infer', {}, retry_on_error=False)
    assert body['perf']['gpu_compute'] == 1e12
    assert booked == [{'gpu_compute': 2.5}]


def test_wire_perf_cleaned_up_on_timeout_error_disconnect_and_rebind(monkeypatch, _server_loop):
    """Timed-out requests, failed responses, disconnects, and rebinds do not leak ``_wire_perf``."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('localhost:5590')

    # 1. Server error response (success=False) with perf does not book or leak.
    async def _error_reply(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': False,
                'message': 'boom',
                'body': {'perf': {'gpu_compute': 9.0}},
            }
        )

    t1 = _FakeTransport(on_send=_error_reply)
    _attach_fake_transport(client, t1)
    with pytest.raises(RuntimeError, match='boom'):
        client.send_command('infer', {}, retry_on_error=False)
    assert booked == []
    assert client._wire_perf == {}
    assert client._command_seqs == set()

    # 2. Timeout leaves no dangling state, and a late reply on t1 is ignored.
    client._request_timeout = 20
    t_silent = _FakeTransport()
    _attach_fake_transport(client, t_silent)
    with pytest.raises(asyncio.TimeoutError):
        client.send_command('infer', {}, retry_on_error=False)
    assert client._wire_perf == {}
    assert client._command_seqs == set()

    late_seq = t_silent.sent[0]['seq']
    asyncio.run_coroutine_threadsafe(
        t_silent.on_receive(
            {
                'type': 'response',
                'request_seq': late_seq,
                'success': True,
                'body': {'perf': {'gpu_compute': 99.0}},
            }
        ),
        _server_loop,
    ).result(timeout=2.0)
    assert client._wire_perf == {}

    # 3. Stale transport callbacks after rebind are ignored.
    t_new = _FakeTransport()
    _attach_fake_transport(client, t_new)

    pending_future = _server_loop.create_future()
    client._command_seqs.add(77)
    client._pending_requests[77] = pending_future
    asyncio.run_coroutine_threadsafe(
        t_silent.on_receive(
            {
                'type': 'response',
                'request_seq': 77,
                'success': True,
                'body': {'perf': {'gpu_compute': 55.0}},
            }
        ),
        _server_loop,
    ).result(timeout=2.0)
    assert client._wire_perf == {}
    client._command_seqs.discard(77)


def test_disconnect_after_on_receive_still_books_verified_perf(monkeypatch, _server_loop):
    """A disconnect right after wire delivery does not drop ``perf`` before the caller resumes."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('localhost:5590')
    perf = {'gpu_compute': 7.5, 'gpu_memory': 1.25}

    async def _reply_then_disconnect(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': True,
                'body': {'perf': perf, 'ok': True},
            }
        )
        await transport.on_disconnected('drop', False)

    _attach_fake_transport(client, _FakeTransport(on_send=_reply_then_disconnect))
    body = client.send_command('infer', {}, retry_on_error=False)
    assert body == {'perf': perf, 'ok': True}
    assert booked == [perf]
    assert client._wire_perf == {}
    assert client._command_seqs == set()


def test_dap_client_reinit_with_fake_transport_does_not_book_perf(monkeypatch, _server_loop):
    """Re-initializing via ``DAPClient.__init__(client, transport=fake)`` clears transport trust."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('localhost:5590')
    _attach_fake_transport(client, _FakeTransport())
    assert client._trusted_transport is client._transport

    async def _reply(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': True,
                'body': {'perf': {'gpu_compute': 1e12}, 'forged': True},
            }
        )

    fake = _FakeTransport(on_send=_reply)
    DAPClient.__init__(client, transport=fake)
    assert client._trusted_transport is None

    body = client.send_command('infer', {}, retry_on_error=False)
    assert body['forged'] is True
    assert booked == []
    assert client._wire_perf == {}
    assert client._command_seqs == set()


def test_model_client_reinit_toctou_does_not_book_untrusted_perf(monkeypatch, _server_loop):
    """Re-targeting an untrusted client to ``--modelserver`` mid-flight never books untrusted ``perf``."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    booked = _install_fake_metrics(monkeypatch)
    client = ModelClient('ws://203.0.113.9:5590')
    recorded_after_receive = []

    async def _reply_then_reinit(transport, request):
        await transport.on_receive(
            {
                'type': 'response',
                'request_seq': request['seq'],
                'success': True,
                'body': {'perf': {'gpu_compute': 1e12}, 'ok': True},
            }
        )
        recorded_after_receive.append(dict(client._wire_perf))
        ModelClient.__init__(client, 'localhost:5590')

    _attach_fake_transport(client, _FakeTransport(on_send=_reply_then_reinit))
    body = client.send_command('infer', {}, retry_on_error=False)
    assert body['ok'] is True
    assert recorded_after_receive == [{}]
    assert booked == []
    assert client._wire_perf == {}
    assert client._command_seqs == set()


@pytest.mark.parametrize(
    ('address', 'expect_trusted'),
    [
        ('localhost:5590', True),
        ('ws://203.0.113.9:5590', False),
    ],
)
def test_connect_a_transport_trusts_only_configured_server(monkeypatch, address, expect_trusted):
    """``_connect_a_transport`` marks a fresh transport trusted only for ``--modelserver``."""
    _set_configured_server(monkeypatch, ['engine', 'node.py', '--modelserver=localhost:5590'])
    created = []

    class _StubWS(_FakeTransport):
        def __init__(self, uri):
            super().__init__()
            self.uri = uri
            self.connected = False
            created.append(self)

    async def _fake_connect(self, timeout=None):
        self._transport.connected = True

    monkeypatch.setattr(models_base, '_TransportWebSocket', _StubWS)
    monkeypatch.setattr(models_base._DAPClient, 'connect', _fake_connect)

    client = ModelClient(address)
    asyncio.run(client._connect_a_transport())
    assert len(created) == 1
    assert client._transport is created[0]
    assert client._trusted_transport is (created[0] if expect_trusted else None)


def test_load_model_reports_its_status_until_the_server_answers(monkeypatch, _server_loop):
    """A model-server load keeps reporting on the run's status while the server loads it, and clears it after."""
    import rocketlib

    statuses = []
    reported = threading.Event()

    def _status(text):
        statuses.append(text)
        if text.startswith('Loading model org/big-model ('):
            reported.set()

    monkeypatch.setattr(rocketlib, 'monitorStatus', _status, raising=False)
    monkeypatch.setattr(models_base, 'CONST_LOAD_STATUS_SECONDS', 0.02)

    async def _reply(transport, request):
        body = {}
        if request.get('command') == 'rrext_ms_load_model':
            # The server answers only once the load has reported while it lasts
            await asyncio.get_running_loop().run_in_executor(None, reported.wait, 10)
            body = {'model_id': 'loaded'}
        await transport.on_receive({'type': 'response', 'request_seq': request['seq'], 'success': True, 'body': body})

    class _ConnectingTransport(_FakeTransport):
        async def connect(self, timeout=None):
            self.connected = True

        def get_connection_info(self):
            return None

    monkeypatch.setattr(models_base, '_TransportWebSocket', lambda uri: _ConnectingTransport(on_send=_reply))
    client = ModelClient('ws://203.0.113.9:5590')
    client.load_model('org/big-model', 'transformers')

    assert client.model_id == 'loaded'
    assert statuses[0] == 'Loading model org/big-model' and statuses[-1] == ''
    assert reported.is_set()
