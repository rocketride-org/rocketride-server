# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A node's door request over the data channel, both ends real: the engine's link, the channel's dispatch, the doors.

The engine's end is ``NodeGateway.door_request`` in a process that has a data channel; the server's end is
``task_channel.handle`` with the ``gw`` command's handler and the real doors service over the doors suite's fake
backends (``Rig``). Only the socket between them is stood in: a request is handed from one end to the other.
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest
from rocketlib.doors import DoorError, DoorQueryError, DoorRefused

from ai.egress.client import CHANNEL_COMMAND, NodeGateway, _error_body
from ai.egress.doors import service as service_module
from ai.modules.data import channel as data_channel
from ai.modules.task import node_doors_channel  # noqa: F401 (registers gw)
from ai.modules.task.task_channel import ChannelStreams, handle

from .test_service import Rig


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


class _Server:
    """The server's end on a loop of its own: the doors service running, and the channel's dispatch for engine e1."""

    def __init__(self, tmp_path, **options):
        self.sent = []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.rig = self._on_loop(self._start(tmp_path, options))
        self.engine = SimpleNamespace(id='task-1', engine_id='e1', streams=ChannelStreams())

    async def _start(self, tmp_path, options):
        rig = Rig(tmp_path, **options)
        service_module.install(rig.service, asyncio.get_running_loop())
        return rig

    def _on_loop(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(30)

    def request_sync(self, command, arguments=None, *, data=None, sink=None, timeout=30.0):
        """What the engine's ``task_channel.request_sync`` does, with the socket left out."""
        self.sent.append(command)
        message = {'command': command, 'arguments': {**(arguments or {}), 'data': data}}
        response = self._on_loop(handle(self.engine, _Client(), self.engine.streams, message, startup_open=False))
        if not response['success']:
            raise data_channel.ChannelError(command, response['message'])
        payload = (response.get('arguments') or {}).get('data')
        return data_channel.ChannelReply(body=dict(response['body']), data=payload)

    def close(self):
        service_module.install(None)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


@pytest.fixture
def wired(tmp_path, monkeypatch):
    """An engine process with a data channel to a server whose doors run: ``(gateway, server)``, by options."""
    made = []

    def start(**options):
        server = _Server(tmp_path, **options)
        made.append(server)
        monkeypatch.setattr(data_channel.task_channel, 'request_sync', server.request_sync)
        return NodeGateway(), server

    yield start
    for server in made:
        server.close()


def _open(gateway, cid='c1'):
    body, _ = gateway.door_request('gw.open', {'correlationId': cid, 'door': 'database', 'scope': '', 'instance': 'i1'})
    return body['handle']


def test_a_door_request_travels_the_data_channel_and_opens_no_connection_of_its_own(wired):
    gateway, server = wired()

    handle_id = _open(gateway)
    body, payload = gateway.door_request(
        'gw.db.execute', {'correlationId': 'c1', 'handle': handle_id, 'count': 3, 'width': 4}, b'bytes'
    )

    assert [row['n'] for row in body['rows']] == [0, 1, 2] and payload == b'bytes'
    assert server.sent == [CHANNEL_COMMAND, CHANNEL_COMMAND]
    assert server.rig.service.open_handles('e1') == 1


def test_a_refusal_and_a_database_failure_reach_the_node_as_the_doors_own_exceptions(wired):
    gateway, server = wired()

    # A binding the engine does not hold
    with pytest.raises(DoorRefused):
        _open(gateway, cid='nobody')

    # A handle the doors no longer hold: the kind the door client reopens on
    handle_id = _open(gateway)
    gateway.door_request('gw.close', {'correlationId': 'c1', 'handle': handle_id})
    with pytest.raises(DoorRefused) as gone:
        gateway.door_request('gw.db.execute', {'correlationId': 'c1', 'handle': handle_id})
    assert gone.value.kind == 'handle_gone'

    # The database's own failure, by its kind
    handle_id = _open(gateway)
    with pytest.raises(DoorQueryError) as failed:
        gateway.door_request('gw.db.query_failure', {'correlationId': 'c1', 'handle': handle_id})
    assert failed.value.kind == 'aborted'


def test_a_channel_that_fails_is_a_transport_failure_never_a_refusal(wired, monkeypatch):
    gateway, server = wired()

    def dropped(command, arguments=None, **_):
        raise data_channel.ChannelUnavailable('the engine disconnected')

    monkeypatch.setattr(data_channel.task_channel, 'request_sync', dropped)
    with pytest.raises(DoorError) as failure:
        _open(gateway)
    assert not isinstance(failure.value, (DoorRefused, DoorQueryError))
    assert 'gw.open: the data channel to the server is not available (the engine disconnected)' == str(failure.value)

    def timed_out(command, arguments=None, **_):
        raise data_channel.ChannelError(command, 'timeout')

    monkeypatch.setattr(data_channel.task_channel, 'request_sync', timed_out)
    with pytest.raises(DoorError, match='gw.open: timeout') as failure:
        _open(gateway)
    assert not isinstance(failure.value, (DoorRefused, DoorQueryError))


def test_only_a_body_of_one_error_member_with_a_class_is_a_doors_error():
    assert _error_body({'error': {'class': 'refused', 'message': 'no'}})
    assert not _error_body({'error': {'class': 'refused'}, 'rows': []})
    assert not _error_body({'error': 'text'})
    assert not _error_body({'error': {'message': 'no class'}})
    assert not _error_body({'rows': []}) and not _error_body({}) and not _error_body(None)
