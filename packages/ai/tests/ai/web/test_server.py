"""Tests for ALLOWED_MODULES allowlist and WebServer.use() validation."""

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
        from ai.constants import CONST_WEB_GRACEFUL_SHUTDOWN_TIMEOUT

        ws = WebServer(config={'host': '127.0.0.1', 'port': 0}, load_env=False)
        assert ws.server.config.timeout_graceful_shutdown == CONST_WEB_GRACEFUL_SHUTDOWN_TIMEOUT
        assert ws.server.config.timeout_graceful_shutdown > 0

    @pytest.mark.asyncio
    async def test_server_stop_cancels_inflight_start_and_runs_shutdown_hook(self, monkeypatch):
        """Refs #4532: stopping the server cancels a stuck in-flight start after the grace timeout and runs shutdown."""
        import asyncio

        monkeypatch.setattr('ai.web.server.CONST_WEB_GRACEFUL_SHUTDOWN_TIMEOUT', 0.15)
        in_flight = asyncio.Event()
        rolled_back = asyncio.Event()
        shutdown_ran = asyncio.Event()

        async def on_shutdown():
            shutdown_ran.set()

        ws = WebServer(config={'host': '127.0.0.1', 'port': 0}, on_shutdown=on_shutdown, load_env=False)
        ws.server.install_signal_handlers = lambda: None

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
    """uvicorn.Server as WebServer uses it: startup binds, then servers holds the sockets."""

    def __init__(self, config):
        self.config = config
        self.servers = []

    async def startup(self, sockets=None):
        self.servers = _bound_servers()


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
