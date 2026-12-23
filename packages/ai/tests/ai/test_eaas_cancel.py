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

    seen = {'constructed': False, 'served': False, 'shutdown': 0}

    class FakeServer:
        def __init__(self, config, standardEndpoints):
            seen['constructed'] = True
            self.app = SimpleNamespace(state=SimpleNamespace())
            self._user_shutdown = None

        def use(self, name):
            if name == 'task':
                self.app.state.task = SimpleNamespace(subscribe_server_bus=lambda: None)
                self.app.state.app_build = SimpleNamespace(start=lambda: None)

                async def _shutdown():
                    seen['shutdown'] += 1

                self._user_shutdown = _shutdown

        async def _on_shutdown(self):
            if self._user_shutdown is not None:
                await self._user_shutdown()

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


async def test_run_rolls_back_initialized_modules_when_cancelled_after_task_use(monkeypatch):
    """Cancelling startup after server.use('task') runs registered shutdown hooks before exiting."""
    from ai.account import account

    seen = _boot(monkeypatch)
    flag = False

    async def cancel_during_init(_server):
        nonlocal flag
        flag = True

    monkeypatch.setattr(account, 'init_account', cancel_during_init)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: flag, raising=False)

    await eaas.run()

    assert seen['served'] is False
    assert seen['shutdown'] == 1


async def test_run_rolls_back_initialized_modules_on_startup_exception(monkeypatch):
    """An exception after server.use('task') runs registered shutdown hooks before propagating."""
    from ai.modules import shell

    seen = _boot(monkeypatch)
    monkeypatch.setattr(shell, 'register_public_pages', AsyncMock(side_effect=RuntimeError('pages boom')))
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: False, raising=False)

    with pytest.raises(RuntimeError, match='pages boom'):
        await eaas.run()

    assert seen['served'] is False
    assert seen['shutdown'] == 1


async def test_run_propagates_external_cancellation_during_watcher_cleanup(monkeypatch):
    """External cancellation queued right before watcher cleanup must not be swallowed or reach serve()."""
    from ai.modules import shell

    seen = _boot(monkeypatch)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: False, raising=False)

    async def cancel_self_on_last_step(_server):
        task = asyncio.current_task()
        assert task is not None
        task.cancel()

    monkeypatch.setattr(shell, 'register_public_pages', cancel_self_on_last_step)

    with pytest.raises(asyncio.CancelledError):
        await eaas.run()

    assert seen['served'] is False
    assert seen['shutdown'] == 1


async def test_run_rollback_completes_when_engine_cancel_arrives_during_shutdown(monkeypatch):
    """SIGTERM arriving while rollback awaits cleanup must not cancel remaining shutdown steps."""
    from ai.modules import shell

    steps = []
    flag = False
    shutdown_started = asyncio.Event()

    _boot(monkeypatch)

    class SlowRollbackServer:
        def __init__(self, config, standardEndpoints):
            self.app = SimpleNamespace(state=SimpleNamespace())
            self._user_shutdown = None

        def use(self, name):
            if name == 'task':
                self.app.state.task = SimpleNamespace(subscribe_server_bus=lambda: None)
                self.app.state.app_build = SimpleNamespace(start=lambda: None)

                async def _shutdown():
                    steps.append('end_live_runs_start')
                    shutdown_started.set()
                    await asyncio.sleep(0.08)
                    steps.append('task_server_shutdown_done')

                self._user_shutdown = _shutdown

        async def _on_shutdown(self):
            if self._user_shutdown is not None:
                await self._user_shutdown()

        async def serve(self):
            steps.append('serve')

    monkeypatch.setattr(eaas, 'WebServer', SlowRollbackServer)
    monkeypatch.setattr(shell, 'register_public_pages', AsyncMock(side_effect=RuntimeError('pages boom')))
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: flag, raising=False)

    run_task = asyncio.create_task(eaas.run())
    await asyncio.wait_for(shutdown_started.wait(), timeout=2.0)
    flag = True
    with pytest.raises(RuntimeError, match='pages boom'):
        await asyncio.wait_for(run_task, timeout=2.0)

    assert steps == ['end_live_runs_start', 'task_server_shutdown_done']


async def test_webserver_serve_runs_shutdown_once_on_early_cancel_return(monkeypatch):
    """Early cancellation returns in WebServer.serve() and _serve_unless_cancelled() still invoke shutdown once."""
    shutdowns = 0

    async def on_shutdown():
        nonlocal shutdowns
        shutdowns += 1

    # Case 1: cancelled before self.server.serve()
    server_a = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False, on_shutdown=on_shutdown)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: True, raising=False)
    await server_a.serve()
    assert shutdowns == 1

    # Case 2: cancelled right after capture_signals() inside _serve_unless_cancelled()
    shutdowns = 0
    flag = False
    server_b = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False, on_shutdown=on_shutdown)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: flag, raising=False)

    from contextlib import contextmanager

    original_capture = server_b.server.capture_signals

    @contextmanager
    def capture_then_cancel():
        nonlocal flag
        with original_capture():
            flag = True
            yield

    monkeypatch.setattr(server_b.server, 'capture_signals', capture_then_cancel)
    await server_b.serve()
    assert shutdowns == 1


async def test_webserver_serve_does_not_double_shutdown_after_lifespan(monkeypatch):
    """Once FastAPI lifespan starts, lifespan owns shutdown and WebServer.serve() does not run it twice."""
    shutdowns = 0

    async def on_shutdown():
        nonlocal shutdowns
        shutdowns += 1

    server = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False, on_shutdown=on_shutdown)
    monkeypatch.setattr(rocketlib, 'isCancelled', lambda: False, raising=False)

    async def fake_uvicorn_serve():
        async with server.app.router.lifespan_context(server.app):
            pass

    monkeypatch.setattr(server.server, 'serve', fake_uvicorn_serve)
    await server.serve()
    assert shutdowns == 1
