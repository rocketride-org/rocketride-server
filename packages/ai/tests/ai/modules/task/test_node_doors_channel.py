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

from ai.egress.doors import service as service_module
from ai.modules.task import node_doors_channel
from ai.modules.task.task_channel import ChannelStreams, handle

from ...egress.doors.test_service import Rig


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


async def _ask(engine, arguments):
    """One ``gw`` request on the engine's connection; the channel's whole response."""
    message = {'command': node_doors_channel.COMMAND, 'arguments': arguments}
    return await handle(engine, _Client(), engine.streams, message, startup_open=False)


async def _door(engine, command, arguments):
    """One door command; its reply body, the channel having answered it."""
    response = await _ask(engine, {'command': command, 'arguments': arguments})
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
            engine, 'gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert opened['handle'] and opened['inTransaction'] is False

        # The handle is the one the service holds for engine e1's binding c1
        assert rig.service.open_handles('e1') == 1 and rig.service.open_handles('e2') == 0

        closed = await _door(engine, 'gw.close', {'correlationId': 'c1', 'handle': opened['handle']})
        assert 'error' not in closed and rig.service.open_handles('e1') == 0

    _installed(tmp_path, run)


def test_the_engine_is_the_connections_never_one_the_request_names(tmp_path):
    async def run(rig):
        # e1 opens a handle; the same handle asked for on e2's connection does not exist there
        opened = await _door(
            _engine('e1'), 'gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        body = await _door(_engine('e2'), 'gw.close', {'correlationId': 'c1', 'handle': opened['handle']})

        assert body['error']['class'] == 'refused' and body['error']['kind'] == 'handle_gone', body
        assert rig.service.open_handles('e1') == 1

    _installed(tmp_path, run)


def test_a_doors_refusal_is_answered_with_its_class_and_kind_not_as_the_channels_error(tmp_path):
    async def run(rig):
        # A binding the engine does not hold: the door refuses, and the channel carries the door's own body
        response = await _ask(
            _engine('e1'),
            {
                'command': 'gw.open',
                'arguments': {'correlationId': 'nobody', 'door': 'database', 'scope': '', 'instance': 'i1'},
            },
        )

        assert response['success'] is True
        assert response['body']['error']['class'] == 'refused' and response['body']['error']['message']

    _installed(tmp_path, run)


def test_a_request_that_names_no_door_command_is_refused_by_the_channel(tmp_path):
    async def run(rig):
        for arguments in ({}, {'command': 7, 'arguments': {}}, {'command': 'gw.open', 'arguments': 'c1'}):
            response = await _ask(_engine('e1'), arguments)
            assert response == {'success': False, 'message': node_doors_channel.MALFORMED}

    _installed(tmp_path, run)


def test_a_server_that_runs_no_doors_service_answers_every_door_closed():
    async def run():
        body = await _door(
            _engine('e1'), 'gw.open', {'correlationId': 'c1', 'door': 'database', 'scope': '', 'instance': 'i1'}
        )
        assert body['error']['class'] == 'transport', body

    service_module.install(None)
    asyncio.run(run())
