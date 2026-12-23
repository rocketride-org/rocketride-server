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

"""
A data pipe's ``on_sse`` callback is dispatched by the request tree (``traceId``), not the slot.

The engine reuses a pipe slot for the next binding once a pipe closes, so an
SSE event that left the engine just before the close can arrive after the
next pipe opened on the same slot. Keyed by the never-reused ``traceId``, that
late event finds no callback instead of reaching the next caller's.
"""

import asyncio

import pytest

from rocketride.mixins.data import DataMixin
from rocketride.mixins.events import EventMixin

# =============================================================================
# Helpers
# =============================================================================


class _SseClient(DataMixin, EventMixin):
    """The two mixins the SSE path crosses: DataPipe registers, EventMixin dispatches."""

    def __init__(self, **kwargs):
        """Start with no subscriptions recorded and no VS Code debugger to forward to."""
        super().__init__(**kwargs)
        self.subscriptions = []
        # RocketRideClient.__init__ sets these; the mixins alone do not
        self._dap_attempted = True
        self._dap_send = None

    async def set_events(self, token, event_types, pipe_id=None):
        """Record the SSE subscription a pipe asks for (its wire form is set_events' own concern)."""
        self.subscriptions.append((token, event_types, pipe_id))


class ScriptedTransport:
    """Answer each ``send()`` with the next scripted body and record what was sent."""

    def __init__(self, bodies):
        """Keep the bodies to answer with, in order."""
        self._bodies = list(bodies)
        self.client = None
        self.sent = []

    def bind(self, **handlers):
        """Accept the client's handlers (unused: responses are fed back directly)."""
        self.handlers = handlers

    def is_connected(self):
        """Always connected."""
        return True

    async def send(self, message):
        """Record the request and answer it with the next body."""
        self.sent.append(message)
        body = self._bodies.pop(0)
        await self.client.on_receive({'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': body})


def _make_client(bodies, one_frame=True):
    """A client over a scripted transport, logged in to a server that names one-frame requests or one that does not."""
    transport = ScriptedTransport(bodies)
    client = _SseClient(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': ['process']} if one_frame else {}
    return client, transport


def _sse(pipe_id, trace_id, kind):
    """An ``apaevt_sse`` event as the server delivers it."""
    return {'type': 'event', 'event': 'apaevt_sse', 'body': {'pipeId': pipe_id, 'traceId': trace_id, 'type': kind}}


def _run(coro):
    """Run one coroutine on a fresh loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# =============================================================================
# Tests
# =============================================================================


def test_sse_reaches_the_callback_of_its_request_tree():
    """An event carrying the pipe's traceId reaches that pipe's callback, with its type and data."""
    client, _ = _make_client([{'pipeId': 7, 'traceId': 'n.e.1'}])
    seen = []

    async def on_sse(kind, data):
        seen.append((kind, data))

    async def run():
        pipe = DataMixin.DataPipe(client, token='tok', mime_type='text/plain', on_sse=on_sse)
        await pipe.open()
        event = _sse(7, 'n.e.1', 'thinking')
        event['body']['data'] = {'step': 1}
        await client.on_event(event)

    _run(run())
    assert seen == [('thinking', {'step': 1})]
    assert list(client._sse_pipe_callbacks) == ['n.e.1']


def test_a_late_event_of_a_closed_pipe_never_reaches_the_next_pipe_on_its_slot():
    """The engine reuses slot 7; the closed request's event finds no callback, the new one's reaches the new pipe."""
    # open A, close A, open B on the SAME slot
    client, _ = _make_client([{'pipeId': 7, 'traceId': 'n.e.1'}, {}, {'pipeId': 7, 'traceId': 'n.e.2'}])
    seen = []

    async def first(kind, data):
        seen.append(('first', kind))

    async def second(kind, data):
        seen.append(('second', kind))

    async def run():
        pipe_a = DataMixin.DataPipe(client, token='tok', mime_type='text/plain', on_sse=first)
        await pipe_a.open()
        await pipe_a.close()
        pipe_b = DataMixin.DataPipe(client, token='tok', mime_type='text/plain', on_sse=second)
        await pipe_b.open()
        await client.on_event(_sse(7, 'n.e.1', 'late'))
        await client.on_event(_sse(7, 'n.e.2', 'chunk'))

    _run(run())
    assert seen == [('second', 'chunk')]
    assert list(client._sse_pipe_callbacks) == ['n.e.2']


@pytest.mark.parametrize('one_frame, subscriptions', [(True, []), (False, [('tok', ['SSE'], 7), ('tok', [], 7)])])
def test_a_pipe_subscribes_only_on_a_server_that_needs_it_and_close_releases_the_tree(one_frame, subscriptions):
    """
    A server that names one-frame requests sends a request's SSE to the connection that opened it.

    Any other server narrows a subscription by slot, taken at the open and given back at the close. Either way the
    callback is gone once the pipe closes.
    """
    client, _ = _make_client([{'pipeId': 7, 'traceId': 'n.e.1'}, {}], one_frame)

    async def on_sse(kind, data):
        pass

    async def run():
        pipe = DataMixin.DataPipe(client, token='tok', mime_type='text/plain', on_sse=on_sse)
        await pipe.open()
        assert list(client._sse_pipe_callbacks) == ['n.e.1']
        await pipe.close()

    _run(run())
    assert client.subscriptions == subscriptions
    assert client._sse_pipe_callbacks == {}


def test_plain_functions_work_as_the_callers_callbacks():
    """A plain (non-async) callback is called like an async one: nothing raises and no error is logged."""
    calls, debug = [], []
    client = _SseClient(
        module='TEST',
        transport=ScriptedTransport([]),
        on_connected=lambda info: calls.append(('connected', info)),
        on_connect_error=lambda message: calls.append(('connect_error', message)),
        on_disconnected=lambda reason, has_error: calls.append(('disconnected', reason, has_error)),
        on_event=lambda message: calls.append(('event', message['body']['type'])),
    )
    client.debug_message = debug.append
    client._register_sse_pipe('n.e.1', lambda kind, data: calls.append(('sse', kind)))

    async def run():
        await client.on_connected('info')
        await client.on_event(_sse(7, 'n.e.1', 'thinking'))
        await client.on_connect_error(RuntimeError('boom'))
        await client.on_disconnected('closed', False)

    _run(run())
    assert calls == [
        ('connected', 'info'),
        ('sse', 'thinking'),
        ('event', 'thinking'),
        ('connect_error', 'boom'),
        ('disconnected', 'closed', False),
    ]
    assert debug == []


def test_a_one_frame_requests_events_reach_its_callback_by_the_requests_number():
    """
    A one-frame request is answered only when it has run, so its events arrive before its traceId is known.

    The server stamps the opener's copy of each with the number the request went out under; the callback is
    in place before the frame is sent and gone once it is answered, so a late event reaches nobody.
    """

    class _Running(ScriptedTransport):
        """Deliver two events of the request, in order, before its answer."""

        async def send(self, message):
            for kind in ('first', 'second'):
                event = _sse(3, 'n.e.9', kind)
                event['body']['requestSeq'] = message['seq']
                await self.client.on_event(event)
            await super().send(message)

    transport = _Running([{'answer': 'ok', 'traceId': 'n.e.9'}])
    client = _SseClient(module='TEST', transport=transport)
    transport.client = client
    client._connect_result = {'serverFeatures': ['process']}
    seen = []

    async def on_sse(kind, data):
        seen.append(kind)

    async def run():
        result = await client.send('tok', 'hello', on_sse=on_sse)
        late = _sse(3, 'n.e.9', 'late')
        late['body']['requestSeq'] = transport.sent[0]['seq']
        await client.on_event(late)
        return result

    result = _run(run())
    assert [message['arguments']['subcommand'] for message in transport.sent] == ['process']
    assert result == {'answer': 'ok', 'traceId': 'n.e.9'}
    assert seen == ['first', 'second']
    assert client._sse_request_callbacks == {} and client.subscriptions == []


def test_an_event_naming_another_requests_number_reaches_nobody():
    """The number is the request's own: an event stamped for a different request finds no callback."""
    client, _ = _make_client([])
    seen = []

    async def on_sse(kind, data):
        seen.append(kind)

    async def run():
        client._register_sse_request(5, on_sse)
        for stamp in (6, True, '5', None):
            event = _sse(3, 'n.e.9', 'chunk')
            event['body']['requestSeq'] = stamp
            await client.on_event(event)

    _run(run())
    assert seen == []


def test_open_pipe_sse_callbacks_clear_on_disconnect_logout_and_detach(monkeypatch):
    """Abandoned DataPipe SSE callbacks are cleared on disconnect, logout, detach, and draining transport replacement."""
    from rocketride import RocketRideClient
    from rocketride.core import DAPClient

    client = RocketRideClient(uri='ws://127.0.0.1:1', auth='test')

    async def on_sse(kind, data):
        pass

    class _DrainingTransport:
        def is_draining(self):
            return True

        def is_connected(self):
            return True

    async def _noop_connect(self, timeout=None):
        return None

    async def run():
        client._register_sse_pipe('n.e.1', on_sse)
        await client.on_disconnected('closed', False)
        assert client._sse_pipe_callbacks == {}

        client._register_sse_pipe('n.e.2', on_sse)
        await client.logout()
        assert client._sse_pipe_callbacks == {}

        client._register_sse_pipe('n.e.3', on_sse)
        await client.detach()
        assert client._sse_pipe_callbacks == {}

        # Replacing a draining transport skips on_disconnected for the old socket,
        # so _connect_a_transport clears its abandoned pipe callbacks directly.
        client._transport = _DrainingTransport()
        client._register_sse_pipe('n.e.4', on_sse)
        monkeypatch.setattr(DAPClient, 'connect', _noop_connect)
        await client._connect_a_transport()
        assert client._sse_pipe_callbacks == {}

        # A stale open() session token captured before disconnect/logout cannot re-register a callback
        stale_session = getattr(client, '_sse_pipe_session', 0)
        await client.logout()
        client._register_sse_pipe('n.e.5', on_sse, session=stale_session)
        assert client._sse_pipe_callbacks == {}

    _run(run())


def test_data_pipe_open_captures_session_per_retry_attempt(monkeypatch):
    """If logout+login happens during open() retry backoff, the retry captures the new session and registers SSE."""
    from rocketride import RocketRideClient
    from rocketride.mixins import data as data_mod

    client = RocketRideClient(auth='k', uri='ws://localhost:5565')
    received = []

    async def on_sse(kind, payload):
        received.append((kind, payload))

    attempts = {'count': 0}

    async def fake_request(req):
        attempts['count'] += 1
        if attempts['count'] == 1:
            return {'type': 'response', 'success': False, 'message': 'Connect call failed'}
        return {'type': 'response', 'success': True, 'body': {'pipeId': 7, 'traceId': 'n.e.7'}}

    async def fake_set_events(token, types, pipe_id=None):
        return None

    async def fake_sleep(_delay):
        # Logout/login advances _sse_pipe_session during retry backoff
        await client.logout()

    monkeypatch.setattr(client, 'request', fake_request)
    monkeypatch.setattr(client, 'set_events', fake_set_events)
    monkeypatch.setattr(client, '_one_frame', lambda: False)
    monkeypatch.setattr(data_mod.asyncio, 'sleep', fake_sleep)

    async def run():
        pipe = await client.pipe(token='tok', on_sse=on_sse)
        await pipe.open()
        assert attempts['count'] == 2
        assert client._sse_pipe_callbacks.get('n.e.7') is on_sse

    _run(run())
