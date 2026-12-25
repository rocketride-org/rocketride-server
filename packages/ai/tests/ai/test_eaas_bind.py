"""ai.eaas — pre-binding fixed listening sockets before init_account writes to the store."""

import errno
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from ai import eaas
from ai.web.server import WebServer, _build_bound_port_publisher


def _fake_server(host='127.0.0.1', port=0, uds=None, fd=None):
    return SimpleNamespace(server=SimpleNamespace(config=SimpleNamespace(host=host, port=port, uds=uds, fd=fd)))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def test_port_zero_returns_no_prebound_sockets():
    assert eaas._bind_listen_sockets(_fake_server(port=0)) == []


def test_fixed_port_clash_exits_with_code_3():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(('127.0.0.1', 0))
        blocker.listen(1)
        port = blocker.getsockname()[1]
        with pytest.raises(SystemExit) as exc:
            eaas._bind_listen_sockets(_fake_server(host='127.0.0.1', port=port))
        assert exc.value.code == 3


def test_partial_bind_closes_earlier_sockets_on_clash(monkeypatch):
    port = _free_port()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(('127.0.0.1', 0))
        blocker.listen(1)
        busy_port = blocker.getsockname()[1]
        created = []
        real_socket = socket.socket

        def tracking_socket(*args, **kwargs):
            s = real_socket(*args, **kwargs)
            created.append(s)
            return s

        monkeypatch.setattr(socket, 'socket', tracking_socket)
        monkeypatch.setattr(
            socket,
            'getaddrinfo',
            lambda *_a, **_kw: [
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', port)),
                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', busy_port)),
            ],
        )
        with pytest.raises(SystemExit) as exc:
            eaas._bind_listen_sockets(_fake_server(host='localhost', port=port))
        assert exc.value.code == 3
        assert len(created) == 2
        assert all(s.fileno() == -1 for s in created)


def test_host_none_and_non_posix_skips_reuseaddr(monkeypatch):
    port = _free_port()
    seen_hosts = []
    seen_opts = []
    real_getaddrinfo = socket.getaddrinfo
    real_socket = socket.socket

    class RecordingSocket(real_socket):
        def setsockopt(self, level, optname, value):
            seen_opts.append((level, optname, value))
            return super().setsockopt(level, optname, value)

    def fake_getaddrinfo(host, p, **kwargs):
        seen_hosts.append(host)
        return real_getaddrinfo('127.0.0.1', p, **kwargs)

    monkeypatch.setattr(socket, 'getaddrinfo', fake_getaddrinfo)
    monkeypatch.setattr(socket, 'socket', RecordingSocket)
    monkeypatch.setattr(eaas.os, 'name', 'nt')

    sockets = eaas._bind_listen_sockets(_fake_server(host=None, port=port))
    try:
        assert seen_hosts == [None]
        assert len(sockets) == 1
        assert (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1) not in seen_opts
    finally:
        for s in sockets:
            s.close()


def test_eaddrnotavail_skipped_when_another_succeeds_and_reraised_when_none_bind(monkeypatch):
    port = _free_port()
    real_socket = socket.socket

    class SometimesUnavailable(real_socket):
        def bind(self, address):
            if address[0] == '192.0.2.1':
                raise OSError(errno.EADDRNOTAVAIL, 'cannot assign requested address')
            return super().bind(address)

    monkeypatch.setattr(socket, 'socket', SometimesUnavailable)
    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', port)),
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', port)),
        ],
    )
    sockets = eaas._bind_listen_sockets(_fake_server(host='localhost', port=port))
    try:
        assert len(sockets) == 1
    finally:
        for s in sockets:
            s.close()

    monkeypatch.setattr(
        socket,
        'getaddrinfo',
        lambda *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('192.0.2.1', port)),
        ],
    )
    with pytest.raises(OSError) as exc:
        eaas._bind_listen_sockets(_fake_server(host='localhost', port=port))
    assert exc.value.errno == errno.EADDRNOTAVAIL


async def test_run_closes_prebound_sockets_when_init_account_fails(monkeypatch):
    import rocketlib

    from ai.account import account

    bound = MagicMock()

    class FakeServer:
        def __init__(self, config, standardEndpoints):
            self.app = SimpleNamespace(state=SimpleNamespace())

        def use(self, name):
            if name == 'task':
                self.app.state.task = SimpleNamespace(subscribe_server_bus=lambda: None)

        async def serve(self, sockets=None):
            raise AssertionError('serve must not be called when init_account fails')

    monkeypatch.setattr(sys, 'argv', ['eaas.py'])
    monkeypatch.setattr(eaas, 'WebServer', FakeServer)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)
    monkeypatch.setattr(eaas, '_require_current_settings', lambda: None)
    monkeypatch.setattr(eaas, '_make_engine_private', lambda: None)
    monkeypatch.setattr(eaas, '_require_store', AsyncMock())
    monkeypatch.setattr(eaas, '_bind_listen_sockets', lambda _srv: [bound])
    monkeypatch.setattr(account, 'init_account', AsyncMock(side_effect=RuntimeError('boom')))
    monkeypatch.setattr(rocketlib, 'loadInstalledNodes', lambda folders=None: None, raising=False)

    with pytest.raises(RuntimeError, match='boom'):
        await eaas.run({'host': '127.0.0.1', 'port': 5636})

    bound.close.assert_called_once_with()


async def test_webserver_serve_forwards_sockets_and_logs_started_message():
    logged = []
    sock = MagicMock()
    uvicorn_server = SimpleNamespace(
        servers=[SimpleNamespace(sockets=[sock])],
        started=False,
        _log_started_message=logged.append,
        serve=AsyncMock(),
    )

    async def startup(sockets=None):
        uvicorn_server.started = True

    uvicorn_server.startup = startup
    uvicorn_server.startup = _build_bound_port_publisher(uvicorn_server, lambda: None)
    web = object.__new__(WebServer)
    web.server = uvicorn_server
    # serve() runs the module shutdown hooks when the lifespan never started (this bare server has none)
    web._on_shutdown = AsyncMock()

    await web.serve(sockets=[sock])
    uvicorn_server.serve.assert_awaited_once_with(sockets=[sock])

    await uvicorn_server.startup(sockets=[sock])
    assert logged == [[sock]]


def test_second_bind_on_same_fixed_port_exits_before_serve():
    port = _free_port()
    first = eaas._bind_listen_sockets(_fake_server(host='127.0.0.1', port=port))
    try:
        assert len(first) == 1
        with pytest.raises(SystemExit) as exc:
            eaas._bind_listen_sockets(_fake_server(host='127.0.0.1', port=port))
        assert exc.value.code == 3
    finally:
        for sock in first:
            sock.close()
