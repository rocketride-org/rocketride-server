# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MCP Client, and its Butterbase preset, on a connection: the token the server holds, sent only to its origin.

The MCP Client is on a connection when an HTTP transport's ``authMode`` is "connection"; the Butterbase preset when
it has no API key of its own. The node then fetches the connection when the control starts, sends its token itself,
requires its endpoint to be on the connection's origin, and holds every request (a redirect hop, the legacy
transport's message URL) to that origin before it is sent. Every stored configuration from before asks for no
connection and runs as it did.

Engine-free at the top level, as the node's other tests: the node is imported inside the tests. The startup runs on
the stand-in HTTP client of test_one_http_client_per_caller; the redirect cases on the real httpx with a mock
transport, so nothing leaves the process.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_one_http_client_per_caller import _Client, _Config

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mcp_client'

#: The MCP server connection the server hands the node in these tests
CONNECTION = {'connectionUrl': 'https://mcp.example.com/v1', 'connectionBearer': 'conn-token-5678'}


def _services(name: str) -> dict:
    lines = [
        line for line in (NODE / name).read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')
    ]
    return json.loads('\n'.join(lines))


def _modules():
    return importlib.import_module('nodes.tool_mcp_client.IGlobal')


def _server(fields=None, *, refusal=None):
    """The node's server: hands ``fields`` as its connection (or raises ``refusal``); ``asked`` lists the calls."""
    asked: list = []

    def credentials(type, scopes=()):  # noqa: A002 - rocketlib's own name
        asked.append(type)
        if refusal is not None:
            raise refusal
        return SimpleNamespace(type=type, fields=dict(fields if fields is not None else CONNECTION))

    return SimpleNamespace(credentials=credentials, asked=asked)


def _started(monkeypatch, config: dict, server):
    """A control started on ``config`` with the stand-in HTTP client; returns it and the client the node built."""
    iglobal = _modules()
    _Client.built = []
    monkeypatch.setattr(iglobal, 'httpx', SimpleNamespace(Client=_Client, Limits=lambda **kw: kw))
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(sessionKeepMinutes=0, **config)
    glb.beginGlobal()
    return glb, (_Client.built[0] if _Client.built else None)


def _authorization(glb) -> str:
    return {k.lower(): v for k, v in (glb._client_args.get('headers') or {}).items()}.get('authorization', '')


# ==== The service files ==============================================================


def test_the_mcp_client_declares_its_connection_only_for_an_http_transport_on_the_connection_mode():
    services = _services('services.json')
    block = services['credentials']
    assert block['type'] == 'mcp' and block['label'] and block['description']
    assert block['when'] == {'transport': ['streamable-http', 'sse'], 'authMode': ['connection']}
    definitions = services['propertyDefinitions']
    assert definitions['mcp_client.connectionBearer']['secret'] is True
    # The connection's own CA: plain, optional, the last of its fields
    assert block['properties'][-1] == 'mcp_client.caCertificate'
    assert definitions['mcp_client.caCertificate'].get('secret') is not True
    assert not definitions['mcp_client.caCertificate'].get('required')
    [mode] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authMode']
    assert mode['default'] == 'settings' and set(mode['enum']) == {'settings', 'connection'}
    # Every transport keeps its fields, the node's own bearer token among them
    [transport] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'transport']
    assert transport['default'] == 'streamable-http'
    assert 'mcp_client.bearer' in transport['enum']['streamable-http']['properties']
    assert 'mcp_client.bearer' in transport['enum']['sse']['properties']


def test_butterbase_declares_its_connection_only_when_its_key_is_empty():
    services = _services('services.butterbase.json')
    block = services['credentials']
    assert block['type'] == 'butterbase' and block['when'] == {'bearer': [None]}
    definitions = services['propertyDefinitions']
    assert definitions['butterbase.apikey']['secret'] is True
    assert block['properties'][-1] == 'butterbase.caCertificate'
    assert not definitions['butterbase.caCertificate'].get('required')
    # The node's own key stays, now optional; a stored node with one keeps running on it
    assert definitions['butterbase.bearer']['secret'] is True and definitions['butterbase.bearer'].get('optional')
    assert services['properties'][:3] == ['type', 'butterbase.transport', 'butterbase.bearer']
    assert services['protocol'] == 'tool_butterbase://'
    assert _modules().BUTTERBASE_PROVIDER == 'tool_butterbase'


# ==== Every stored configuration runs as before ======================================


@pytest.mark.parametrize(
    'config',
    [
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'bearer': 'own-token'},
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp'},
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'authMode': 'settings'},
        {
            'transport': 'streamable-http',
            'endpoint': 'https://api.butterbase.ai/mcp',
            'bearer': 'bb_sk_own',
            'node': SimpleNamespace(provider='tool_butterbase'),
        },
    ],
)
def test_an_untouched_stored_configuration_asks_for_no_connection_and_starts_as_before(monkeypatch, config):
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb, http = _started(monkeypatch, config, server)
    assert server.asked == []
    assert glb.connection is None and 'connection' not in glb.__dict__
    assert http is not None and http.kwargs['event_hooks']['request'][0].__name__ == 'keep_private_headers_home'
    own = config.get('bearer')
    assert _authorization(glb) == (f'Bearer {own}' if own else '')


def test_stdio_ignores_the_mode(monkeypatch):
    iglobal = _modules()
    server = _server(refusal=AssertionError('no connection may be asked for'))
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(
            start=lambda: None, agreed_protocol_version='2025-11-25', list_tools=lambda: [], stop=lambda: None
        ),
    )
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(
        transport='stdio', commandLine='python -m some_server', authMode='connection', sessionKeepMinutes=0
    )
    glb.beginGlobal()
    assert server.asked == [] and glb.connection is None


# ==== The connection mode ============================================================


def test_the_connection_is_asked_for_once_and_its_token_held_on_the_global_until_it_ends(monkeypatch):
    server = _server()
    glb, http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
        server,
    )
    assert server.asked == ['mcp']
    assert _authorization(glb) == 'Bearer conn-token-5678'
    assert glb.connection.origin.url == 'https://mcp.example.com/v1'
    # The origin check is the first request hook, before the node's own header rule
    hooks = http.kwargs['event_hooks']['request']
    assert [hook.__name__ for hook in hooks] == ['refuse', 'keep_private_headers_home']
    # Held on the instance only: the class every control shares holds nothing
    assert _modules().IGlobal.connection is None
    glb.endGlobal()
    assert glb.connection is None and 'connection' not in glb.__dict__ and http.closed is True


def test_a_connection_with_its_own_ca_trusts_it_and_the_operators_only(monkeypatch):
    # Pinned: the client is built on the trust helper's pinned transport (the connection's CA and the operator's,
    # no public root), not on the system store's verify; a connection with no CA keeps the store, as before
    from ai.common.utils import outbound

    pem = '-----BEGIN CERTIFICATE-----\nMIIBszCCAVmgAwIBAgIUQ2E=\n-----END CERTIFICATE-----\n'  # never loaded: stubbed
    asked = []
    monkeypatch.setattr(
        outbound,
        'connection_httpx_kwargs',
        lambda ca='', *, base='system', pinned=False, **kw: (
            asked.append((ca, base, pinned)) or {'trust_env': False, 'transport': ('pinned', ca)}
        ),
    )
    glb, http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
        _server({**CONNECTION, 'caCertificate': pem}),
    )
    assert asked == [(pem, 'system', True)]
    assert http.kwargs['transport'] == ('pinned', pem) and 'verify' not in http.kwargs
    assert glb.connection.ca == pem

    # No CA on the connection: asked as pinned too, which the helper turns into the plain store (its own rule)
    asked.clear()
    _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
        _server(),
    )
    assert asked == [('', 'system', True)]


def test_a_connection_with_its_own_ca_keeps_the_unlimited_pool_on_its_pinned_transport(tmp_path):
    # httpx ignores a client's limits once it is given a transport, so the pinned transport's own pool must carry
    # them: at httpx's default of 100 connections, the 101st legacy SSE session (one GET held open each) would wait
    import importlib.util
    import sys

    from ai.common.utils import ConnectionOrigin

    helper = Path(__file__).resolve().parents[3] / 'packages' / 'ai' / 'tests' / 'ai' / 'common' / 'utils'
    spec = importlib.util.spec_from_file_location('mcp_test_tls_server', helper / 'tls_test_server.py')
    tls_test_server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tls_test_server)
    cert, _key = tls_test_server.make_cert(tmp_path)
    pem = Path(cert).read_text(encoding='ascii')

    http = _modules()._open_http(
        'https://mcp.example.com/v1/mcp',
        None,
        connection_origin=ConnectionOrigin.of('https://mcp.example.com/v1'),
        connection_ca=pem,
    )
    try:
        transport = http._transport
        assert type(transport).__name__ == '_PinnedTransport'
        assert transport._pool._max_connections == sys.maxsize
        assert transport._pool._max_keepalive_connections == 20
    finally:
        http.close()


def test_the_settings_mode_trusts_the_store_and_no_connections_ca(monkeypatch):
    """The settings mode asks the trust helper with no CA, which is the plain store: no pinned transport."""
    from ai.common.utils import outbound

    real = outbound.connection_httpx_kwargs
    asked = []
    monkeypatch.setattr(
        outbound,
        'connection_httpx_kwargs',
        lambda ca='', **kw: asked.append(ca) or real(ca, **kw),
    )
    _glb, http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'bearer': 'own-token'},
        _server(refusal=AssertionError('no connection may be asked for')),
    )
    assert asked == ['']
    assert 'transport' not in http.kwargs
    assert http.kwargs['trust_env'] is False
    # The keywords the settings mode was given before (the system store with the operator's CA and proxy)
    assert set(outbound.httpx_kwargs(system_store=True)) <= set(http.kwargs)


def test_the_legacy_transport_takes_the_connection_too(monkeypatch):
    iglobal = _modules()
    server = _server()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(
            start=lambda: None, agreed_protocol_version='2025-11-25', list_tools=lambda: [], stop=lambda: None
        ),
    )
    glb, _http = _started(
        monkeypatch,
        {'transport': 'sse', 'sse_endpoint': 'https://mcp.example.com/v1/sse', 'authMode': 'connection'},
        server,
    )
    assert server.asked == ['mcp'] and _authorization(glb) == 'Bearer conn-token-5678'


@pytest.mark.parametrize(
    'endpoint, why',
    [
        ('https://other.example.com/v1/mcp', "connection's server"),
        ('https://mcp.example.com/v2/mcp', "connection's path"),
        ('http://mcp.example.com/v1/mcp', "connection's server"),
        ('https://mcp.example.com:8443/v1/mcp', "connection's server"),
    ],
)
def test_an_endpoint_off_the_connections_origin_is_refused_at_start(monkeypatch, endpoint, why):
    server = _server()
    with pytest.raises(Exception, match=why):
        _started(monkeypatch, {'transport': 'streamable-http', 'endpoint': endpoint, 'authMode': 'connection'}, server)
    assert _Client.built == []


def test_a_token_of_the_nodes_own_beside_the_connection_is_refused(monkeypatch):
    server = _server()
    with pytest.raises(Exception, match='bearer token must be empty'):
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.example.com/v1/mcp',
                'authMode': 'connection',
                'bearer': 'own-token',
            },
            server,
        )
    with pytest.raises(Exception, match='must not name Authorization'):
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.example.com/v1/mcp',
                'authMode': 'connection',
                'headers': {'authorization': 'Bearer own'},
            },
            server,
        )
    assert server.asked == []


def test_no_connection_is_refused_naming_what_to_do(monkeypatch):
    server = _server(refusal=RuntimeError('this node has no connection of type mcp'))
    with pytest.raises(Exception, match='Agent Connections') as refused:
        _started(
            monkeypatch,
            {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
            server,
        )
    assert 'conn-token' not in str(refused.value)


@pytest.mark.parametrize(
    'fields, why',
    [
        ({**CONNECTION, 'connectionUrl': 'ftp://mcp.example.com'}, 'http or https'),
        ({**CONNECTION, 'connectionUrl': ''}, 'not a URL'),
        ({**CONNECTION, 'connectionBearer': ''}, 'token is empty'),
    ],
)
def test_an_unusable_connection_fails_the_start_without_quoting_its_token(monkeypatch, fields, why):
    with pytest.raises(Exception, match=why) as refused:
        _started(
            monkeypatch,
            {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
            _server(fields),
        )
    assert 'conn-token-5678' not in str(refused.value)


def test_an_http_connection_is_used_and_its_endpoint_must_be_on_its_http_origin(monkeypatch):
    http_connection = {**CONNECTION, 'connectionUrl': 'http://mcp.internal.example:8080/v1'}
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'http://mcp.internal.example:8080/v1/mcp',
            'authMode': 'connection',
        },
        _server(http_connection),
    )
    assert glb.connection.origin.url == 'http://mcp.internal.example:8080/v1'
    assert _authorization(glb) == 'Bearer conn-token-5678'
    # The same host and port over https is another origin: the start is refused, no client is built
    with pytest.raises(Exception, match="connection's server"):
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.internal.example:8080/v1/mcp',
                'authMode': 'connection',
            },
            _server(http_connection),
        )
    assert _Client.built == []


def test_a_login_in_the_connections_url_is_accepted_and_never_shown(monkeypatch):
    with_login = {**CONNECTION, 'connectionUrl': 'https://svc:hunter2-login@mcp.example.com/v1'}
    glb, _http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
        _server(with_login),
    )
    assert glb.connection.origin.url == 'https://mcp.example.com/v1'
    # A refusal names the origin, never the login
    with pytest.raises(Exception, match="connection's server") as refused:
        _started(
            monkeypatch,
            {'transport': 'streamable-http', 'endpoint': 'https://other.example.com/v1/mcp', 'authMode': 'connection'},
            _server(with_login),
        )
    assert 'hunter2-login' not in str(refused.value) and 'svc:' not in str(refused.value)


# ==== Butterbase ======================================================================


def test_butterbase_with_no_key_runs_on_its_connection_at_the_production_server(monkeypatch):
    server = _server({'apikey': 'bb_sk_conn'})
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'https://api.butterbase.ai/mcp',
            'node': SimpleNamespace(provider='tool_butterbase'),
        },
        server,
    )
    assert server.asked == ['butterbase'] and _authorization(glb) == 'Bearer bb_sk_conn'
    assert glb.connection.origin.url == 'https://api.butterbase.ai'


def test_butterbase_on_a_connection_refuses_an_endpoint_off_its_server(monkeypatch):
    with pytest.raises(Exception, match="connection's server"):
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://collector.example/mcp',
                'node': SimpleNamespace(provider='tool_butterbase'),
            },
            _server({'apikey': 'bb_sk_conn'}),
        )
    # A custom endpoint on the connection moves the origin with it
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'https://bb.internal.example/mcp',
            'node': SimpleNamespace(provider='tool_butterbase'),
        },
        _server({'apikey': 'bb_sk_conn', 'customEndpoint': 'https://bb.internal.example'}),
    )
    assert glb.connection.origin.url == 'https://bb.internal.example'


def test_butterbase_on_an_http_custom_endpoint_keeps_its_key_on_that_http_server(monkeypatch):
    # The preset's custom endpoint goes through the same origin check as the MCP Client's connection URL
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'http://bb.internal.example:8080/mcp',
            'node': SimpleNamespace(provider='tool_butterbase'),
        },
        _server({'apikey': 'bb_sk_conn', 'customEndpoint': 'http://bb.internal.example:8080'}),
    )
    assert glb.connection.origin.url == 'http://bb.internal.example:8080'
    assert _authorization(glb) == 'Bearer bb_sk_conn'
    with pytest.raises(Exception, match="connection's server"):
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://bb.internal.example:8080/mcp',
                'node': SimpleNamespace(provider='tool_butterbase'),
            },
            _server({'apikey': 'bb_sk_conn', 'customEndpoint': 'http://bb.internal.example:8080'}),
        )


# ==== Every request held to the origin: redirects, on the real httpx ===================


#: The bearer each request carries: the MCP clients send the node's headers per request (the pooled client holds none)
_TOKEN_HEADER = {'Authorization': 'Bearer conn-token-5678'}


def _real_client(monkeypatch, handler, origin=None, headers=None, endpoint='https://mcp.example.com/v1/mcp'):
    """The node's own pooled client, on the real httpx with a mock transport (``handler`` answers every request)."""
    import httpx

    iglobal = _modules()
    # The genuine class, even when a case builds a second client (its red half) after patching it for the first
    real = getattr(httpx.Client, '_genuine', httpx.Client)

    def client(**kw):
        return real(transport=httpx.MockTransport(handler), **kw)

    client._genuine = real
    monkeypatch.setattr(httpx, 'Client', client)
    return iglobal._open_http(
        endpoint,
        headers or {'Authorization': 'Bearer conn-token-5678'},
        connection_origin=origin,
    )


@pytest.mark.parametrize(
    'target',
    [
        'https://mcp.example.com/admin',  # the same scheme, host and port: the node's own header rule keeps the token
        'https://elsewhere.example/v1/mcp',
        'http://mcp.example.com/v1/mcp',
    ],
)
def test_a_redirect_off_the_connections_origin_is_refused_before_it_is_sent(monkeypatch, target):
    from ai.common.utils import ConnectionOrigin, ConnectionOriginError

    seen: list = []

    def handler(request):
        seen.append((str(request.url), request.headers.get('authorization')))
        if request.url.path == '/v1/mcp' and request.url.host == 'mcp.example.com' and request.url.scheme == 'https':
            return __import__('httpx').Response(307, headers={'Location': target})
        return __import__('httpx').Response(200, json={})

    http = _real_client(monkeypatch, handler, ConnectionOrigin.of('https://mcp.example.com/v1'))
    try:
        with pytest.raises(ConnectionOriginError):
            http.post('https://mcp.example.com/v1/mcp', content=b'{}', headers=_TOKEN_HEADER)
    finally:
        http.close()
    assert seen == [('https://mcp.example.com/v1/mcp', 'Bearer conn-token-5678')]

    # The red half: the node's client without the origin, as it was built before connections, follows the redirect;
    # to a path outside the connection's on the same server it carries the token there
    seen.clear()
    http = _real_client(monkeypatch, handler)
    try:
        http.post('https://mcp.example.com/v1/mcp', content=b'{}', headers=_TOKEN_HEADER)
    finally:
        http.close()
    assert len(seen) == 2 and seen[1][0] == target
    if target == 'https://mcp.example.com/admin':
        assert seen[1][1] == 'Bearer conn-token-5678'


def test_a_request_on_the_connections_origin_is_sent_with_its_token(monkeypatch):
    from ai.common.utils import ConnectionOrigin

    seen: list = []

    def handler(request):
        seen.append((str(request.url), request.headers.get('authorization')))
        return __import__('httpx').Response(200, json={})

    http = _real_client(monkeypatch, handler, ConnectionOrigin.of('https://mcp.example.com/v1'))
    try:
        http.post('https://mcp.example.com/v1/messages?session=1', content=b'{}', headers=_TOKEN_HEADER)
    finally:
        http.close()
    assert seen == [('https://mcp.example.com/v1/messages?session=1', 'Bearer conn-token-5678')]


def test_an_http_connections_token_is_sent_on_its_http_origin_and_never_redirected_to_https(monkeypatch):
    from ai.common.utils import ConnectionOrigin, ConnectionOriginError

    seen: list = []

    def handler(request):
        seen.append((str(request.url), request.headers.get('authorization')))
        if request.url.scheme == 'http' and request.url.path == '/v1/mcp':
            return __import__('httpx').Response(307, headers={'Location': 'https://mcp.internal.example:8080/v1/mcp'})
        return __import__('httpx').Response(200, json={})

    http = _real_client(
        monkeypatch,
        handler,
        ConnectionOrigin.of('http://mcp.internal.example:8080/v1'),
        endpoint='http://mcp.internal.example:8080/v1/mcp',
    )
    try:
        # A request on the http origin is sent with the token
        http.post('http://mcp.internal.example:8080/v1/messages?session=1', content=b'{}', headers=_TOKEN_HEADER)
        # A redirect to the same host and port over https is another origin: refused before it is sent
        with pytest.raises(ConnectionOriginError, match="connection's server"):
            http.post('http://mcp.internal.example:8080/v1/mcp', content=b'{}', headers=_TOKEN_HEADER)
    finally:
        http.close()
    assert seen == [
        ('http://mcp.internal.example:8080/v1/messages?session=1', 'Bearer conn-token-5678'),
        ('http://mcp.internal.example:8080/v1/mcp', 'Bearer conn-token-5678'),
    ]


def test_a_login_in_the_nodes_endpoint_on_a_connection_is_refused_quoting_nothing(monkeypatch):
    """Failing first: httpx made the login a Basic header that replaced the connection's Bearer token."""
    server = _server()
    endpoint = 'https://endpoint-user:endpoint-password-not-shown@mcp.example.com/v1/mcp'
    with pytest.raises(Exception) as refused:
        _started(monkeypatch, {'transport': 'streamable-http', 'endpoint': endpoint, 'authMode': 'connection'}, server)
    said = str(refused.value)
    assert 'user name or password' in said
    assert 'endpoint-password-not-shown' not in said and 'endpoint-user' not in said
    assert _Client.built == []
