# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The buffers of a web server's listening sockets: asked for once, read back, and taken by what is accepted.

Nothing here measures time. That the sizes make an upload faster is the benchmark's to show; these tests
show that each server asks for its size, that the operating system's answer is read back, that a connection
accepted from the listening socket has the size, and that a size that was not given is said and stops nothing.
"""

from __future__ import annotations

import socket
import sys
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import MagicMock

import pytest

import ai.eaas as eaas
import ai.node as node
import ai.web.socket_buffers as socket_buffers
from ai.constants import CONST_EAAS_SOCKET_BUFFER_BYTES, CONST_NODE_SOCKET_BUFFER_BYTES
from ai.web.server import WebServer
from ai.web.socket_buffers import size_listen_sockets, size_socket

MIB = 1024 * 1024

#: A wait no test should come near: it ends a test whose connection never arrives, and decides nothing else
HANG_GUARD_SECONDS = 30.0


def _no_limit(_path: str) -> Optional[int]:
    """An operating system with no limit to read (Windows, macOS)."""
    return None


def _sizes(sock: socket.socket) -> Tuple[int, int]:
    return (
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF),
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF),
    )


class _Socket:
    """A socket as the sizing uses it: it records what it was asked, and gives what the test says."""

    def __init__(self, gives: Optional[int] = None, refuses: bool = False, port: int = 54321) -> None:
        self.asked: List[Tuple[int, int]] = []
        self._gives, self._refuses, self._port = gives, refuses, port
        self._held: Dict[int, int] = {}

    def getsockname(self) -> Tuple[str, int]:
        return ('127.0.0.1', self._port)

    def setsockopt(self, level: int, option: int, value: int) -> None:
        assert level == socket.SOL_SOCKET
        if self._refuses:
            raise OSError('no buffer space available')
        self.asked.append((option, value))
        self._held[option] = value if self._gives is None else self._gives

    def getsockopt(self, level: int, option: int) -> int:
        assert level == socket.SOL_SOCKET
        return self._held[option]


@pytest.fixture
def said(monkeypatch) -> Dict[str, List[str]]:
    """What the sizing logged: its warnings and its debug lines."""
    lines: Dict[str, List[str]] = {'warning': [], 'debug': []}
    monkeypatch.setattr(socket_buffers, 'warning', lines['warning'].append)
    monkeypatch.setattr(socket_buffers, 'debug', lines['debug'].append)
    return lines


# ---------------------------------------------------------------------------
# One socket
# ---------------------------------------------------------------------------


def test_a_socket_is_asked_for_both_buffers_and_what_it_gave_is_read_back():
    sock = _Socket()

    assert size_socket(sock, 2 * MIB, _no_limit) == {}
    assert sock.asked == [(socket.SO_SNDBUF, 2 * MIB), (socket.SO_RCVBUF, 2 * MIB)]


def test_a_smaller_buffer_than_asked_is_reported_with_what_was_given():
    sock = _Socket(gives=212992)

    assert size_socket(sock, 2 * MIB, _no_limit) == {'send': '212992 bytes given', 'receive': '212992 bytes given'}


def test_a_buffer_the_system_gives_more_of_is_not_reported():
    """Linux reads a size back doubled: more than asked is the size."""
    assert size_socket(_Socket(gives=4 * MIB), 2 * MIB, _no_limit) == {}


def test_a_refused_size_is_reported_and_raises_nothing():
    short = size_socket(_Socket(refuses=True), 2 * MIB, _no_limit)

    assert set(short) == {'send', 'receive'}
    assert all(reason.startswith('refused (') for reason in short.values())


def test_a_limit_below_the_size_leaves_the_buffer_to_the_kernel():
    """
    Linux caps a size a process sets, and stops sizing a socket whose size was set.

    Below the size asked, a set size would fix the buffer at the limit, smaller than the kernel grows it by
    itself: the socket is not touched, and the reason names the setting to raise.
    """
    limits = {'/proc/sys/net/core/wmem_max': 212992, '/proc/sys/net/core/rmem_max': 4 * MIB}
    sock = _Socket()

    short = size_socket(sock, 2 * MIB, limits.get)

    # The send buffer is under the limit's size and is left alone; the receive buffer's limit allows the size
    assert sock.asked == [(socket.SO_RCVBUF, 2 * MIB)]
    assert short == {'send': 'left to the kernel: net.core.wmem_max is 212992'}


def test_a_real_socket_gets_the_size_on_this_machine_or_says_why_not():
    """The real call on the machine the tests run on: what it reports matches what the socket then holds."""
    with socket.socket() as sock:
        short = size_socket(sock, 2 * MIB)
        send, receive = _sizes(sock)

    assert ('send' in short) == (send < 2 * MIB)
    assert ('receive' in short) == (receive < 2 * MIB)


# ---------------------------------------------------------------------------
# What is accepted from a listening socket
# ---------------------------------------------------------------------------


def test_a_connection_accepted_from_a_sized_listening_socket_has_its_sizes():
    """The sizes are set on the listening socket after listen(), as the server sets them once bound."""
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        listener.settimeout(HANG_GUARD_SECONDS)
        if size_socket(listener, 2 * MIB):
            pytest.skip('this machine does not give a 2 MiB socket buffer')
        with socket.create_connection(listener.getsockname(), timeout=HANG_GUARD_SECONDS):
            accepted, _address = listener.accept()
            with accepted:
                send, receive = _sizes(accepted)

    assert send >= 2 * MIB
    assert receive >= 2 * MIB


# ---------------------------------------------------------------------------
# A server's listening sockets
# ---------------------------------------------------------------------------


def test_every_listening_socket_is_sized_and_a_full_grant_is_not_a_warning(said):
    sockets = [_Socket(), _Socket()]

    size_listen_sockets(sockets, 2 * MIB, 'localhost:5565')

    assert [sock.asked for sock in sockets] == [[(socket.SO_SNDBUF, 2 * MIB), (socket.SO_RCVBUF, 2 * MIB)]] * 2
    assert said['warning'] == []
    assert len(said['debug']) == 1


def test_a_size_that_was_not_given_is_said_once_for_the_server(said):
    """Two listening sockets (IPv4 and IPv6) that are given less: one warning, not one per socket."""
    size_listen_sockets([_Socket(gives=65536), _Socket(gives=65536)], 2 * MIB, 'localhost:5565')

    assert len(said['warning']) == 1
    assert 'localhost:5565' in said['warning'][0]
    assert '65536 bytes given' in said['warning'][0]


def test_a_server_with_no_listening_socket_says_nothing(said):
    size_listen_sockets([], 2 * MIB, 'localhost:5565')

    assert said == {'warning': [], 'debug': []}


# ---------------------------------------------------------------------------
# The web server: sized once, when it has bound
# ---------------------------------------------------------------------------


class _Uvicorn:
    """uvicorn.Server as WebServer uses it: startup binds, and servers then holds the listening sockets."""

    listening: List[Any] = []

    def __init__(self, config: Any) -> None:
        self.config = config
        self.servers: List[Any] = []

    async def startup(self, sockets: Any = None) -> None:
        self.servers = [SimpleNamespace(sockets=list(self.listening))]

    async def shutdown(self, sockets: Any = None) -> None:
        return None


@pytest.fixture
def uvicorn_stand_in(monkeypatch):
    monkeypatch.setenv('RR_BASE_URL', 'http://127.0.0.1:54321')
    monkeypatch.setattr('ai.web.server.uvicorn.Server', _Uvicorn)
    monkeypatch.setattr(_Uvicorn, 'listening', [_Socket(), _Socket()])
    return _Uvicorn


async def test_a_web_server_sizes_its_listening_sockets_once_it_has_bound(uvicorn_stand_in, said):
    web = WebServer(config={'host': '127.0.0.1', 'port': 0, 'socketBufferBytes': 4 * MIB}, load_env=False)

    # Nothing is bound yet, so nothing was asked
    assert [sock.asked for sock in uvicorn_stand_in.listening] == [[], []]

    await web.server.startup()

    asked = [(socket.SO_SNDBUF, 4 * MIB), (socket.SO_RCVBUF, 4 * MIB)]
    assert [sock.asked for sock in uvicorn_stand_in.listening] == [asked, asked]


async def test_a_web_server_given_no_size_leaves_its_sockets_as_the_system_made_them(uvicorn_stand_in, said):
    web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

    await web.server.startup()

    assert [sock.asked for sock in uvicorn_stand_in.listening] == [[], []]
    assert said == {'warning': [], 'debug': []}


async def test_a_size_that_cannot_be_set_does_not_stop_the_callbacks_after_the_bind(
    uvicorn_stand_in, said, monkeypatch
):
    """The start goes on: the callbacks registered for the bind still run."""
    monkeypatch.setattr(_Uvicorn, 'listening', [_Socket(refuses=True)])
    web = WebServer(config={'host': '127.0.0.1', 'port': 0, 'socketBufferBytes': 4 * MIB}, load_env=False)
    ran: List[str] = []
    web.on_bound(lambda: ran.append('bound'))

    await web.server.startup()

    assert ran == ['bound']
    assert len(said['warning']) == 1


# ---------------------------------------------------------------------------
# Which size each server asks for
# ---------------------------------------------------------------------------


def test_the_sizes_are_two_mib_for_the_server_and_four_for_a_task():
    assert CONST_EAAS_SOCKET_BUFFER_BYTES == 2 * MIB
    assert CONST_NODE_SOCKET_BUFFER_BYTES == 4 * MIB


class _Built(Exception):
    """Raised by the stand-in web server once it has its config: the rest of the start is not under test."""


async def test_the_server_asks_for_its_size(monkeypatch):
    seen: Dict[str, Any] = {}

    def web_server(config: Dict[str, Any], standardEndpoints: bool) -> Any:
        seen.update(config)
        raise _Built()

    monkeypatch.setattr(eaas, 'WebServer', web_server)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)

    with pytest.raises(_Built):
        await eaas._prepare_server({'host': '127.0.0.1', 'port': 5636}, {'server': None, 'sockets': []})

    assert seen['socketBufferBytes'] == CONST_EAAS_SOCKET_BUFFER_BYTES


async def test_a_size_the_caller_named_for_the_server_is_kept(monkeypatch):
    seen: Dict[str, Any] = {}

    def web_server(config: Dict[str, Any], standardEndpoints: bool) -> Any:
        seen.update(config)
        raise _Built()

    monkeypatch.setattr(eaas, 'WebServer', web_server)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)

    with pytest.raises(_Built):
        await eaas._prepare_server(
            {'host': '127.0.0.1', 'port': 5636, 'socketBufferBytes': MIB}, {'server': None, 'sockets': []}
        )

    assert seen['socketBufferBytes'] == MIB


def test_a_task_asks_for_its_size(monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345', '--data_host=127.0.0.1'])
    seen: Dict[str, Any] = {}

    def web_server(config: Optional[Dict[str, Any]] = None, on_startup: Any = None, **kwargs: Any) -> Any:
        seen.update(config or {})
        raise _Built()

    monkeypatch.setattr('ai.web.WebServer', web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock(name='future'))

    with pytest.raises(_Built):
        node._setup_shared_web_server()

    assert seen == {'host': '127.0.0.1', 'port': 12345, 'socketBufferBytes': CONST_NODE_SOCKET_BUFFER_BYTES}
