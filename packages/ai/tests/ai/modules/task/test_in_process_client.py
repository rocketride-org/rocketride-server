# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The server's in-process client: an SDK client joined to a real ``TaskConn`` with no socket and no second login.

The client and the connection are the real ones; only the task server behind the connection is a stand-in
that records what a connection asks of it. So what is shown is the join itself: the login is answered with
the account that was handed over and never reads a credential, requests and their answers cross both ways,
several run at once, and the disconnect ends the session and releases the connection as a socket's close does.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest

from ai.account.models import AccountInfo
from ai.constants import CONST_SERVER_FEATURES
from ai.modules.task import task_server_facade as facade
from ai.modules.task.task_conn import TaskConn

#: A wait no test should come near: it ends a test that hangs, and decides nothing else
HANG_GUARD_SECONDS = 30.0


class _WebServer:
    """The web server behind the task server: it counts the credentials it is asked to authenticate."""

    def __init__(self) -> None:
        self.authenticated: List[str] = []

    async def authenticate_credential(self, credential: str) -> Any:
        self.authenticated.append(credential)
        return (401, 'Invalid authorization provided')


class _Server:
    """A task server as a connection uses it at its login and its end: it records the connections it holds."""

    def __init__(self) -> None:
        self._server = _WebServer()
        self._ids = 0
        self.connected: List[TaskConn] = []
        self.disconnected: List[TaskConn] = []
        self.events: List[Dict[str, Any]] = []

    def _next_connection_id(self) -> int:
        self._ids += 1
        return self._ids

    async def _dapbase_on_connected(self, conn: TaskConn) -> None:
        self.connected.append(conn)

    async def _dapbase_on_disconnected(self, conn: TaskConn) -> None:
        self.disconnected.append(conn)

    async def broadcast_server_event(self, _kind: Any, event: Dict[str, Any], **_kwargs: Any) -> None:
        self.events.append(event)

    def release_unauthed_slot(self, _ip: str) -> None:
        return None


ALICE = AccountInfo(userId='alice', auth='rr_alices_key', displayName='Alice', email='alice@example.com')


@pytest.fixture
def server() -> _Server:
    return _Server()


async def _connected(server: _Server, account: AccountInfo = ALICE) -> facade.InProcessClient:
    client = facade.InProcessClient(server, account)
    await asyncio.wait_for(client.connect(), HANG_GUARD_SECONDS)
    return client


async def test_the_login_is_answered_with_the_account_handed_over_and_reads_no_credential(server):
    client = await _connected(server)
    try:
        conn = server.connected[0]

        # The connection is the caller's, and nothing was authenticated again
        assert conn._authenticated is True
        assert conn._account_info is ALICE
        assert server._server.authenticated == []

        # The client holds what a login answers: the account, and the features this server runs
        answered = client.get_account_info()
        assert answered['userId'] == 'alice'
        assert list(answered['serverFeatures']) == list(CONST_SERVER_FEATURES)
        assert client._one_frame() is True and client._streams() is True
    finally:
        await asyncio.wait_for(client.disconnect(), HANG_GUARD_SECONDS)


async def test_the_callers_own_key_is_not_what_the_login_sends(server, monkeypatch):
    """The key the caller authenticated with stays where the middleware read it."""
    seen: List[str] = []

    class Conn(facade._HandedOverConn):
        async def _authenticate(self, credential: str) -> Any:
            seen.append(credential)
            return await super()._authenticate(credential)

    monkeypatch.setattr(facade, '_HandedOverConn', Conn)
    client = await _connected(server)
    await asyncio.wait_for(client.disconnect(), HANG_GUARD_SECONDS)

    assert seen == [facade._HANDED_OVER]
    assert 'rr_alices_key' not in seen


async def test_a_request_is_answered_through_the_connections_own_handler(server):
    client = await _connected(server)
    try:
        response = await asyncio.wait_for(client.request(client.build_request('rrext_ping')), HANG_GUARD_SECONDS)

        assert response['success'] is True
        assert response['request_seq'] is not None
    finally:
        await asyncio.wait_for(client.disconnect(), HANG_GUARD_SECONDS)


async def test_a_request_that_takes_long_does_not_hold_the_one_after_it(server, monkeypatch):
    """Each message is handled in a task of its own, as a socket's are: the order of the answers shows it."""
    release = asyncio.Event()
    order: List[str] = []

    class Conn(facade._HandedOverConn):
        async def on_rrext_slow(self, request: Dict[str, Any]) -> Dict[str, Any]:
            await release.wait()
            order.append('slow')
            return self.build_response(request, body={})

        async def on_rrext_quick(self, request: Dict[str, Any]) -> Dict[str, Any]:
            order.append('quick')
            release.set()
            return self.build_response(request, body={})

    monkeypatch.setattr(facade, '_HandedOverConn', Conn)
    client = await _connected(server)
    try:
        slow = asyncio.ensure_future(client.request(client.build_request('rrext_slow')))
        quick = asyncio.ensure_future(client.request(client.build_request('rrext_quick')))
        answers = await asyncio.wait_for(asyncio.gather(slow, quick), HANG_GUARD_SECONDS)
    finally:
        await asyncio.wait_for(client.disconnect(), HANG_GUARD_SECONDS)

    # The second request was answered while the first still waited, and it is what let the first end
    assert order == ['quick', 'slow']
    assert [answer['success'] for answer in answers] == [True, True]


async def test_the_disconnect_ends_the_session_and_releases_the_connection(server):
    client = await _connected(server)
    conn = server.connected[0]
    closed: List[str] = []
    conn._close_session_pipes = lambda: closed.append('pipes')

    await asyncio.wait_for(client.disconnect(), HANG_GUARD_SECONDS)

    # The connection was released on the server once, its pipes closed as a socket's close closes them
    assert server.disconnected == [conn]
    assert 'pipes' in closed
    assert client.is_connected() is False

    # Nothing is sent on a closed connection
    with pytest.raises(Exception):
        await asyncio.wait_for(client.request(client.build_request('rrext_ping')), HANG_GUARD_SECONDS)


async def test_each_client_gets_a_connection_of_its_own(server):
    first = await _connected(server)
    second = await _connected(server, AccountInfo(userId='bob', auth='rr_bobs_key'))
    try:
        one, two = server.connected

        assert one is not two
        assert one.get_connection_id() != two.get_connection_id()
        assert (one._account_info.userId, two._account_info.userId) == ('alice', 'bob')
    finally:
        await asyncio.wait_for(first.disconnect(), HANG_GUARD_SECONDS)
        await asyncio.wait_for(second.disconnect(), HANG_GUARD_SECONDS)

    assert sorted(conn.get_connection_id() for conn in server.disconnected) == [1, 2]
