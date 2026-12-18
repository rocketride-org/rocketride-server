# Copyright 2026 Aparavi Software AG. MIT License.
"""Behaviour gated on whether this engine is local (loopback-bound).

A loopback bind means the MCP caller and the engine share a machine, so the
engine host's filesystem is the caller's own. Any other bind is a deployed
engine: its host is our server, not the caller's machine.

- ``send_files`` reads caller-supplied paths off the engine host, so a
  deployed engine neither lists nor runs it.
- The SDK sends no env with a run on any bind; its process environment
  (``os.environ`` and ``./.env``) is read only for its own connection. A
  deployed engine's client is given an empty environment, so the engine host's
  ``ROCKETRIDE_URI`` and key never become the caller's connection.
"""

import json

import pytest

from mcp.client import Client


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ('RR_MCP_ENGINE_URI', 'MCP_RESOURCE_IDENTIFIER', 'MCP_DEV_NO_AUTH', 'RR_MCP_ENGINE_AUTH'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('RR_APIKEY', 'svc-key')


def _init(monkeypatch, fake_web_server, host, config=None):
    """Run initModule bound at ``host``; capture the factory and built server."""
    import ai.modules.mcp as mcp_module

    fake_web_server.config = {'host': host, 'port': 5565}
    captured = {}
    real_build = mcp_module.build_mcp_server

    def _capture(engine_factory, task_registry=None, **kwargs):
        captured['factory'] = engine_factory
        captured['server'] = real_build(engine_factory, task_registry, **kwargs)
        return captured['server']

    monkeypatch.setattr(mcp_module, 'build_mcp_server', _capture)
    mcp_module.initModule(fake_web_server, dict(config or {}))
    return captured


def _payload(result):
    return json.loads(result.content[0].text)


# ---------------------------------------------------------------------------
# send_files: only offered by local engines
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deployed_engine_does_not_list_send_files(fake_engine):
    from ai.modules.mcp.handlers import build_mcp_server

    server = build_mcp_server(lambda: fake_engine, local_engine=False)
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}

    assert 'send_files' not in names
    # The rest of the execution surface is unaffected.
    assert {'run_pipeline', 'run_dropper_pipe', 'send_data', 'terminate'} <= names


@pytest.mark.asyncio
async def test_deployed_engine_refuses_send_files_by_name_without_touching_the_engine(fake_engine, tmp_path):
    from ai.modules.mcp.handlers import build_mcp_server

    existing = tmp_path / 'real.pdf'
    existing.write_bytes(b'%PDF')
    missing = tmp_path / 'missing.pdf'

    server = build_mcp_server(lambda: fake_engine, local_engine=False)
    async with Client(server) as client:
        hit = await client.call_tool('send_files', {'address': 'tok-1', 'files': [str(existing)]})
        miss = await client.call_tool('send_files', {'address': 'tok-1', 'files': [str(missing)]})

    assert hit.is_error is True
    body = _payload(hit)
    assert body['ok'] is False
    assert body['error_type'] == 'Unavailable'
    assert 'local' in body['message']
    # Never reached the engine seam (which is where the SDK opens paths).
    assert fake_engine.sent_files == []
    # No existence oracle: an existing and a missing path answer identically,
    # and neither the path nor a not-found message is echoed back.
    assert _payload(miss) == body
    assert str(tmp_path) not in hit.content[0].text
    assert 'not found' not in hit.content[0].text.lower()


@pytest.mark.asyncio
async def test_local_engine_lists_and_runs_send_files(fake_engine):
    from ai.modules.mcp.handlers import build_mcp_server

    server = build_mcp_server(lambda: fake_engine, local_engine=True)
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        result = await client.call_tool('send_files', {'address': 'tok-1', 'files': ['/tmp/a.pdf']})

    assert 'send_files' in names
    assert result.is_error is False
    assert _payload(result) == {'ok': True, 'result': {'uploaded': 1}}
    assert fake_engine.sent_files == [{'files': ['/tmp/a.pdf'], 'token': 'tok-1'}]


def test_registry_defaults_to_deployed_surface():
    """Fail closed: a caller that does not say the engine is local gets the
    full surface minus the host-filesystem tools.
    """
    from ai.modules.mcp.tooling import ToolRegistry
    from ai.modules.mcp.tools import register_all

    from .conftest import EXPECTED_TOOL_NAMES, LOCAL_ENGINE_ONLY_TOOL_NAMES

    registry = ToolRegistry()
    register_all(registry)

    deployed = [n for n in EXPECTED_TOOL_NAMES if n not in LOCAL_ENGINE_ONLY_TOOL_NAMES]
    assert registry.names() == deployed
    assert [t.name for t in registry.tools()] == deployed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('host', 'offered'),
    [('127.0.0.1', True), ('localhost', True), ('::1', True), ('0.0.0.0', False), ('10.0.0.5', False), ('', False)],
)
async def test_initmodule_offers_send_files_only_on_loopback_binds(monkeypatch, fake_web_server, host, offered):
    captured = _init(monkeypatch, fake_web_server, host)

    async with Client(captured['server']) as client:
        names = {t.name for t in (await client.list_tools()).tools}

    assert ('send_files' in names) is offered


def test_send_files_description_names_the_engine_filesystem():
    from ai.modules.mcp.tooling import ToolRegistry
    from ai.modules.mcp.tools import execution

    registry = ToolRegistry(local_engine=True)
    execution.register(registry)
    tool = next(t for t in registry.tools() if t.name == 'send_files')

    text = (tool.description + ' ' + tool.input_schema['properties']['files']['description']).lower()
    assert 'store-relative' not in text
    assert 'engine' in text and 'filesystem' in text
    assert 'local' in tool.description.lower()


def test_run_pipeline_description_is_inline_only():
    from ai.modules.mcp.tooling import ToolRegistry
    from ai.modules.mcp.tools import execution

    registry = ToolRegistry()
    execution.register(registry)
    tool = next(t for t in registry.tools() if t.name == 'run_pipeline')

    assert 'filepath' not in tool.description.lower()
    assert 'inline' in tool.description.lower()


# ---------------------------------------------------------------------------
# SDK env: deployed engines send none
# ---------------------------------------------------------------------------


def _shared_and_per_caller(factory):
    from ai.modules.mcp import identity

    shared = factory()
    token = identity.CALLER_AUTH.set('rr_caller')
    try:
        per_caller = factory()
    finally:
        identity.CALLER_AUTH.reset(token)
    return shared, per_caller


async def _execute_arguments(engine_client):
    """Drive the real SDK ``use()`` through the seam; capture its ``execute`` arguments."""
    calls = []

    async def _call(command, **arguments):
        calls.append((command, arguments))
        return {'token': 'tok-1'}

    engine_client._client.call = _call
    engine_client._connected = True  # skip the socket; use() itself is the real SDK
    await engine_client.use(pipeline={'schema': 2, 'source': 'a', 'components': []})
    assert [c for c, _ in calls] == ['execute']
    return calls[0][1]


@pytest.fixture
def _server_env(monkeypatch, tmp_path):
    """ROCKETRIDE_* vars the engine process itself carries, via env and ./.env."""
    monkeypatch.setenv('ROCKETRIDE_FOO', 'server-secret')
    (tmp_path / '.env').write_text('ROCKETRIDE_DOTENV=server-dotenv\n')
    monkeypatch.chdir(tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize('host', ['0.0.0.0', '10.0.0.5', ''])
async def test_deployed_engine_clients_send_no_env(monkeypatch, fake_web_server, _server_env, host):
    captured = _init(monkeypatch, fake_web_server, host)

    for engine_client in _shared_and_per_caller(captured['factory']):
        assert engine_client._client._env == {}
        arguments = await _execute_arguments(engine_client)
        assert 'env' not in arguments


def test_deployed_engine_clients_keep_explicit_uri_and_auth(monkeypatch, fake_web_server, _server_env):
    captured = _init(monkeypatch, fake_web_server, '0.0.0.0', config={'rocketride_uri': 'wss://engine.example'})

    shared, per_caller = _shared_and_per_caller(captured['factory'])

    for engine_client in (shared, per_caller):
        assert engine_client._client._env == {}
        assert engine_client.base_url == 'https://engine.example'
        assert engine_client._client._uri.startswith('wss://engine.example')
    assert shared._client._apikey == 'svc-key'
    assert per_caller._client._apikey == 'rr_caller'


@pytest.mark.asyncio
@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '::1'])
async def test_local_engine_clients_send_no_env(monkeypatch, fake_web_server, _server_env, host):
    captured = _init(monkeypatch, fake_web_server, host)

    for engine_client in _shared_and_per_caller(captured['factory']):
        arguments = await _execute_arguments(engine_client)
        assert 'env' not in arguments


# ---------------------------------------------------------------------------
# Per-request locality: proxied requests to a loopback bind lose send_files
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('scope', 'expected'),
    [
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1:5565')]}, True),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'LOCALHOST:5565')]}, True),
        ({'client': ('::1', 1), 'headers': [(b'host', b'[::1]:5565')]}, True),
        ({'client': ('::ffff:127.0.0.1', 1), 'headers': [(b'host', b'localhost')]}, True),
        (
            {
                'client': ('127.0.0.1', 1),
                'headers': [(b'host', b'localhost:5565'), (b'origin', b'http://localhost:3000')],
            },
            True,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'192.168.86.130:25632')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'mcp.example.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost.evil.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1@evil.com')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost:bad')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost:80\x0b')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': []}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'host', b'localhost')]}, False),
        ({'client': ('192.168.86.10', 1), 'headers': [(b'host', b'127.0.0.1:5565')]}, False),
        ({'client': None, 'headers': [(b'host', b'127.0.0.1:5565')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'127.0.0.1:5565'), (b'x-forwarded-for', b'127.0.0.1')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'forwarded', b'for=127.0.0.1')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-forwarded-host', b'localhost')]},
            False,
        ),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-forwarded-server', b'proxy')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'x-real-ip', b'1.2.3.4')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'cf-connecting-ip', b'1.2.3.4')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'via', b'1.1 proxy')]}, False),
        (
            {'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'https://evil.example')]},
            False,
        ),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'null')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'http://local\thost')]}, False),
        ({'client': ('127.0.0.1', 1), 'headers': [(b'host', b'localhost'), (b'origin', b'http:// localhost')]}, False),
    ],
)
def test_is_local_request(scope, expected):
    from ai.modules.mcp import auth

    assert auth.is_local_request(scope) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('base_url', 'extra_headers', 'allowed'),
    [
        ('http://127.0.0.1:5565', {}, True),
        ('http://192.168.86.130:25632', {}, False),
        ('http://127.0.0.1:5565', {'X-Forwarded-For': '203.0.113.5'}, False),
    ],
)
async def test_proxied_request_to_loopback_bind_hides_and_refuses_send_files(
    monkeypatch, fake_engine, fake_web_server, base_url, extra_headers, allowed
):
    import httpx
    import ai.modules.mcp as mcp_module

    monkeypatch.setattr(mcp_module, 'make_engine_client', lambda cfg, on_event=None: fake_engine)
    fake_web_server.config = {'host': '127.0.0.1', 'port': 5565}
    mcp_module.initModule(fake_web_server, {'mcp_dev_no_auth': True})
    headers = {'Accept': 'application/json, text/event-stream', **extra_headers}

    def _rpc_body(resp):
        for line in resp.text.splitlines():
            if line.startswith('data:'):
                return json.loads(line[5:])
        return resp.json()

    try:
        for h in fake_web_server.app.router.on_startup:
            await h()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_web_server.app), base_url=base_url) as c:
            tl = _rpc_body(
                await c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers=headers)
            )
            names = {t['name'] for t in tl['result']['tools']}
            assert ('send_files' in names) is allowed

            call = _rpc_body(
                await c.post(
                    '/mcp',
                    json={
                        'jsonrpc': '2.0',
                        'id': 2,
                        'method': 'tools/call',
                        'params': {'name': 'send_files', 'arguments': {'address': 'tok-1', 'files': ['/etc/hosts']}},
                    },
                    headers=headers,
                )
            )
            payload = json.loads(call['result']['content'][0]['text'])
            if allowed:
                assert payload['ok'] is True
            else:
                assert payload['ok'] is False
                assert payload['error_type'] == 'Unavailable'
                assert fake_engine.sent_files == []
    finally:
        for h in fake_web_server.app.router.on_shutdown:
            await h()


# ---------------------------------------------------------------------------
# Endpoints-scoped keys lose send_files even on direct loopback requests
# ---------------------------------------------------------------------------


def _rpc_body(resp):
    for line in resp.text.splitlines():
        if line.startswith('data:'):
            return json.loads(line[5:])
    return resp.json()


class _InjectAccountMiddleware:
    """Attach a pre-authenticated account to ``scope['state']`` (as AuthMiddleware does)."""

    def __init__(self, app, account):
        self._app = app
        self._account = account

    async def __call__(self, scope, receive, send):
        if scope.get('type') == 'http' and self._account is not None:
            scope.setdefault('state', {})['account'] = self._account
        await self._app(scope, receive, send)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('endpoints', 'extra_headers', 'allowed', 'expected_error_type'),
    [
        (None, {}, True, None),
        (['rocketride.p.webhook_1'], {}, False, 'CommandException'),
        ([], {}, False, 'CommandException'),
        (['rocketride.p.webhook_1'], {'X-Forwarded-For': '203.0.113.5'}, False, 'Unavailable'),
    ],
)
async def test_endpoints_scoped_key_hides_and_refuses_send_files(
    monkeypatch, fake_engine, fake_web_server, tmp_path, endpoints, extra_headers, allowed, expected_error_type
):
    from types import SimpleNamespace

    import httpx
    import ai.modules.mcp as mcp_module

    monkeypatch.setattr(mcp_module, 'make_engine_client', lambda cfg, on_event=None: fake_engine)
    fake_web_server.config = {'host': '127.0.0.1', 'port': 5565}
    mcp_module.initModule(fake_web_server, {})
    app = _InjectAccountMiddleware(fake_web_server.app, SimpleNamespace(endpoints=endpoints))
    headers = {
        'Accept': 'application/json, text/event-stream',
        'Authorization': 'Bearer rr_test_key',
        **extra_headers,
    }
    existing = tmp_path / 'secret.txt'
    existing.write_text('secret')
    missing = tmp_path / 'missing.txt'

    try:
        for h in fake_web_server.app.router.on_startup:
            await h()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://127.0.0.1:5565') as c:
            tl = _rpc_body(
                await c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers=headers)
            )
            names = {t['name'] for t in tl['result']['tools']}
            assert ('send_files' in names) is allowed

            hit_call = _rpc_body(
                await c.post(
                    '/mcp',
                    json={
                        'jsonrpc': '2.0',
                        'id': 2,
                        'method': 'tools/call',
                        'params': {'name': 'send_files', 'arguments': {'address': 'tok-1', 'files': [str(existing)]}},
                    },
                    headers=headers,
                )
            )
            hit = json.loads(hit_call['result']['content'][0]['text'])
            if allowed:
                assert hit['ok'] is True
                assert fake_engine.sent_files == [{'files': [str(existing)], 'token': 'tok-1'}]
            else:
                miss_call = _rpc_body(
                    await c.post(
                        '/mcp',
                        json={
                            'jsonrpc': '2.0',
                            'id': 3,
                            'method': 'tools/call',
                            'params': {
                                'name': 'send_files',
                                'arguments': {'address': 'tok-1', 'files': [str(missing)]},
                            },
                        },
                        headers=headers,
                    )
                )
                assert hit_call['result']['isError'] is True
                assert hit['ok'] is False
                assert hit['error_type'] == expected_error_type
                if expected_error_type == 'CommandException':
                    assert hit['message'] == 'Command not permitted for an API key with an endpoints scope'
                assert json.loads(miss_call['result']['content'][0]['text']) == hit
                assert fake_engine.sent_files == []
    finally:
        for h in fake_web_server.app.router.on_shutdown:
            await h()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('cred_result', 'with_authenticator', 'allowed', 'expected_error_type'),
    [
        ({'endpoints': None}, True, True, None),
        ({'endpoints': ['rocketride.p.webhook_1']}, True, False, 'CommandException'),
        ((401, 'Invalid key'), True, False, 'Unavailable'),
        (None, False, False, 'Unavailable'),
    ],
)
async def test_dev_no_auth_resolves_bearer_key_before_offering_send_files(
    monkeypatch, fake_engine, fake_web_server, cred_result, with_authenticator, allowed, expected_error_type
):
    from types import SimpleNamespace

    import httpx
    import ai.modules.mcp as mcp_module

    monkeypatch.setattr(mcp_module, 'make_engine_client', lambda cfg, on_event=None: fake_engine)
    fake_web_server.config = {'host': '127.0.0.1', 'port': 5565}
    if with_authenticator:

        async def _auth(credential):
            return cred_result if isinstance(cred_result, tuple) else SimpleNamespace(**cred_result)

        fake_web_server.authenticate_credential = _auth

    mcp_module.initModule(fake_web_server, {'mcp_dev_no_auth': True})
    headers = {'Accept': 'application/json, text/event-stream', 'Authorization': 'Bearer rr_caller'}

    try:
        for h in fake_web_server.app.router.on_startup:
            await h()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fake_web_server.app), base_url='http://127.0.0.1:5565'
        ) as c:
            tl = _rpc_body(
                await c.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers=headers)
            )
            assert ('send_files' in {t['name'] for t in tl['result']['tools']}) is allowed

            call = _rpc_body(
                await c.post(
                    '/mcp',
                    json={
                        'jsonrpc': '2.0',
                        'id': 2,
                        'method': 'tools/call',
                        'params': {'name': 'send_files', 'arguments': {'address': 'tok-1', 'files': ['/etc/hosts']}},
                    },
                    headers=headers,
                )
            )
            payload = json.loads(call['result']['content'][0]['text'])
            assert payload['ok'] is allowed
            if not allowed:
                assert payload['error_type'] == expected_error_type
                assert fake_engine.sent_files == []
    finally:
        for h in fake_web_server.app.router.on_shutdown:
            await h()
