# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A node's database, vector and graph doors over the data channel (``gw``), through the real channel dispatch.

The doors service is the real one over the doors suite's fake backends (``Rig``), made the running one with
``install``; each request goes through ``task_channel.handle`` as an engine's connection hands it over.
"""

import asyncio
from types import SimpleNamespace

import pytest

from ai.doors import service as service_module
from ai.doors import channel  # noqa: F401 (registers the doors' channel commands)
from ai.modules.task.task_channel import ChannelStreams, handle

from .test_service import FakeEngine, Rig


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


def _engine(engine_id='e1'):
    """The engine a data channel connection belongs to, as the channel hands it to a handler."""
    return SimpleNamespace(id='task-1', engine_id=engine_id, streams=ChannelStreams())


async def _ask(engine, command, arguments):
    """One door command on the engine's connection; the channel's whole response."""
    message = {'command': command, 'arguments': arguments}
    return await handle(engine, _Client(), engine.streams, message, startup_open=False)


async def _door(engine, command, arguments):
    """One door command; its reply body, the channel having answered it."""
    response = await _ask(engine, command, arguments)
    assert response['success'], response
    return response['body']


def _installed(tmp_path, run):
    """Run ``run(rig)`` with the rig's service as the running doors service."""

    async def main():
        rig = Rig(tmp_path)
        service_module.install(rig.service, asyncio.get_running_loop())
        try:
            await run(rig)
        finally:
            service_module.install(None)

    asyncio.run(main())


def test_a_door_opens_and_operates_over_the_channel_for_the_engine_of_the_connection(tmp_path):
    async def run(rig):
        engine = _engine('e1')
        opened = await _door(
            engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert opened['handle'] and opened['inTransaction'] is False

        # The handle is the one the service holds for engine e1's binding c1
        assert rig.service.open_handles('e1') == 1 and rig.service.open_handles('e2') == 0

        closed = await _door(engine, 'door.close', {'correlationId': 'c1', 'handle': opened['handle']})
        assert 'error' not in closed and rig.service.open_handles('e1') == 0

    _installed(tmp_path, run)


def test_the_engine_is_the_connections_never_one_the_request_names(tmp_path):
    async def run(rig):
        # e1 opens a handle; the same handle asked for on e2's connection does not exist there
        opened = await _door(
            _engine('e1'), 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        body = await _door(_engine('e2'), 'door.close', {'correlationId': 'c1', 'handle': opened['handle']})

        assert body['error']['class'] == 'refused' and body['error']['kind'] == 'handle_gone', body
        assert rig.service.open_handles('e1') == 1

    _installed(tmp_path, run)


def test_a_doors_refusal_is_answered_with_its_class_and_kind_not_as_the_channels_error(tmp_path):
    async def run(rig):
        # A binding the engine does not hold: the door refuses, and the channel carries the door's own body
        response = await _ask(
            _engine('e1'),
            'door.open',
            {'correlationId': 'nobody', 'door': 'database', 'scope': '', 'instance': 'i1'},
        )

        assert response['success'] is True
        assert response['body']['error']['class'] == 'refused' and response['body']['error']['message']

    _installed(tmp_path, run)


def test_the_first_door_request_starts_the_doors_and_the_engines_end_forgets_it():
    """Nothing starts the doors with the server and nothing admits an engine: the first request does both."""
    from ai.doors import backend as door_backend

    async def run():
        # An engine as the channel hands one over, with a task engine's binding records (it holds none)
        engine = FakeEngine()
        engine.id, engine.engine_id, engine.streams = 'task-1', 'e1', ChannelStreams()
        assert service_module._active is None and service_module._engines == {}
        # No binding on this engine: refused by the doors themselves, so they are running
        body = await _door(
            engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert body['error']['class'] == 'refused', body
        service, loop = service_module._active
        assert loop is asyncio.get_running_loop() and service_module._engines == {'e1': engine}
        # The hosted rule was said as the doors started (a stand-in engine is not the hosted server's)
        assert door_backend._HOSTED is not None

        # The same doors answer the next request; the engine's end takes it out of what they know
        await _door(engine, 'door.open', {'correlationId': 'c1', 'door': 'vector', 'scope': '', 'instance': 'i1'})
        assert service_module._active[0] is service
        service_module.end_engine('e1')
        assert service_module._engines == {}

        # A retirement reaches them; stopped, it reaches nothing, and a stop twice is safe
        assert service_module.retire_target('team:t1') is True
        await service_module.stop()
        await service_module.stop()
        assert service_module._active is None and service_module.retire_target('team:t1') is False
        assert door_backend._HOSTED is None and door_backend.hosted_rule() is True

    # Whatever an earlier test's requests left known is not this test's
    service_module.install(None)
    service_module._engines.clear()
    asyncio.run(run())


def test_no_request_starts_the_doors_while_they_stop():
    """Failing first: a request that arrived while stop() closed the handles built new doors nothing would close."""

    async def run():
        engine = FakeEngine()
        engine.id, engine.engine_id, engine.streams = 'task-1', 'e1', ChannelStreams()
        await _door(engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'})
        running = service_module._active[0]
        closing = asyncio.Event()
        close = running.aclose

        async def slow_close():
            closing.set()
            await asyncio.sleep(0.2)
            await close()

        running.aclose = slow_close
        stopping = asyncio.ensure_future(service_module.stop())
        await closing.wait()

        # Mid-stop: refused in words, and nothing was started
        body = await _door(
            engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert body['error']['class'] == 'refused' and 'stopping' in body['error']['message'], body
        assert service_module._active is None and service_module._engines == {}
        await stopping

        # Once stopped, the first request starts them again (a test's next server, a restart in one process)
        await _door(engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'})
        assert service_module._active is not None
        await service_module.stop()

    service_module.install(None)
    service_module._engines.clear()
    asyncio.run(run())


def test_a_cancelled_stop_does_not_keep_the_doors_closed():
    """Failing first: a stop cancelled while it closed the handles left the stopping flag set, so every later request
    in the process was refused with "this server is stopping".
    """

    async def run():
        engine = FakeEngine()
        engine.id, engine.engine_id, engine.streams = 'task-1', 'e1', ChannelStreams()
        await _door(engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'})
        running = service_module._active[0]
        closing = asyncio.Event()
        close = running.aclose

        async def slow_close():
            closing.set()
            await asyncio.sleep(30)

        running.aclose = slow_close
        stopping = asyncio.ensure_future(service_module.stop())
        await closing.wait()
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert service_module._stopping is False
        # The handles the cancelled stop left are closed here, as the test's own cleanup
        await close()

        body = await _door(
            engine, 'door.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert 'stopping' not in str(body), body
        assert service_module._active is not None
        await service_module.stop()

    service_module.install(None)
    service_module._engines.clear()
    asyncio.run(run())
