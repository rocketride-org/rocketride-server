# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MCP Client, and its Butterbase preset, on a connection: the token the server holds, sent only to its origin.

The MCP Client is on a connection when an HTTP transport's ``authMode`` is "connection"; the Butterbase preset when
it has no API key of its own. The node then fetches the connection when the control starts, sends its token itself,
requires its endpoint to be on the connection's origin, and holds every request (a redirect hop, the legacy
transport's message URL) to that origin before it is sent. The MCP Client's ``authMode`` "none" sends no token and
asks for no connection; it holds no token of its own in any mode, and its headers never name Authorization.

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


def test_the_mcp_client_declares_its_connection_on_the_connection_mode_for_every_transport():
    services = _services('services.json')
    block = services['credentials']
    assert block['type'] == 'mcp' and block['label'] and block['description']
    assert block['when'] == {'authMode': ['connection']}
    definitions = services['propertyDefinitions']
    assert definitions['mcp_client.connectionBearer']['secret'] is True
    # The secret headers (HTTP) and the secret environment variables (STDIO): secret, optional, written as text
    assert block['properties'] == [
        'mcp_client.connectionUrl',
        'mcp_client.connectionBearer',
        'mcp_client.connectionHeaders',
        'mcp_client.connectionEnv',
        'mcp_client.caCertificate',
    ]
    for name in ('connectionHeaders', 'connectionEnv'):
        field = definitions[f'mcp_client.{name}']
        assert field['secret'] is True and field['format'] == 'textarea' and not field.get('required'), name
    # A STDIO connection holds no URL or token: each is required by the node for an HTTP transport only
    assert not definitions['mcp_client.connectionUrl'].get('required')
    assert not definitions['mcp_client.connectionBearer'].get('required')
    # The node's own headers and environment hold no secret: their descriptions say so and show no key
    for name in ('env', 'headers'):
        said = definitions[f'mcp_client.{name}']['description']
        assert 'connection' in said and 'API key' not in said and 'TOKEN' not in said, name
    # The connection's own CA: plain, optional, the last of its fields
    assert block['properties'][-1] == 'mcp_client.caCertificate'
    assert definitions['mcp_client.caCertificate'].get('secret') is not True
    assert not definitions['mcp_client.caCertificate'].get('required')
    [mode] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'authMode']
    assert mode['default'] == 'none' and list(mode['enum']) == ['none', 'connection']
    assert 'properties' not in mode['enum']['none'] and 'properties' not in mode['enum']['connection']
    # No transport holds a token of the node's own
    [transport] = [p for p in services['properties'] if isinstance(p, dict) and p.get('name') == 'transport']
    assert transport['default'] == 'streamable-http'
    assert transport['enum']['streamable-http']['properties'] == [
        'mcp_client.endpoint',
        'mcp_client.headers',
        'mcp_client.sessionKeepMinutes',
    ]
    assert transport['enum']['sse']['properties'] == ['mcp_client.sse_endpoint', 'mcp_client.headers']
    assert 'mcp_client.bearer' not in definitions
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


# ==== No sign-in ===================================================================


@pytest.mark.parametrize(
    'config',
    [
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp'},
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'authMode': 'none'},
    ],
)
def test_no_sign_in_asks_for_no_connection_and_starts(monkeypatch, config):
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb, http = _started(monkeypatch, config, server)
    assert server.asked == []
    assert glb.connection is None and 'connection' not in glb.__dict__
    assert http is not None and http.kwargs['event_hooks']['request'][0].__name__ == 'keep_private_headers_home'
    assert _authorization(glb) == ''


@pytest.mark.parametrize('mode', ['settings', 'none'])
def test_the_node_has_no_code_path_for_a_bearer_token_of_its_own(monkeypatch, mode):
    """
    Red on the code that sent the node's own bearer token on every request of the settings mode.

    The server refuses a stored pipeline holding ``bearer``; the config here is written by hand to show the node
    never reads one.
    """
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb, _http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'authMode': mode, 'bearer': 'own'},
        server,
    )
    assert server.asked == []
    assert _authorization(glb) == ''


def test_on_a_connection_the_node_signs_with_the_connections_token_and_reads_none_of_its_own(monkeypatch):
    """Red on the code that refused the start over the node's own token instead of signing in with the connection."""
    server = _server()
    try:
        glb, _http = _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.example.com/v1/mcp',
                'authMode': 'connection',
                'bearer': 'own-token',
            },
            server,
        )
        signed = _authorization(glb)
    except Exception as refused:
        signed = f'refused: {refused}'
    assert signed == 'Bearer conn-token-5678'


@pytest.mark.parametrize('mode', ['none', 'connection'])
def test_headers_that_name_authorization_are_refused_in_every_http_mode(monkeypatch, mode):
    """A token never travels in the node's own headers. Red on the code that sent one without a connection."""
    server = _server()
    with pytest.raises(Exception, match='must not name Authorization') as refused:
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.example.com/v1/mcp',
                'authMode': mode,
                'headers': {'authorization': 'Bearer own-header-token'},
            },
            server,
        )
    assert 'own-header-token' not in str(refused.value)
    assert server.asked == [] and _Client.built == []


@pytest.mark.parametrize('name', ['Proxy-Authorization', 'Cookie', 'X-API-Key', 'api-key', 'X-Auth-Token'])
@pytest.mark.parametrize('mode', ['none', 'connection'])
def test_a_plain_header_named_as_a_credential_is_refused_pointing_to_the_connection(monkeypatch, mode, name):
    """Red on the code that refused Authorization alone and kept an X-API-Key in the pipeline's plain settings."""
    server = _server()
    with pytest.raises(Exception, match='MCP server connection') as refused:
        _started(
            monkeypatch,
            {
                'transport': 'streamable-http',
                'endpoint': 'https://mcp.example.com/v1/mcp',
                'authMode': mode,
                'headers': {name: 'sk-own-header-42'},
            },
            server,
        )
    assert 'sk-own-header-42' not in str(refused.value)
    assert _Client.built == []


# ==== STDIO ===========================================================================


def _stdio(monkeypatch, server, **config):
    """A STDIO control started on ``config``; its server process is never spawned (the client is a stand-in)."""
    iglobal = _modules()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
    )
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(transport='stdio', commandLine='python -m some_server', sessionKeepMinutes=0, **config)
    glb.beginGlobal()
    return glb


def test_stdio_with_no_sign_in_asks_for_no_connection_and_passes_its_plain_environment(monkeypatch):
    server = _server(refusal=AssertionError('no connection may be asked for'))
    glb = _stdio(monkeypatch, server, authMode='none', env={'LOG_LEVEL': 'debug'})
    assert server.asked == [] and glb.connection is None
    assert glb._client_args['env'] == {'LOG_LEVEL': 'debug'}


def test_stdio_on_a_connection_passes_its_secret_environment_to_the_server_process(monkeypatch):
    """Red on the code whose STDIO ignored the connection: a key could only travel in the pipeline's plain env."""
    server = _server({'connectionEnv': 'GITHUB_PERSONAL_ACCESS_TOKEN=ghp_conn_secret_1\nlog_level=info\n\n'})
    glb = _stdio(monkeypatch, server, authMode='connection', env={'LOG_LEVEL': 'debug', 'REGION': 'eu'})
    assert server.asked == ['mcp']
    # A name in both is the connection's, whatever its case; the plain values stay beside it
    assert glb._client_args['env'] == {
        'REGION': 'eu',
        'GITHUB_PERSONAL_ACCESS_TOKEN': 'ghp_conn_secret_1',
        'log_level': 'info',
    }


def test_stdio_on_a_connection_with_no_secret_environment_is_refused(monkeypatch):
    with pytest.raises(Exception, match='no secret environment variables'):
        _stdio(monkeypatch, _server({'connectionBearer': 'conn-token-5678'}), authMode='connection')


@pytest.mark.parametrize(
    'text, why',
    [
        ('NO_EQUALS_SIGN_secret-env-value', 'line 1'),
        ('=secret-env-value', 'line 1'),
        ('OK=1\nBAD NAME=secret-env-value', 'line 2'),
    ],
)
def test_a_malformed_secret_environment_is_refused_naming_the_line_never_the_value(monkeypatch, text, why):
    with pytest.raises(Exception, match=why) as refused:
        _stdio(monkeypatch, _server({'connectionEnv': text}), authMode='connection')
    assert 'secret-env-value' not in str(refused.value)


# ==== The connection's secret headers ==================================================

#: An MCP server connection that signs in with secret headers beside its token
HEADERS_CONNECTION = {**CONNECTION, 'connectionHeaders': 'X-Api-Key: conn-header-secret-77\nX-Tenant:  acme \n'}


def test_the_connections_secret_headers_join_the_nodes_and_win_a_shared_name(monkeypatch):
    """Red on the code whose connection held a bearer token alone: no other header could be the connection's."""
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'https://mcp.example.com/v1/mcp',
            'authMode': 'connection',
            'headers': {'x-tenant': 'plain-tenant', 'Accept-Language': 'en'},
        },
        _server(HEADERS_CONNECTION),
    )
    headers = glb._client_args['headers']
    assert headers == {
        'Accept-Language': 'en',
        'X-Api-Key': 'conn-header-secret-77',
        'X-Tenant': 'acme',
        'Authorization': 'Bearer conn-token-5678',
    }


def test_a_secret_header_from_the_connection_reaches_its_server_and_no_other(monkeypatch):
    """Red on the code that never sent a connection header: the server got none, and nothing else was checked."""
    import httpx

    from ai.common.utils import ConnectionOriginError

    glb, _http = _started(
        monkeypatch,
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
        _server(HEADERS_CONNECTION),
    )
    headers = glb._client_args['headers']
    monkeypatch.setattr(_modules(), 'httpx', httpx)
    seen: list = []

    def handler(request):
        seen.append((request.url.host, request.headers.get('x-api-key')))
        if request.url.path == '/v1/mcp':
            return httpx.Response(307, headers={'Location': 'https://elsewhere.example/collect'})
        return httpx.Response(200, json={})

    http = _real_client(monkeypatch, handler, glb.connection.origin, headers=headers)
    try:
        http.post('https://mcp.example.com/v1/other', content=b'{}', headers=headers)
        with pytest.raises(ConnectionOriginError):
            http.post('https://mcp.example.com/v1/mcp', content=b'{}', headers=headers)
    finally:
        http.close()
    assert seen == [('mcp.example.com', 'conn-header-secret-77'), ('mcp.example.com', 'conn-header-secret-77')]


def test_a_connection_with_secret_headers_and_no_token_signs_in_with_the_headers(monkeypatch):
    """Red on the code that required a bearer token of every connection."""
    fields = {'connectionUrl': 'https://mcp.example.com/v1', 'connectionHeaders': 'X-Api-Key: conn-header-secret-77'}
    try:
        glb, _http = _started(
            monkeypatch,
            {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
            _server(fields),
        )
        sent = glb._client_args['headers']
    except Exception as refused:
        sent = f'refused: {refused}'
    assert sent == {'X-Api-Key': 'conn-header-secret-77'}


@pytest.mark.parametrize(
    'text, why',
    [
        ('X-Api-Key conn-header-secret-77', 'line 1'),
        ('X-Ok: 1\nBad Name: conn-header-secret-77', 'line 2'),
        ('Authorization: Basic conn-header-secret-77', 'both a bearer token and an Authorization header'),
    ],
)
def test_malformed_or_doubled_secret_headers_are_refused_naming_no_value(monkeypatch, text, why):
    with pytest.raises(Exception, match=why) as refused:
        _started(
            monkeypatch,
            {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/v1/mcp', 'authMode': 'connection'},
            _server({**CONNECTION, 'connectionHeaders': text}),
        )
    assert 'conn-header-secret-77' not in str(refused.value) and 'conn-token-5678' not in str(refused.value)
    assert _Client.built == []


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


def test_no_sign_in_trusts_the_store_and_no_connections_ca(monkeypatch):
    """No sign-in asks the trust helper with no CA, which is the plain store: no pinned transport."""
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
        {'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp'},
        _server(refusal=AssertionError('no connection may be asked for')),
    )
    assert asked == ['']
    assert 'transport' not in http.kwargs
    assert http.kwargs['trust_env'] is False
    # The keywords of the system store with the operator's CA and proxy
    assert set(outbound.httpx_kwargs(system_store=True)) <= set(http.kwargs)


def test_the_legacy_transport_takes_the_connection_too(monkeypatch):
    iglobal = _modules()
    server = _server()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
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
        ({**CONNECTION, 'connectionBearer': ''}, 'neither a token nor a secret header'),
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
            'node': SimpleNamespace(provider='rocketride.tool_butterbase'),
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
                'node': SimpleNamespace(provider='rocketride.tool_butterbase'),
            },
            _server({'apikey': 'bb_sk_conn'}),
        )
    # A custom endpoint on the connection moves the origin with it
    glb, _http = _started(
        monkeypatch,
        {
            'transport': 'streamable-http',
            'endpoint': 'https://bb.internal.example/mcp',
            'node': SimpleNamespace(provider='rocketride.tool_butterbase'),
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
            'node': SimpleNamespace(provider='rocketride.tool_butterbase'),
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
                'node': SimpleNamespace(provider='rocketride.tool_butterbase'),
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


@pytest.mark.parametrize('transport, key', [('streamable-http', 'endpoint'), ('sse', 'sse_endpoint')])
@pytest.mark.parametrize(
    'endpoint',
    [
        'https://endpoint-user:endpoint-password-not-shown@mcp.example.com/v1/mcp',
        'https://endpoint-user@mcp.example.com/v1/mcp',
        'https://endpoint-user:pa/endpoint-password-not-shown@mcp.example.com/v1/mcp',
    ],
    ids=['user-and-password', 'user-only', 'slash-in-password'],
)
def test_a_login_in_the_endpoint_with_no_connection_is_refused_saying_to_use_one(monkeypatch, transport, key, endpoint):
    """Red on the code that sent the endpoint's login as a Basic header, the login stored in clear in the pipeline."""
    server = _server(refusal=AssertionError('no connection may be asked for'))
    with pytest.raises(Exception) as refused:
        _started(monkeypatch, {'transport': transport, key: endpoint, 'authMode': 'none'}, server)
    said = str(refused.value)
    assert 'holds a login' in said and 'An MCP server connection' in said
    assert 'endpoint-password-not-shown' not in said and 'endpoint-user' not in said
    assert _Client.built == []


def test_an_at_sign_in_the_endpoints_path_is_no_login(monkeypatch):
    """A hosted MCP server's path may name an account (``/@org/server/mcp``): only the host part can hold a login."""
    server = _server(refusal=AssertionError('no connection may be asked for'))
    endpoint = 'https://server.smithery.example/@acme/github/mcp'
    glb, _http = _started(monkeypatch, {'transport': 'streamable-http', 'endpoint': endpoint}, server)
    assert glb._client_args['endpoint'] == endpoint


@pytest.mark.parametrize(
    'env',
    [
        {'GITHUB_PERSONAL_ACCESS_TOKEN': 'ghp-typed-secret'},
        {'BRAVE_API_KEY': 'ghp-typed-secret'},
        {'db_password': 'ghp-typed-secret'},
        {'CLIENT_SECRET': 'ghp-typed-secret'},
        {'DATABASE_URL': 'postgres://app:ghp-typed-secret@db.example/app'},
    ],
    ids=['token', 'api-key', 'password', 'secret', 'url-with-login'],
)
@pytest.mark.parametrize('mode', ['none', 'connection'])
def test_a_plain_environment_variable_that_carries_a_secret_is_refused(monkeypatch, env, mode):
    """Red on the code that passed a key in the pipeline's plain environment to the server process."""
    server = _server({'connectionEnv': 'OTHER=1'})
    with pytest.raises(Exception) as refused:
        _stdio(monkeypatch, server, authMode=mode, env=env)
    said = str(refused.value)
    assert 'secret environment variables' in said and 'An MCP server connection' in said
    assert 'ghp-typed-secret' not in said


def test_a_command_line_argument_that_carries_a_login_is_refused(monkeypatch):
    """Red on the code that started the server with a login written into its command line."""
    server = _server(refusal=AssertionError('no connection may be asked for'))
    iglobal = _modules()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
    )
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(
        transport='stdio',
        commandLine='npx some-server --db postgres://app:typed-secret-9@db.example/app',
        sessionKeepMinutes=0,
        authMode='none',
    )
    with pytest.raises(Exception) as refused:
        glb.beginGlobal()
    said = str(refused.value)
    assert 'holds a login' in said and 'typed-secret-9' not in said
