# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Tests for ai.egress.target: absolute-form request targets on the HTTP listener (R310).

Two layers. The guard alone, driven with ASGI scopes shaped as uvicorn's h11
parser builds them (the target before any "?" in ``raw_path`` and ``path``,
the rest in ``query_string``; its WebSocket protocols do the same with the
handshake's target). Then the whole service over raw sockets, as an engine's
curl transport writes the request line, with a stand-in provider that reports
what reached it: the service's listener runs h11, the parser the core pins.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import socket
from urllib.parse import unquote

import pytest
from fastapi import FastAPI, Request, WebSocket

from ai.egress import core as core_module
from ai.egress.client import ProxyEndpoints, credential
from ai.egress.core import ProxyCore
from ai.egress.identity import Grant
from ai.egress.service import EgressService, _engine_host, own_authorities
from ai.egress.target import BAD_TARGET, FOREIGN_TARGET, HOST_DISAGREES, TargetGuard, parse_authority

from .types_fixture import bearer, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'

#: The guard's own port in the scope-level tests.
PORT = 5599

#: The authorities the scope-level guard calls its own, as the service gives them for a 127.0.0.1 bind.
OWN = own_authorities('127.0.0.1', PORT)


# ==== Authorities =====================================================================


@pytest.mark.parametrize(
    'text, parsed',
    [
        ('127.0.0.1:5599', ('127.0.0.1', 5599)),
        ('LocalHost:5599', ('localhost', 5599)),
        ('[::1]:5599', ('::1', 5599)),
        ('[::1]', ('::1', 80)),
        ('example.com', ('example.com', 80)),
    ],
)
def test_an_authority_parses_to_its_lowercased_host_and_port(text, parsed):
    assert parse_authority(text) == parsed


@pytest.mark.parametrize(
    'text',
    [
        '',
        'user@127.0.0.1:5599',
        'user:pw@127.0.0.1:5599',
        '127.0.0.1:',
        '127.0.0.1:55a9',
        '127.0.0.1:0',
        '127.0.0.1:65536',
        '127.0.0.1:5599:1',
        '[::1',
        '[::1]5599',
        '[not-v6]:5599',
        '::1:5599',
        '127.0.0.1%2e:5599',
        ':5599',
    ],
)
def test_an_authority_that_does_not_parse_or_carries_userinfo_is_none(text):
    assert parse_authority(text) is None


@pytest.mark.parametrize(
    'bind, engine_host, hosts',
    [
        ('127.0.0.1', '127.0.0.1', {'127.0.0.1', 'localhost'}),
        ('0.0.0.0', '127.0.0.1', {'127.0.0.1', 'localhost'}),
        ('::', '::1', {'::1', 'localhost'}),
        ('::1', '::1', {'::1', 'localhost'}),
        ('localhost', 'localhost', {'localhost'}),
    ],
)
def test_the_services_own_authorities_are_the_engine_host_and_localhost_at_the_bound_port(bind, engine_host, hosts):
    assert _engine_host(bind) == engine_host
    assert own_authorities(_engine_host(bind), 4321) == {(host, 4321) for host in hosts}


# ==== The guard, on h11-shaped scopes ================================================


def _scope(target: bytes, host: object = b'127.0.0.1:5599', method: str = 'GET', kind: str = 'http') -> dict:
    """
    A scope as uvicorn's h11 parser builds one for a request line's target.

    ``host`` is the Host header's value, a list of values (sent twice), or None (no header).
    """
    raw_path, _, query = target.partition(b'?')
    hosts = [] if host is None else host if isinstance(host, list) else [host]
    scope = {
        'type': kind,
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'scheme': 'http' if kind == 'http' else 'ws',
        'root_path': '',
        'path': unquote(raw_path.decode('ascii')),
        'raw_path': raw_path,
        'query_string': query,
        'headers': [(b'host', value) for value in hosts] + [(b'x-other', b'kept')],
        'server': ('127.0.0.1', PORT),
        'client': ('127.0.0.1', 50000),
    }
    if kind == 'http':
        scope['method'] = method
    return scope


def _drive(scope: dict, own=OWN):
    """
    Run one scope through a guard over a recording app.

    Returns:
        ``(scope the app saw or None, messages the guard or app sent)``.
    """
    seen = []

    async def app(scope, receive, send):
        seen.append(scope)
        if scope['type'] == 'http':
            await send({'type': 'http.response.start', 'status': 200, 'headers': []})
            await send({'type': 'http.response.body', 'body': b'served'})

    guard = TargetGuard(app)
    guard.allow(own)
    sent = []
    first = {
        'http': {'type': 'http.request', 'body': b'', 'more_body': False},
        'websocket': {'type': 'websocket.connect'},
    }

    async def receive():
        return first[scope['type']]

    async def send(message):
        sent.append(message)

    asyncio.run(guard(scope, receive, send))
    return (seen[0] if seen else None), sent


def _refusal(sent) -> tuple:
    """The status, refusal header and JSON body of a response the guard sent."""
    start = next(message for message in sent if message['type'] == 'http.response.start')
    headers = dict(start['headers'])
    body = json.loads(b''.join(message.get('body', b'') for message in sent if message['type'] == 'http.response.body'))
    return start['status'], headers.get(b'x-rr-proxy'), body


@pytest.mark.parametrize(
    'target, host',
    [
        (b'http://127.0.0.1:5599/h/azure_blob/c/a%2Fb.txt?comp=list&x=%20y', b'127.0.0.1:5599'),
        (b'http://localhost:5599/h/azure_blob/c/a%2Fb.txt?comp=list&x=%20y', b'localhost:5599'),
        (b'HTTP://LOCALHOST:5599/h/azure_blob/c/a%2Fb.txt?comp=list&x=%20y', b'localhost:5599'),
        # no Host header (HTTP/1.0): the target's authority alone is judged
        (b'http://127.0.0.1:5599/h/azure_blob/c/a%2Fb.txt?comp=list&x=%20y', None),
    ],
)
def test_an_own_authority_is_rewritten_to_origin_form_with_its_bytes_kept(target, host):
    seen, sent = _drive(_scope(target, host))
    assert seen is not None
    assert seen['raw_path'] == b'/h/azure_blob/c/a%2Fb.txt'
    assert seen['path'] == '/h/azure_blob/c/a/b.txt'
    assert seen['query_string'] == b'comp=list&x=%20y'
    assert (b'x-other', b'kept') in seen['headers']
    assert sent[0]['status'] == 200


def test_an_own_ipv6_authority_is_rewritten():
    seen, _ = _drive(_scope(b'http://[::1]:5599/h/x/y', b'[::1]:5599'), own_authorities('::1', PORT))
    assert seen['raw_path'] == b'/h/x/y'


def test_an_own_authority_with_no_path_is_the_root():
    seen, _ = _drive(_scope(b'http://127.0.0.1:5599?q=1'))
    assert (seen['raw_path'], seen['path'], seen['query_string']) == (b'/', '/', b'q=1')


def test_an_origin_form_scope_is_passed_on_untouched():
    scope = _scope(b'/h/openai/v1/models?x=1')
    seen, sent = _drive(scope)
    assert seen is scope
    assert sent[0]['status'] == 200


@pytest.mark.parametrize(
    'target, host, method',
    [
        # another host, by name and by address
        (b'http://example.com/h/openai/v1/models', b'example.com', 'GET'),
        (b'http://10.0.0.5:5599/h/openai/v1/models', b'10.0.0.5:5599', 'GET'),
        # this host on another port, and on the default one
        (b'http://127.0.0.1:5600/h/openai/v1/models', b'127.0.0.1:5600', 'GET'),
        (b'http://127.0.0.1/h/openai/v1/models', b'127.0.0.1', 'GET'),
        # another loopback, and another spelling of ::1: the set is explicit
        (b'http://127.0.0.2:5599/h/openai/v1/models', b'127.0.0.2:5599', 'GET'),
        (b'http://[0:0::1]:5599/h/openai/v1/models', b'[0:0::1]:5599', 'GET'),
        # https, and another scheme
        (b'https://127.0.0.1:5599/h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        (b'ftp://127.0.0.1:5599/h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        # userinfo
        (b'http://user:pw@127.0.0.1:5599/h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        (b'http://@127.0.0.1:5599/h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        # targets that do not parse
        (b'http:/h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        (b'http://', b'127.0.0.1:5599', 'GET'),
        (b'http://[::1/h/openai', b'127.0.0.1:5599', 'GET'),
        (b'http://127.0.0.1:5599#/h/openai', b'127.0.0.1:5599', 'GET'),
        (b'h/openai/v1/models', b'127.0.0.1:5599', 'GET'),
        # authority form and asterisk form, whatever the method
        (b'127.0.0.1:5599', b'127.0.0.1:5599', 'GET'),
        (b'127.0.0.1:5599', b'127.0.0.1:5599', 'CONNECT'),
        (b'example.com:443', b'example.com:443', 'CONNECT'),
        (b'*', b'127.0.0.1:5599', 'OPTIONS'),
    ],
)
def test_any_other_target_is_refused_and_never_reaches_the_app(target, host, method):
    seen, sent = _drive(_scope(target, host, method))
    assert seen is None
    assert _refusal(sent) == (400, b'refused', {'error': BAD_TARGET, 'message': FOREIGN_TARGET})


@pytest.mark.parametrize(
    'host',
    [
        b'localhost:5599',
        b'example.com',
        b'127.0.0.1:5600',
        b'127.0.0.1',
        b'not a host',
        [b'127.0.0.1:5599', b'127.0.0.1:5599'],
        [b'127.0.0.1:5599', b'example.com'],
    ],
)
def test_a_host_header_that_disagrees_with_the_targets_authority_is_refused(host):
    seen, sent = _drive(_scope(b'http://127.0.0.1:5599/h/openai/v1/models', host))
    assert seen is None
    assert _refusal(sent) == (400, b'refused', {'error': BAD_TARGET, 'message': HOST_DISAGREES})


def test_a_host_header_differing_only_in_case_agrees():
    seen, _ = _drive(_scope(b'http://localhost:5599/h/openai/v1/models', b'LOCALHOST:5599'))
    assert seen['raw_path'] == b'/h/openai/v1/models'


def test_before_its_authorities_are_given_every_absolute_target_is_refused():
    seen, sent = _drive(_scope(b'http://127.0.0.1:5599/h/openai/v1/models'), own=())
    assert seen is None
    assert _refusal(sent)[0] == 400


@pytest.mark.parametrize(
    'target',
    [b'http://127.0.0.1:5599/ws/openai/socket', b'http://example.com/ws/openai/socket', b'*', b'127.0.0.1:5599'],
)
def test_a_websocket_handshake_in_any_other_form_is_closed_before_it_is_accepted(target):
    seen, sent = _drive(_scope(target, kind='websocket'))
    assert seen is None
    assert sent == [{'type': 'websocket.close', 'code': 1008, 'reason': BAD_TARGET}]


def test_an_origin_form_websocket_handshake_is_passed_on_untouched():
    scope = _scope(b'/ws/openai/socket', kind='websocket')
    seen, _ = _drive(scope)
    assert seen is scope


def test_a_lifespan_scope_is_passed_on():
    seen, _ = _drive({'type': 'lifespan', 'asgi': {'version': '3.0'}})
    assert seen['type'] == 'lifespan'


# ==== Why the core pins h11 ===========================================================


def test_httptools_would_hand_the_guard_a_foreign_target_without_its_authority():
    # The reason ProxyCore.add_http_app pins h11: httptools keeps only an
    # absolute target's path, so a foreign authority reaches the app as if
    # the request had been origin form, and no guard above it could refuse it
    seen = []

    async def app(scope, receive, send):
        seen.append(scope.get('raw_path'))
        await send({'type': 'http.response.start', 'status': 204, 'headers': []})
        await send({'type': 'http.response.body', 'body': b''})

    class Pinned(core_module._ServerLoggingConfig):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **{**kwargs, 'http': 'httptools'})

    core = ProxyCore(workers=1, name='egress-target-httptools')
    core.start()
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(core_module, '_ServerLoggingConfig', Pinned)
            port = core.add_http_app('http', app, '127.0.0.1').port
        status, _, _ = _raw(port, b'GET http://example.com/h/openai/x HTTP/1.1\r\nHost: example.com\r\n')
    finally:
        core.stop()
    assert status == 204
    assert seen == [b'/h/openai/x']


# ==== The service, over raw sockets ===================================================


class _Store:
    """An account store: the openai account ``work`` is open to CONTROL; records what it is asked."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.asked = []

    async def lookup(self, control_id, account, provider, scopes=()):
        self.asked.append((control_id, account, provider))
        if control_id != CONTROL_ID or account != 'work':
            return None
        return Grant(control_id, account, 'openai', self.origin, {'apikey': 'sk-REAL'})


def _upstream(state):
    """A stand-in provider that answers with the target that reached it."""
    app = FastAPI()

    @app.get('/echo/{rest:path}')
    async def echo(request: Request, rest: str):
        state['hits'] += 1
        return {
            'raw_path': request.scope['raw_path'].decode('latin-1'),
            'query': request.scope['query_string'].decode('latin-1'),
            'authorization': request.headers.get('authorization'),
        }

    @app.websocket('/socket')
    async def socket_(ws: WebSocket):
        state['hits'] += 1
        await ws.accept()
        await ws.close()

    return app


@pytest.fixture(scope='module')
def stack():
    upstream_core = ProxyCore(workers=1, name='egress-target-upstream')
    upstream_core.start()
    state = {'hits': 0}
    upstream = upstream_core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    store = _Store(f'http://127.0.0.1:{upstream.port}')
    service = EgressService(
        holds=lambda engine, control: (engine, control) == ('e-target', CONTROL_ID),
        accounts=store,
        types=types_of(openai=bearer()),
        allow_private=True,
        workers=2,
    )
    service.start()
    try:
        token = service.register_engine('e-target')
        endpoints = ProxyEndpoints.from_task_file(json.loads(json.dumps(service.task_file_block(token))))
        url = f'http://{endpoints.address("http")}/h/openai'
        hooks = credential(endpoints, {'node': 'work', 'control': CONTROL_ID, 'url': url}).headers()
        yield {'port': service.ports['http'], 'hooks': hooks, 'state': state, 'store': store}
    finally:
        service.stop()
        upstream_core.stop()


def _raw(port: int, head: bytes, headers=None) -> tuple:
    """
    Send one request head exactly as written, and read the whole response.

    Args:
        port: The listener's port.
        head: The request line and any headers, each line ending CRLF, without the blank line.
        headers: More headers to add.

    Returns:
        ``(status, {lowercased header: value}, body)``.
    """
    extra = b''.join(f'{name}: {value}\r\n'.encode('latin-1') for name, value in (headers or {}).items())
    with socket.create_connection(('127.0.0.1', port), timeout=10) as conn:
        conn.sendall(head + extra + b'Connection: close\r\n\r\n')
        data = b''
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    response_head, _, body = data.partition(b'\r\n\r\n')
    lines = response_head.decode('latin-1').split('\r\n')
    parsed = {}
    for line in lines[1:]:
        name, _, value = line.partition(':')
        parsed[name.strip().lower()] = value.strip()
    return int(lines[0].split()[1]), parsed, body


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost'])
def test_the_service_serves_its_own_absolute_target_in_origin_form(stack, host):
    port = stack['port']
    authority = f'{host}:{port}'
    head = f'GET http://{authority}/h/openai/echo/a%2Fb?x=1&y=%20 HTTP/1.1\r\nHost: {authority}\r\n'.encode()
    hits = stack['state']['hits']
    status, _, body = _raw(port, head, stack['hooks'])
    assert status == 200
    assert json.loads(body) == {'raw_path': '/echo/a%2Fb', 'query': 'x=1&y=%20', 'authorization': 'Bearer sk-REAL'}
    assert stack['state']['hits'] == hits + 1


def test_the_service_serves_an_origin_form_target_as_before(stack):
    port = stack['port']
    status, _, body = _raw(
        port, f'GET /h/openai/echo/x?q=1 HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n'.encode(), stack['hooks']
    )
    assert status == 200
    assert json.loads(body)['raw_path'] == '/echo/x'


#: Request heads the service refuses ``400 bad_target``, with the sentence each is
#: refused with; ``{own}`` is the listener's authority, ``{port}`` its port, ``{other}`` another port.
REFUSED = [
    ('GET http://example.com/h/openai/echo/x HTTP/1.1\r\nHost: example.com\r\n', FOREIGN_TARGET),
    ('GET http://127.0.0.1:{other}/h/openai/echo/x HTTP/1.1\r\nHost: 127.0.0.1:{other}\r\n', FOREIGN_TARGET),
    ('GET https://{own}/h/openai/echo/x HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('GET http://u:p@{own}/h/openai/echo/x HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('GET http://{own}:1/h/openai/echo/x HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('GET http:/h/openai/echo/x HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('GET {own} HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('OPTIONS * HTTP/1.1\r\nHost: {own}\r\n', FOREIGN_TARGET),
    ('GET http://{own}/h/openai/echo/x HTTP/1.1\r\nHost: localhost:{port}\r\n', HOST_DISAGREES),
    ('GET http://{own}/h/openai/echo/x HTTP/1.1\r\nHost: example.com\r\n', HOST_DISAGREES),
]


@pytest.mark.parametrize('template, message', REFUSED, ids=[head.strip().replace('\r\n', ' / ') for head, _ in REFUSED])
def test_the_service_refuses_any_other_target_before_the_provider_or_the_store(stack, template, message):
    port = stack['port']
    head = template.format(own=f'127.0.0.1:{port}', port=port, other=port + 1)
    hits, asked = stack['state']['hits'], len(stack['store'].asked)
    status, headers, body = _raw(port, head.encode(), stack['hooks'])
    assert status == 400
    assert headers['x-rr-proxy'] == 'refused'
    assert json.loads(body) == {'error': BAD_TARGET, 'message': message}
    assert stack['state']['hits'] == hits
    assert len(stack['store'].asked) == asked


def test_a_foreign_target_is_refused_before_its_type_or_label_is_looked_at(stack):
    # an unknown type and no label at all: the target is refused first, not as
    # unknown_provider or no_credential
    port = stack['port']
    status, _, body = _raw(port, b'GET http://example.com/h/nobody/x HTTP/1.1\r\nHost: example.com\r\n')
    assert status == 400
    assert json.loads(body)['error'] == BAD_TARGET


def test_the_service_refuses_an_absolute_form_websocket_handshake(stack):
    port = stack['port']
    own = f'127.0.0.1:{port}'
    upgrade = {
        'Upgrade': 'websocket',
        # a fresh nonce, as a client makes one (RFC 6455 §4.1)
        'Sec-WebSocket-Key': base64.b64encode(os.urandom(16)).decode('ascii'),
        'Sec-WebSocket-Version': '13',
        **stack['hooks'],
    }
    hits = stack['state']['hits']
    head = f'GET http://{own}/ws/openai/socket HTTP/1.1\r\nHost: {own}\r\n'.encode()
    # Connection: Upgrade rather than _raw's close, so the parser takes the handshake path
    extra = b''.join(f'{name}: {value}\r\n'.encode('latin-1') for name, value in upgrade.items())
    with socket.create_connection(('127.0.0.1', port), timeout=10) as conn:
        conn.sendall(head + extra + b'Connection: Upgrade\r\n\r\n')
        data = conn.recv(65536)
    assert data.split(b' ', 2)[1] == b'403'
    assert stack['state']['hits'] == hits
