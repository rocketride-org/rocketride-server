"""
Unit tests for ai.node — the subprocess entrypoint helpers.

ai.node is the Python script that the C engine spawns for every pipeline.
It runs `processArguments` (a blocking C call into the engine) on the
main thread; alongside, it now bootstraps a shared FastAPI WebServer on
the background `server_loop` so EaaS can reach the subprocess for DAP
traffic regardless of pipeline shape.

Because `run()` blocks indefinitely on `processArguments` in production,
this test file targets the small `_setup_shared_web_server()` and
`_teardown_shared_web_server()` helpers in isolation. They're pure-logic
and small-state, exactly the surface that benefits from unit coverage.

These tests pin the contract that the shared-web-server bootstrap must
satisfy:

- ``_setup`` returns ``(None, None)`` when ``--data_port`` is absent from
  ``sys.argv`` (legacy / direct invocations stay working).
- ``_setup`` constructs ``WebServer`` with the parsed host/port when
  ``--data_port=N`` is present, calls ``.use('data')`` on it, schedules
  ``serve()`` on ``server_loop``, and blocks until the server's startup
  callback fires.
- ``_setup`` returns even if the startup callback never fires, logging
  a debug message once the timeout elapses.
- ``_teardown`` is a no-op when given ``(None, None)``.
- ``_teardown`` calls ``server.stop()`` and awaits the future when the
  server is set, swallowing exceptions from either so cleanup never
  masks the original error.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import ai.node as node


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fire_startup_callback_async(on_startup) -> None:
    """Invoke an ``on_startup`` async callback on a fresh background loop.

    Simulates what would happen when ``WebServer.serve()`` triggers the
    lifespan callback — the callback runs on the asyncio loop, sets the
    threading.Event, and releases the caller's blocking wait.
    """

    def fire():
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(on_startup())
        finally:
            loop.close()

    threading.Thread(target=fire, daemon=True).start()


def _fire_startup_callback_now(on_startup) -> None:
    """Invoke an ``on_startup`` async callback and return once it has run.

    Unlike :pyfunc:`_fire_startup_callback_async`, the event is set before this
    returns. Tests that need ``signalled`` to be true use this so they cannot
    race the wait's own timeout on a loaded machine.
    """
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(on_startup())
    finally:
        loop.close()


# ---------------------------------------------------------------------------
# _setup_shared_web_server — argv parsing and gating
# ---------------------------------------------------------------------------


def test_setup_returns_none_when_data_port_absent(monkeypatch):
    """No --data_port → no server, no error.

    Nothing to bind, and a pipeline with no Python source node never needs
    the DAP channel.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py'])

    assert node._setup_shared_web_server() == (None, None)


def test_setup_builds_no_server_when_data_port_absent(monkeypatch):
    """The no-port path must not construct a WebServer at all — not even an unbound one."""
    constructed = []

    def fake_web_server(config=None, on_startup=None, **kwargs):
        constructed.append(config)
        return MagicMock(name='WebServer-instance')

    monkeypatch.setattr(sys, 'argv', ['node.py'])
    monkeypatch.setattr('ai.web.WebServer', fake_web_server)

    node._setup_shared_web_server()

    assert constructed == []


# ---------------------------------------------------------------------------
# _setup_shared_web_server — WebServer construction with --data_port set
# ---------------------------------------------------------------------------


def test_setup_constructs_WebServer_with_parsed_host_and_port(monkeypatch):
    """With --data_port=N --data_host=H, WebServer is built bound to (H, N)."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345', '--data_host=127.0.0.1'])

    captured = {}

    def fake_web_server(config=None, on_startup=None, **kwargs):
        captured['config'] = config
        captured['on_startup'] = on_startup
        _fire_startup_callback_async(on_startup)
        return MagicMock(name='WebServer-instance')

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock(name='future'))

    node._setup_shared_web_server()

    assert captured['config']['host'] == '127.0.0.1'
    assert captured['config']['port'] == 12345


def test_setup_does_not_reload_the_engine_dotenv(monkeypatch):
    """The subprocess runs on the allowlisted env the engine handed it; the
    shared WebServer must not read the engine's .env and put excluded names back.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])

    captured = {}

    def fake_web_server(config=None, on_startup=None, **kwargs):
        captured.update(kwargs)
        _fire_startup_callback_async(on_startup)
        return MagicMock(name='WebServer-instance')

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock(name='future'))

    node._setup_shared_web_server()

    assert captured['load_env'] is False


def test_setup_defaults_host_to_localhost_when_only_data_port_provided(monkeypatch):
    """--data_port alone → host defaults to localhost (cloud-safe default)."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=20001'])

    captured = {}

    def fake_web_server(config=None, on_startup=None, **kwargs):
        captured['config'] = config
        _fire_startup_callback_async(on_startup)
        return MagicMock()

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock())

    node._setup_shared_web_server()

    assert captured['config']['host'] == '127.0.0.1'
    assert captured['config']['port'] == 20001


def test_setup_calls_use_data_on_the_constructed_server(monkeypatch):
    """The shared server must register /task/data via .use('data')."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])

    server_instance = MagicMock(name='WebServer-instance')

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_async(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock())

    node._setup_shared_web_server()

    # No --data_token_sha256 on this argv, so the module fails closed
    name, config = server_instance.use.call_args.args
    assert name == 'data'
    assert config['token_sha256'] is None


def test_setup_schedules_serve_on_server_loop(monkeypatch):
    """``serve()`` is scheduled on the module-level ``server_loop``."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])

    server_instance = MagicMock(name='WebServer-instance')
    serve_coro = MagicMock(name='serve-coroutine')
    server_instance.serve = MagicMock(return_value=serve_coro)

    captured = {}

    def fake_run_coroutine_threadsafe(coro, loop):
        captured['coro'] = coro
        captured['loop'] = loop
        return MagicMock(name='future')

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_async(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', fake_run_coroutine_threadsafe)

    node._setup_shared_web_server()

    # Server.serve() was called and its result was passed to run_coroutine_threadsafe
    server_instance.serve.assert_called_once()
    assert captured['coro'] is serve_coro
    assert captured['loop'] is node.server_loop


def test_setup_returns_server_and_future(monkeypatch):
    """``_setup`` returns the WebServer instance and the scheduled future."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])

    server_instance = MagicMock(name='WebServer-instance')
    future = MagicMock(name='future')

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_async(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    returned_server, returned_future = node._setup_shared_web_server()

    assert returned_server is server_instance
    assert returned_future is future


# ---------------------------------------------------------------------------
# _setup_shared_web_server — startup-event handshake
# ---------------------------------------------------------------------------


@pytest.mark.full
def test_setup_blocks_until_on_startup_fires(monkeypatch):
    """``_setup`` must not return until the WebServer's on_startup callback runs."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])

    on_startup_holder = {}
    return_marker = []
    # Signal-based handoff: the fake server sets this once it has captured
    # the callback, so the test never races against `_setup_shared_web_server`
    # on a slow runner.
    callback_captured = threading.Event()

    def fake_web_server(config=None, on_startup=None, **kwargs):
        on_startup_holder['cb'] = on_startup
        callback_captured.set()
        # Note: do NOT fire on_startup here — the test controls timing.
        return MagicMock()

    # A real serve() future is pending while the server runs, and the wait polls
    # it: a bare MagicMock would report done() truthy and end the wait at once.
    pending_future = MagicMock(name='future')
    pending_future.done.return_value = False

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: pending_future)

    # Use a sub-thread so we can observe whether _setup is still blocked.
    def call_setup():
        node._setup_shared_web_server()
        return_marker.append('returned')

    setup_thread = threading.Thread(target=call_setup, daemon=True)
    setup_thread.start()

    # Wait for the fake server to capture the callback before touching it.
    assert callback_captured.wait(timeout=2.0), 'on_startup callback was never captured'

    # Give _setup a moment to reach the wait.
    setup_thread.join(timeout=0.2)
    assert return_marker == [], '_setup returned before on_startup fired'

    # Now fire on_startup — _setup should release within milliseconds.
    _fire_startup_callback_async(on_startup_holder['cb'])

    setup_thread.join(timeout=2.0)
    assert return_marker == ['returned'], '_setup did not return after on_startup fired'


def test_setup_returns_even_when_startup_callback_never_fires(monkeypatch):
    """If startup never signals within the timeout, ``_setup`` still returns."""
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])
    # Make the timeout tiny so the test isn't slow.
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.05)

    def fake_web_server(config=None, on_startup=None, **kwargs):
        # Never fire on_startup.
        return MagicMock()

    # A live serve() future is pending. A bare MagicMock reports done() truthy,
    # which would end both waits on their first pass and leave the 0.05s budget
    # unspent — the timeout path this test exists for would never be reached.
    pending_future = MagicMock(name='future')
    pending_future.done.return_value = False

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: pending_future)

    debug_messages = []
    monkeypatch.setattr(node, 'debug', lambda msg, *a, **kw: debug_messages.append(str(msg)))
    monkeypatch.setattr(node, 'warning', lambda msg, *a, **kw: None)

    server, future = node._setup_shared_web_server()

    # Returned despite timeout.
    assert server is not None
    assert future is not None
    # And logged something about the timeout.
    assert any('timeout' in m.lower() or 'startup' in m.lower() for m in debug_messages), (
        f'expected timeout/startup mention in debug log; got {debug_messages!r}'
    )


def test_setup_reraises_when_serve_future_already_failed(monkeypatch):
    """If ``serve()`` exits before signalling startup, ``_setup`` must re-raise.

    Pins the fail-fast contract: rather than publishing a dead ``shared_web_server``
    whose ``/task/data`` is unreachable for the rest of the subprocess lifetime,
    the call site must surface the bind-failure exception immediately so source
    nodes don't silently fail when they try to write ``state.target``.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])
    # Tiny timeout: the wait elapses, then the done()/result() branch fires.
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.05)

    future = MagicMock(name='future')
    future.done.return_value = True
    future.result.side_effect = RuntimeError('bind failed')

    def fake_web_server(config=None, on_startup=None, **kwargs):
        return MagicMock(name='WebServer-instance')

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    with pytest.raises(RuntimeError, match='bind failed'):
        node._setup_shared_web_server()


@pytest.mark.full
def test_setup_reraises_without_waiting_out_the_timeout(monkeypatch):
    """A ``serve()`` that dies before the callback fires is reported at once.

    Nothing will ever set the event, so waiting out the full budget before
    looking at the future would delay the diagnosis by exactly that long.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345'])
    # Generous on purpose: the point of the test is that it is not spent.
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 30.0)

    future = MagicMock(name='future')
    future.done.return_value = True
    future.result.side_effect = RuntimeError('lifespan startup failed')

    def fake_web_server(config=None, on_startup=None, **kwargs):
        # Never fire on_startup: the failure precedes it.
        return MagicMock(name='WebServer-instance')

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    started_at = time.monotonic()
    with pytest.raises(RuntimeError, match='lifespan startup failed'):
        node._setup_shared_web_server()
    elapsed = time.monotonic() - started_at

    assert elapsed < 5.0, f'should not have waited out the 30s budget; took {elapsed:.1f}s'


def test_setup_reports_a_server_that_stopped_before_listening(monkeypatch):
    """``serve()`` ending cleanly during startup must not return in silence.

    It raises nothing, so the fail-fast branch has nothing to re-raise — but the
    listener never came up either, and the caller is about to publish a
    ``shared_web_server`` whose ``/task/data`` stays unreachable for the rest of
    the subprocess's life. That is the one path that can hand back a dead server.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_host=127.0.0.1', '--data_port=12345'])

    server_instance = MagicMock(name='WebServer-instance')
    server_instance.server.started = False

    # Completed, and completed cleanly: result() returns rather than raising.
    future = MagicMock(name='future')
    future.done.return_value = True
    future.result.return_value = None

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_now(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    warnings = []
    monkeypatch.setattr(node, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))
    monkeypatch.setattr(node, 'debug', lambda msg, *a, **kw: None)

    node._setup_shared_web_server()

    assert any('stopped before it began listening on 127.0.0.1:12345' in m for m in warnings), (
        f'a cleanly-stopped server must be named, not returned silently; got {warnings!r}'
    )


def test_setup_reports_when_the_listener_never_comes_up(monkeypatch):
    """Startup signalled but no socket bound is its own diagnosis.

    A different fault from "the callback never fired", and the one a reserved or
    occupied port produces, so it must name the endpoint and stay quiet about
    the callback.
    """
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_host=127.0.0.1', '--data_port=12345'])
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.05)

    # A bare MagicMock reports done() truthy and started truthy, which would
    # leave the poll at the future branch and never reach the deadline.
    server_instance = MagicMock(name='WebServer-instance')
    server_instance.server.started = False
    future = MagicMock(name='future')
    future.done.return_value = False

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_now(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    warnings = []
    debugs = []
    monkeypatch.setattr(node, 'warning', lambda msg, *a, **kw: warnings.append(str(msg)))
    monkeypatch.setattr(node, 'debug', lambda msg, *a, **kw: debugs.append(str(msg)))

    server, returned_future = node._setup_shared_web_server()

    assert server is not None
    assert returned_future is not None
    # A warning, not a debug: engLib's debug() is gated on the DebugOut level,
    # which is off by default, so a failure routed through it would be invisible
    # exactly when it matters.
    assert any('never began listening on 127.0.0.1:12345' in m for m in warnings), (
        f'expected the listener case named as a warning; got {warnings!r}'
    )
    assert not any('did not signal' in m for m in debugs), (
        f'callback did fire, so the not-signalled line must stay quiet; got {debugs!r}'
    )


def test_setup_is_quiet_when_the_listener_comes_up(monkeypatch):
    """A healthy startup logs nothing — the control for the test above."""
    # Healthy includes the engine's token hash
    monkeypatch.setattr(
        sys, 'argv', ['node.py', '--data_host=127.0.0.1', '--data_port=12345', f'--data_token_sha256={"a" * 64}']
    )
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.5)

    server_instance = MagicMock(name='WebServer-instance')
    server_instance.server.started = True
    future = MagicMock(name='future')
    future.done.return_value = False

    def fake_web_server(config=None, on_startup=None, **kwargs):
        _fire_startup_callback_now(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: future)

    messages = []
    monkeypatch.setattr(node, 'debug', lambda msg, *a, **kw: messages.append(str(msg)))
    monkeypatch.setattr(node, 'warning', lambda msg, *a, **kw: messages.append(str(msg)))

    node._setup_shared_web_server()

    assert messages == [], f'a healthy startup should be silent; got {messages!r}'


# ---------------------------------------------------------------------------
# _teardown_shared_web_server — safe cleanup
# ---------------------------------------------------------------------------


def test_teardown_is_noop_for_None_server():
    """Teardown with no server (no --data_port path) must not raise."""
    # Must not raise.
    node._teardown_shared_web_server(None, None)


def test_teardown_calls_stop_and_awaits_future():
    """Teardown calls server.stop() and waits on the future when both are set."""
    server = MagicMock(name='server')
    future = MagicMock(name='future')

    node._teardown_shared_web_server(server, future)

    server.stop.assert_called_once()
    future.result.assert_called_once()


def test_teardown_swallows_stop_exceptions():
    """A stop() exception must not propagate — cleanup must not mask original error."""
    server = MagicMock(name='server')
    server.stop.side_effect = RuntimeError('stop failed')
    future = MagicMock(name='future')

    # Must not raise.
    node._teardown_shared_web_server(server, future)

    server.stop.assert_called_once()


def test_teardown_swallows_future_result_exceptions():
    """A future.result() exception must not propagate either."""
    server = MagicMock(name='server')
    future = MagicMock(name='future')
    future.result.side_effect = RuntimeError('future failed')

    # Must not raise.
    node._teardown_shared_web_server(server, future)

    future.result.assert_called_once()


def test_teardown_still_calls_stop_when_future_is_None():
    """If the future is missing but the server isn't, still stop the server."""
    server = MagicMock(name='server')

    node._teardown_shared_web_server(server, None)

    server.stop.assert_called_once()


# ---------------------------------------------------------------------------
# require_shared_web_server — the guard source nodes call
# ---------------------------------------------------------------------------


def test_require_returns_the_shared_server_when_set(monkeypatch):
    """Happy path (EaaS): the guard hands back the server untouched."""
    server = MagicMock(name='server')
    monkeypatch.setattr(node, 'shared_web_server', server)

    assert node.require_shared_web_server('webhook') is server


def test_require_raises_named_error_when_no_shared_server(monkeypatch):
    """No server → RuntimeError naming the node and --data_port, never AttributeError.

    Without this guard the caller does `node.shared_web_server.app.state.target = ...`
    and the pipeline dies with "'NoneType' object has no attribute 'app'" raised
    out of scanObjects, which names neither the cause nor the fix.
    """
    monkeypatch.setattr(node, 'shared_web_server', None)

    with pytest.raises(RuntimeError, match='data_port'):
        node.require_shared_web_server('webhook')


def test_require_error_names_the_calling_node(monkeypatch):
    """The node name reaches the message, so the log says which source failed."""
    monkeypatch.setattr(node, 'shared_web_server', None)

    with pytest.raises(RuntimeError, match='dropper'):
        node.require_shared_web_server('dropper')


def test_run_refuses_when_the_task_could_not_be_made_private(monkeypatch):
    """A task that should hide its /proc entries and could not must not run pipeline code."""
    started = []
    monkeypatch.setattr(node, '_proc_private_error', 'prctl failed')
    monkeypatch.setattr(node, '_start_event_loop', lambda: started.append(True))
    monkeypatch.setattr(node, 'warning', lambda *a, **k: None)

    with pytest.raises(node.TaskNotPrivateError, match='could not make the task process private'):
        node.run()
    assert started == []


def test_a_run_that_fails_before_the_engine_takes_over_exits_non_zero():
    """
    In a container for custom nodes, an import that fails at the start is a failed run, not a completed one.

    Each run is a process of its own, as the engine starts it: a run changes its process for good (its import
    path, its event loop, the trust store it checks certificates against).
    """
    script = (
        'import runpy, sys\n'
        "sys.argv = ['node.py']\n"
        "sys.modules['ai.web.metrics'] = None\n"
        f"runpy.run_path({node.__file__!r}, run_name='__main__')\n"
    )

    def code(environ):
        return subprocess.run([sys.executable, '-c', script], env=environ, capture_output=True, timeout=300).returncode

    environ = {name: value for name, value in os.environ.items() if name != 'RR_CUSTOM_NODES'}
    assert code(environ) == 0  # any other run ends as before
    assert code({**environ, 'RR_CUSTOM_NODES': '1'}) == 1


# ---------------------------------------------------------------------------
# _setup_shared_web_server — the data-channel token and the standard endpoints
# ---------------------------------------------------------------------------


def _capture_use(monkeypatch, argv):
    """Run ``_setup`` with ``argv`` and return the fake server and warnings.

    Args:
        monkeypatch: pytest fixture.
        argv: The process argv to simulate.

    Returns:
        tuple: ``(server_instance, warnings, web_server_kwargs)``.
    """
    monkeypatch.setattr(sys, 'argv', argv)

    server_instance = MagicMock(name='WebServer-instance')
    warnings = []
    captured = {}

    def fake_web_server(config=None, on_startup=None, **kwargs):
        """Stand in for WebServer: keep its keyword arguments and fire the startup callback."""
        captured.update(kwargs)
        _fire_startup_callback_async(on_startup)
        return server_instance

    monkeypatch.setattr('ai.web.WebServer', fake_web_server)
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock())
    monkeypatch.setattr(node, 'warning', warnings.append)

    node._setup_shared_web_server()
    return server_instance, warnings, captured


HASH = 'a' * 64


def test_setup_turns_off_the_standard_endpoints(monkeypatch):
    """The task's server never serves /use, /ping, /shutdown or /auth/callback."""
    _, _, kwargs = _capture_use(monkeypatch, ['node.py', '--data_port=12345'])

    assert kwargs['standardEndpoints'] is False


def test_setup_hands_the_token_hash_to_the_data_module(monkeypatch):
    """The hash the engine put on argv is what /task/data checks against."""
    server, warnings, _ = _capture_use(
        monkeypatch, ['node.py', '/tmp/task-1.json', '--autoterm', '--data_port=12345', f'--data_token_sha256={HASH}']
    )

    assert server.use.call_args.args[1]['token_sha256'] == HASH
    assert warnings == []


def test_setup_keeps_the_engines_hash_over_a_later_one(monkeypatch):
    """Pipeline args come after the engine's flags; a second hash cannot replace the first."""
    argv = ['node.py', f'--data_token_sha256={HASH}', '--data_port=12345', '--data_token_sha256', 'b' * 64]

    server, _, _ = _capture_use(monkeypatch, argv)

    assert server.use.call_args.args[1]['token_sha256'] == HASH


def test_setup_does_not_take_an_abbreviated_flag(monkeypatch):
    """``--data_token=...`` is not read as ``--data_token_sha256``."""
    server, warnings, _ = _capture_use(monkeypatch, ['node.py', '--data_port=12345', f'--data_token={HASH}'])

    assert server.use.call_args.args[1]['token_sha256'] is None
    assert len(warnings) == 1


@pytest.mark.parametrize(
    'pipeline_copy',
    [
        ['--data_host=6.6.6.6', '--data_port=6666'],
        ['--data_host', '6.6.6.6', '--data_port', '6666'],
        ['--data_port=not-a-port'],
    ],
    ids=['equals', 'two tokens', 'bad port'],
)
def test_the_engines_data_host_and_port_win_over_a_later_copy(pipeline_copy):
    """Item 3: the engine's --data_host / --data_port come first and the FIRST is read (argparse alone took the
    last); a later bad port cannot end the task in argparse either.
    """
    argv = ['node.py', '/tmp/task-1.json', '--data_port=12345', '--data_host=127.0.0.1', *pipeline_copy]

    assert node._parse_data_host_port(argv) == ('127.0.0.1', 12345)


@pytest.mark.parametrize('abbreviated', ['--data_h=6.6.6.6', '--data_ho=6.6.6.6', '--data_p=6666'])
def test_an_abbreviated_data_flag_is_not_taken(abbreviated):
    """Item 3: no abbreviations, so a copy spelled short is never read for the engine's flag."""
    assert node._parse_data_host_port(['node.py', abbreviated]) == ('127.0.0.1', None)
    assert node._parse_data_host_port(['node.py', '--data_port=12345', abbreviated]) == ('127.0.0.1', 12345)


@pytest.mark.parametrize('argv_tail', [[], ['--data_token_sha256=']], ids=['absent', 'empty'])
def test_setup_without_a_hash_fails_closed(monkeypatch, argv_tail):
    """No hash: /task/data gets None, which refuses every connection, and says so."""
    server, warnings, _ = _capture_use(monkeypatch, ['node.py', '--data_port=12345', *argv_tail])

    assert server.use.call_args.args[1]['token_sha256'] is None
    assert len(warnings) == 1


# ---------------------------------------------------------------------------
# Channel signals and the HTTP authenticator
# ---------------------------------------------------------------------------


def _capture_signals(monkeypatch):
    """Record ``monitorOther`` calls instead of writing to the engine's stdout."""
    import rocketlib

    calls = []
    monkeypatch.setattr(rocketlib, 'monitorOther', lambda *args: calls.append(args), raising=False)
    return calls


def test_channel_signal_goes_through_the_monitor(monkeypatch):
    calls = _capture_signals(monkeypatch)
    node._channel_signal('1')
    node._channel_signal('1', 'abcd')
    node._channel_signal('2')
    assert calls == [('CHN', '1'), ('CHN', '1*abcd'), ('CHN', '2')]


def test_announce_sends_ready_then_startup_over_only_with_a_listener(monkeypatch):
    calls = _capture_signals(monkeypatch)
    node._announce_channel(SimpleNamespace(server=SimpleNamespace(started=True)))
    assert calls == [('CHN', '1'), ('CHN', '2')]

    calls.clear()
    node._announce_channel(SimpleNamespace(server=SimpleNamespace(started=False)))
    node._announce_channel(None)
    assert calls == []


async def test_http_authenticator_accepts_only_the_channel_token():
    import hashlib

    authenticate = node._channel_authenticator(hashlib.sha256(b'run-token').hexdigest())
    assert (await authenticate('run-token')).userId == 'task'
    with pytest.raises(PermissionError):
        await authenticate('engine-key')
    with pytest.raises(PermissionError):
        await node._channel_authenticator(None)('run-token')


def test_setup_installs_the_authenticator_and_the_close_signal(monkeypatch):
    calls = _capture_signals(monkeypatch)
    monkeypatch.setattr(sys, 'argv', ['node.py', '--data_port=12345', '--data_token_sha256=' + 'ab' * 32])

    class FakeServer:
        def __init__(self, **kwargs):
            self.use = MagicMock()
            self.add_authenticator = MagicMock()
            self.serve = MagicMock()
            self.server = SimpleNamespace(started=True)

    created = []
    monkeypatch.setattr('ai.web.WebServer', lambda **kw: created.append(FakeServer(**kw)) or created[-1])
    monkeypatch.setattr('asyncio.run_coroutine_threadsafe', lambda coro, loop: MagicMock())
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.05)

    node._setup_shared_web_server()

    server = created[0]
    server.add_authenticator.assert_called_once()
    config = server.use.call_args.args[1]
    config['on_closed']('0123abcd')
    assert calls == [('CHN', '1*0123abcd')]


def _wait_until(condition, seconds=5.0):
    """Poll ``condition`` until it holds or ``seconds`` pass; return whether it held."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_a_listener_that_binds_after_the_startup_wait_is_still_announced(monkeypatch):
    """
    On a loaded machine the listener can bind after the startup wait gave up: the channel is announced when it does.

    Before, nothing announced it: the engine never dialled the data channel, and a run's input never arrived (a crash
    test then waited for a task that could not end). The delay is injected: the wait's budget is 0.05 s and the
    listener binds at 0.3 s.
    """
    calls = _capture_signals(monkeypatch)
    monkeypatch.setattr(node, '_SHARED_SERVER_STARTUP_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr(node, 'debug', lambda *a, **kw: None)
    server = SimpleNamespace(server=SimpleNamespace(started=False))
    future = SimpleNamespace(done=lambda: False)

    node._announce_channel(server, future)
    assert calls == [], 'nothing is announced before the listener binds'

    threading.Timer(0.3, lambda: setattr(server.server, 'started', True)).start()

    assert _wait_until(lambda: calls == [('CHN', '1'), ('CHN', '2')]), calls


@pytest.mark.full
def test_a_server_that_ends_before_listening_is_never_announced(monkeypatch):
    """The watcher stops when serve() ends: a port nobody holds is never offered to the engine."""
    calls = _capture_signals(monkeypatch)
    server = SimpleNamespace(server=SimpleNamespace(started=False))
    state = {'done': False}
    future = SimpleNamespace(done=lambda: state['done'])

    node._announce_channel(server, future)
    state['done'] = True
    time.sleep(0.2)
    server.server.started = True
    time.sleep(0.2)

    assert calls == []


# ---------------------------------------------------------------------------
# _install_nodes — a run installs the nodes the rail serves it, over its data channel
# ---------------------------------------------------------------------------


def _node_files(module):
    """The files of one version of a node folder: the same for every definition the folder holds."""
    return {'services.json': json.dumps({'path': f'nodes.{module}'}).encode('utf-8'), 'IGlobal.py': b''}


def _rail(monkeypatch, tmp_path, served, required, sources=None, fail=None):
    """
    The run's data channel to a server that serves ``served`` (provider -> node folder) to this run's owner.

    ``node.manifests`` answers the manifest of each named provider the rail serves, ``node.fetch`` writes that
    version's package; ``fail`` maps a command to the error it raises instead.

    Returns:
        A namespace: ``asked`` (each command and its arguments), ``manifests`` and ``packages`` by provider,
        and ``nodes_dir``, the nodes folder the run installs into (not made here).
    """
    import rocketlib

    from ai.common import node_packages
    from ai.modules.data import channel

    manifests, packages = {}, {}
    for provider, module in served.items():
        files = _node_files(module)
        sha256 = node_packages.content_digest(files)
        manifests[provider] = {'provider': provider, 'module': module, 'sha256': sha256, 'version': 1}
        packages[provider] = node_packages.pack(module, files)
    asked = []

    def request_sync(command, arguments=None, *, data=None, sink=None, timeout=None):
        asked.append((command, dict(arguments or {})))
        if fail and command in fail:
            raise fail[command]
        if command == 'node.manifests':
            named = arguments['nodes']
            nodes = [manifest for provider, manifest in manifests.items() if provider in named]
            return channel.ChannelReply(body={'nodes': nodes, 'notServed': [n for n in named if n not in manifests]})
        sink.write(packages[arguments['provider']])
        return channel.ChannelReply(body={})

    nodes_dir = tmp_path / 'nodes'
    monkeypatch.setattr(channel.task_channel, 'available', True)
    monkeypatch.setattr(channel.task_channel, 'request_sync', request_sync)
    monkeypatch.setattr(node, '_required_nodes', lambda: list(required))
    monkeypatch.setattr(node, '_nodes_dir', lambda: str(nodes_dir))
    monkeypatch.setattr(rocketlib, 'nodesSourceDir', lambda: str(sources) if sources else '', raising=False)
    monkeypatch.setattr(rocketlib, 'monitorStatus', lambda message: None, raising=False)
    monkeypatch.setattr(node, 'debug', lambda *a, **kw: None)
    monkeypatch.setattr(node, '_installed_now', [])
    monkeypatch.setattr(node, '_replaced_now', {})
    return SimpleNamespace(asked=asked, manifests=manifests, packages=packages, nodes_dir=nodes_dir)


def test_a_run_installs_the_nodes_the_rail_serves_it_and_names_their_folders(monkeypatch, tmp_path):
    from ai.common import node_packages

    served = {'llm_x': 'llm_x', 'acme.echo': 'acme__echo'}
    rail = _rail(monkeypatch, tmp_path, served, ['llm_x', 'acme.echo', 'webhook'])

    modules = node._install_nodes()

    # Every node the rail serves the run, in the server's order; webhook is not served, so it is the engine's own
    assert modules == ['llm_x', 'acme__echo']
    assert rail.asked == [
        ('node.manifests', {'nodes': ['llm_x', 'acme.echo', 'webhook']}),
        ('node.fetch', {'provider': 'llm_x'}),
        ('node.fetch', {'provider': 'acme.echo'}),
    ]
    for provider, module in (('llm_x', 'llm_x'), ('acme.echo', 'acme__echo')):
        assert node_packages.digest_of(str(rail.nodes_dir / module)) == rail.manifests[provider]['sha256']
    # No lock and no staging folder is left beside them
    assert sorted(os.listdir(rail.nodes_dir)) == ['acme__echo', 'llm_x']


def test_a_node_written_into_the_engines_nodes_folder_is_not_one_of_the_runs_nodes(monkeypatch, tmp_path):
    """A folder no rung serves is not named to the load, whatever it holds: a custom node goes on the rail or in --nodes.

    The nodes folder beside the engine holds what runs downloaded, for whichever owner; a run that loaded a
    folder by name alone would run a node, or a version of one, the rail does not serve its owner.
    """
    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, ['llm_x', 'my_node'])
    custom = rail.nodes_dir / 'my_node'
    custom.mkdir(parents=True)
    for name, data in _node_files('my_node').items():
        (custom / name).write_bytes(data)

    # The run loads the shared core and llm_x; my_node is left to the node sources, or refused by name
    assert node._install_nodes() == ['llm_x']


@pytest.mark.parametrize('installed', ['this-version', 'another-version'])
def test_a_node_in_the_nodes_folder_is_kept_only_at_the_version_served(monkeypatch, tmp_path, installed):
    from ai.common import node_packages

    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x', 'acme.echo': 'acme__echo'}, ['llm_x', 'acme.echo'])
    # An earlier run installed llm_x: at the version the rail serves now, or at another
    if installed == 'this-version':
        package, sha256 = rail.packages['llm_x'], rail.manifests['llm_x']['sha256']
    else:
        older = {'services.json': b'{"path": "nodes.llm_x", "old": true}'}
        package, sha256 = node_packages.pack('llm_x', older), node_packages.content_digest(older)
    node_packages.unpack('llm_x', package, sha256, str(rail.nodes_dir))

    modules = node._install_nodes()

    # Named either way: the run loads its folder
    assert modules == ['llm_x', 'acme__echo']
    fetched = [arguments['provider'] for command, arguments in rail.asked if command == 'node.fetch']
    assert fetched == (['acme.echo'] if installed == 'this-version' else ['llm_x', 'acme.echo'])
    assert node_packages.digest_of(str(rail.nodes_dir / 'llm_x')) == rail.manifests['llm_x']['sha256']


def test_a_folder_that_holds_two_of_the_runs_nodes_is_fetched_and_named_once(monkeypatch, tmp_path):
    served = {'tool_mail': 'tool_suite', 'tool_cal': 'tool_suite'}
    rail = _rail(monkeypatch, tmp_path, served, ['tool_mail', 'tool_cal'])

    assert node._install_nodes() == ['tool_suite']
    assert [command for command, _ in rail.asked] == ['node.manifests', 'node.fetch']


def test_a_folder_served_at_two_versions_to_one_run_refuses_the_run(monkeypatch, tmp_path):
    from ai.common import node_packages

    served = {'tool_mail': 'tool_suite', 'tool_cal': 'tool_suite'}
    rail = _rail(monkeypatch, tmp_path, served, ['tool_mail', 'tool_cal'])
    # The rail serves tool_cal at another version of the folder the two share: a whole, valid package of it
    other = {'services.json': b'{"path": "nodes.tool_suite", "other": true}'}
    rail.manifests['tool_cal']['sha256'] = node_packages.content_digest(other)
    rail.packages['tool_cal'] = node_packages.pack('tool_suite', other)

    # Never the second version unpacked over the first, with one of the two nodes run on the other's files
    with pytest.raises(node.TaskNodesError, match='^Refusing to run: node tool_cal .* tool_suite .* two versions'):
        node._install_nodes()

    # Refused before anything is installed
    assert [command for command, _ in rail.asked] == ['node.manifests']
    assert not rail.nodes_dir.exists()


def test_a_node_of_the_node_sources_is_used_from_there_unless_it_is_compiled(monkeypatch, tmp_path):
    from ai.common import node_packages

    # The node sources (--nodes=<folder>): a Python node, a C++ one, whose sources hold no library, and a
    # folder that defines no node (what a branch switch leaves of a node the branch does not have)
    sources = tmp_path / 'sources'
    (sources / 'llm_x').mkdir(parents=True)
    (sources / 'llm_x' / 'services.json').write_text('{}')
    (sources / 'ocr_c').mkdir()
    (sources / 'ocr_c' / 'services.json').write_text('{}')
    (sources / 'ocr_c' / 'CMakeLists.txt').write_text('project(ocr_c)\n')
    (sources / 'llm_gone' / '__pycache__').mkdir(parents=True)
    served = {'llm_x': 'llm_x', 'ocr_c': 'ocr_c', 'llm_gone': 'llm_gone'}
    rail = _rail(monkeypatch, tmp_path, served, list(served), sources=sources)

    modules = node._install_nodes()

    assert modules == ['llm_x', 'ocr_c', 'llm_gone']
    assert rail.asked[1:] == [('node.fetch', {'provider': 'ocr_c'}), ('node.fetch', {'provider': 'llm_gone'})]
    assert not (rail.nodes_dir / 'llm_x').exists()
    assert node_packages.digest_of(str(rail.nodes_dir / 'ocr_c')) == rail.manifests['ocr_c']['sha256']
    assert node_packages.digest_of(str(rail.nodes_dir / 'llm_gone')) == rail.manifests['llm_gone']['sha256']


def test_a_nodes_folder_the_run_cannot_write_to_refuses_the_run_by_the_nodes_name(monkeypatch, tmp_path):
    rail = _rail(monkeypatch, tmp_path, {'acme.echo': 'acme__echo'}, ['acme.echo'])
    # A file where the nodes folder goes: neither the folder nor the node's lock can be made
    rail.nodes_dir.write_bytes(b'')

    with pytest.raises(node.TaskNodesError, match=r'^Refusing to run: node acme\.echo could not be installed'):
        node._install_nodes()

    assert [command for command, _ in rail.asked] == ['node.manifests']


@pytest.mark.parametrize('corrupt', ['dir', 'non_utf8'])
def test_corrupt_digest_marker_refuses_run_and_cleans_up_earlier_installs(monkeypatch, tmp_path, corrupt):
    from ai.common import node_packages

    rail = _rail(
        monkeypatch,
        tmp_path,
        {'acme.first': 'acme__first', 'acme.second': 'acme__second'},
        ['acme.first', 'acme.second'],
    )
    second_dir = rail.nodes_dir / 'acme__second'
    second_dir.mkdir(parents=True)
    marker = second_dir / node_packages.DIGEST_FILE
    if corrupt == 'dir':
        marker.mkdir()
    else:
        marker.write_bytes(b'\xff\xfe')

    monkeypatch.setattr(node, '_channel_signal', lambda *args: None)
    listening = SimpleNamespace(server=SimpleNamespace(started=True))

    with pytest.raises(node.TaskNodesError, match=r'^Refusing to run: node acme\.second could not be installed'):
        node._open_channel_and_install(listening)

    assert not (rail.nodes_dir / 'acme__first').exists()


def test_a_fetch_that_is_still_going_keeps_its_lock_from_looking_abandoned(monkeypatch, tmp_path):
    from ai.modules.data import channel

    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, ['llm_x'])
    lock = rail.nodes_dir / '.rrnode-lock-llm_x'
    answer = channel.task_channel.request_sync
    ages = []

    def slow_fetch(command, arguments=None, *, data=None, sink=None, timeout=None):
        if command != 'node.fetch':
            return answer(command, arguments, data=data, sink=sink, timeout=timeout)
        # The transfer has run for longer than a lock may age before another run takes it
        long_ago = time.time() - 2 * node._NODE_LOCK_STALE_SECONDS
        os.utime(lock, (long_ago, long_ago))
        reply = answer(command, arguments, data=data, sink=sink, timeout=timeout)
        ages.append(time.time() - os.path.getmtime(lock))
        return reply

    monkeypatch.setattr(channel.task_channel, 'request_sync', slow_fetch)

    assert node._install_nodes() == ['llm_x']

    # The chunk that arrived renewed the lock: a run waiting on it does not take it from a live install
    assert len(ages) == 1 and ages[0] < node._NODE_LOCK_STALE_SECONDS


@pytest.mark.parametrize('why', ['no-channel', 'no-required-nodes'])
def test_a_run_with_no_manifests_to_ask_for_installs_nothing_and_answers_none(monkeypatch, tmp_path, why):
    from ai.modules.data import channel

    required = [] if why == 'no-required-nodes' else ['llm_x']
    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, required)
    if why == 'no-channel':
        monkeypatch.setattr(channel.task_channel, 'available', False)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    assert node._install_nodes() is None

    assert not rail.nodes_dir.exists()
    assert rail.asked == [] and warned == []


@pytest.mark.parametrize('broken', ['no-server', 'manifests', 'fetch', 'digest'])
def test_a_node_the_run_cannot_install_refuses_the_run(monkeypatch, tmp_path, broken):
    from ai.common import node_packages
    from ai.modules.data import channel

    fail = {
        # No answer at all: another version of the node may be on disk, and is not taken for the one served
        'no-server': {'node.manifests': channel.ChannelUnavailable('the engine has not connected')},
        'manifests': {'node.manifests': channel.ChannelError('node.manifests', 'refused')},
        'fetch': {'node.fetch': channel.ChannelError('node.fetch', 'not served')},
        'digest': None,
    }[broken]
    rail = _rail(monkeypatch, tmp_path, {'acme.echo': 'acme__echo'}, ['acme.echo'], fail=fail)
    if broken == 'digest':
        # A package whose files are not the version the manifest names
        rail.packages['acme.echo'] = node_packages.pack('acme__echo', {'IGlobal.py': b'tampered'})

    with pytest.raises(node.TaskNodesError, match='^Refusing to run: '):
        node._install_nodes()

    assert not (rail.nodes_dir / 'acme__echo').exists()
    # The node's lock goes whatever failed
    assert not rail.nodes_dir.exists() or not [n for n in os.listdir(rail.nodes_dir) if n.startswith('.rrnode-lock-')]


def test_a_stale_node_lock_that_cannot_be_removed_is_waited_on_to_the_deadline(monkeypatch, tmp_path):
    lock = tmp_path / '.rrnode-lock-llm_x'
    lock.write_bytes(b'')
    attempts = []

    def remove(path):
        attempts.append(path)
        if len(attempts) > 3:
            pytest.fail('the run spins on a lock it cannot remove, past its deadline')
        raise PermissionError(13, 'Permission denied', path)

    # The lock is stale at once, cannot be removed, and the wait for it is already over
    monkeypatch.setattr(node, '_NODE_LOCK_STALE_SECONDS', -1.0)
    monkeypatch.setattr(node, '_NODE_LOCK_WAIT_SECONDS', 0.0)
    monkeypatch.setattr(node.os, 'remove', remove)

    with pytest.raises(node.TaskNodesError, match=r'another run is still installing \.rrnode-lock-llm_x'):
        node._acquire_node_lock(str(lock))
    assert attempts == [str(lock)]


def test_the_start_up_phase_ends_whatever_the_install_did(monkeypatch, tmp_path):
    signals = []
    monkeypatch.setattr(node, '_channel_signal', lambda *args: signals.append(args))
    listening = SimpleNamespace(server=SimpleNamespace(started=True))

    monkeypatch.setattr(node, '_install_nodes', lambda: signals.append('install') or ['acme__echo'])
    assert node._open_channel_and_install(listening) == ['acme__echo']
    assert signals == [('1',), 'install', ('2',)]

    signals.clear()

    def refused():
        signals.append('install')
        raise node.TaskNodesError('Refusing to run: node acme.echo could not be fetched (node.fetch: not served)')

    monkeypatch.setattr(node, '_install_nodes', refused)
    # What the run unpacked before the refusal is taken away again: its requirements were never compiled with
    # the nodes already there, and every later engine start compiles from the whole folder
    from ai.common import node_packages

    unpacked = tmp_path / 'acme__first'
    unpacked.mkdir()
    (unpacked / node_packages.DIGEST_FILE).write_text('a' * 64)
    monkeypatch.setattr(node, '_installed_now', [(str(unpacked), 'a' * 64)])
    with pytest.raises(node.TaskNodesError):
        node._open_channel_and_install(listening)
    assert signals == [('1',), 'install', ('2',)]
    assert not unpacked.exists()


def test_a_listener_not_up_yet_is_announced_later_and_the_run_installs_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(node, '_announce_channel', lambda server, future: calls.append('announce'))
    monkeypatch.setattr(node, '_install_nodes', lambda: calls.append('install') or [])

    assert node._open_channel_and_install(SimpleNamespace(server=SimpleNamespace(started=False))) is None
    assert calls == ['announce']


# ---------------------------------------------------------------------------
# _compile_requirements — a run compiles the constraints of the nodes on disk before they load
# ---------------------------------------------------------------------------


def test_a_run_compiles_the_constraints_of_its_own_nodes_with_no_file_to_install(monkeypatch, tmp_path):
    import depends

    calls = []
    monkeypatch.setattr(depends, 'depends', lambda *args, **kwargs: calls.append((args, kwargs)))
    named = []
    monkeypatch.setattr(depends, 'use_node_folders', named.append)
    monkeypatch.setattr(rocketlib_engine(), 'nodesSourceDir', lambda: '', raising=False)
    monkeypatch.setattr(node, '_nodes_dir', lambda: str(tmp_path))
    # Another run's node, left in the shared folder: no input of this run
    (tmp_path / 'acme__other').mkdir()

    node._compile_requirements(['core', 'llm_x'])

    # Only the constraints: no requirements file of any node is installed here. The run names its own
    # pipeline's folders and no other; the shared core is the engine's own
    assert calls == [((), {})]
    assert named == [[os.path.join(str(tmp_path), 'llm_x')]]


def test_a_container_for_custom_nodes_installs_the_packages_of_the_nodes_it_fetched(monkeypatch, tmp_path):
    import depends

    installed = []
    monkeypatch.setattr(depends, 'depends', installed.append)
    monkeypatch.setattr(node, '_nodes_dir', lambda: str(tmp_path))
    monkeypatch.setattr(node, '_env_dir', None)
    monkeypatch.setattr(node, '_open_channel_and_install', lambda server, future: ['acme__echo'])
    monkeypatch.setattr(node, '_compile_requirements', lambda modules: None)
    monkeypatch.setenv('RR_CUSTOM_NODES', '1')
    folder = tmp_path / 'acme__echo'
    (folder / 'vendor').mkdir(parents=True)
    for name in ('requirements.txt', 'requirements-extra.txt', 'overrides.txt', 'vendor/requirements.txt'):
        (folder / name).write_text('')

    # A node that runs in a container of its own never asks for its packages, and must load here too: every
    # requirement file at its top, as in its bundle
    node._install_and_resolve(None)
    assert installed == [str(folder / 'requirements-extra.txt'), str(folder / 'requirements.txt')]


def rocketlib_engine():
    """The rocketlib module node.py reads ``nodesSourceDir`` from."""
    import rocketlib

    return rocketlib


def test_a_run_names_each_node_where_it_loads_it_from_before_the_compile(monkeypatch, tmp_path):
    import depends

    sources, installed = tmp_path / 'sources', tmp_path / 'nodes'
    (sources / 'llm_x').mkdir(parents=True)
    (installed / 'acme__echo').mkdir(parents=True)
    order = []
    monkeypatch.setattr(depends, 'depends', lambda *args, **kwargs: order.append('compile'))
    monkeypatch.setattr(depends, 'use_node_folders', lambda folders: order.append(('folders', list(folders))))
    monkeypatch.setattr(rocketlib_engine(), 'nodesSourceDir', lambda: str(sources), raising=False)
    monkeypatch.setattr(node, '_nodes_dir', lambda: str(installed))

    node._compile_requirements(['llm_x', 'acme__echo'])

    # Named before the compile, so the one compile covers their requirement files: a node of the node
    # sources from there, a downloaded one from the nodes folder
    assert order == [
        ('folders', [os.path.join(str(sources), 'llm_x'), os.path.join(str(installed), 'acme__echo')]),
        'compile',
    ]

    # A run with no manifests to go by loads every folder it holds, so it names every one (not the core)
    (installed / 'core').mkdir()
    order.clear()
    node._compile_requirements(None)
    assert order == [('folders', [os.path.join(str(installed), 'acme__echo')]), 'compile']


def test_a_run_whose_nodes_cannot_be_installed_together_stops_and_names_them(monkeypatch):
    import depends

    def conflict(*args, **kwargs):
        raise depends.RequirementsConflict('acme__a and acme__b cannot be installed together: Because shared==1')

    monkeypatch.setattr(depends, 'depends', conflict)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    with pytest.raises(node.TaskRequirementsError, match='^Refusing to run: acme__a and acme__b '):
        node._compile_requirements(None)

    assert warned == ['Refusing to run: acme__a and acme__b cannot be installed together: Because shared==1']


def test_a_run_whose_nodes_cannot_be_installed_takes_away_the_folders_it_unpacked(monkeypatch, tmp_path):
    """Left there, the folder would fail the compile of every later engine start, the server's too."""
    import depends

    from ai.common import node_packages

    def conflict(*args, **kwargs):
        raise depends.RequirementsConflict('acme__b cannot be installed with the engine: Because shared==1')

    monkeypatch.setattr(depends, 'depends', conflict)
    monkeypatch.setattr(node, 'warning', lambda message: None)
    before, brought = tmp_path / 'acme__a', tmp_path / 'acme__b'
    for folder in (before, brought):
        folder.mkdir()
        (folder / 'requirements.txt').write_text('shared==1\n')
    (brought / node_packages.DIGEST_FILE).write_text('b' * 64)
    monkeypatch.setattr(node, '_installed_now', [(str(brought), 'b' * 64)])

    with pytest.raises(node.TaskRequirementsError):
        node._compile_requirements(None)

    assert not brought.exists(), 'the folder this run unpacked is gone'
    assert before.exists(), 'a folder that was there before the run stays'
    assert node._installed_now == []


def test_a_restore_that_fails_does_not_stop_the_rollback(monkeypatch, tmp_path):
    """A kept copy that cannot be moved back is logged and kept; the other folders this run unpacked still go."""
    from ai.common import node_packages

    warnings = []
    monkeypatch.setattr(node, 'warning', warnings.append)
    replaced, brought = tmp_path / 'acme__a', tmp_path / 'acme__b'
    for folder, sha256 in ((replaced, 'a' * 64), (brought, 'b' * 64)):
        folder.mkdir()
        (folder / node_packages.DIGEST_FILE).write_text(sha256)
    backup_dir = tmp_path / 'kept'
    backup_copy = backup_dir / 'acme__a'
    backup_copy.mkdir(parents=True)
    (backup_copy / 'IInstance.py').write_text('OLD = True\n')
    # The replaced folder is rolled back first (the list is taken from its end)
    monkeypatch.setattr(node, '_installed_now', [(str(brought), 'b' * 64), (str(replaced), 'a' * 64)])
    monkeypatch.setattr(node, '_replaced_now', {str(replaced): (str(backup_copy), str(backup_dir))})

    def held(src, dst):
        raise PermissionError('in use by another process')

    monkeypatch.setattr(node.shutil, 'move', held)

    node._remove_installed()

    assert not brought.exists(), 'the next folder is still taken away'
    assert (backup_copy / 'IInstance.py').read_text() == 'OLD = True\n', 'the kept copy that could not go back stays'
    assert len(warnings) == 1 and str(replaced) in warnings[0] and 'in use by another process' in warnings[0]
    assert node._installed_now == [] and node._replaced_now == {}
    assert not any(name.startswith('.rrnode-lock-') for name in os.listdir(tmp_path))


def test_a_folder_gone_at_rollback_gets_the_engines_kept_copy_back(monkeypatch, tmp_path):
    """A replaced unmarked folder that is gone when the run is refused is restored from its kept copy, not dropped."""
    logged = []
    monkeypatch.setattr(node, 'debug', logged.append)
    folder = tmp_path / 'acme__a'
    backup_dir = tmp_path / 'kept'
    backup_copy = backup_dir / 'acme__a'
    backup_copy.mkdir(parents=True)
    (backup_copy / 'IInstance.py').write_text('OLD = True\n')
    # The folder this run unpacked is gone by the rollback (nothing stands at its name)
    monkeypatch.setattr(node, '_installed_now', [(str(folder), 'a' * 64)])
    monkeypatch.setattr(node, '_replaced_now', {str(folder): (str(backup_copy), str(backup_dir))})

    node._remove_installed()

    assert (folder / 'IInstance.py').read_text() == 'OLD = True\n', "the engine's copy is back"
    assert not backup_dir.exists(), 'the emptied staging folder is dropped'
    assert any('restored' in line and str(folder) in line for line in logged)
    assert not any('another run installed' in line for line in logged)
    assert node._installed_now == [] and node._replaced_now == {}
    assert not any(name.startswith('.rrnode-lock-') for name in os.listdir(tmp_path))


def test_a_compile_that_fails_naming_no_node_refuses_the_run_too(monkeypatch):
    import depends

    def unreachable(*args, **kwargs):
        raise RuntimeError('Failed to compile constraints: the index cannot be reached')

    monkeypatch.setattr(depends, 'depends', unreachable)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    # Without constraints no install of this run could be made: it ends here, saying why, with the
    # non-zero exit a refused run has, not as a run that completed
    with pytest.raises(node.TaskRequirementsError, match='the index cannot be reached'):
        node._compile_requirements(None)

    assert warned == ['Refusing to run: Failed to compile constraints: the index cannot be reached']


def _run_in_order(monkeypatch, order, server):
    """Stand in for what run() calls around the node install, each recording itself in ``order``."""
    import types

    import ai
    import ai.common.ssl
    import rocketlib

    # The switch to the OS trust store is process-wide and never undone: only its place in the order matters here
    monkeypatch.setattr(ai.common.ssl, 'ensure', lambda: order.append('trust store'))
    # The real guard imports the model stack; only its install call matters here
    monkeypatch.setitem(
        sys.modules, 'ai.common.models.gpu_guard', types.SimpleNamespace(install_gpu_guard=lambda: None)
    )
    monkeypatch.setattr(node, '_proc_private_error', None)
    # A run with no folder of its own, unless a test gives it one
    monkeypatch.setattr(node, '_prepare_environment', lambda: order.append('environment'))
    monkeypatch.setattr(node, '_env_dir', None)
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    monkeypatch.setattr(node, '_start_event_loop', lambda: None)
    monkeypatch.setattr(node, '_stop_event_loop', lambda: None)
    monkeypatch.setattr(node, '_setup_shared_web_server', lambda: (server, None))
    monkeypatch.setattr(node, '_teardown_shared_web_server', lambda server, future: None)
    monkeypatch.setattr(node, '_announce_channel', lambda server, future: order.append('announce'))
    monkeypatch.setattr(node, '_compile_requirements', lambda modules: order.append(('requirements', modules)))
    monkeypatch.setattr(
        rocketlib, 'loadInstalledNodes', lambda folders=None: order.append(('nodes', folders)), raising=False
    )
    monkeypatch.setattr(ai, 'install_node_baseline', lambda: order.append('baseline'), raising=False)
    monkeypatch.setattr(rocketlib, 'monitorStatus', lambda message: None, raising=False)
    monkeypatch.setattr(rocketlib, 'processArguments', lambda argv: order.append('load'), raising=False)


def test_a_run_compiles_its_requirements_before_the_engine_loads_its_nodes(monkeypatch):
    # No listener (no --data_port): the channel is announced, nothing is installed, and the engine loads
    # every node on disk (None)
    order = []
    _run_in_order(monkeypatch, order, None)

    node.run()

    assert order == [
        'environment',
        'trust store',
        'announce',
        ('requirements', None),
        ('nodes', None),
        'baseline',
        'load',
    ]


def test_a_run_loads_the_folders_of_the_nodes_it_installed_and_no_other(monkeypatch):
    order = []
    _run_in_order(monkeypatch, order, SimpleNamespace(server=SimpleNamespace(started=True)))
    monkeypatch.setattr(node, '_channel_signal', lambda *args: order.append(('signal',) + args))
    installed = ['llm_x', 'acme__echo']
    monkeypatch.setattr(node, '_install_nodes', lambda: order.append('install') or list(installed))

    node.run()

    assert order == [
        'environment',
        'trust store',
        ('signal', '1'),
        'install',
        ('signal', '2'),
        ('requirements', installed),
        ('nodes', installed),
        'baseline',
        'load',
    ]


# ---------------------------------------------------------------------------
# _prepare_environment — a run installs its nodes' packages into its own folder before it imports anything
# ---------------------------------------------------------------------------


def _environment(monkeypatch, tmp_path, sources, carried):
    """Give the run a folder of its own, a node folder and a task file; return (env dir, the installer's calls)."""
    import depends
    import engLib

    env = tmp_path / 'envs' / 'launch-1'
    task = tmp_path / 'task.json'
    task.write_text(json.dumps({'config': {}, 'nodeRequirements': carried}), encoding='utf-8')
    monkeypatch.setenv('RR_ENV_DIR', str(env))
    monkeypatch.setattr(sys, 'argv', ['node.py', str(task), '--data_port=1'])
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(engLib, 'nodesSourceDir', lambda: str(sources(env)) if sources else '', raising=False)
    monkeypatch.setattr(node, '_env_dir', None)
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    calls = []
    monkeypatch.setattr(depends, 'use_environment', lambda folder: calls.append(('environment', folder)))
    monkeypatch.setattr(depends, 'use_node_folders', lambda folders: calls.append(('folders', list(folders))))
    monkeypatch.setattr(depends, 'install_nodes', lambda: calls.append(('install', sys.path[0])))
    return env, calls


def test_a_run_writes_its_nodes_requirement_files_as_carried_and_installs_into_its_own_folder(monkeypatch, tmp_path):
    text = '# as on the rail\r\nacme-lib>=2 ; python_version > "3.9"\n'
    carried = {'llm_x': {'requirements.txt': text, 'sub/requirements-extra.txt': 'other==1\n'}}
    env, calls = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', carried)

    node._prepare_environment()

    folder = env / 'nodes' / 'llm_x'
    # Byte for byte, line ends included: the text is never read
    assert (folder / 'requirements.txt').read_bytes() == text.encode('utf-8')
    assert (folder / 'sub' / 'requirements-extra.txt').read_bytes() == b'other==1\n'
    # The run's folder first on the import path before the install, which names the node's folder
    site_libs = str(env / 'site-libs')
    assert calls == [('environment', str(env)), ('folders', [str(folder)]), ('install', site_libs)]
    assert (node._env_dir, node._env_holds_nodes) == (str(env), True)
    assert node._nodes_dir() == str(env / 'nodes')


def test_a_run_that_holds_its_nodes_imports_a_node_unpacked_into_a_folder_made_after_the_engine_started(
    monkeypatch, tmp_path
):
    """A container's ``<env>`` does not exist as its engine starts, so the engine never put it on the path."""
    import importlib

    env, _ = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', {'llm_x': {'requirements.txt': 'a\n'}})
    assert not env.exists()
    before = list(sys.path)

    node._prepare_environment()

    # Right after the run's own packages, ahead of everything the engine put there
    assert sys.path == [str(env / 'site-libs'), str(env), *before]
    # A node unpacked there later (_install_nodes) imports as nodes.<name>
    probe = env / 'nodes' / 'acme_probe_4527'
    probe.mkdir()
    (probe / '__init__.py').write_text('VALUE = 4527\n', encoding='utf-8')
    package = sys.modules.get('nodes')
    importlib.invalidate_caches()
    try:
        assert importlib.import_module('nodes.acme_probe_4527').VALUE == 4527
    finally:
        sys.modules.pop('nodes.acme_probe_4527', None)
        if package is None:
            sys.modules.pop('nodes', None)
        else:
            vars(package).pop('acme_probe_4527', None)

    # Prepared twice, the folder is still on the path once
    node._prepare_environment()
    assert sys.path.count(str(env)) == 1


def test_a_run_whose_folder_the_engine_put_on_the_path_under_another_spelling_does_not_add_it_again(
    monkeypatch, tmp_path
):
    """A spawned task's ``<env>`` exists as its engine starts, which puts it on the path resolved."""
    env, _ = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', {'llm_x': {'requirements.txt': 'a\n'}})
    resolved = tmp_path / 'resolved'
    resolved.mkdir()
    env.parent.mkdir(parents=True)
    try:
        env.symlink_to(resolved, target_is_directory=True)
    except OSError:
        pytest.skip('this system does not let the test make a link')
    sys.path.append(str(resolved))
    before = list(sys.path)

    node._prepare_environment()

    assert sys.path == [str(env / 'site-libs'), *before]


def test_a_run_of_a_server_with_node_sources_installs_for_the_source_folders(monkeypatch, tmp_path):
    sources = tmp_path / 'sources'
    (sources / 'llm_x').mkdir(parents=True)
    (sources / 'llm_x' / 'services.json').write_text('{}')
    (sources / 'parse').mkdir()
    (sources / 'parse' / 'services.json').write_text('{}')
    (sources / 'parse' / 'CMakeLists.txt').write_text('')
    carried = {'llm_x': {'requirements.txt': 'a==1\n'}, 'parse': {}, 'acme__echo': {'requirements.txt': 'b==1\n'}}
    env, calls = _environment(monkeypatch, tmp_path, lambda env: sources, carried)

    node._prepare_environment()

    # Only the node the sources define, from its source folder; nothing is written for it. A compiled node
    # and a downloaded one are unpacked beside the engine and install as they load
    assert calls[1] == ('folders', [str(sources / 'llm_x')])
    assert not (env / 'nodes' / 'llm_x').exists()
    assert (node._env_dir, node._env_holds_nodes) == (str(env), False)
    assert node._nodes_dir() != str(env / 'nodes')
    # Its nodes import from the sources and from beside the engine, never from its own folder
    assert str(env) not in sys.path


def test_a_run_started_with_no_node_folder_resolves_its_nodes_in_its_own_folder_all_the_same(monkeypatch, tmp_path):
    """A container of a server with node sources is given a folder and no ``--nodes``: its nodes are resolved the same way."""
    env, calls = _environment(
        monkeypatch, tmp_path, None, {'store_weaviate': {'requirements.txt': 'weaviate-client\n'}}
    )

    node._prepare_environment()

    folder = env / 'nodes' / 'store_weaviate'
    assert (folder / 'requirements.txt').read_bytes() == b'weaviate-client\n'
    assert calls == [('environment', str(env)), ('folders', [str(folder)]), ('install', str(env / 'site-libs'))]
    # The node itself is unpacked beside the engine, which in a container is this run's alone
    assert (node._env_dir, node._env_holds_nodes) == (str(env), False)
    assert node._nodes_dir() != str(env / 'nodes')
    assert str(env) not in sys.path


def test_a_run_given_no_folder_of_its_own_prepares_nothing(monkeypatch, tmp_path):
    env, calls = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', {'llm_x': {'requirements.txt': 'a\n'}})
    monkeypatch.delenv('RR_ENV_DIR')

    node._prepare_environment()

    assert calls == [] and node._env_dir is None and not env.exists()


@pytest.mark.parametrize(
    'carried',
    [
        {'../other': {'requirements.txt': 'a\n'}},
        {'llm_x': {'../requirements.txt': 'a\n'}},
        {'llm_x': {'/abs/requirements.txt': 'a\n'}},
        {'llm_x': {'sub\\..\\requirements.txt': 'a\n'}},
        {'llm_x': {'C:/requirements.txt': 'a\n'}},
    ],
)
def test_a_run_refuses_a_requirement_file_carried_outside_its_node(monkeypatch, tmp_path, carried):
    env, calls = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', carried)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    with pytest.raises(node.TaskRequirementsError, match='^Refusing to run: the task file ') as refused:
        node._prepare_environment()

    # Warned as well: the server reads why a run refused itself from its warnings
    assert warned == [str(refused.value)]
    assert calls == []
    assert not any(path.is_file() for path in tmp_path.rglob('requirements.txt'))


def test_a_run_whose_nodes_cannot_be_installed_is_refused_with_the_node_named(monkeypatch, tmp_path):
    import depends

    env, calls = _environment(monkeypatch, tmp_path, lambda env: env / 'nodes', {'llm_x': {'requirements.txt': 'a\n'}})

    def conflict():
        raise depends.RequirementsConflict('llm_x cannot be installed with the engine: Because shared==1')

    monkeypatch.setattr(depends, 'install_nodes', conflict)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    with pytest.raises(node.TaskRequirementsError, match='^Refusing to run: llm_x cannot be installed'):
        node._prepare_environment()

    assert warned == ['Refusing to run: llm_x cannot be installed with the engine: Because shared==1']
    assert node._env_dir is None


def test_a_run_with_its_own_folder_compiles_nothing_later_and_names_no_folder_beside_the_engine(monkeypatch):
    order = []
    _run_in_order(monkeypatch, order, SimpleNamespace(server=SimpleNamespace(started=True)))
    monkeypatch.setattr(node, '_channel_signal', lambda *args: None)
    monkeypatch.setattr(node, '_install_nodes', lambda: ['llm_x'])
    monkeypatch.setattr(node, '_env_dir', 'C:/envs/launch-1')
    monkeypatch.setattr(node, '_env_holds_nodes', True)

    node.run()

    # Its nodes are in the folder it was started with: the engine loads that folder and the shared core
    assert order == ['environment', 'trust store', ('nodes', []), 'baseline', 'load']

    # A run of a server with node sources still names its downloaded nodes beside the engine
    order.clear()
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    node.run()
    assert order == ['environment', 'trust store', ('nodes', ['llm_x']), 'baseline', 'load']


def test_a_node_package_replaces_the_requirement_files_written_for_it(monkeypatch, tmp_path):
    from ai.common import node_packages

    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, ['llm_x'])
    # What _prepare_environment left where the node is unpacked: its requirement files, and no digest
    stub = rail.nodes_dir / 'llm_x'
    stub.mkdir(parents=True)
    (stub / 'requirements.txt').write_text('a==1\n')
    monkeypatch.setattr(node, '_env_dir', str(tmp_path))
    monkeypatch.setattr(node, '_env_holds_nodes', True)

    assert node._install_nodes() == ['llm_x']

    assert node_packages.digest_of(str(stub)) == rail.manifests['llm_x']['sha256']
    assert any(name.startswith('services') for name in os.listdir(stub))

    # Beside the engine the same folder is a node the server carries, and no package replaces it
    shutil.rmtree(stub)
    stub.mkdir()
    (stub / 'requirements.txt').write_text('a==1\n')
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    node._install_nodes()
    assert node_packages.digest_of(str(stub)) is None


def test_with_node_sources_elsewhere_an_unmarked_folder_beside_the_engine_is_replaced(monkeypatch, tmp_path):
    from ai.common import node_packages

    sources = tmp_path / 'custom_nodes'
    sources.mkdir()
    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, ['llm_x'], sources=sources)
    leftover = rail.nodes_dir / 'llm_x'
    leftover.mkdir(parents=True)
    (leftover / 'IInstance.py').write_text('OLD = True\n')
    monkeypatch.setattr(node, '_env_dir', str(tmp_path / 'env'))
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    warned = []
    monkeypatch.setattr(node, 'warning', warned.append)

    assert node._install_nodes() == ['llm_x']
    assert node_packages.digest_of(str(leftover)) == rail.manifests['llm_x']['sha256']
    assert not (leftover / 'IInstance.py').exists()
    assert warned and 'Replaced unmarked node folder' in warned[0]

    # A corrupt package restores the unmarked folder instead of deleting it
    shutil.rmtree(leftover)
    leftover.mkdir()
    (leftover / 'IInstance.py').write_text('OLD = True\n')
    rail.packages['llm_x'] = b'corrupt'
    with pytest.raises(node.TaskNodesError, match='could not be installed'):
        node._install_nodes()
    assert (leftover / 'IInstance.py').read_text() == 'OLD = True\n'

    # When --nodes points at the engine's own nodes folder, an unmarked folder stays intact
    rail_same = _rail(
        monkeypatch, tmp_path / 'same', {'ocr_c': 'ocr_c'}, ['ocr_c'], sources=tmp_path / 'same' / 'nodes'
    )
    same_dir = rail_same.nodes_dir / 'ocr_c'
    same_dir.mkdir(parents=True)
    (same_dir / 'services.json').write_text('{}')
    (same_dir / 'CMakeLists.txt').write_text('project(ocr_c)\n')
    assert node._install_nodes() == ['ocr_c']
    assert node_packages.digest_of(str(same_dir)) is None


def test_an_unreadable_digest_after_unpack_restores_the_replaced_unmarked_folder(monkeypatch, tmp_path):
    """The installed folder's digest cannot be read (not UTF-8): the run is refused and the engine's copy is back."""
    from ai.common import node_packages

    sources = tmp_path / 'custom_nodes'
    sources.mkdir()
    rail = _rail(monkeypatch, tmp_path, {'llm_x': 'llm_x'}, ['llm_x'], sources=sources)
    leftover = rail.nodes_dir / 'llm_x'
    leftover.mkdir(parents=True)
    (leftover / 'IInstance.py').write_text('OLD = True\n')
    monkeypatch.setattr(node, '_env_dir', str(tmp_path / 'env'))
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    monkeypatch.setattr(node, 'warning', lambda message: None)
    monkeypatch.setattr(node, '_installed_now', [])
    monkeypatch.setattr(node, '_replaced_now', {})
    real_unpack = node_packages.unpack

    def unpack_then_garble(name, data, sha256, nodes_dir, **kwargs):
        folder = real_unpack(name, data, sha256, nodes_dir, **kwargs)
        with open(os.path.join(folder, node_packages.DIGEST_FILE), 'wb') as file:
            file.write(b'\xff\xfe')
        return folder

    monkeypatch.setattr(node_packages, 'unpack', unpack_then_garble)

    with pytest.raises(node.TaskNodesError, match='could not be installed'):
        node._install_nodes()

    assert (rail.nodes_dir / 'llm_x' / 'IInstance.py').read_text() == 'OLD = True\n'
    assert node._installed_now == [] and node._replaced_now == {}
    assert not [name for name in os.listdir(rail.nodes_dir) if name.startswith(node_packages._STAGING)]


def test_refused_run_restores_replaced_unmarked_folder_beside_the_engine(monkeypatch, tmp_path):
    """When a later node fetch or compile fails after replacing an unmarked folder, rollback restores the original."""
    from ai.common import node_packages
    from ai.modules.data import channel

    sources = tmp_path / 'custom_nodes'
    sources.mkdir()
    rail = _rail(
        monkeypatch,
        tmp_path,
        {'llm_x': 'llm_x', 'acme.echo': 'acme__echo'},
        ['llm_x', 'acme.echo'],
        sources=sources,
    )
    leftover = rail.nodes_dir / 'llm_x'
    leftover.mkdir(parents=True)
    (leftover / 'IInstance.py').write_text('OLD = True\n')
    monkeypatch.setattr(node, '_env_dir', str(tmp_path / 'env'))
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    monkeypatch.setattr(node, 'warning', lambda *a, **kw: None)

    # First node replaces the unmarked folder; second node fetch fails
    real_request = channel.task_channel.request_sync

    def fail_second_fetch(command, arguments=None, *, data=None, sink=None, timeout=None):
        if command == 'node.fetch' and (arguments or {}).get('provider') == 'acme.echo':
            raise channel.ChannelError('NOT_FOUND', 'acme.echo missing')
        return real_request(command, arguments, data=data, sink=sink, timeout=timeout)

    monkeypatch.setattr(channel.task_channel, 'request_sync', fail_second_fetch)

    with pytest.raises(node.TaskNodesError, match='acme.echo could not be fetched'):
        node._install_nodes()

    node._remove_installed()
    assert (leftover / 'IInstance.py').read_text() == 'OLD = True\n'
    assert node_packages.digest_of(str(leftover)) is None
    assert not any(name.startswith(node_packages._STAGING) for name in os.listdir(rail.nodes_dir))

    # In the order run() uses: a run with _env_dir set resolved its requirements in _prepare_environment, so
    # once every node is installed the run can no longer be refused and the kept backup folder is discarded
    monkeypatch.setattr(channel.task_channel, 'request_sync', real_request)
    monkeypatch.setattr(node, '_channel_signal', lambda *args: None)

    def no_compile(modules):
        raise AssertionError('a run with a folder of its own does not compile here')

    monkeypatch.setattr(node, '_compile_requirements', no_compile)
    kept_before_discard = []
    real_discard = node._discard_replaced

    def spy_discard():
        kept_before_discard.append(dict(node._replaced_now))
        real_discard()

    monkeypatch.setattr(node, '_discard_replaced', spy_discard)
    listening = SimpleNamespace(server=SimpleNamespace(started=True))
    assert node._install_and_resolve(listening) == ['llm_x', 'acme__echo']
    assert len(kept_before_discard) == 1 and list(kept_before_discard[0]) == [str(leftover)]
    assert node_packages.digest_of(str(leftover)) == rail.manifests['llm_x']['sha256']
    assert not any(name.startswith(node_packages._STAGING) for name in os.listdir(rail.nodes_dir))
    assert node._replaced_now == {}


def test_a_refused_run_keeps_a_folder_another_run_installed_since(monkeypatch, tmp_path):
    """Rollback takes away a folder only under its lock and only while it holds the digest this run unpacked.

    The nodes folder is shared, and a node's lock is released once the node is unpacked: a second run may
    install its own version into the folder before this run is refused on a later node. That folder, and
    whatever the second run loads from it, stays; only this run's kept copy of the replaced folder goes.
    """
    from ai.common import node_packages
    from ai.modules.data import channel

    sources = tmp_path / 'custom_nodes'
    sources.mkdir()
    rail = _rail(
        monkeypatch,
        tmp_path,
        {'llm_x': 'llm_x', 'acme.echo': 'acme__echo'},
        ['llm_x', 'acme.echo'],
        sources=sources,
    )
    folder = rail.nodes_dir / 'llm_x'
    folder.mkdir(parents=True)
    (folder / 'IInstance.py').write_text('OLD = True\n')
    monkeypatch.setattr(node, '_env_dir', str(tmp_path / 'env'))
    monkeypatch.setattr(node, '_env_holds_nodes', False)
    monkeypatch.setattr(node, 'warning', lambda *a, **kw: None)

    other = {'services.json': b'{"path": "nodes.llm_x", "second_run": true}'}
    other_sha256 = node_packages.content_digest(other)
    real_request = channel.task_channel.request_sync

    def second_run_installs_then_fetch_fails(command, arguments=None, *, data=None, sink=None, timeout=None):
        if command == 'node.fetch' and (arguments or {}).get('provider') == 'acme.echo':
            # Run 1 unpacked llm_x and released its lock; run 2 installs its own version there now
            assert node_packages.digest_of(str(folder)) == rail.manifests['llm_x']['sha256']
            node_packages.unpack('llm_x', node_packages.pack('llm_x', other), other_sha256, str(rail.nodes_dir))
            raise channel.ChannelError('NOT_FOUND', 'acme.echo missing')
        return real_request(command, arguments, data=data, sink=sink, timeout=timeout)

    monkeypatch.setattr(channel.task_channel, 'request_sync', second_run_installs_then_fetch_fails)

    with pytest.raises(node.TaskNodesError, match='acme.echo could not be fetched'):
        node._install_nodes()
    assert node._installed_now == [(str(folder), rail.manifests['llm_x']['sha256'])]
    node._remove_installed()

    # The second run's install stays as it is; the old unmarked copy is not put back over it
    assert node_packages.digest_of(str(folder)) == other_sha256
    assert not (folder / 'IInstance.py').exists()
    assert node._installed_now == [] and node._replaced_now == {}
    # The kept copy and the lock are gone
    assert sorted(os.listdir(rail.nodes_dir)) == ['llm_x']


def test_a_refused_run_leaves_a_folder_whose_lock_another_run_holds(monkeypatch, tmp_path):
    """A folder whose lock another run holds past the wait is that run's: rollback leaves it and its lock."""
    from ai.common import node_packages

    nodes_dir = tmp_path / 'nodes'
    folder = nodes_dir / 'acme__echo'
    folder.mkdir(parents=True)
    (folder / node_packages.DIGEST_FILE).write_text('c' * 64)
    lock = nodes_dir / '.rrnode-lock-acme__echo'
    lock.write_text('')
    monkeypatch.setattr(node, '_NODE_LOCK_WAIT_SECONDS', 0.0)
    monkeypatch.setattr(node, 'debug', lambda *a, **kw: None)
    monkeypatch.setattr(node, '_installed_now', [(str(folder), 'c' * 64)])
    monkeypatch.setattr(node, '_replaced_now', {})

    node._remove_installed()

    assert node_packages.digest_of(str(folder)) == 'c' * 64
    assert lock.exists(), "the other run's lock is not taken from it"
    assert node._installed_now == []


def test_a_rollback_waits_only_briefly_for_a_lock_another_run_holds(monkeypatch, tmp_path):
    """The rollback gives up on a held lock after its own short wait, not the install's two minutes."""
    from ai.common import node_packages

    nodes_dir = tmp_path / 'nodes'
    folder = nodes_dir / 'acme__echo'
    folder.mkdir(parents=True)
    (folder / node_packages.DIGEST_FILE).write_text('c' * 64)
    (nodes_dir / '.rrnode-lock-acme__echo').write_text('')
    waits = []
    real_acquire = node._acquire_node_lock

    def acquire(path, wait=None):
        waits.append(wait)
        return real_acquire(path, wait=wait)

    monkeypatch.setattr(node, '_acquire_node_lock', acquire)
    monkeypatch.setattr(node, '_NODE_LOCK_ROLLBACK_WAIT_SECONDS', 0.0)
    monkeypatch.setattr(node, 'debug', lambda *a, **kw: None)
    monkeypatch.setattr(node, '_installed_now', [(str(folder), 'c' * 64)])
    monkeypatch.setattr(node, '_replaced_now', {})

    started = time.monotonic()
    node._remove_installed()

    assert waits == [0.0] and node._NODE_LOCK_WAIT_SECONDS == 120.0
    assert time.monotonic() - started < 5.0
    assert node_packages.digest_of(str(folder)) == 'c' * 64


def test_ensure_nodes_namespace_neutralizes_leftover_init_py(monkeypatch, tmp_path):
    import importlib

    import ai
    import engLib

    env_root = tmp_path / 'env'
    exec_root = tmp_path / 'exec'
    (env_root / 'nodes' / 'demo_ns_pkg').mkdir(parents=True)
    (env_root / 'nodes' / 'demo_ns_pkg' / '__init__.py').write_text('ORIGIN = "env"\n')
    (exec_root / 'nodes' / 'demo_ns_pkg').mkdir(parents=True)
    (exec_root / 'nodes' / 'demo_ns_pkg' / '__init__.py').write_text('ORIGIN = "stale"\n')
    (exec_root / 'nodes' / 'core_ns_only').mkdir(parents=True)
    (exec_root / 'nodes' / 'core_ns_only' / '__init__.py').write_text('CORE = True\n')

    # Clean path without nodes/__init__.py: no finder installed
    monkeypatch.setattr(sys, 'path', [str(env_root), str(exec_root)])
    monkeypatch.setattr(sys, 'meta_path', list(sys.meta_path))
    assert ai.ensure_nodes_namespace() is False

    # Leftover 3.6.0-style nodes/__init__.py in exec_root: warns, never executes it, and env wins
    (exec_root / 'nodes' / '__init__.py').write_text('raise AssertionError("leftover __init__.py ran")\n')
    warned = []
    monkeypatch.setattr(engLib, 'warning', warned.append, raising=False)
    mod_names = ('nodes', 'nodes.demo_ns_pkg', 'nodes.core_ns_only')
    saved = {name: sys.modules.pop(name) for name in mod_names if name in sys.modules}
    importlib.invalidate_caches()
    try:
        assert ai.ensure_nodes_namespace() is True
        assert warned and 'Ignoring leftover' in warned[0]
        assert importlib.import_module('nodes.demo_ns_pkg').ORIGIN == 'env'
        assert importlib.import_module('nodes.core_ns_only').CORE is True
        assert sys.modules['nodes'].__file__ is None
    finally:
        for name in mod_names:
            sys.modules.pop(name, None)
        sys.modules.update(saved)
        importlib.invalidate_caches()


def test_failure_cleanup_preserves_node_replaced_by_another_run_and_removes_unreplaced_one(monkeypatch, tmp_path):
    """When a later node fails (e.g. non-UTF-8 digest), cleanup keeps a shared node another run replaced."""
    from ai.common import node_packages

    rail = _rail(
        monkeypatch,
        tmp_path,
        {'acme.first': 'acme__first', 'acme.second': 'acme__second'},
        ['acme.first', 'acme.second'],
    )
    monkeypatch.setattr(node, '_channel_signal', lambda *args: None)
    listening = SimpleNamespace(server=SimpleNamespace(started=True))

    # Corrupt acme__second's digest marker with non-UTF-8 bytes so reading it raises TaskNodesError
    second_dir = rail.nodes_dir / 'acme__second'
    second_dir.mkdir(parents=True)
    (second_dir / node_packages.DIGEST_FILE).write_bytes(b'\xff\xfe')

    # Intercept digest_of on acme__second to simulate another run replacing acme__first after Run 1 released its lock
    first_dir = rail.nodes_dir / 'acme__first'
    real_digest = node_packages.digest_of
    replaced = False

    def digest_with_concurrent_replace(folder: str):
        nonlocal replaced
        if folder == str(second_dir) and not replaced and first_dir.exists():
            replaced = True
            (first_dir / node_packages.DIGEST_FILE).write_text('sha-from-second-run\n', encoding='utf-8')
            (first_dir / 'v2_marker.txt').write_text('run2', encoding='utf-8')
        return real_digest(folder)

    monkeypatch.setattr(node_packages, 'digest_of', digest_with_concurrent_replace)
    monkeypatch.setattr(node, '_installed_now', [])
    with pytest.raises(node.TaskNodesError, match='acme.second'):
        node._open_channel_and_install(listening)
    assert first_dir.exists(), 'replacement installed by another run must not be removed'
    assert (first_dir / 'v2_marker.txt').read_text(encoding='utf-8') == 'run2'
    assert real_digest(str(first_dir)) == 'sha-from-second-run'

    # Complementary case: when nobody replaced acme__first, cleanup removes the folder this run installed
    shutil.rmtree(first_dir)
    monkeypatch.setattr(node_packages, 'digest_of', real_digest)
    monkeypatch.setattr(node, '_installed_now', [])
    with pytest.raises(node.TaskNodesError, match='acme.second'):
        node._open_channel_and_install(listening)
    assert not first_dir.exists(), 'unreplaced folder installed by the failing run is removed'
