"""ai.eaas & ai.web.server — SIGTERM/SIGINT during start-up stops cleanly with exit 0."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import rocketlib

from ai import eaas
from ai.web.server import WebServer


def _boot(monkeypatch, *, require_store=None):
    """Stub eaas.run() startup steps so cancellation can be exercised without a real store or socket."""
    from ai.account import account
    from ai.modules import shell
    from ai.modules.task import node_store

    seen = {'constructed': False, 'served': False}

    class FakeServer:
        def __init__(self, config, standardEndpoints):
            seen['constructed'] = True
            self.app = SimpleNamespace(state=SimpleNamespace())

        def use(self, name):
            if name == 'task':
                self.app.state.task = SimpleNamespace(subscribe_server_bus=lambda: None)

        async def serve(self):
            seen['served'] = True

    monkeypatch.setattr(sys, 'argv', ['eaas.py'])
    monkeypatch.setattr(eaas, 'WebServer', FakeServer)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)
    monkeypatch.setattr(eaas, '_require_current_settings', lambda: None)
    monkeypatch.setattr(eaas, '_set_switch_interval', lambda: None)
    monkeypatch.setattr(eaas, '_make_engine_private', lambda: None)
    monkeypatch.setattr(eaas, '_require_store', require_store or AsyncMock())
    monkeypatch.setattr(account, 'init_account', AsyncMock())
    monkeypatch.setattr(shell, 'register_public_pages', AsyncMock())
    monkeypatch.setattr(node_store, 'refresh_declarations', AsyncMock())
    monkeypatch.setattr(node_store, 'unavailable', lambda: None)
    monkeypatch.setattr(rocketlib, 'loadInstalledNodes', lambda folders=None: None, raising=False)
    return seen


async def test_run_exits_cleanly_when_cancelled_before_start(monkeypatch):
    """If the C++ engine already caught SIGTERM/SIGINT during imports, run() returns without starting."""
    seen = _boot(monkeypatch)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: True, raising=False)

    await eaas.run()

    assert seen['constructed'] is False
    assert seen['served'] is False


async def test_run_interrupts_slow_startup_step_on_cancel(monkeypatch):
    """A signal arriving mid-startup cancels the slow step promptly and never calls serve()."""
    cancelled = False
    started = asyncio.Event()

    async def slow_store():
        started.set()
        await asyncio.sleep(30)

    seen = _boot(monkeypatch, require_store=slow_store)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: cancelled, raising=False)

    run_task = asyncio.create_task(eaas.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    cancelled = True
    await asyncio.wait_for(run_task, timeout=2.0)

    assert seen['served'] is False


async def test_webserver_serve_skips_binding_when_cancelled(monkeypatch):
    """WebServer.serve() aborts before binding sockets if the engine was cancelled just before serve()."""
    server = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
    bound = False

    async def fail_if_called(sockets=None):
        nonlocal bound
        bound = True

    monkeypatch.setattr(server.server, 'startup', fail_if_called)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: True, raising=False)

    await server.serve()

    assert bound is False


async def test_webserver_inner_serve_skips_when_cancelled_after_capture(monkeypatch):
    """Even if cancellation lands right as capture_signals() installs handlers, _serve() does not bind."""
    server = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
    bound = False
    flag = False

    async def fail_if_called(sockets=None):
        nonlocal bound
        bound = True

    monkeypatch.setattr(server.server, 'startup', fail_if_called)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: flag, raising=False)

    # First check in WebServer.serve() sees False; flip to True before _serve runs
    original_capture = server.server.capture_signals

    from contextlib import contextmanager

    @contextmanager
    def capture_then_cancel():
        nonlocal flag
        with original_capture():
            flag = True
            yield

    monkeypatch.setattr(server.server, 'capture_signals', capture_then_cancel)

    await server.serve()

    assert bound is False


async def test_run_propagates_external_cancellation_when_engine_not_cancelled(monkeypatch):
    """Cancelling eaas.run() externally without engine cancel still raises asyncio.CancelledError."""
    started = asyncio.Event()

    async def slow_store():
        started.set()
        await asyncio.sleep(30)

    _boot(monkeypatch, require_store=slow_store)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: False, raising=False)

    run_task = asyncio.create_task(eaas.run())
    await asyncio.wait_for(started.wait(), timeout=2.0)
    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run_task


async def test_webserver_on_tick_stops_when_engine_cancels_after_serve_entry(monkeypatch):
    """If the C++ Signal Listener sets isCancelled() after _serve starts, on_tick() stops the loop."""
    server = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
    flag = False
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: flag, raising=False)

    assert await server.server.on_tick(0) is False
    assert server.server.should_exit is False

    flag = True
    assert await server.server.on_tick(1) is True
    assert server.server.should_exit is True

