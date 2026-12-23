# Copyright 2026 Aparavi Software AG. MIT License.
from types import SimpleNamespace

import pytest


def test_base_url_from_uri_normalizes_scheme_and_strips_trailing_slash():
    import ai.modules.mcp as mcp_module

    assert mcp_module._base_url_from_uri('ws://localhost:5565/') == 'http://localhost:5565'
    assert mcp_module._base_url_from_uri('wss://host/') == 'https://host'
    assert mcp_module._base_url_from_uri('http://localhost:5565') == 'http://localhost:5565'


def test_base_url_from_uri_reads_the_scheme_as_the_client_does():
    """The module's engine origin reads scheme case, a missing scheme and an unknown scheme as the client does."""
    import ai.modules.mcp as mcp_module

    assert mcp_module._base_url_from_uri('WSS://host/') == 'https://host'
    assert mcp_module._base_url_from_uri('Ws://localhost:5565') == 'http://localhost:5565'
    assert mcp_module._base_url_from_uri('localhost:5565') == 'http://localhost:5565'
    assert mcp_module._base_url_from_uri('tcp://localhost:5565') == 'http://localhost:5565'


async def _no_tasks():
    return []


@pytest.mark.asyncio
async def test_shutdown_closes_engine_client_after_session_manager(monkeypatch, fake_web_server):
    """When a request has already lazily created the engine client, shutdown
    must still close it — the reordering to drain-then-close must not turn
    into "never close".

    Drives the module through its real startup/shutdown lifespan hooks and
    the actual `mcp_server` object `initModule` builds internally (captured
    via the `build_mcp_server` seam), so
    `engine_factory()` fires through the real closure created inside
    `initModule` rather than a stand-in built directly in the test. This
    avoids driving the raw HTTP/session-manager transport at all — v1's
    `streamable_http_client` yielded a 3-tuple `(read_stream, write_stream,
    get_session_id)`; v2 narrowed that to 2, and the module's own lifespan
    hooks are sufficient to exercise "engine client closed after session
    manager teardown" without depending on that wire-level shape.
    """
    from mcp.client import Client

    import ai.modules.mcp as mcp_module

    close_events = []

    class FakeClosableEngine:
        async def with_sdk(self, call):
            return await call(SimpleNamespace(get_tasks=_no_tasks))

        async def close(self):
            close_events.append('closed')

    monkeypatch.setattr(mcp_module, 'make_engine_client', lambda cfg, on_event=None: FakeClosableEngine())

    captured = {}
    real_build_mcp_server = mcp_module.build_mcp_server

    def _capturing_build_mcp_server(*args, **kwargs):
        # Forward everything unchanged: build_mcp_server also takes `registry`
        # and `apps_dir`; a fixed 2-arg wrapper would misroute them.
        server = real_build_mcp_server(*args, **kwargs)
        captured['server'] = server
        return server

    monkeypatch.setattr(mcp_module, 'build_mcp_server', _capturing_build_mcp_server)

    # Record the session-manager drain alongside the engine close so the
    # RELATIVE order is pinned — 'closed' first would pass a bare "was it
    # closed" check while violating the drain-then-close contract.
    import contextlib as _contextlib

    real_session_manager_cls = mcp_module.StreamableHTTPSessionManager

    class RecordingSessionManager(real_session_manager_cls):
        @_contextlib.asynccontextmanager
        async def run(self):
            async with super().run():
                try:
                    yield
                finally:
                    close_events.append('drained')

    monkeypatch.setattr(mcp_module, 'StreamableHTTPSessionManager', RecordingSessionManager)

    srv = fake_web_server
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})

    for handler in srv.app.router.on_startup:
        await handler()

    # Reading a resource (unlike list_tools, which is purely registry-based
    # and never touches the engine) routes through engine_factory(), lazily
    # creating _state['client'] inside the initModule closure.
    async with Client(captured['server']) as client:
        await client.read_resource('rocketride://status')

    assert close_events == []  # not yet — only shutdown closes it

    for handler in srv.app.router.on_shutdown:
        await handler()

    # 'drained' must precede 'closed' — the ordering this test exists to pin.
    assert close_events == ['drained', 'closed']


@pytest.mark.asyncio
async def test_startup_failure_leaves_lifecycle_retryable(monkeypatch, fake_web_server):
    """A raising session-manager enter must not latch the started flag: the
    other lifecycle path (router event vs chained hook) must be able to retry
    instead of returning early against a manager that never started.
    """
    import contextlib as _contextlib

    import ai.modules.mcp as mcp_module

    attempts = []
    real_session_manager_cls = mcp_module.StreamableHTTPSessionManager

    class FlakySessionManager(real_session_manager_cls):
        @_contextlib.asynccontextmanager
        async def run(self):
            attempts.append('enter')
            if len(attempts) == 1:
                raise RuntimeError('startup boom')
            async with super().run():
                yield

    monkeypatch.setattr(mcp_module, 'StreamableHTTPSessionManager', FlakySessionManager)

    srv = fake_web_server
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})

    with pytest.raises(RuntimeError, match='startup boom'):
        for handler in srv.app.router.on_startup:
            await handler()

    # Retry actually re-enters instead of hitting a latched started flag.
    for handler in srv.app.router.on_startup:
        await handler()
    assert attempts == ['enter', 'enter']

    for handler in srv.app.router.on_shutdown:
        await handler()


@pytest.mark.asyncio
async def test_shutdown_failure_leaves_lifecycle_retryable(monkeypatch, fake_web_server):
    """A raising engine-client close must not latch the stopped flag: a second
    shutdown pass must reach close() again rather than returning early with
    the client still open.
    """
    from mcp.client import Client

    import ai.modules.mcp as mcp_module

    close_calls = []

    class FlakyCloseEngine:
        async def with_sdk(self, call):
            return await call(SimpleNamespace(get_tasks=_no_tasks))

        async def close(self):
            close_calls.append('close')
            if len(close_calls) == 1:
                raise RuntimeError('close boom')

    monkeypatch.setattr(mcp_module, 'make_engine_client', lambda cfg, on_event=None: FlakyCloseEngine())

    captured = {}
    real_build_mcp_server = mcp_module.build_mcp_server

    def _capturing_build_mcp_server(*args, **kwargs):
        server = real_build_mcp_server(*args, **kwargs)
        captured['server'] = server
        return server

    monkeypatch.setattr(mcp_module, 'build_mcp_server', _capturing_build_mcp_server)

    srv = fake_web_server
    mcp_module.initModule(srv, {'mcp_dev_no_auth': True})

    for handler in srv.app.router.on_startup:
        await handler()

    # Force lazy engine-client creation so shutdown has something to close.
    async with Client(captured['server']) as client:
        await client.read_resource('rocketride://status')

    with pytest.raises(RuntimeError, match='close boom'):
        for handler in srv.app.router.on_shutdown:
            await handler()

    for handler in srv.app.router.on_shutdown:
        await handler()
    assert close_calls == ['close', 'close']


# ---------------------------------------------------------------------------
# Startup guard: registered public PATTERNS, on either server shape
#
# The real WebServer keeps its public patterns in `_public_paths`; the test
# double keeps a plain `public` set. `initModule` already writes to both when
# it applies the dev bypass, so the guard reads both too.
# ---------------------------------------------------------------------------


def test_guard_reads_public_patterns_off_the_test_double_too(fake_web_server):
    import ai.modules.mcp as mcp_module

    # A converter-typed pattern no probe literal matches: only reading the
    # registered patterns off the double catches it.
    fake_web_server.public.add('/mcp/{id:int}')

    with pytest.raises(RuntimeError, match='/mcp'):
        mcp_module.initModule(fake_web_server, {})
