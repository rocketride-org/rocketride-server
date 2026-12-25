import asyncio

import pytest

from rocketride.core.dap_client import DAPClient


class FailingSendTransport:
    def __init__(self):
        self.send_count = 0
        self.handlers = {}

    def bind(self, **handlers):
        self.handlers = handlers

    def is_connected(self):
        return True

    async def send(self, message):
        self.send_count += 1
        raise RuntimeError('send failed')


class SilentTransport:
    def bind(self, **handlers):
        pass

    def is_connected(self):
        return True

    async def send(self, message):
        pass


@pytest.mark.parametrize('timeout', [1, 1.0])
def test_request_timeout_says_request_timed_out_after_ms(timeout):
    """A request the server never answers raises asyncio.TimeoutError('Request timed out after 1ms'), as TypeScript does."""

    async def run_test():
        client = DAPClient(module='TEST', transport=SilentTransport())

        with pytest.raises(asyncio.TimeoutError) as raised:
            await client.request({'type': 'request', 'command': 'example', 'seq': 7}, timeout=timeout)

        assert str(raised.value) == 'Request timed out after 1ms'
        assert client._pending_requests == {}

    asyncio.run(run_test())


def test_request_cleans_pending_request_when_send_fails():
    async def run_test():
        transport = FailingSendTransport()
        client = DAPClient(module='TEST', transport=transport)

        with pytest.raises(ConnectionError, match='Could not send request'):
            await client.request({'type': 'request', 'command': 'example', 'seq': 42})

        assert transport.send_count == 1
        assert client._pending_requests == {}

    asyncio.run(run_test())


class StalledSendTransport:
    """A socket whose peer has stopped reading: the send waits for buffer space that never comes."""

    def __init__(self):
        self.sends = 0

    def bind(self, **handlers):
        pass

    def is_connected(self):
        return True

    async def send(self, message):
        self.sends += 1
        await asyncio.Event().wait()


@pytest.mark.parametrize('configured', ['client', 'call'])
def test_the_request_timeout_bounds_a_send_the_server_never_takes(configured):
    """A ``request_timeout`` covers the whole request, its transmit included, as TypeScript's timer does."""

    async def run_test():
        transport = StalledSendTransport()
        client = DAPClient(
            module='TEST', transport=transport, **({'request_timeout': 50} if configured == 'client' else {})
        )

        # The outer bound only keeps a regression from hanging the suite; the client's own bound must fire first
        with pytest.raises(asyncio.TimeoutError) as raised:
            await asyncio.wait_for(
                client.request(
                    {'type': 'request', 'command': 'example', 'seq': 9}, timeout=50 if configured == 'call' else None
                ),
                timeout=2,
            )

        assert str(raised.value) == 'Request timed out after 50ms', 'the request was not bounded by its own timeout'
        assert transport.sends == 1
        assert client._pending_requests == {}

    asyncio.run(run_test())


async def test_with_no_connection_a_request_says_not_connected():
    """Before connect or after a disconnect (no transport): RuntimeError('Server is not connected'), as TypeScript."""
    client = DAPClient(module='TEST', transport=None)

    with pytest.raises(RuntimeError, match='^Server is not connected$'):
        await client.request({'type': 'request', 'command': 'ping', 'seq': 1})

    assert client._pending_requests == {}


def test_a_request_cancelled_as_its_send_finishes_is_cancelled():
    """
    A cancellation that arrives in the loop pass in which the send finishes still cancels the request.

    The send is immediate. The request runs one pass, in which the bounded send starts; the test then cancels
    it, in the pass in which the send has just finished and the request has not yet been woken.

    Failed first on Python 3.10 and 3.11, where ``asyncio.wait_for`` bounded the send: it answered the
    cancellation with the finished send's result, so the request went on to wait for its answer and ended in
    ``TimeoutError('Request timed out after 200ms')`` some 200 ms later. (From 3.12 ``wait_for`` does not lose
    it, so there the case passed before the change as well.)
    """

    async def run_test():
        client = DAPClient(module='TEST', transport=SilentTransport(), request_timeout=200)
        loop = asyncio.get_running_loop()
        request = asyncio.ensure_future(client.request({'type': 'request', 'command': 'example', 'seq': 11}))

        # One pass: the request reaches its send, which finishes at once
        await asyncio.sleep(0)
        started = loop.time()
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request

        assert request.cancelled(), 'the request carried on after it was cancelled'
        assert loop.time() - started < 0.1, 'the cancellation waited for the request timeout'

    asyncio.run(run_test())


def test_a_streamed_frame_cancelled_as_its_send_finishes_is_cancelled():
    """
    The bounded send by itself, as a streamed write uses it: a cancellation as the send finishes is raised.

    Failed first on Python 3.10 and 3.11: ``_send_within`` returned as if the frame had simply been sent, and
    the write went on to its next frame.
    """

    async def run_test():
        client = DAPClient(module='TEST', transport=SilentTransport(), request_timeout=200)
        frame = asyncio.ensure_future(client._send_within({'type': 'event', 'event': 'example'}))

        await asyncio.sleep(0)
        frame.cancel()
        with pytest.raises(asyncio.CancelledError):
            await frame

    asyncio.run(run_test())


def test_a_bounded_send_that_fails_raises_its_own_failure():
    """A send that fails inside its bound still raises what the transport raised, not a timeout."""

    async def run_test():
        client = DAPClient(module='TEST', transport=FailingSendTransport(), request_timeout=200)
        with pytest.raises(RuntimeError, match='^send failed$'):
            await client._send_within({'type': 'event', 'event': 'example'})

    asyncio.run(run_test())


def test_a_timed_out_pipe_open_releases_its_late_response():
    """A pipe open that times out cancels and closes the pipe when its late open response arrives."""

    class RecordingTransport(SilentTransport):
        def __init__(self):
            self.sent = []
            self.client = None

        async def send(self, message):
            self.sent.append(message)
            args = message.get('arguments') or {}
            if args.get('subcommand') in ('cancel', 'close'):
                await self.client.on_receive(
                    {'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': {}}
                )

    async def run_test():
        transport = RecordingTransport()
        client = DAPClient(module='TEST', transport=transport, request_timeout=20)
        transport.client = client
        req = client.build_request('rrext_process', arguments={'subcommand': 'open'}, token='=control/orig')
        with pytest.raises(asyncio.TimeoutError):
            await client.request(req)
        await client.on_receive(
            {
                'type': 'response',
                'request_seq': req['seq'],
                'success': True,
                'body': {'pipeId': 0, 'traceId': '1.2.3', 'controlId': '=control/actual'},
            }
        )
        if client._cleanup_tasks:
            await asyncio.gather(*list(client._cleanup_tasks))
        followups = [
            (
                (m.get('arguments') or {}).get('token'),
                (m.get('arguments') or {}).get('subcommand'),
                (m.get('arguments') or {}).get('pipeId'),
                (m.get('arguments') or {}).get('traceId'),
            )
            for m in transport.sent[1:]
        ]
        assert followups == [
            ('=control/actual', 'cancel', 0, '1.2.3'),
            ('=control/actual', 'close', 0, '1.2.3'),
        ]

    asyncio.run(run_test())


def test_a_cancelled_pipe_open_releases_response_arriving_before_resume():
    """If on_receive runs after future.cancel() but before request() resumes, the pipe is still released once."""

    class RecordingTransport(SilentTransport):
        def __init__(self):
            self.sent = []
            self.client = None

        async def send(self, message):
            self.sent.append(message)
            args = message.get('arguments') or {}
            if args.get('subcommand') in ('cancel', 'close'):
                await self.client.on_receive(
                    {'type': 'response', 'request_seq': message['seq'], 'success': True, 'body': {}}
                )

    async def run_test():
        transport = RecordingTransport()
        client = DAPClient(module='TEST', transport=transport)
        transport.client = client
        req = client.build_request('rrext_process', arguments={'subcommand': 'open'}, token='=control/orig')
        pending_task = asyncio.create_task(client.request(req))
        await asyncio.sleep(0)
        pending_task.cancel()
        # Deliver the open response in the same turn, after future.cancel() but before pending_task resumes
        await client.on_receive(
            {
                'type': 'response',
                'request_seq': req['seq'],
                'success': True,
                'body': {'pipeId': 2, 'traceId': '1.9.1', 'controlId': '=control/raced'},
            }
        )
        with pytest.raises(asyncio.CancelledError):
            await pending_task
        if client._cleanup_tasks:
            await asyncio.gather(*list(client._cleanup_tasks))
        assert req['seq'] not in client._abandoned_opens
        followups = [
            ((m.get('arguments') or {}).get('token'), (m.get('arguments') or {}).get('subcommand'))
            for m in transport.sent[1:]
        ]
        assert followups == [('=control/raced', 'cancel'), ('=control/raced', 'close')]

    asyncio.run(run_test())


def test_request_preserves_transport_connection_error_on_send():
    """A ConnectionError raised by transport.send (e.g. send timeout) reaches the caller intact."""

    class _SendTimeoutTransport(SilentTransport):
        async def send(self, message):
            raise ConnectionError('Send timeout after 180 seconds')

    async def run_test():
        client = DAPClient(module='TEST', transport=_SendTimeoutTransport())
        with pytest.raises(ConnectionError, match='^Send timeout after 180 seconds$'):
            await client.request({'type': 'request', 'command': 'rrext_ping', 'seq': 1})
        assert client._pending_requests == {}

    asyncio.run(run_test())


def test_a_request_cancelled_during_blocked_send_clears_pending_requests():
    """Cancelling a request while transmit is blocked still removes its entry from _pending_requests."""

    class BlockingSendTransport(SilentTransport):
        def __init__(self):
            super().__init__()
            self.send_started = asyncio.Event()

        async def send(self, _message):
            self.send_started.set()
            await asyncio.sleep(60)

    async def run_test():
        transport = BlockingSendTransport()
        client = DAPClient(module='TEST', transport=transport, request_timeout=None)
        req_task = asyncio.ensure_future(client.request({'type': 'request', 'command': 'example', 'seq': 42}))

        await asyncio.wait_for(transport.send_started.wait(), timeout=2.0)
        assert 42 in client._pending_requests

        req_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await req_task

        assert 42 not in client._pending_requests

    asyncio.run(run_test())
