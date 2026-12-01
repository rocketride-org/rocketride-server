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
End-to-end tests for ai.egress.http_relay, over real sockets.

An engine-side httpx client calls the relay, served on a ProxyCore; the relay
calls a stand-in provider served on the same core. The stand-in reports what
reached it, so each test can check what the provider saw.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import httpcore
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ai.egress.catalog import Catalog, Placement, Provider
from ai.egress.core import ProxyCore
from ai.egress.destination import DestinationRefused
from ai.egress.http_relay import _PublicBackend, create_http_app, create_upstream_client
from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError
from ai.egress.label import Label

CONTROL = '0123456789abcdef0123456789abcdef'
OTHER = 'fedcba9876543210fedcba9876543210'
LABEL = str(Label(CONTROL, 'work'))
PIPE_LABEL = str(Label(CONTROL, 'deals'))
ENGINE_TOKEN = 'engine-token-1'


class _Identity:
    """Knows one engine, which holds CONTROL; grants its two accounts."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.peers = []

    async def engine_for(self, token, peer):
        self.peers.append(peer)
        if token != ENGINE_TOKEN:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        if label.control != CONTROL:
            raise IdentityError(403, 'control_not_held', 'The calling engine does not hold that control')
        accounts = {
            'work': Grant(label.control_id, 'work', 'openai', self.origin, 'sk-REAL'),
            'deals': Grant(label.control_id, 'deals', 'pipe', self.origin, 'pd-REAL'),
        }
        if label.account not in accounts:
            raise IdentityError(403, 'unknown_account', 'No such account')
        return accounts[label.account]


def _upstream(state):
    """A stand-in provider that reports what reached it."""
    app = FastAPI()

    @app.api_route('/echo/{rest:path}', methods=['GET', 'POST', 'DELETE'])
    async def echo(request: Request, rest: str):
        state['hits'] += 1
        body = await request.body()
        return JSONResponse(
            {
                'method': request.method,
                'raw_path': request.scope['raw_path'].decode('latin-1'),
                # from the scope: request.url would move a %3F in the path into the query
                'query': request.scope['query_string'].decode('latin-1'),
                'headers': {k: v for k, v in request.headers.items()},
                'body': body.decode('utf-8', 'replace'),
            }
        )

    @app.post('/upload')
    async def upload(request: Request):
        state['hits'] += 1
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
        return {'received': total}

    @app.get('/sse')
    async def sse():
        state['hits'] += 1

        async def events():
            yield b'data: first\n\n'
            await state['release'].wait()
            yield b'data: second\n\n'
            state['finished'] = True

        return StreamingResponse(events(), media_type='text/event-stream')

    @app.get('/cookies')
    async def cookies():
        response = Response('ok')
        response.raw_headers.append((b'set-cookie', b'a=1'))
        response.raw_headers.append((b'set-cookie', b'b=2'))
        return response

    return app


@pytest.fixture(scope='module')
def stack():
    core = ProxyCore(workers=4, name='egress-relay-test')
    core.start()
    state = {'hits': 0, 'finished': False}

    async def make_event():
        return asyncio.Event()

    state['release'] = core.call(make_event(), 5)
    upstream = core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    origin = f'http://127.0.0.1:{upstream.port}'

    catalog = Catalog(
        [
            Provider('openai', Placement('header', 'authorization', 'Bearer ')),
            Provider('pipe', Placement('query', 'api_token')),
        ]
    )
    identity = _Identity(origin)

    async def make_client():
        return create_upstream_client(http2=False)

    client = core.call(make_client(), 5)
    app = create_http_app(identity=CachedIdentity(identity), catalog=catalog, client=client)
    proxy = core.add_http_app('http', app, '127.0.0.1')
    try:
        yield {
            'core': core,
            'state': state,
            'identity': identity,
            'proxy': f'http://127.0.0.1:{proxy.port}',
        }
    finally:
        core.call(client.aclose(), 5)
        core.stop()


def _hooks(label=LABEL, token=ENGINE_TOKEN):
    """The headers the base classes' client hooks add."""
    return {'x-rr-credential': label, 'x-rr-engine': token}


def test_the_real_key_replaces_every_credential_the_engine_sent(stack):
    headers = {**_hooks(), 'authorization': 'Bearer placeholder', 'x-api-key': 'junk', 'x-custom': 'kept'}
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=headers, timeout=10).json()
    assert seen['headers']['authorization'] == 'Bearer sk-REAL'
    for gone in ('x-rr-credential', 'x-rr-engine', 'x-api-key'):
        assert gone not in seen['headers']
    assert seen['headers']['x-custom'] == 'kept'
    assert seen['raw_path'] == '/echo/models'


def test_a_client_with_no_hook_carries_the_label_in_the_providers_slot(stack):
    headers = {'authorization': f'Bearer {LABEL}', 'x-rr-engine': ENGINE_TOKEN}
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=headers, timeout=10).json()
    assert seen['headers']['authorization'] == 'Bearer sk-REAL'


def test_a_query_slot_carries_the_label_in_and_the_key_out(stack):
    url = f'{stack["proxy"]}/h/pipe/echo/deals?start=0&api_token={PIPE_LABEL}'
    seen = httpx.get(url, headers={'x-rr-engine': ENGINE_TOKEN}, timeout=10).json()
    assert dict(p.split('=', 1) for p in seen['query'].split('&')) == {'start': '0', 'api_token': 'pd-REAL'}


@pytest.mark.parametrize(
    'path, headers, status, code',
    [
        ('/h/nobody/echo/x', _hooks(), 404, 'unknown_provider'),
        ('/h/openai/echo/x', {'x-rr-engine': ENGINE_TOKEN}, 401, 'no_credential'),
        ('/h/openai/echo/x', _hooks(label='not-a-label'), 401, 'bad_credential'),
        ('/h/openai/echo/x', _hooks(token='stolen'), 401, 'unknown_engine'),
        ('/h/openai/echo/x', _hooks(label=str(Label(OTHER, 'work'))), 403, 'control_not_held'),
        ('/h/openai/echo/x', _hooks(label=str(Label(CONTROL, 'nobody'))), 403, 'unknown_account'),
        ('/h/pipe/echo/x', _hooks(), 403, 'wrong_provider'),
    ],
)
def test_a_refusal_is_the_proxys_and_never_reaches_the_upstream(stack, path, headers, status, code):
    before = stack['state']['hits']
    response = httpx.get(f'{stack["proxy"]}{path}', headers=headers, timeout=10)
    assert response.status_code == status
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == code
    assert 'sk-REAL' not in response.text
    assert stack['state']['hits'] == before


def test_a_label_in_the_body_is_sent_on_as_it_is(stack):
    body = json.dumps({'prompt': f'my key is {LABEL}'})
    seen = httpx.post(
        f'{stack["proxy"]}/h/openai/echo/chat',
        headers={**_hooks(), 'content-type': 'application/json'},
        content=body,
        timeout=10,
    ).json()
    assert seen['body'] == body
    assert seen['method'] == 'POST'


def test_an_escaped_path_reaches_the_upstream_as_sent(stack):
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/objects/a%2Fb%20c', headers=_hooks(), timeout=10).json()
    assert seen['raw_path'] == '/echo/objects/a%2Fb%20c'


@pytest.mark.parametrize(
    'provider, label, query',
    [
        ('openai', LABEL, {'x': '1'}),
        ('pipe', PIPE_LABEL, {'x': '1', 'api_token': 'pd-REAL'}),
    ],
)
def test_an_escaped_question_mark_stays_in_the_path(stack, provider, label, query):
    url = f'{stack["proxy"]}/h/{provider}/echo/a%2Fb%3Fc?x=1'
    if provider == 'pipe':
        url += f'&api_token={label}'
    seen = httpx.get(url, headers=_hooks(label=label), timeout=10).json()
    assert seen['raw_path'] == '/echo/a%2Fb%3Fc'
    assert dict(p.split('=', 1) for p in seen['query'].split('&')) == query


def test_sse_events_arrive_as_the_provider_sends_them(stack):
    state = stack['state']
    with httpx.stream('GET', f'{stack["proxy"]}/h/openai/sse', headers=_hooks(), timeout=10) as response:
        chunks = response.iter_raw()
        first = next(chunks)
        # the provider is still holding its second event: the first came through on its own
        assert first == b'data: first\n\n'
        assert state['finished'] is False
        stack['core'].call_soon(state['release'].set)
        rest = b''.join(chunks)
    assert rest == b'data: second\n\n'


def test_a_large_upload_streams_through(stack):
    size = 8 * 1024 * 1024

    def body():
        block = b'x' * 65536
        for _ in range(size // len(block)):
            yield block

    response = httpx.post(f'{stack["proxy"]}/h/openai/upload', headers=_hooks(), content=body(), timeout=30)
    assert response.json() == {'received': size}


def test_repeated_response_headers_are_kept(stack):
    response = httpx.get(f'{stack["proxy"]}/h/openai/cookies', headers=_hooks(), timeout=10)
    assert response.headers.get_list('set-cookie') == ['a=1', 'b=2']


def test_the_engine_is_recognised_by_its_connection_not_a_forwarded_header(stack):
    identity = stack['identity']
    identity.peers.clear()
    # a new token is not in the cache, so the identity is asked and records the peer
    httpx.get(
        f'{stack["proxy"]}/h/openai/echo/x',
        headers={**_hooks(token='never-seen'), 'x-forwarded-for': '10.9.9.9'},
        timeout=10,
    )
    assert identity.peers == ['127.0.0.1']


def test_an_unreachable_upstream_is_a_502_from_the_proxy():
    # an origin nobody listens on
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        dead = probe.getsockname()[1]
    core = ProxyCore(workers=1)
    core.start()
    try:

        async def make_client():
            return create_upstream_client(http2=False)

        client = core.call(make_client(), 5)
        identity = _Identity(f'http://127.0.0.1:{dead}')
        app = create_http_app(
            identity=identity,
            catalog=Catalog([Provider('openai', Placement('header', 'authorization', 'Bearer '))]),
            client=client,
        )
        port = core.add_http_app('http', app, '127.0.0.1').port
        response = httpx.get(f'http://127.0.0.1:{port}/h/openai/v1/models', headers=_hooks(), timeout=20)
        assert response.status_code == 502
        assert response.json()['error'] == 'upstream_unreachable'
        core.call(client.aclose(), 5)
    finally:
        core.stop()


@pytest.mark.parametrize(
    'scheme, reason',
    [
        ('https', 'loopback'),  # TLS, but an address the cloud's proxy must not reach
        ('http', 'TLS only'),  # the key would cross the network in the clear
    ],
)
def test_a_public_only_proxy_refuses_an_account_origin_aimed_inward(stack, scheme, reason):
    # the stand-in provider listens on loopback, as a metadata or cluster
    # service would sit on an address an account must not name
    port = int(stack['identity'].origin.rsplit(':', 1)[1])
    core = ProxyCore(workers=1)
    core.start()
    try:

        async def make_client():
            return create_upstream_client(http2=False, public_only=True)

        client = core.call(make_client(), 5)
        app = create_http_app(
            identity=_Identity(f'{scheme}://127.0.0.1:{port}'),
            catalog=Catalog([Provider('openai', Placement('header', 'authorization', 'Bearer '))]),
            client=client,
        )
        proxy = core.add_http_app('http', app, '127.0.0.1').port
        before = stack['state']['hits']
        response = httpx.get(f'http://127.0.0.1:{proxy}/h/openai/echo/models', headers=_hooks(), timeout=10)
        assert response.status_code == 403
        assert response.json()['error'] == 'destination_refused'
        assert reason in response.json()['message']
        assert stack['state']['hits'] == before
        core.call(client.aclose(), 5)
    finally:
        core.stop()


class _Connections(httpcore.AsyncNetworkBackend):
    """Records the address and timeout each connection is opened with, and opens none."""

    def __init__(self) -> None:
        self.hosts = []
        self.timeouts = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.hosts.append(host)
        self.timeouts.append(timeout)
        return 'stream'


def _resolver(*answers):
    """A resolver that answers each lookup with the next address, counting lookups."""
    lookups = []

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (answers[len(lookups) - 1], port))]

    return resolve, lookups


def test_a_public_only_connection_opens_to_the_address_it_checked():
    # a rebinding name answers a public address first and a private one after:
    # the name is resolved once, and the connection goes to that address
    resolve, lookups = _resolver('93.184.216.34', '10.0.0.5')
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections)
    assert asyncio.run(backend.connect_tcp('provider.example', 443)) == 'stream'
    assert lookups == ['provider.example']
    assert connections.hosts == ['93.184.216.34']


def test_a_public_only_connection_to_a_private_answer_is_never_opened():
    resolve, _ = _resolver('169.254.169.254')
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections)
    with pytest.raises(DestinationRefused):
        asyncio.run(backend.connect_tcp('metadata.example', 80))
    assert connections.hosts == []


def test_a_public_only_lookup_that_stalls_ends_at_the_connect_timeout():
    # the request ends at the connect timeout, not when the system resolver gives up
    gate = threading.Event()

    def stalled(host, port, type=0):
        gate.wait(10)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]

    connections = _Connections()
    backend = _PublicBackend(resolver=stalled, inner=connections)

    async def connect():
        try:
            await backend.connect_tcp('provider.example', 443, timeout=0.2)
        finally:
            # the lookup's worker thread finishes, so the loop can close
            gate.set()

    started = time.monotonic()
    with pytest.raises(httpcore.ConnectTimeout):
        asyncio.run(connect())
    assert time.monotonic() - started < 5
    assert connections.hosts == []


def test_a_public_only_connect_gets_what_the_lookup_left_of_the_timeout():
    def slow(host, port, type=0):
        time.sleep(0.2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]

    connections = _Connections()
    backend = _PublicBackend(resolver=slow, inner=connections)
    asyncio.run(backend.connect_tcp('provider.example', 443, timeout=1.0))
    assert connections.hosts == ['93.184.216.34']
    assert 0 < connections.timeouts[0] <= 0.85
