"""Tests for ALLOWED_MODULES allowlist and WebServer.use() validation."""

import asyncio
import contextlib
import logging
import os
import signal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# The real modules, imported the way the sibling tests import them: the suite
# runs inside the engine, which provides rocketlib, ai.account and the rest.
# Stand-in modules placed in sys.modules would break the suite's own set-up
# (tests/conftest.py imports ai.account.store around every test) whenever
# this file runs without another test having loaded the real ones first
from ai.constants import CONST_WEB_STOP_TIMEOUT_SECONDS
from ai.web.server import WebServer, _build_bound_port_publisher, _build_signal_safe_capture
from ai.modules import ALL as ALLOWED_MODULES


class TestDotenvLoading:
    """The engine reads its .env on construction; a task subprocess must not."""

    def test_loads_dotenv_by_default(self, monkeypatch):
        load = MagicMock(name='load_server_dotenv')
        monkeypatch.setattr('ai.web.server.load_server_dotenv', load)
        WebServer(config={'host': '127.0.0.1', 'port': 0})
        load.assert_called_once()

    def test_load_env_false_skips_dotenv(self, monkeypatch):
        load = MagicMock(name='load_server_dotenv')
        monkeypatch.setattr('ai.web.server.load_server_dotenv', load)
        WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        load.assert_not_called()


@pytest.fixture
def uvicorn_loggers_without_redactor():
    """Start with no RequestTargetRedactor on either uvicorn logger; restore the filter lists afterwards.

    The redactor is a process-global singleton, so an earlier test that constructed a WebServer
    would otherwise leave it attached and this test could pass with the install call removed.
    """
    from ai.web.access_log import UVICORN_LOGGERS, RequestTargetRedactor

    saved = {name: list(logging.getLogger(name).filters) for name in UVICORN_LOGGERS}
    for name in UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for f in list(logger.filters):
            if isinstance(f, RequestTargetRedactor):
                logger.removeFilter(f)
    yield
    for name, filters in saved.items():
        logging.getLogger(name).filters[:] = filters


class TestAccessLogRedaction:
    """Constructing a WebServer installs the request-target redactor on uvicorn's loggers, once."""

    def test_configure_server_installs_one_redactor_per_logger(self, uvicorn_loggers_without_redactor):
        from ai.web.access_log import UVICORN_LOGGERS, RequestTargetRedactor

        def redactors(name):
            return [f for f in logging.getLogger(name).filters if isinstance(f, RequestTargetRedactor)]

        for name in UVICORN_LOGGERS:
            assert redactors(name) == [], name  # precondition: nothing left over from other tests

        WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

        for name in UVICORN_LOGGERS:
            assert len(redactors(name)) == 1, (name, logging.getLogger(name).filters)

    def test_configure_server_bounds_graceful_shutdown(self):
        from ai.constants import CONST_WEB_STOP_TIMEOUT_SECONDS

        ws = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        assert ws.server.config.timeout_graceful_shutdown == CONST_WEB_STOP_TIMEOUT_SECONDS
        assert ws.server.config.timeout_graceful_shutdown > 0

    @pytest.mark.asyncio
    async def test_server_stop_cancels_inflight_start_and_runs_shutdown_hook(self, monkeypatch):
        """Refs #4532: stopping the server cancels a stuck in-flight start after the grace timeout and runs shutdown."""
        import asyncio

        monkeypatch.setattr('ai.web.server.CONST_WEB_STOP_TIMEOUT_SECONDS', 0.15)
        in_flight = asyncio.Event()
        rolled_back = asyncio.Event()
        shutdown_ran = asyncio.Event()

        async def on_shutdown():
            shutdown_ran.set()

        ws = WebServer(config={'host': '127.0.0.1', 'port': 0}, on_shutdown=on_shutdown, load_env=False)
        # No signal handlers: under the engine the saved SIGTERM handler cannot be restored
        # (_build_signal_safe_capture skips it), so this stopped server's handle_exit would stay
        # installed, and sse_starlette, which reads SIGTERM's handler, would end every later SSE stream
        ws.server.install_signal_handlers = lambda: None
        ws.server.capture_signals = contextlib.nullcontext

        async def stuck_start():
            in_flight.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                rolled_back.set()
                raise

        ws.add_route('/test-stuck-start', stuck_start, ['GET'], public=True)

        serve_task = asyncio.create_task(ws.server.serve())
        writer = None
        try:
            for _ in range(200):
                if ws.server.started:
                    break
                await asyncio.sleep(0.01)
            assert ws.server.started
            port = ws.get_port()
            assert port > 0

            _reader, writer = await asyncio.open_connection('127.0.0.1', port)
            writer.write(b'GET /test-stuck-start HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n')
            await writer.drain()

            await asyncio.wait_for(in_flight.wait(), timeout=2.0)
            ws.server.should_exit = True

            await asyncio.wait_for(serve_task, timeout=3.0)
            assert rolled_back.is_set()
            assert shutdown_ran.is_set()
        finally:
            if writer is not None:
                writer.close()
            if not serve_task.done():
                ws.server.force_exit = True
                serve_task.cancel()
                try:
                    await serve_task
                except BaseException:
                    pass


# ============================================================================
# ALLOWED_MODULES constant tests
# ============================================================================


class TestAllowedModules:
    """Verify the ALLOWED_MODULES constant is correct and immutable."""

    def test_allowed_modules_is_frozenset(self):
        assert isinstance(ALLOWED_MODULES, frozenset)

    def test_allowed_modules_contains_expected_entries(self):
        expected = {
            'clients',
            'data',
            'mcp',
            'pipe',
            'shell',
            'task',
            'task_http',
        }
        assert expected == ALLOWED_MODULES


# ============================================================================
# WebServer.use() tests
# ============================================================================


def _make_server() -> WebServer:
    """Build a minimal WebServer-like object suitable for testing use()."""
    server = object.__new__(WebServer)
    server.app = SimpleNamespace(state=SimpleNamespace(modules={}))
    return server


class TestUseMethod:
    """Verify that WebServer.use() enforces the allowlist."""

    def test_use_rejects_non_allowlisted_module(self):
        server = _make_server()
        with pytest.raises(ValueError, match='not allowed'):
            server.use('malicious_module')

    def test_use_refuses_the_services_module_which_is_removed(self):
        # The HTTP /services endpoint returned every node's full definition to anyone; no module serves it
        server = _make_server()
        with pytest.raises(ValueError, match='not allowed'):
            server.use('services')

    def test_use_rejects_path_traversal_attempt(self):
        server = _make_server()
        with pytest.raises(ValueError, match='not allowed'):
            server.use('../../etc/passwd')

    @patch('ai.web.server.importlib.import_module')
    def test_use_accepts_valid_allowlisted_module(self, mock_import):
        mock_module = MagicMock()
        mock_import.return_value = mock_module

        server = _make_server()
        server.use('clients')

        mock_import.assert_called_once_with('ai.modules.clients')
        mock_module.initModule.assert_called_once_with(server, {})

    @patch('ai.web.server.importlib.import_module')
    def test_use_normalizes_module_name(self, mock_import):
        mock_module = MagicMock()
        mock_import.return_value = mock_module

        server = _make_server()
        server.use('  CLIENTS  ')

        mock_import.assert_called_once_with('ai.modules.clients')

    @patch('ai.web.server.importlib.import_module')
    def test_use_does_not_reload_already_loaded_module(self, mock_import):
        server = _make_server()
        cached_module = MagicMock(initModule=MagicMock())
        server.app.state.modules['clients'] = cached_module

        server.use('clients')

        mock_import.assert_not_called()
        cached_module.initModule.assert_not_called()


class TestSignalCapture:
    """Verify Uvicorn shutdown signal restoration is tolerant of embedded runtimes."""

    def test_capture_signals_skips_unrestorable_previous_handler(self, monkeypatch):
        import ai.web.server as server_module

        handled_signal = signal.SIGTERM
        fake_server = SimpleNamespace(handle_exit=MagicMock(), _captured_signals=[])
        calls = []

        # uvicorn is the real module: its signal list is set for this test only
        monkeypatch.setattr(server_module.uvicorn.server, 'HANDLED_SIGNALS', [handled_signal])

        def fake_signal(sig, handler):
            calls.append((sig, handler))
            if handler is fake_server.handle_exit:
                return None
            if handler is None:
                raise TypeError('signal handler must be signal.SIG_IGN, signal.SIG_DFL, or a callable object')
            return signal.SIG_DFL

        monkeypatch.setattr(server_module.signal, 'signal', fake_signal)
        monkeypatch.setattr(server_module.signal, 'raise_signal', MagicMock())

        capture_signals = _build_signal_safe_capture(fake_server)

        with capture_signals():
            pass

        assert calls == [(handled_signal, fake_server.handle_exit)]


# ============================================================================
# The bound port and RR_BASE_URL with port 0
# ============================================================================

#: The port the fake bind below "assigns".
BOUND_PORT = 54321


def _bound_servers(port: int = BOUND_PORT) -> list:
    """What uvicorn's Server.servers holds after a bind: servers with sockets that name their address."""
    return [SimpleNamespace(sockets=[SimpleNamespace(getsockname=lambda: ('127.0.0.1', port))])]


class _FakeUvicornServer:
    """uvicorn.Server as WebServer uses it: startup binds, then servers holds the sockets; shutdown is recorded."""

    def __init__(self, config):
        self.config = config
        self.servers = []
        self.steps = []

    async def startup(self, sockets=None):
        self.servers = _bound_servers()

    async def shutdown(self, sockets=None):
        self.steps.append(('shutdown', sockets))


@pytest.fixture
def no_base_url(monkeypatch):
    """RR_BASE_URL unset for the test, and whatever the test sets removed afterwards."""
    monkeypatch.setenv('RR_BASE_URL', 'placeholder')
    monkeypatch.delenv('RR_BASE_URL')


class TestBoundPortPublisher:
    """With port 0 the port is resolved, and RR_BASE_URL published, as soon as uvicorn has bound."""

    async def test_on_bound_runs_after_the_original_startup_returns(self):
        order = []
        fake = SimpleNamespace(servers=[])

        async def startup(sockets=None):
            order.append(('startup', sockets))
            fake.servers = _bound_servers()

        fake.startup = startup
        await _build_bound_port_publisher(fake, lambda: order.append('bound'))(sockets=None)
        assert order == [('startup', None), 'bound']

    async def test_a_startup_that_bound_nothing_publishes_nothing(self):
        bound = MagicMock()
        fake = SimpleNamespace(servers=[])

        async def startup(sockets=None):
            return None

        fake.startup = startup
        await _build_bound_port_publisher(fake, bound)()
        bound.assert_not_called()

    async def test_a_port_0_server_publishes_rr_base_url_once_bound(self, monkeypatch, no_base_url):
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

        # Nothing is bound yet, so nothing is published
        assert 'RR_BASE_URL' not in os.environ

        await web.server.startup()
        assert os.environ['RR_BASE_URL'] == f'http://127.0.0.1:{BOUND_PORT}'
        assert web.get_port() == BOUND_PORT

    async def test_an_operators_rr_base_url_is_kept(self, monkeypatch):
        monkeypatch.setenv('RR_BASE_URL', 'https://files.example.com')
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

        await web.server.startup()
        assert os.environ['RR_BASE_URL'] == 'https://files.example.com'
        assert web.get_port() == BOUND_PORT

    async def test_on_bound_callbacks_run_after_bind_and_isolate_failures(self, monkeypatch, no_base_url):
        """R13-C07-05-b1: on_bound callbacks run after port bind, skip unbound startup, and isolate errors."""
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        seen = []

        def broken():
            seen.append('broken')
            raise RuntimeError('callback boom')

        web.on_bound(broken)
        web.on_bound(lambda: seen.append(('ok', os.environ.get('RR_BASE_URL'))))

        await web.server.startup()
        assert seen == ['broken', ('ok', f'http://127.0.0.1:{BOUND_PORT}')]

        # When no sockets bind, on_bound callbacks do not run
        class _UnboundServer(_FakeUvicornServer):
            async def startup(self, sockets=None):
                self.servers = []

        monkeypatch.setattr('ai.web.server.uvicorn.Server', _UnboundServer)
        web2 = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        called = MagicMock()
        web2.on_bound(called)
        await web2.server.startup()
        called.assert_not_called()


# ============================================================================
# The start of the server's stop
# ============================================================================


class _HeldCall:
    """A route whose call stays open until ``release`` is set, on a server that records the steps of its stop."""

    def __init__(self):
        self.steps = []
        self.reached = asyncio.Event()
        self.release = asyncio.Event()
        self.web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        self.web.add_route('/held', self._handle, ['GET'], public=True)
        self.web._user_shutdown = self._hook

    async def _handle(self):
        from fastapi.responses import JSONResponse

        self.reached.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.steps.append('call cancelled')
            raise
        self.steps.append('call ended')
        return JSONResponse({'ok': True})

    async def _hook(self):
        self.steps.append('hook')

    async def stop_during_the_call(self):
        """Serve, open the call, stop the server while it is open; returns once the server has exited."""
        import httpx

        bound = asyncio.Event()
        self.web.on_bound(bound.set)
        serving = asyncio.ensure_future(self.web.serve())
        calling = None
        try:
            await asyncio.wait_for(bound.wait(), timeout=30)
            async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{self.web.get_port()}', timeout=60) as client:
                calling = asyncio.ensure_future(client.get('/held'))
                reached = asyncio.ensure_future(self.reached.wait())
                await asyncio.wait({reached, calling}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
                assert self.reached.is_set(), calling.result() if calling.done() else 'the call did not arrive'
                self.web.server.should_exit = True
                await asyncio.wait_for(asyncio.shield(serving), timeout=30)
                await asyncio.gather(calling, return_exceptions=True)
        finally:
            self.release.set()
            self.web.server.should_exit = self.web.server.force_exit = True
            await asyncio.gather(serving, *([calling] if calling else []), return_exceptions=True)


class TestStopping:
    """on_stopping runs before uvicorn waits for the open calls, which it does before the shutdown hook (#4532)."""

    async def test_callbacks_run_before_uvicorns_shutdown_and_isolate_failures(self, monkeypatch):
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        warnings = []
        monkeypatch.setattr('ai.web.server.warning', warnings.append)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        steps = web.server.steps

        def broken():
            steps.append('broken')
            raise RuntimeError('callback boom')

        web.on_stopping(broken)
        web.on_stopping(lambda: steps.append('second'))

        await web.server.shutdown(sockets=['given'])
        assert steps == ['broken', 'second', ('shutdown', ['given'])]
        assert len(warnings) == 1 and 'callback boom' in warnings[0]

    def test_the_wait_for_open_calls_is_bounded(self):
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        assert web.server.config.timeout_graceful_shutdown == CONST_WEB_STOP_TIMEOUT_SECONDS

    @pytest.mark.full
    async def test_a_callback_ends_the_call_the_stop_would_wait_for(self, no_base_url):
        held = _HeldCall()
        # No bound: only the callback can end the call
        held.web.server.config.timeout_graceful_shutdown = None

        def end_the_call():
            held.steps.append('stopping')
            held.release.set()

        held.web.on_stopping(end_the_call)
        await held.stop_during_the_call()
        assert held.steps == ['stopping', 'call ended', 'hook']

    @pytest.mark.parametrize('ends', [True, False], ids=['ends', 'outlasts the bound'])
    async def test_what_a_callback_began_is_waited_for_when_uvicorn_does_not_wait(self, monkeypatch, ends):
        """After a second Ctrl+C uvicorn may return first, and the loop then cancels every task: a Job half removed."""
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        # A bound that has passed as soon as the wait begins, or one this test never reaches
        monkeypatch.setattr('ai.web.server.CONST_WEB_STOP_TIMEOUT_SECONDS', 60 if ends else 0)
        warnings = []
        monkeypatch.setattr('ai.web.server.warning', warnings.append)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        steps, let_end = web.server.steps, asyncio.Event()

        async def remove_what_was_made():
            await let_end.wait()
            steps.append('removed')

        def begin():
            work.append(asyncio.ensure_future(remove_what_was_made()))
            return work

        work = []
        web.on_stopping(begin)
        stopping = asyncio.ensure_future(web.server.shutdown())
        try:
            if ends:
                for _ in range(5):
                    await asyncio.sleep(0)
                assert steps == [('shutdown', None)] and not stopping.done()
                let_end.set()
            await asyncio.wait_for(stopping, timeout=30)
            assert steps == [('shutdown', None)] + (['removed'] if ends else [])
            # Work cut off by the exit is said once
            assert len(warnings) == (0 if ends else 1) and all('1 of its stop steps' in line for line in warnings)
        finally:
            let_end.set()
            await asyncio.gather(stopping, *work, return_exceptions=True)

    @pytest.mark.full
    async def test_the_shutdown_hook_runs_when_an_open_call_outlasts_the_bound(self, monkeypatch, no_base_url):
        # The bound has passed as soon as the wait begins
        monkeypatch.setattr('ai.web.server.CONST_WEB_STOP_TIMEOUT_SECONDS', 0)
        held = _HeldCall()
        await held.stop_during_the_call()
        assert 'hook' in held.steps and 'call ended' not in held.steps


# ============================================================================
# Widget origins on the MCP upload route
# ============================================================================


async def test_widget_origins_reach_the_upload_route_only_and_without_credentials(monkeypatch):
    import httpx
    from fastapi.responses import JSONResponse

    monkeypatch.setenv('RR_CORS_WIDGET_ORIGINS', 'https://*.claudemcpcontent.com, http://rrv-widget.localhost:9')
    monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
    web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

    async def ok(request):
        return JSONResponse({'ok': True})

    web.add_route('/mcp/upload/{nonce}', ok, ['PUT'], public=True)
    web.add_route('/version2', ok, ['PUT'], public=True)
    widget = 'https://0123abcd.claudemcpcontent.com'
    preflight = {
        'origin': widget,
        'access-control-request-method': 'PUT',
        'access-control-request-headers': 'content-type',
    }
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://127.0.0.1') as client:
        upload_preflight = await client.options('/mcp/upload/n1', headers=preflight)
        upload = await client.put('/mcp/upload/n1', content=b'x', headers={'origin': widget})
        elsewhere = await client.options('/version2', headers=preflight)
        stranger = await client.options('/mcp/upload/n1', headers={**preflight, 'origin': 'https://evil.example'})

    assert upload_preflight.status_code == 204
    assert upload_preflight.headers['access-control-allow-origin'] == widget
    assert 'PUT' in upload_preflight.headers['access-control-allow-methods']
    assert upload.headers['access-control-allow-origin'] == widget
    for answer in (upload_preflight, upload):
        assert 'access-control-allow-credentials' not in answer.headers
    assert 'access-control-allow-origin' not in elsewhere.headers
    assert 'access-control-allow-origin' not in stranger.headers


async def _widget_preflights(monkeypatch, configured, origins, path='/mcp/upload/n1'):
    """Preflight ``path`` from each of ``origins`` on a server configured with ``RR_CORS_WIDGET_ORIGINS=configured``.

    Returns the ``Access-Control-Allow-Origin`` each preflight was answered with, or None.
    """
    import httpx
    from fastapi.responses import JSONResponse

    monkeypatch.setenv('RR_CORS_WIDGET_ORIGINS', configured)
    # Neither the engine's own CORS list nor its localhost default may answer for a widget origin
    monkeypatch.delenv('RR_CORS_ORIGINS', raising=False)
    monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
    web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)

    async def ok(request):
        return JSONResponse({'ok': True})

    web.add_route('/mcp/upload/{nonce}', ok, ['PUT'], public=True)
    answers = {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url='http://127.0.0.1') as client:
        for origin in origins:
            headers = {'origin': origin, 'access-control-request-method': 'PUT'}
            answers[origin] = (await client.options(path, headers=headers)).headers.get('access-control-allow-origin')
    return answers


@pytest.mark.parametrize(
    'origin',
    [
        'https://claudemcpcontent.com',  # the wildcard stands for one label, never none
        'https://a.b.claudemcpcontent.com',  # ... and never two
        'https://0123abcd.claudemcpcontent.com.evil.example',  # a listed origin as a prefix of another host
        'https://evil.example/https://0123abcd.claudemcpcontent.com',  # ... or a path
        'https://evil-claudemcpcontent.com',  # the listed dot is a dot, not any character
        'http://0123abcd.claudemcpcontent.com',  # another scheme
        'https://0123abcd.claudemcpcontent.com:8443',  # another port
        'https://0123abcd.claudemcpcontent.com/',  # not an origin: a trailing slash
        'https://ab_cd.claudemcpcontent.com',  # a label character the wildcard does not take
        'null',  # an opaque origin (a sandboxed iframe without allow-same-origin)
        '',
    ],
)
async def test_an_origin_that_only_resembles_a_widget_origin_gets_no_cors_on_the_upload_route(monkeypatch, origin):
    answers = await _widget_preflights(monkeypatch, 'https://*.claudemcpcontent.com', [origin])
    assert answers[origin] is None


async def test_a_lone_wildcard_widget_origin_does_not_open_the_upload_route_to_every_origin(monkeypatch):
    # ``*`` stands for one host label, so it matches no origin a browser sends
    origins = ['https://evil.example', 'https://0123abcd.claudemcpcontent.com', 'https://evil']
    answers = await _widget_preflights(monkeypatch, '*', origins)
    assert answers == dict.fromkeys(origins)


async def test_blank_widget_origins_add_no_widget_cors(monkeypatch):
    widget = 'https://0123abcd.claudemcpcontent.com'
    answers = await _widget_preflights(monkeypatch, ' , ,', [widget])
    assert answers[widget] is None


async def test_widget_origins_are_matched_whatever_case_they_are_configured_in(monkeypatch):
    widget = 'https://0123abcd.claudemcpcontent.com'
    answers = await _widget_preflights(monkeypatch, ' HTTPS://*.ClaudeMcpContent.com ,', [widget])
    assert answers[widget] == widget


async def test_a_widget_origin_gets_no_cors_beside_the_upload_route(monkeypatch):
    widget = 'https://0123abcd.claudemcpcontent.com'
    for path in ('/mcp', '/mcp/upload', '/mcp/uploads/n1', '/x/mcp/upload/n1'):
        answers = await _widget_preflights(monkeypatch, 'https://*.claudemcpcontent.com', [widget], path=path)
        assert answers[widget] is None, path


#: Bind hosts and the base URL each publishes: an IPv6 literal is bracketed exactly once, the
#: IPv4 wildcard is published as localhost, and every other host is written as it is.
_PUBLISHED_BASE_URLS = [
    ('127.0.0.1', 'http://127.0.0.1:5565'),
    ('localhost', 'http://localhost:5565'),
    ('0.0.0.0', 'http://localhost:5565'),
    ('::1', 'http://[::1]:5565'),
    ('2001:db8::5', 'http://[2001:db8::5]:5565'),
    ('[::1]', 'http://[::1]:5565'),
    ('::', 'http://[::]:5565'),
]


class TestPublishedBaseUrlHost:
    """RR_BASE_URL is a URL: the bind host goes into its authority in URL form."""

    @pytest.mark.parametrize(('host', 'published'), _PUBLISHED_BASE_URLS)
    def test_a_configured_port_publishes_the_host_in_url_form(self, monkeypatch, no_base_url, host, published):
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        WebServer(config={'host': host, 'port': 5565}, load_env=False)
        assert os.environ['RR_BASE_URL'] == published

    @pytest.mark.parametrize(('host', 'published'), _PUBLISHED_BASE_URLS)
    async def test_a_port_0_server_publishes_the_host_in_url_form_once_bound(
        self, monkeypatch, no_base_url, host, published
    ):
        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': host, 'port': 0}, load_env=False)
        await web.server.startup()
        assert os.environ['RR_BASE_URL'] == published.replace(':5565', f':{BOUND_PORT}')


class TestRetiredTaskTokenAuth:
    """Retired tk_/pk_ tokens rejected at auth get migration guidance on WS and HTTP without echoing the token."""

    @pytest.mark.parametrize('retired', ['tk_0123456789abcdef0123456789abcdef', 'pk_0123456789abcdef0123456789abcdef'])
    async def test_retired_token_gets_migration_hint_on_ws_and_http(self, monkeypatch, retired):
        from unittest.mock import AsyncMock
        from starlette.requests import Request

        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        web.account = MagicMock()
        web.account.authenticate = AsyncMock(return_value=(401, 'Invalid API key'))
        # HTTP doors authenticate headless (no UI app assembly); the OSS account answers both alike
        web.account.authenticate_headless = web.account.authenticate

        code, msg = await web.authenticate_credential(retired)
        assert code == 401 and retired not in msg and 'retired' in msg.lower() and 'rr_' in msg

        scope = {
            'type': 'http',
            'method': 'POST',
            'path': '/webhook/rocketride.demo.webhook_1',
            'headers': [(b'authorization', f'Bearer {retired}'.encode()), (b'content-type', b'text/plain')],
        }
        resp = await web.authenticate_request(Request(scope))
        assert resp.status_code == 401
        body = resp.body.decode('utf-8')
        assert retired not in body and 'retired' in body.lower() and 'rr_' in body

        # Ordinary bad keys keep generic 'Access denied' on HTTP
        bad_scope = {**scope, 'headers': [(b'authorization', b'Bearer rr_wrong'), (b'content-type', b'text/plain')]}
        bad_resp = await web.authenticate_request(Request(bad_scope))
        assert bad_resp.status_code == 401 and bad_resp.body.decode('utf-8') == 'Access denied'

    async def test_client_key_only_message_is_not_overwritten_by_retired_token_hint(self, monkeypatch):
        from unittest.mock import AsyncMock

        from ai.common.server_env import CLIENT_KEY_ONLY_MESSAGE

        monkeypatch.setattr('ai.web.server.uvicorn.Server', _FakeUvicornServer)
        web = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        web.account = MagicMock()
        web.account.authenticate = AsyncMock(return_value=(401, CLIENT_KEY_ONLY_MESSAGE))

        code, msg = await web.authenticate_credential('tk_0123456789abcdef0123456789abcdef')
        assert (code, msg) == (401, CLIENT_KEY_ONLY_MESSAGE)
