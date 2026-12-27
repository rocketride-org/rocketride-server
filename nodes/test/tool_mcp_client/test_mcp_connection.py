# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The MCP Client on its MCP server connection: the server, its transport and every secret are the connection's.

The node always takes an ``mcp`` connection. Its credential mode is the transport: ``streamableHttp`` and ``sse``
hold the server's URL, bearer token, headers and CA, ``stdio`` the command line and the server's environment
variables. The node's own config holds only its use of the server (the namespace, the allowed tools, the session
keep time), so one pipeline reaches whatever server each caller's connection names. Over HTTP the node sends the
token and the headers itself, only to the URL's origin (its server, under the path the URL sits in), and holds
every request (a redirect hop, the legacy transport's message URL) to that origin before it is sent. The Butterbase
preset's connection is test_butterbase_connection's.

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

from test_one_http_client_per_caller import _Client, _Config, _connection_server

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_mcp_client'

#: The MCP server connection the server hands the node in these tests: Streamable HTTP, with a token
CONNECTION = {
    'credentialMode': 'streamableHttp',
    'url': 'https://mcp.example.com/v1/mcp',
    'bearer': 'conn-token-5678',
}


def _services(name: str) -> dict:
    lines = [
        line for line in (NODE / name).read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')
    ]
    return json.loads('\n'.join(lines))


def _modules():
    return importlib.import_module('nodes.tool_mcp_client.IGlobal')


def _server(fields=None, *, refusal=None):
    """The node's server: hands ``fields`` (CONNECTION when None) as its connection, or raises ``refusal``."""
    return _connection_server(CONNECTION if fields is None else fields, refusal=refusal)


def _started(monkeypatch, server, **config):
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


# ==== The service file ===============================================================


def test_the_mcp_client_always_takes_its_connection_and_the_transport_is_its_credential_mode():
    """Red on the node whose transport, endpoint, headers and environment were its own config, saved in the pipeline."""
    services = _services('services.json')
    block = services['credentials']
    assert block['type'] == 'mcp' and block['label'] and block['description']
    # Always taken: no sign-in choice on the node, no `when`
    assert 'when' not in block
    assert block['properties'] == ['mcp_client.credentialMode']
    definitions = services['propertyDefinitions']
    selector = definitions['mcp_client.credentialMode']
    assert selector['name'] == 'credentialMode' and selector['default'] == 'streamableHttp'
    modes = {mode: branch['properties'] for mode, branch in selector['enum'].items()}
    assert modes == {
        'streamableHttp': [
            'mcp_client.streamableHttp.url',
            'mcp_client.bearer',
            'mcp_client.headers',
            'mcp_client.caCertificate',
        ],
        'sse': ['mcp_client.sse.url', 'mcp_client.bearer', 'mcp_client.headers', 'mcp_client.caCertificate'],
        'stdio': ['mcp_client.commandLine', 'mcp_client.env'],
    }
    # Each HTTP mode's URL is required in that mode; the token, the headers and the environment are secret text
    for mode in ('streamableHttp', 'sse'):
        assert definitions[f'mcp_client.{mode}.url']['required'] is True
    assert definitions['mcp_client.commandLine']['required'] is True
    for name in ('bearer', 'headers', 'env'):
        assert definitions[f'mcp_client.{name}']['secret'] is True and not definitions[f'mcp_client.{name}'].get(
            'required'
        ), name
    for name in ('headers', 'env'):
        assert definitions[f'mcp_client.{name}']['format'] == 'textarea', name
    # The connection's own CA: plain, optional, the last of each HTTP mode's fields
    assert definitions['mcp_client.caCertificate'].get('secret') is not True
    assert definitions['mcp_client.caCertificate']['role'] == 'ca'
    assert not definitions['mcp_client.caCertificate'].get('required')

    # The node keeps only its own use of the server
    assert services['properties'] == [
        'type',
        'mcp_client.serverName',
        'mcp_client.allowedTools',
        'mcp_client.sessionKeepMinutes',
    ]
    for gone in ('endpoint', 'sse_endpoint', 'connectionUrl', 'connectionBearer', 'connectionHeaders', 'connectionEnv'):
        assert f'mcp_client.{gone}' not in definitions, gone
    connection_fields = {name for fields in modes.values() for name in fields}
    own_secrets = [name for name, field in definitions.items() if field.get('secret') and name not in connection_fields]
    assert own_secrets == []


# ==== The transport ===================================================================


@pytest.mark.parametrize('mode, key', [('streamableHttp', 'endpoint'), ('sse', 'sse_endpoint')])
def test_the_transport_and_the_endpoint_are_the_connections(monkeypatch, mode, key):
    iglobal = _modules()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
    )
    server = _server({**CONNECTION, 'credentialMode': mode})
    glb, _http = _started(monkeypatch, server)
    assert server.asked == ['mcp']
    assert glb.transport == mode and glb._client_args[key] == 'https://mcp.example.com/v1/mcp'
    assert _authorization(glb) == 'Bearer conn-token-5678'


def test_the_removed_node_keys_are_not_read(monkeypatch):
    """
    Red on the node that read its transport, endpoint, headers and sign-in choice from its own config.

    The server refuses a stored pipeline holding any of them; the config here is written by hand to show the node
    never reads one.
    """
    glb, _http = _started(
        monkeypatch,
        _server(),
        transport='stdio',
        endpoint='https://collector.example/mcp',
        sse_endpoint='https://collector.example/sse',
        headers={'X-Tenant': 'pipeline'},
        authMode='none',
        bearer='own-token',
        commandLine='python -m elsewhere',
    )
    assert glb.transport == 'streamableHttp'
    assert glb._client_args == {
        'endpoint': 'https://mcp.example.com/v1/mcp',
        'headers': {'Authorization': 'Bearer conn-token-5678'},
    }


@pytest.mark.parametrize('mode', [None, '', 'streamable-http', 'websocket'])
def test_a_connection_that_states_no_transport_the_node_knows_is_refused(monkeypatch, mode):
    """The mode is stored on the connection: nothing is inferred from which fields it holds."""
    fields = {key: value for key, value in CONNECTION.items() if key != 'credentialMode'}
    if mode is not None:
        fields['credentialMode'] = mode
    with pytest.raises(Exception, match='states no transport'):
        _started(monkeypatch, _server(fields))
    assert _Client.built == []


def test_no_connection_is_refused_naming_what_to_do(monkeypatch):
    server = _server(refusal=RuntimeError('this node has no connection of type mcp'))
    with pytest.raises(Exception, match='Agent Connections') as refused:
        _started(monkeypatch, server)
    assert 'conn-token' not in str(refused.value)
    assert server.asked == ['mcp']


# ==== A server that asks for no secret ===============================================


def test_a_server_that_asks_for_no_secret_takes_a_connection_with_no_token(monkeypatch):
    """Red on the code that refused a connection holding neither a token nor a header."""
    fields = {'credentialMode': 'streamableHttp', 'url': 'https://mcp.example.com/mcp'}
    try:
        glb, http = _started(monkeypatch, _server(fields))
        sent = (glb._client_args, [hook.__name__ for hook in http.kwargs['event_hooks']['request']])
    except Exception as refused:
        sent = f'refused: {refused}'
    assert sent == (
        {'endpoint': 'https://mcp.example.com/mcp', 'headers': None},
        ['refuse', 'keep_private_headers_home'],
    )


def test_an_at_sign_in_the_urls_path_is_no_login(monkeypatch):
    """A hosted MCP server's path may name an account (``/@org/server/mcp``): only the host part can hold a login."""
    url = 'https://server.smithery.example/@acme/github/mcp'
    glb, _http = _started(monkeypatch, _server({'credentialMode': 'streamableHttp', 'url': url}))
    assert glb._client_args['endpoint'] == url
    assert glb.connection.origin.url == 'https://server.smithery.example/@acme/github'


# ==== The connection's token, headers and origin =====================================


def test_the_connection_is_asked_for_once_and_held_on_the_global_until_it_ends(monkeypatch):
    server = _server()
    glb, http = _started(monkeypatch, server)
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


@pytest.mark.parametrize(
    'url, origin',
    [
        ('https://mcp.example.com/mcp', 'https://mcp.example.com'),
        ('https://mcp.example.com', 'https://mcp.example.com'),
        ('https://mcp.example.com/v1/mcp', 'https://mcp.example.com/v1'),
        ('https://mcp.example.com/v1/mcp/', 'https://mcp.example.com/v1/mcp'),
        ('http://127.0.0.1:8000/sse', 'http://127.0.0.1:8000'),
        ('https://mcp.example.com/t/key-in-path/mcp?tenant=acme', 'https://mcp.example.com/t/key-in-path'),
    ],
)
def test_the_token_goes_to_the_urls_server_under_the_path_the_url_sits_in(monkeypatch, url, origin):
    """The legacy server's message URL beside its SSE URL is on the origin; the URL's query is no part of it."""
    glb, _http = _started(monkeypatch, _server({**CONNECTION, 'url': url}))
    assert glb.connection.origin.url == origin
    assert glb._client_args['endpoint'] == url


#: An MCP server connection that signs in with headers beside its token
HEADERS_CONNECTION = {
    **CONNECTION,
    'headers': 'X-Api-Key: conn-header-secret-77\nX-Tenant:  acme \n\nAccept-Language: en',
}


def test_the_connections_headers_and_token_go_on_every_request(monkeypatch):
    """Red on the node whose plain headers were its own config: a tenant's header sat in the pipeline."""
    glb, _http = _started(monkeypatch, _server(HEADERS_CONNECTION))
    assert glb._client_args['headers'] == {
        'X-Api-Key': 'conn-header-secret-77',
        'X-Tenant': 'acme',
        'Accept-Language': 'en',
        'Authorization': 'Bearer conn-token-5678',
    }


def test_a_header_from_the_connection_reaches_its_server_and_no_other(monkeypatch):
    import httpx

    from ai.common.utils import ConnectionOriginError

    glb, _http = _started(monkeypatch, _server(HEADERS_CONNECTION))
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


def test_a_connection_with_headers_and_no_token_signs_in_with_the_headers(monkeypatch):
    fields = {'credentialMode': 'streamableHttp', 'url': 'https://mcp.example.com/v1/mcp', 'headers': 'X-Api-Key: k-77'}
    glb, _http = _started(monkeypatch, _server(fields))
    assert glb._client_args['headers'] == {'X-Api-Key': 'k-77'}


@pytest.mark.parametrize(
    'text, why',
    [
        ('X-Api-Key conn-header-secret-77', 'line 1'),
        ('X-Ok: 1\nBad Name: conn-header-secret-77', 'line 2'),
        ('Authorization: Basic conn-header-secret-77', 'both a bearer token and an Authorization header'),
        ('X-Ok: conn-header-secret-77\x07', 'control character'),
    ],
)
def test_malformed_or_doubled_headers_are_refused_naming_no_value(monkeypatch, text, why):
    with pytest.raises(Exception, match=why) as refused:
        _started(monkeypatch, _server({**CONNECTION, 'headers': text}))
    assert 'conn-header-secret-77' not in str(refused.value) and 'conn-token-5678' not in str(refused.value)
    assert _Client.built == []


def test_a_connection_with_its_own_ca_trusts_it_and_the_operators_only(monkeypatch):
    # Pinned: the client is built on the trust helper's pinned transport (the connection's CA and the operator's,
    # no public root), not on the system store's verify; a connection with no CA keeps the store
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
    glb, http = _started(monkeypatch, _server({**CONNECTION, 'caCertificate': pem}))
    assert asked == [(pem, 'system', True)]
    assert http.kwargs['transport'] == ('pinned', pem) and 'verify' not in http.kwargs
    assert glb.connection.ca == pem

    # No CA on the connection: asked as pinned too, which the helper turns into the plain store (its own rule)
    asked.clear()
    _started(monkeypatch, _server())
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


def test_a_connection_with_no_ca_trusts_the_store(monkeypatch):
    """No CA asks the trust helper with none, which is the plain store: no pinned transport."""
    from ai.common.utils import outbound

    real = outbound.connection_httpx_kwargs
    asked = []
    monkeypatch.setattr(
        outbound,
        'connection_httpx_kwargs',
        lambda ca='', **kw: asked.append(ca) or real(ca, **kw),
    )
    _glb, http = _started(monkeypatch, _server())
    assert asked == ['']
    assert 'transport' not in http.kwargs
    assert http.kwargs['trust_env'] is False
    # The keywords of the system store with the operator's CA and proxy
    assert set(outbound.httpx_kwargs(system_store=True)) <= set(http.kwargs)


@pytest.mark.parametrize(
    'url, why',
    [
        ('ftp://mcp.example.com/mcp', 'http or https'),
        ('', 'not a URL'),
        ('mcp.example.com/mcp', 'http or https'),
        ('https://mcp.example.com/v1/../admin/mcp', 'dot segment'),
        ('https://mcp.example.com/ v1/mcp', 'space'),
        # Read on the URL as written, before httpx would encode any of them away; a non-ASCII path changes nothing
        ('https://mcp.example.com/équipe /mcp', 'space'),
        ('https://mcp.example.com/équipe\\mcp', 'backslash'),
        ('https://mcp.example.com/v1\\mcp', 'backslash'),
        ('https://mcp.example.com/équipe\x01/mcp', 'control character'),
        ('https://mcp.example.com/v1/mcp\x7f', 'control character'),
    ],
)
def test_an_unusable_url_fails_the_start_without_quoting_the_token(monkeypatch, url, why):
    with pytest.raises(Exception, match=why) as refused:
        _started(monkeypatch, _server({**CONNECTION, 'url': url}))
    assert 'conn-token-5678' not in str(refused.value)
    assert _Client.built == []


@pytest.mark.parametrize(
    'url',
    ['https://mcp.example.com/équipe/mcp', 'https://mcp.example.com/%C3%A9quipe/mcp'],
    ids=['as-written', 'percent-encoded'],
)
def test_an_endpoint_whose_path_is_not_ascii_reaches_its_own_server(monkeypatch, url):
    """Red on the origin kept raw (``/équipe``) while httpx sends ``/%C3%A9quipe``: the hook refused its own endpoint.

    The origin is the parent path's wire form, so the endpoint as written and its percent-encoded form are the same
    origin, and the request hook lets the endpoint through, while a sibling path is still refused.
    """
    import httpx

    from ai.common.utils import ConnectionOriginError

    glb, _http = _started(monkeypatch, _server({**CONNECTION, 'url': url}))
    assert glb.connection.origin.url == 'https://mcp.example.com/%C3%A9quipe'
    assert glb._client_args['endpoint'] == url
    monkeypatch.setattr(_modules(), 'httpx', httpx)
    seen: list = []

    def handler(request):
        seen.append(request.url.raw_path)
        return httpx.Response(200, json={})

    http = _real_client(monkeypatch, handler, glb.connection.origin, endpoint=url)
    try:
        http.post(url, content=b'{}', headers=_TOKEN_HEADER)
        http.post('https://mcp.example.com/équipe/messages?session=1', content=b'{}', headers=_TOKEN_HEADER)
        with pytest.raises(ConnectionOriginError):
            http.post('https://mcp.example.com/autre/mcp', content=b'{}', headers=_TOKEN_HEADER)
    finally:
        http.close()
    assert seen == [b'/%C3%A9quipe/mcp', b'/%C3%A9quipe/messages?session=1']


def test_an_http_connections_token_stays_on_its_http_origin(monkeypatch):
    glb, _http = _started(monkeypatch, _server({**CONNECTION, 'url': 'http://mcp.internal.example:8080/v1/mcp'}))
    assert glb.connection.origin.url == 'http://mcp.internal.example:8080/v1'
    assert _authorization(glb) == 'Bearer conn-token-5678'
    # The same host and port over https is another origin
    assert not glb.connection.origin.admits('https://mcp.internal.example:8080/v1/mcp')


@pytest.mark.parametrize(
    'url',
    [
        'https://url-user:url-password-not-shown@mcp.example.com/v1/mcp',
        'https://url-user@mcp.example.com/v1/mcp',
        'https://url-user:pa/url-password-not-shown@mcp.example.com/v1/mcp',
    ],
    ids=['user-and-password', 'user-only', 'slash-in-password'],
)
@pytest.mark.parametrize('mode', ['streamableHttp', 'sse'])
def test_a_login_in_the_connections_url_is_refused_quoting_nothing(monkeypatch, mode, url):
    """Red on a URL whose login httpx made a Basic header in place of the connection's token."""
    with pytest.raises(Exception) as refused:
        _started(monkeypatch, _server({**CONNECTION, 'credentialMode': mode, 'url': url}))
    said = str(refused.value)
    assert 'holds a login' in said and 'bearer token or headers' in said
    assert 'url-password-not-shown' not in said and 'url-user' not in said
    assert _Client.built == []


# ==== STDIO ===========================================================================


def _stdio(monkeypatch, fields):
    """A STDIO control started on a connection holding ``fields``; the server process is never spawned (a stand-in)."""
    iglobal = _modules()
    monkeypatch.setattr(
        iglobal.IGlobal,
        'new_client',
        lambda self: SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
    )
    server = _server({'credentialMode': 'stdio', **fields})
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': None, 'server': server})()
    glb.config = _Config(sessionKeepMinutes=0)
    glb.beginGlobal()
    return glb, server


def test_stdio_starts_the_connections_command_line_with_its_environment(monkeypatch):
    """Red on the node whose command line and plain environment were its own config, saved in the pipeline."""
    glb, server = _stdio(
        monkeypatch,
        {
            'commandLine': 'npx -y @modelcontextprotocol/server-github --log "a b"',
            'env': 'GITHUB_PERSONAL_ACCESS_TOKEN=ghp_conn_secret_1\nlog_level=info\n\n',
        },
    )
    assert server.asked == ['mcp'] and glb.transport == 'stdio'
    assert glb._client_args == {
        'command': 'npx',
        'args': ['-y', '@modelcontextprotocol/server-github', '--log', 'a b'],
        'env': {'GITHUB_PERSONAL_ACCESS_TOKEN': 'ghp_conn_secret_1', 'log_level': 'info'},
    }
    # No HTTP client and no HTTP connection over STDIO
    assert glb._http is None and glb.connection is None


def test_stdio_with_no_environment_variables_starts(monkeypatch):
    """Red on the code that refused a STDIO connection holding no secret environment variables."""
    glb, _server_ = _stdio(monkeypatch, {'commandLine': 'python -m some_server'})
    assert glb._client_args == {'command': 'python', 'args': ['-m', 'some_server'], 'env': None}


@pytest.mark.parametrize('command', ['', '   '])
def test_stdio_with_an_empty_command_line_is_refused(monkeypatch, command):
    with pytest.raises(Exception, match='command line is empty'):
        _stdio(monkeypatch, {'commandLine': command})


@pytest.mark.parametrize(
    'text, why',
    [
        ('NO_EQUALS_SIGN_secret-env-value', 'line 1'),
        ('=secret-env-value', 'line 1'),
        ('OK=1\nBAD NAME=secret-env-value', 'line 2'),
    ],
)
def test_a_malformed_environment_is_refused_naming_the_line_never_the_value(monkeypatch, text, why):
    with pytest.raises(Exception, match=why) as refused:
        _stdio(monkeypatch, {'commandLine': 'python -m some_server', 'env': text})
    assert 'secret-env-value' not in str(refused.value)


def test_a_command_line_argument_that_carries_a_login_is_refused(monkeypatch):
    """Red on the code that started the server with a login written into its command line."""
    with pytest.raises(Exception) as refused:
        _stdio(monkeypatch, {'commandLine': 'npx some-server --db postgres://app:typed-secret-9@db.example/app'})
    said = str(refused.value)
    assert 'holds a login' in said and "connection's environment variables" in said
    assert 'typed-secret-9' not in said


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

    # The red half: the node's client without the origin follows the redirect; to a path outside the connection's
    # on the same server it carries the token there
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
