# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Unit tests for ai.egress.core: the proxy's own thread, loop, pool and listeners.

These tests open real sockets on 127.0.0.1 with ports the system picks.
"""

from __future__ import annotations

import logging
import socket
import threading
import time

import httpx
import pytest
from fastapi import FastAPI

from ai.egress.core import ProxyCore, ProxyCoreError


@pytest.fixture
def core():
    proxy = ProxyCore(workers=4, name='egress-test')
    proxy.start()
    try:
        yield proxy
    finally:
        proxy.stop()


def test_the_loop_runs_on_a_thread_of_its_own(core):
    async def where():
        return threading.current_thread().name

    assert core.call(where(), 5) == 'egress-test-loop'
    assert threading.current_thread().name != 'egress-test-loop'


def test_blocking_calls_run_on_the_worker_pool(core):
    async def run():
        return await core.run_blocking(lambda: threading.current_thread().name)

    assert core.call(run(), 5).startswith('egress-test-worker')


def test_start_twice_is_refused_and_stop_twice_is_safe():
    proxy = ProxyCore(workers=1)
    proxy.start()
    with pytest.raises(ProxyCoreError):
        proxy.start()
    proxy.stop()
    proxy.stop()
    with pytest.raises(ProxyCoreError):
        _ = proxy.loop


def test_an_http_app_is_served_on_the_port_the_system_picked(core):
    app = FastAPI()

    @app.get('/ping')
    async def ping():
        return {'thread': threading.current_thread().name}

    listener = core.add_http_app('http', app, '127.0.0.1')
    assert listener.port > 0
    response = httpx.get(f'http://127.0.0.1:{listener.port}/ping', timeout=5)
    assert response.json() == {'thread': 'egress-test-loop'}


def test_an_http_listener_leaves_the_processs_logging_alone(core):
    # uvicorn.Config reconfigures the uvicorn loggers process-wide when given a
    # log_config or a log_level; inside the EaaS server that would undo the
    # server's own access-log setup and its credential redaction
    names = ('uvicorn', 'uvicorn.error', 'uvicorn.access', 'uvicorn.asgi')
    marker = logging.Handler()
    logging.getLogger('uvicorn.access').addHandler(marker)
    try:
        before = {n: (logging.getLogger(n).level, list(logging.getLogger(n).handlers)) for n in names}
        core.add_http_app('http', FastAPI(), '127.0.0.1')
        after = {n: (logging.getLogger(n).level, list(logging.getLogger(n).handlers)) for n in names}
        assert after == before
    finally:
        logging.getLogger('uvicorn.access').removeHandler(marker)


def test_a_tcp_listener_serves_plain_streams(core):
    async def echo(reader, writer):
        writer.write((await reader.readline()).upper())
        await writer.drain()
        writer.close()

    listener = core.add_tcp_listener('echo', echo, '127.0.0.1')
    with socket.create_connection(('127.0.0.1', listener.port), timeout=5) as conn:
        conn.sendall(b'hello\n')
        assert conn.recv(16) == b'HELLO\n'


def test_stop_closes_every_listener():
    proxy = ProxyCore(workers=1)
    proxy.start()
    app = FastAPI()
    http_port = proxy.add_http_app('http', app, '127.0.0.1').port

    async def noop(reader, writer):
        writer.close()

    tcp_port = proxy.add_tcp_listener('tcp', noop, '127.0.0.1').port
    assert len(proxy.listeners) == 2
    proxy.stop()
    for port in (http_port, tcp_port):
        with pytest.raises(OSError):
            socket.create_connection(('127.0.0.1', port), timeout=2).close()


def test_stop_cancels_the_connections_still_served_and_awaits_their_cleanup():
    # A handler waiting on a silent client: stop cancels it on the loop, its
    # cleanup runs before the loop stops, and the client sees the close
    proxy = ProxyCore(workers=1)
    proxy.start()
    started, cleaned = threading.Event(), threading.Event()

    async def wait_for_the_client(reader, writer):
        started.set()
        try:
            await reader.read()
        finally:
            writer.close()
            cleaned.set()

    port = proxy.add_tcp_listener('tcp', wait_for_the_client, '127.0.0.1').port
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=5) as conn:
            assert started.wait(5)
            began = time.monotonic()
            proxy.stop()
            assert cleaned.is_set()
            assert time.monotonic() - began < 2
            conn.settimeout(5)
            try:
                assert conn.recv(16) == b''
            except (ConnectionResetError, ConnectionAbortedError):
                pass
    finally:
        proxy.stop()


def test_a_connection_whose_task_starts_after_the_close_began_is_closed_unserved(core, monkeypatch):
    # The close cancels the tasks it finds; a connection accepted just before
    # it whose task first runs afterwards is missed by that pass, so it must
    # never reach the handler (where a silent client would hold wait_closed)
    import asyncio

    callbacks, served = [], []
    real_start_server = asyncio.start_server

    async def recording_start_server(callback, *args, **kwargs):
        callbacks.append(callback)
        return await real_start_server(callback, *args, **kwargs)

    monkeypatch.setattr(asyncio, 'start_server', recording_start_server)

    async def handler(reader, writer):
        served.append(writer)

    listener = core.add_tcp_listener('tcp', handler, '127.0.0.1')

    class _Writer:
        closed = False

        def close(self):
            self.closed = True

    async def close_then_arrive():
        await listener._close()
        writer = _Writer()
        await callbacks[0](None, writer)
        return writer

    writer = core.call(close_then_arrive(), 5)
    assert served == [] and writer.closed


def test_a_port_already_taken_is_reported(core):
    holder = socket.socket()
    holder.bind(('127.0.0.1', 0))
    holder.listen(1)
    try:
        with pytest.raises(ProxyCoreError):
            core.add_tcp_listener('tcp', lambda r, w: None, '127.0.0.1', holder.getsockname()[1])
    finally:
        holder.close()
