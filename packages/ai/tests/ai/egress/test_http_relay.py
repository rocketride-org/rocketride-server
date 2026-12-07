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
import gzip
import json
import socket
import threading
import time
import types
import zlib
from urllib.parse import parse_qs, urlencode

import httpcore
import httptools  # noqa: F401  (uvicorn's second parser, which PARSERS runs the stack under: missing, the run fails)
import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ai.connections import upstream as upstream_module
from ai.connections.upstream import _PublicBackend, create_upstream_client
from ai.egress import core as core_module
from ai.egress import http_relay
from ai.egress.core import ProxyCore
from ai.egress.credential_types import CredentialTypes
from ai.egress.destination import DestinationRefused
from ai.egress.flows import FLOWS, TokenFlow, register
from ai.egress.http_relay import create_http_app
from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.rules import parse_body_target
from ai.egress.task_identity import NOT_BOUND_REFUSAL
from ai.egress.usage import MAX_JSON

from .types_fixture import BEARER, bearer, fixture_schemas, kind, login, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
OTHER = 'fedcba9876543210fedcba9876543210'
LABEL = str(Label(CONTROL, 'work'))
PIPE_LABEL = str(Label(CONTROL, 'deals'))
RULED_PIPE_LABEL = str(Label(CONTROL, 'dealsruled'))
BOT_LABEL = str(Label(CONTROL, 'bot'))
STORE_LABEL = str(Label(CONTROL, 'store'))
ENGINE_TOKEN = 'engine-token-1'

#: The binding (a request's correlationId) the stand-in identity refuses: another holder's request (R396).
FOREIGN_BINDING = 'b' * 32

#: The connections' secrets: long enough for the relay to keep them out of response headers.
OPENAI_KEY = 'sk-REAL-openai-key'
PIPE_KEY = 'pd-REAL-pipe-key'
BOT_KEY = '123456:BOT-REAL-key'
STORE_KEY = 'qd-REAL-store-key'

#: A secret too short to search for inside a value: kept out of a response header it is the whole of, or a token of.
SHORT_KEY = 'sk-1234'

#: A secret with spaces, which a query placement writes with "+" and a path with "%20".
SPACED_KEY = 'pd REAL spaced key'

#: A secret no header can carry: httpx writes a header in ASCII.
ACCENTED_KEY = 'sk-clé-réelle'

#: Keys for a type whose rules judge the header its key goes in: only a live key, never a revoked one.
LIVE_KEY = 'live-REAL-key'
TEST_KEY = 'test-REAL-key'
REVOKED_KEY = 'live-revoked-REAL-key'

#: A short secret with a space, which a query placement writes as "ab+cd".
TINY_KEY = 'ab cd'

#: A short secret that is also an ordinary response header's value.
GZIP_KEY = 'gzip'

#: The types the stand-in identity's accounts are of, and one declared type it cannot serve.
TYPES = CredentialTypes(
    types_of(
        openai=bearer(),
        # a database login (E6): reached through its protocol's listener, never an HTTP path
        postgres=login('postgres'),
        pipe=kind([{'type': 'query', 'name': 'api_token', 'value': '$apikey'}]),
        # the same type once it gains a rule (one every request meets): the
        # control-character check comes with the rules, with no code of its own
        pipe_ruled=kind([{'type': 'query', 'name': 'api_token', 'value': '$apikey'}], allow=[{'url': '^/echo/'}]),
        # a key that goes in the path, as Telegram takes it
        tele=kind([{'type': 'url', 'value': '/bot$token'}], names=('url', 'token')),
        # a key in two headers and a plain field in the query
        multi=kind(
            [
                *BEARER,
                {'type': 'header', 'name': 'x-signing', 'value': 'sig=$signing'},
                {'type': 'query', 'name': 'project', 'value': '$project'},
            ],
            names=('url', 'apikey', 'signing', 'project'),
        ),
        # a store whose connection allows collections: Qdrant's rules, under the stand-in's /echo
        store=kind(
            [{'type': 'header', 'name': 'api-key', 'value': '$apikey'}],
            scoped=True,
            allow=[{'url': '^/echo/collections/($scopes)(/|$)'}, {'url': '^/echo/collections/?$', 'method': 'GET'}],
            deny=[{'url': '^/echo/collections/[^/]+/?$', 'method': 'DELETE'}],
        ),
        # a key in a header the type's own rules judge: a live key goes on, a revoked one never
        ruled=kind(
            [{'type': 'header', 'name': 'x-api-key', 'value': '$apikey'}],
            allow=[{'url': '^/echo/', 'header': {'x-api-key': '^live-'}}],
            deny=[{'header': {'x-api-key': '^live-revoked'}}],
        ),
        # The real Qdrant type, as the engine hands it over: its allow and deny rules over the
        # path (the grouped query, any escape after a collection) and its bodyTargets (a query's
        # lookups, a new collection's init_from). Its connection's origin carries the stand-in's
        # /echo as a base path, so the rules judge /collections/... as Qdrant would see it
        qdrant=fixture_schemas()['qdrant'],
        # rules on the Host the upstream is sent: the stand-in's own, and one it never is
        hosted=bearer(allow=[{'url': '^/echo/', 'header': {'host': '^127\\.0\\.0\\.1:[0-9]+$'}}]),
        elsewhere=bearer(allow=[{'url': '^/echo/', 'header': {'host': '^api\\.example$'}}]),
        # The real OpenAI-compatible type, as the engine hands it over: its key optional (a keyless local server)
        openai_compatible=fixture_schemas()['openai_compatible'],
        # a key that may be left out of the query
        optq=kind([{'type': 'query', 'name': 'key', 'value': '$apikey', 'optional': True}]),
    ),
    refused={'s3': 'Credential type s3 needs the aws-sigv4 signer, which the proxy does not have yet'},
)


class _Identity:
    """Knows one engine, which holds CONTROL; grants its accounts."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.peers = []
        self.bindings = []
        self.carriers = []
        self.hooked = []

    async def engine_for(self, token, peer):
        self.peers.append(peer)
        if token != ENGINE_TOKEN:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        if label.control != CONTROL:
            raise IdentityError(403, 'control_not_held', 'The calling engine does not hold that control')
        control, origin = label.control_id, self.origin
        accounts = {
            'work': Grant(control, 'work', 'openai', origin, {'apikey': OPENAI_KEY}),
            'deals': Grant(control, 'deals', 'pipe', origin, {'apikey': PIPE_KEY}),
            'dealsruled': Grant(control, 'dealsruled', 'pipe_ruled', origin, {'apikey': PIPE_KEY}),
            'bot': Grant(control, 'bot', 'tele', origin, {'token': BOT_KEY}),
            'multi': Grant(
                control, 'multi', 'multi', origin, {'apikey': OPENAI_KEY, 'signing': 'sig-REAL'}, (), {'project': 'p 7'}
            ),
            'partial': Grant(control, 'partial', 'multi', origin, {'apikey': OPENAI_KEY}),
            'store': Grant(control, 'store', 'store', origin, {'apikey': STORE_KEY}, (), {}, ('docs', 'My Notes')),
            'storepart': Grant(control, 'storepart', 'store', origin, {}, (), {}, ('docs',)),
            'short': Grant(control, 'short', 'openai', origin, {'apikey': SHORT_KEY}),
            'spaced': Grant(control, 'spaced', 'pipe', origin, {'apikey': SPACED_KEY}),
            'accented': Grant(control, 'accented', 'openai', origin, {'apikey': ACCENTED_KEY}),
            'live': Grant(control, 'live', 'ruled', origin, {'apikey': LIVE_KEY}),
            'testkey': Grant(control, 'testkey', 'ruled', origin, {'apikey': TEST_KEY}),
            'revoked': Grant(control, 'revoked', 'ruled', origin, {'apikey': REVOKED_KEY}),
            'tiny': Grant(control, 'tiny', 'pipe', origin, {'apikey': TINY_KEY}),
            'qd': Grant(control, 'qd', 'qdrant', f'{origin}/echo', {'apikey': STORE_KEY}, (), {}, ('a', 'b')),
            'gz': Grant(control, 'gz', 'openai', origin, {'apikey': GZIP_KEY}),
            'hosted': Grant(control, 'hosted', 'hosted', origin, {'apikey': OPENAI_KEY}),
            'elsewhere': Grant(control, 'elsewhere', 'elsewhere', origin, {'apikey': OPENAI_KEY}),
            # a local server's connection with no key, and one with a key
            'keyless': Grant(control, 'keyless', 'openai_compatible', origin, {}, (), {'url': origin}),
            'keyed': Grant(control, 'keyed', 'openai_compatible', origin, {'apikey': OPENAI_KEY}, (), {'url': origin}),
            'optqless': Grant(control, 'optqless', 'optq', origin, {}),
            'optqkey': Grant(control, 'optqkey', 'optq', origin, {'apikey': PIPE_KEY}),
        }
        if label.account not in accounts:
            raise IdentityError(403, 'unknown_account', 'No such account')
        return accounts[label.account]

    async def admits(self, engine, label):
        # The cache asks it before every grant (R396): it records the binding
        # each request named, and refuses the one the binding tests name
        self.bindings.append(engine.binding)
        self.carriers.append(engine.carrier)
        self.hooked.append(engine.hooked)
        if engine.binding == FOREIGN_BINDING:
            raise IdentityError(403, 'not_bound', NOT_BOUND_REFUSAL)


def _upstream(state):
    """A stand-in provider that reports what reached it."""
    app = FastAPI()

    @app.api_route('/echo/{rest:path}', methods=['GET', 'POST', 'PUT', 'DELETE'])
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
                # each header's bytes as they arrived, in hex
                'header_bytes': {k.decode('latin-1'): v.hex() for k, v in request.scope['headers']},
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

    @app.get('/leaky')
    async def leaky(request: Request):
        # an upstream that echoes the credential it was sent in a header
        response = Response('ok')
        response.raw_headers.append((b'x-debug-auth', request.headers.get('authorization', '').encode()))
        response.raw_headers.append((b'x-kept', b'plain'))
        return response

    @app.get('/reflect')
    async def reflect(request: Request):
        # an upstream that echoes what it was sent in its response headers:
        # each query parameter as x-reflect-<name>, and the query as it arrived
        response = Response('ok')
        for name, value in request.query_params.multi_items():
            response.raw_headers.append((f'x-reflect-{name}'.encode(), value.encode('latin-1')))
        response.raw_headers.append((b'x-query', request.scope['query_string']))
        return response

    @app.get('/gzipped')
    async def gzipped():
        # a compressed body, unreadable without its content-encoding
        state['hits'] += 1
        body = gzip.compress(b'{"ok": true}')
        return Response(body, media_type='application/json', headers={'content-encoding': 'gzip'})

    @app.api_route('/{rest:path}', methods=['GET', 'POST', 'DELETE'])
    async def anything(request: Request, rest: str):
        # a path with a key in it (Telegram's /bot<key>/...); a redirect on it
        # points under the key, at the key's root (its query kept), or runs
        # on inside the key's own segment
        state['hits'] += 1
        raw = request.scope['raw_path'].decode('latin-1')
        query = request.scope['query_string'].decode('latin-1')
        if raw.endswith('/redirect-me'):
            return Response(status_code=302, headers={'location': raw.replace('/redirect-me', '/after')})
        if raw.endswith('/redirect-root'):
            root = raw[: -len('/redirect-root')] + (f'?{query}' if query else '')
            return Response(status_code=302, headers={'location': root})
        if raw.endswith('/redirect-glued'):
            return Response(status_code=302, headers={'location': raw[: -len('/redirect-glued')] + 'abc'})
        return JSONResponse({'raw_path': raw, 'query': query})

    return app


#: uvicorn's HTTP parsers. The proxy serves with h11 (ProxyCore.add_http_app
#: pins it, R310); the two hand the app different paths for a raw "#", and every
#: test through the stack still runs under each, so the relay holds under both
#: should the pin ever go.
PARSERS = ('h11', 'httptools')


def _serve(core, name, app, parser):
    """
    Serve an app on the core as ``ProxyCore.add_http_app`` does, with uvicorn's HTTP parser pinned.

    Args:
        core: The proxy core.
        name: What the listener serves.
        app: The ASGI app.
        parser: ``h11`` or ``httptools``.

    Returns:
        The listener.
    """

    class Pinned(core_module._ServerLoggingConfig):
        """The core's uvicorn configuration, its parser pinned."""

        def __init__(self, *args, **kwargs):
            """Build the configuration with ``http`` set to the parser, in place of the core's own."""
            super().__init__(*args, **{**kwargs, 'http': parser})

    # The configuration is built inside add_http_app, so the pin lasts only that call
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(core_module, '_ServerLoggingConfig', Pinned)
        return core.add_http_app(name, app, '127.0.0.1')


@pytest.fixture(scope='module', params=PARSERS)
def stack(request):
    parser = request.param
    core = ProxyCore(workers=4, name='egress-relay-test')
    core.start()
    state = {'hits': 0, 'finished': False}

    async def make_event():
        return asyncio.Event()

    state['release'] = core.call(make_event(), 5)
    upstream = core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    origin = f'http://127.0.0.1:{upstream.port}'

    identity = _Identity(origin)

    async def make_client():
        return create_upstream_client(http2=False)

    client = core.call(make_client(), 5)
    app = create_http_app(identity=CachedIdentity(identity), types=TYPES, client=client)
    proxy = _serve(core, 'http', app, parser)
    try:
        yield {
            'core': core,
            'state': state,
            'identity': identity,
            'proxy': f'http://127.0.0.1:{proxy.port}',
            'parser': parser,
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
    assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'
    for gone in ('x-rr-credential', 'x-rr-engine', 'x-api-key'):
        assert gone not in seen['headers']
    assert seen['headers']['x-custom'] == 'kept'
    assert seen['raw_path'] == '/echo/models'


def test_the_binding_reaches_the_identity_and_never_the_upstream(stack):
    # R396: the request's x-rr-binding is what the identity checks the label
    # against; like the label and the token it is the proxy's, never the provider's
    stack['identity'].bindings.clear()
    headers = {**_hooks(), 'x-rr-binding': 'a' * 32}
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=headers, timeout=10).json()
    assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'
    assert 'x-rr-binding' not in seen['headers']
    assert stack['identity'].bindings == ['a' * 32]
    # the request's carrier is the type its path names (R396)
    assert stack['identity'].carriers[-1] == 'openai'

    # with no binding part, the identity is asked about an unhooked request ('', not hooked)
    stack['identity'].bindings.clear()
    stack['identity'].hooked.clear()
    httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=_hooks(), timeout=10)
    assert (stack['identity'].bindings, stack['identity'].hooked) == ([''], [False])


@pytest.mark.parametrize(
    ('sent', 'binding', 'hooked'),
    [
        pytest.param({'x-rr-binding': 'a' * 32}, 'a' * 32, True, id='bound'),
        pytest.param({'x-rr-binding': '-'}, '', True, id='explicit-none'),
        pytest.param({}, '', False, id='no-part'),
    ],
)
def test_the_prefixed_route_maps_each_binding_part_to_its_state(stack, sent, binding, hooked):
    # R396: a binding, the explicit none (a hook outside any request) and no part (unhooked) reach the identity apart
    identity = stack['identity']
    identity.bindings.clear()
    identity.hooked.clear()
    response = httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers={**_hooks(), **sent}, timeout=10)
    assert response.status_code == 200
    assert (identity.bindings, identity.hooked) == ([binding], [hooked])
    # the marker is the proxy's, never the provider's
    assert 'x-rr-binding' not in response.json()['headers']


def test_a_label_inside_another_holders_binding_is_refused_even_from_the_cache(stack):
    # R396: the grant for this label is cached by the request before; the
    # binding is asked again, so another holder's request is refused all the same
    hits = stack['state']['hits']
    httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=_hooks(), timeout=10)
    response = httpx.get(
        f'{stack["proxy"]}/h/openai/echo/models', headers={**_hooks(), 'x-rr-binding': FOREIGN_BINDING}, timeout=10
    )
    assert response.status_code == 403
    assert response.json() == {'error': 'not_bound', 'message': NOT_BOUND_REFUSAL}
    assert stack['state']['hits'] == hits + 1


@pytest.mark.parametrize('binding', ['has/slash', 'has~tilde', 'x' * 65])
def test_a_malformed_binding_is_a_401(stack, binding):
    response = httpx.get(
        f'{stack["proxy"]}/h/openai/echo/models', headers={**_hooks(), 'x-rr-binding': binding}, timeout=10
    )
    assert (response.status_code, response.json()['error']) == (401, 'bad_credential')


def test_a_header_byte_outside_ascii_reaches_the_upstream_as_the_engine_sent_it(stack):
    # "café" as one latin-1 byte per character: the server reads it as latin-1,
    # and the relay sends those same bytes on rather than failing to write them
    sent = 'café; ÿ'.encode('latin-1')
    response = httpx.get(f'{stack["proxy"]}/h/openai/echo/x', headers={**_hooks(), 'x-accent': sent}, timeout=10)
    assert response.status_code == 200
    seen = response.json()
    assert seen['header_bytes']['x-accent'] == sent.hex()
    assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'


def test_a_client_with_no_hook_carries_the_label_in_the_providers_slot(stack):
    headers = {'authorization': f'Bearer {LABEL}', 'x-rr-engine': ENGINE_TOKEN}
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/models', headers=headers, timeout=10).json()
    assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'


def test_a_query_slot_carries_the_label_in_and_the_key_out(stack):
    url = f'{stack["proxy"]}/h/pipe/echo/deals?start=0&api_token={PIPE_LABEL}'
    seen = httpx.get(url, headers={'x-rr-engine': ENGINE_TOKEN}, timeout=10).json()
    assert dict(p.split('=', 1) for p in seen['query'].split('&')) == {'start': '0', 'api_token': PIPE_KEY}


@pytest.mark.parametrize(
    'path, headers, status, code',
    [
        ('/h/nobody/echo/x', _hooks(), 404, 'unknown_provider'),
        ('/h/postgres/echo/x', _hooks(), 400, 'login_type'),
        ('/h/openai/echo/x', {'x-rr-engine': ENGINE_TOKEN}, 401, 'no_credential'),
        ('/h/openai/echo/x', _hooks(label='not-a-label'), 401, 'bad_credential'),
        ('/h/openai/echo/x', _hooks(token='stolen'), 401, 'unknown_engine'),
        ('/h/openai/echo/x', _hooks(label=str(Label(OTHER, 'work'))), 403, 'control_not_held'),
        ('/h/openai/echo/x', _hooks(label=str(Label(CONTROL, 'nobody'))), 403, 'unknown_account'),
        ('/h/pipe/echo/x', _hooks(), 403, 'wrong_provider'),
        ('/h/s3/echo/x', _hooks(), 403, 'unsupported_credential_type'),
        ('/h/multi/echo/x', _hooks(label=str(Label(CONTROL, 'partial'))), 403, 'credential_incomplete'),
        ('/h/store/echo/collections/secret/points', _hooks(label=STORE_LABEL), 403, 'request_not_allowed'),
    ],
)
def test_a_refusal_is_the_proxys_and_never_reaches_the_upstream(stack, path, headers, status, code):
    before = stack['state']['hits']
    response = httpx.get(f'{stack["proxy"]}{path}', headers=headers, timeout=10)
    assert response.status_code == status
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == code
    assert OPENAI_KEY not in response.text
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
        ('pipe', PIPE_LABEL, {'x': '1', 'api_token': PIPE_KEY}),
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


# ==== Where the type puts the credential ==================================================


def test_secret_and_plain_fields_go_into_every_placement_the_type_names(stack):
    label = str(Label(CONTROL, 'multi'))
    seen = httpx.get(f'{stack["proxy"]}/h/multi/echo/x?q=1', headers=_hooks(label=label), timeout=10).json()
    assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'
    assert seen['headers']['x-signing'] == 'sig=sig-REAL'
    assert parse_qs(seen['query']) == {'q': ['1'], 'project': ['p 7']}


def test_a_field_the_connection_lacks_is_named_never_a_value(stack):
    response = httpx.get(f'{stack["proxy"]}/h/multi/echo/x', headers=_hooks(label=str(Label(CONTROL, 'partial'))))
    assert 'signing' in response.json()['message'] and OPENAI_KEY not in response.text


def test_a_key_no_header_can_carry_is_refused_before_anything_is_sent(stack):
    # httpx writes a header in ASCII: the key is refused here, never failed at the send
    before = stack['state']['hits']
    label = str(Label(CONTROL, 'accented'))
    response = httpx.get(f'{stack["proxy"]}/h/openai/echo/x', headers=_hooks(label=label), timeout=10)
    assert response.status_code == 403
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == 'unsupported_credential'
    assert 'sk-cl' not in response.text
    assert stack['state']['hits'] == before


@pytest.mark.parametrize('value', ['sk-clé', 'sk-\x7f', 'sk-\x01', 'sk-\x0b', 'sk-\x00', 'sk-\r\nx-evil: 1'])
def test_a_header_value_outside_tab_and_printable_ascii_is_refused(value):
    grant = Grant(CONTROL, 'work', 'openai', 'https://api.example', {'apikey': value})
    with pytest.raises(http_relay.Refused) as refused:
        http_relay.render_auth(TYPES.get('openai'), grant)
    assert refused.value.code == 'unsupported_credential' and value not in str(refused.value)


# ==== An optional placement: a keyless connection =========================================

KEYLESS_LABEL = str(Label(CONTROL, 'keyless'))
KEYED_LABEL = str(Label(CONTROL, 'keyed'))


def test_a_keyless_connection_reaches_the_upstream_with_no_authorization_header(stack):
    seen = httpx.get(
        f'{stack["proxy"]}/h/openai_compatible/echo/v1/models', headers=_hooks(label=KEYLESS_LABEL), timeout=10
    ).json()
    assert 'authorization' not in seen['headers']
    assert seen['raw_path'] == '/echo/v1/models'
    for gone in ('x-rr-credential', 'x-rr-engine'):
        assert gone not in seen['headers']


def test_a_keyless_connection_sends_no_authorization_even_when_the_node_sends_its_own(stack):
    # The node's SDK insists on a key and sends a stand-in: the relay drops it as a credential-shaped
    # header, and the optional placement writes nothing in its place, so the upstream sees neither
    headers = {**_hooks(label=KEYLESS_LABEL), 'Authorization': 'Bearer placeholder'}
    seen = httpx.get(f'{stack["proxy"]}/h/openai_compatible/echo/v1/models', headers=headers, timeout=10).json()
    assert 'authorization' not in seen['headers']
    assert 'placeholder' not in json.dumps(seen)


def test_a_keyless_connection_carries_no_label_upstream_from_a_client_with_no_hook(stack):
    # A client with no hook puts the label where the key goes: read there, and never sent on
    headers = {'authorization': f'Bearer {KEYLESS_LABEL}', 'x-rr-engine': ENGINE_TOKEN}
    seen = httpx.get(f'{stack["proxy"]}/h/openai_compatible/echo/v1/models', headers=headers, timeout=10).json()
    assert 'authorization' not in seen['headers']
    assert KEYLESS_LABEL not in json.dumps(seen)


def test_a_connection_with_a_key_sends_it_as_a_bearer_token(stack):
    for sent in (_hooks(label=KEYED_LABEL), {**_hooks(label=KEYED_LABEL), 'authorization': 'Bearer placeholder'}):
        seen = httpx.get(f'{stack["proxy"]}/h/openai_compatible/echo/v1/models', headers=sent, timeout=10).json()
        assert seen['headers']['authorization'] == f'Bearer {OPENAI_KEY}'


def test_an_optional_query_placement_left_out_drops_the_nodes_own_value_in_its_slot(stack):
    label = str(Label(CONTROL, 'optqless'))
    seen = httpx.get(f'{stack["proxy"]}/h/optq/echo/x?key={label}&q=1', headers=_hooks(label=label), timeout=10).json()
    assert parse_qs(seen['query']) == {'q': ['1']}

    # With a key, it goes in the slot
    label = str(Label(CONTROL, 'optqkey'))
    seen = httpx.get(f'{stack["proxy"]}/h/optq/echo/x?key={label}&q=1', headers=_hooks(label=label), timeout=10).json()
    assert parse_qs(seen['query']) == {'q': ['1'], 'key': [PIPE_KEY]}


@pytest.mark.parametrize('secrets, fields', [({}, {}), ({'apikey': ''}, {}), ({}, {'apikey': ''})])
def test_an_optional_placement_whose_field_is_missing_or_empty_renders_nothing(secrets, fields):
    grant = Grant(CONTROL, 'keyless', 'openai_compatible', 'http://127.0.0.1:11434', secrets, (), fields)
    assert http_relay.render_auth(TYPES.get('openai_compatible'), grant) == http_relay.Rendered()

    # One that is not optional is still refused for the field it lacks
    with pytest.raises(http_relay.Refused) as refused:
        http_relay.render_auth(TYPES.get('openai'), Grant(CONTROL, 'work', 'openai', 'https://api.example', {}))
    assert refused.value.code == 'credential_incomplete'


def test_a_header_value_of_tab_and_printable_ascii_is_carried():
    value = 'sk-\tA z~!'
    grant = Grant(CONTROL, 'work', 'openai', 'https://api.example', {'apikey': value})
    assert http_relay.render_auth(TYPES.get('openai'), grant).headers == (('authorization', f'Bearer {value}'),)


def test_a_key_in_the_path_goes_where_the_type_puts_it(stack):
    # the hook carries the label; the node's path is its own
    seen = httpx.get(f'{stack["proxy"]}/h/tele/sendMessage', headers=_hooks(label=BOT_LABEL), timeout=10).json()
    assert seen['raw_path'] == f'/bot{BOT_KEY}/sendMessage'

    # a client with no hook puts the label where the key goes, as a Telegram client builds its URL
    url = f'{stack["proxy"]}/h/tele/bot{BOT_LABEL}/getMe'
    seen = httpx.get(url, headers={'x-rr-engine': ENGINE_TOKEN}, timeout=10).json()
    assert seen['raw_path'] == f'/bot{BOT_KEY}/getMe'


def test_a_redirect_under_the_key_in_the_path_comes_back_without_it(stack):
    response = httpx.get(f'{stack["proxy"]}/h/tele/redirect-me', headers=_hooks(label=BOT_LABEL), timeout=10)
    assert response.status_code == 302
    assert response.headers['location'] == '/h/tele/after'
    assert BOT_KEY not in str(response.headers)


@pytest.mark.parametrize('query, location', [('', '/h/tele/'), ('?page=2', '/h/tele/?page=2')])
def test_a_redirect_to_the_keys_own_root_comes_back_to_the_types_root(stack, query, location):
    response = httpx.get(f'{stack["proxy"]}/h/tele/redirect-root{query}', headers=_hooks(label=BOT_LABEL), timeout=10)
    assert response.status_code == 302
    assert response.headers['location'] == location
    assert BOT_KEY not in str(response.headers)

    # the relay's route takes it: followed, it reaches the key's root
    seen = httpx.get(f'{stack["proxy"]}{location}', headers=_hooks(label=BOT_LABEL), timeout=10).json()
    assert seen['raw_path'] == f'/bot{BOT_KEY}/' and seen['query'] == query.lstrip('?')


@pytest.mark.parametrize(
    'value, location',
    [
        ('/botKEY', '/h/tele/'),
        ('/botKEY?x=1', '/h/tele/?x=1'),
        ('/botKEY#top', '/h/tele/#top'),
        # below the root, and off it, as before
        ('/botKEY/', '/h/tele/'),
        ('/botKEY/after?x=1', '/h/tele/after?x=1'),
        ('/elsewhere', '/h/tele/elsewhere'),
        ('/', '/h/tele/'),
    ],
)
def test_a_root_relative_redirect_keeps_the_routes_slash(value, location):
    assert http_relay._rewrite_location(value, 'https://api.example', 'tele', 'http://proxy/', '/botKEY') == location


@pytest.mark.parametrize(
    'value, location',
    [
        # R98 item 35: the default port named is the same origin
        ('https://api.example:443/v1/next', 'http://proxy/h/tele/v1/next'),
        ('//api.example:443/v1/next', 'http://proxy/h/tele/v1/next'),
        ('https://API.Example:443/v1/next?x=1', 'http://proxy/h/tele/v1/next?x=1'),
        ('https://api.example/v1/next', 'http://proxy/h/tele/v1/next'),
        # another port, scheme or host is another origin: as it came
        ('https://api.example:8443/v1/next', 'https://api.example:8443/v1/next'),
        ('http://api.example:443/v1/next', 'http://api.example:443/v1/next'),
        ('http://api.example/v1/next', 'http://api.example/v1/next'),
        ('https://api.example.evil:443/v1/next', 'https://api.example.evil:443/v1/next'),
        # an explicit port 0 is port 0, never the scheme's default (CodeRabbit on #3661)
        ('https://api.example:0/v1/next', 'https://api.example:0/v1/next'),
        ('//api.example:0/v1/next', '//api.example:0/v1/next'),
        # userinfo is never the origin's, and a port that does not parse is relayed as it came
        ('https://user@api.example:443/v1/next', 'https://user@api.example:443/v1/next'),
        ('https://api.example:44x3/v1/next', 'https://api.example:44x3/v1/next'),
    ],
)
def test_a_redirect_is_on_the_origin_by_scheme_host_and_effective_port(value, location):
    assert http_relay._rewrite_location(value, 'https://api.example', 'tele', 'http://proxy/') == location


def test_an_origin_naming_its_default_port_matches_a_redirect_that_leaves_it_out():
    location = http_relay._rewrite_location(
        'https://api.example/v1/next', 'https://api.example:443', 'tele', 'http://proxy/'
    )
    assert location == 'http://proxy/h/tele/v1/next'


def test_an_origin_naming_port_0_is_not_its_schemes_default_port():
    # the default stands only for a port left out, on the origin's side too
    for value in ('https://api.example/v1/next', 'https://api.example:443/v1/next'):
        assert http_relay._rewrite_location(value, 'https://api.example:0', 'tele', 'http://proxy/') == value
    assert (
        http_relay._rewrite_location('https://api.example:0/v1/next', 'https://api.example:0', 'tele', 'http://proxy/')
        == 'http://proxy/h/tele/v1/next'
    )


@pytest.mark.parametrize(
    'value',
    [
        '/botKEYabc',
        '/botKEYabc/x?y=1',
        'https://api.example/botKEYabc',
        '//api.example/botKEYabc',
        'https://api.example:443/botKEYabc',
    ],
)
def test_a_redirect_that_runs_on_inside_the_keys_segment_is_dropped(value):
    # /bot<key>abc is under no path of the proxy's: never glued onto /h/<type>
    assert http_relay._rewrite_location(value, 'https://api.example', 'tele', 'http://proxy/', '/botKEY') is None


def test_a_redirect_into_the_keys_own_segment_reaches_the_engine_without_its_location(stack):
    response = httpx.get(f'{stack["proxy"]}/h/tele/redirect-glued', headers=_hooks(label=BOT_LABEL), timeout=10)
    assert response.status_code == 302
    assert 'location' not in response.headers
    assert BOT_KEY not in str(response.headers)


def test_a_response_header_echoing_the_key_never_reaches_the_engine(stack):
    response = httpx.get(f'{stack["proxy"]}/h/openai/leaky', headers=_hooks(), timeout=10)
    assert 'x-debug-auth' not in response.headers and response.headers['x-kept'] == 'plain'
    assert OPENAI_KEY not in str(response.headers)


def test_a_short_key_echoed_whole_or_as_a_token_never_reaches_the_engine(stack):
    label = str(Label(CONTROL, 'short'))
    # the stand-in echoes the authorization it was sent: the key is a token of "Bearer <key>"
    response = httpx.get(f'{stack["proxy"]}/h/openai/leaky', headers=_hooks(label=label), timeout=10)
    assert 'x-debug-auth' not in response.headers and response.headers['x-kept'] == 'plain'

    # whole, a token among spaces, commas and semicolons, a cookie's value or
    # a query parameter's: dropped. Inside a longer token, where a short value
    # turns up by chance: kept
    sent = {
        'whole': SHORT_KEY,
        'listed': f'a, {SHORT_KEY}; b',
        'cookie': f'api_key={SHORT_KEY}; Path=/',
        'param': f'/cb?state=1&token={SHORT_KEY}',
        'inside': f'req-{SHORT_KEY}-9',
        'plain': 'ok',
    }
    response = httpx.get(
        f'{stack["proxy"]}/h/openai/reflect?{urlencode(sent)}', headers=_hooks(label=label), timeout=10
    )
    for dropped in ('whole', 'listed', 'cookie', 'param'):
        assert f'x-reflect-{dropped}' not in response.headers
    assert response.headers['x-reflect-inside'] == f'req-{SHORT_KEY}-9'
    assert response.headers['x-reflect-plain'] == 'ok'


def test_a_short_key_echoed_as_a_query_parameter_never_reaches_the_engine(stack):
    # the relay writes "ab cd" into the query as api_token=ab+cd; the upstream
    # echoes its query, where the key's form is the value of a parameter
    label = str(Label(CONTROL, 'tiny'))
    response = httpx.get(f'{stack["proxy"]}/h/pipe/reflect?x=1', headers=_hooks(label=label), timeout=10)
    assert response.status_code == 200
    assert 'x-query' not in response.headers and 'x-reflect-api_token' not in response.headers
    assert response.headers['x-reflect-x'] == '1'


def test_a_key_in_a_header_the_body_needs_withholds_the_response(stack):
    # a key of "gzip" is the response's content-encoding: dropping that header
    # would relay a compressed body as if plain, so the response is withheld whole
    before = stack['state']['hits']
    label = str(Label(CONTROL, 'gz'))
    response = httpx.get(f'{stack["proxy"]}/h/openai/gzipped', headers=_hooks(label=label), timeout=10)
    assert stack['state']['hits'] == before + 1
    assert response.status_code == 502
    assert response.headers['x-rr-proxy'] == 'refused'
    assert response.json()['error'] == 'response_withheld'
    assert 'content-encoding' not in response.json()['message']

    # the same response to a key that is in none of its headers is relayed as sent
    response = httpx.get(f'{stack["proxy"]}/h/openai/gzipped', headers=_hooks(), timeout=10)
    assert response.status_code == 200
    assert response.headers['content-encoding'] == 'gzip' and response.json() == {'ok': True}


def test_a_key_echoed_as_its_query_placement_wrote_it_never_reaches_the_engine(stack):
    # the relay writes the key into the query with "+" for each space: an
    # upstream that echoes its query sends that form back, which is neither
    # the key as written nor its path form (%20)
    label = str(Label(CONTROL, 'spaced'))
    response = httpx.get(f'{stack["proxy"]}/h/pipe/reflect?x=1', headers=_hooks(label=label), timeout=10)
    assert response.status_code == 200
    assert 'x-query' not in response.headers and 'x-reflect-api_token' not in response.headers
    assert response.headers['x-reflect-x'] == '1'
    assert SPACED_KEY.replace(' ', '+') not in str(response.headers)


@pytest.mark.parametrize(
    'secret, value, found',
    [
        # a long secret, anywhere in a value, in each form it travels in
        (OPENAI_KEY, f'Bearer {OPENAI_KEY}', True),
        (OPENAI_KEY, f'id={OPENAI_KEY}x', True),
        (SPACED_KEY, 'api_token=pd+REAL+spaced+key&x=1', True),
        (SPACED_KEY, '/pd%20REAL%20spaced%20key/x', True),
        (SPACED_KEY, 'pd REAL', False),
        # a short one, whole or as a token, in each form
        (SHORT_KEY, SHORT_KEY, True),
        (SHORT_KEY, f' {SHORT_KEY} ', True),
        (SHORT_KEY, f'Bearer {SHORT_KEY}', True),
        (SHORT_KEY, f'a,{SHORT_KEY};b', True),
        ('ab cd', 'ab+cd', True),
        ('ab cd', 'x, ab%20cd', True),
        ('ab cd', 'ab cd', True),
        # a cookie's value and a query parameter's are tokens too
        ('1234567', 'api_key=1234567; Path=/', True),
        ('ab cd', 'x=ab+cd', True),
        (SHORT_KEY, f'https://cb.example/done?state=1&token={SHORT_KEY}', True),
        # a short base64 form keeps its padding, echoed whole or assigned (CodeRabbit #3741 round 3, 4812701627)
        ('ab', 'Basic YWI=', True),
        ('ab', 'x-echo=YWI=; Path=/', True),
        # never inside a longer token
        (SHORT_KEY, f'req-{SHORT_KEY}', False),
        (SHORT_KEY, f'req-{SHORT_KEY}-9', False),
        (SHORT_KEY, f'{SHORT_KEY}5', False),
        ('1234567', 'api_key=12345678; Path=/', False),
        ('ab', 'Basic YWIx', False),
        # an empty secret matches nothing
        ('', '', False),
        ('', 'a, , b', False),
        # a secret's UTF-8 bytes, as a header read as latin-1 holds them
        ('clé-REAL-key', 'echo clé-REAL-key'.encode('utf-8').decode('latin-1'), True),
    ],
)
def test_a_response_header_holding_a_secret_is_found(secret, value, found):
    texts = http_relay.secret_texts(Grant(CONTROL, 'work', 'openai', 'https://api.example', {'apikey': secret}))
    assert texts.found_in(value) is found


# ==== What the type allows ================================================================


@pytest.mark.parametrize(
    'method, path',
    [
        ('GET', '/echo/collections/docs/points'),
        ('POST', '/echo/collections/docs/points/search'),
        ('GET', '/echo/collections/My%20Notes'),  # a target as a client escapes it
        ('GET', '/echo/collections'),
        ('DELETE', '/echo/collections/docs/points'),
    ],
)
def test_a_request_within_the_grants_targets_goes_on_with_the_key(stack, method, path):
    response = httpx.request(method, f'{stack["proxy"]}/h/store{path}', headers=_hooks(label=STORE_LABEL), timeout=10)
    assert response.status_code == 200
    seen = response.json()
    assert seen['raw_path'] == path and seen['headers']['api-key'] == STORE_KEY


@pytest.mark.parametrize(
    'method, path',
    [
        ('GET', '/echo/collections/secret/points'),  # a collection the grant does not hold
        ('GET', '/echo/collections/doc/points'),  # a prefix of one
        ('DELETE', '/echo/collections/docs'),  # deny wins over the allow rule that matches
        ('DELETE', '/echo/collections'),  # listing is GET only
        ('GET', '/echo/other'),  # nothing in the allow list
        ('GET', '/echo/collections/docs%2F..%2Fsecret/points'),  # an escaped "/"
        ('GET', '/echo/collections/docs/%2e%2e/secret/points'),  # an escaped dot segment
        ('GET', '/echo/collections//secret'),  # an empty segment
    ],
)
def test_a_request_the_types_rules_refuse_never_reaches_the_upstream(stack, method, path):
    before = stack['state']['hits']
    response = httpx.request(method, f'{stack["proxy"]}/h/store{path}', headers=_hooks(label=STORE_LABEL), timeout=10)
    assert response.status_code == 403
    assert response.json()['error'] == 'request_not_allowed'
    # the refusal names the type, never the path, a target or the key
    assert 'secret' not in response.json()['message'] and 'docs' not in response.json()['message']
    assert STORE_KEY not in response.text
    assert stack['state']['hits'] == before


@pytest.mark.parametrize('term', ['Acme%09Corp', 'Acme%0ACorp'])
def test_an_unruled_types_query_holding_a_control_character_goes_on_byte_for_byte(stack, term):
    # Pipedrive's search tools send the model's term as it is; no rule runs on an
    # unruled type, so there is nothing a decoded tab or newline could slip past
    url = f'{stack["proxy"]}/h/pipe/echo/deals/search?term={term}&api_token={PIPE_LABEL}'
    response = httpx.get(url, headers={'x-rr-engine': ENGINE_TOKEN}, timeout=10)
    assert response.status_code == 200
    assert f'term={term}' in response.json()['query'].split('&')


@pytest.mark.parametrize(
    'query', ['term=Acme%0ACorp', 'term=Acme%0D', 'te%0Drm=Acme', 'term=%00', 'te%00rm=x', 'term=%7F']
)
def test_the_same_query_is_refused_once_the_type_has_rules_before_any_rule(stack, query):
    # the order is pinned: the check comes with a type's rules, with no code of its own
    hooks = {'x-rr-engine': ENGINE_TOKEN}
    unruled = httpx.get(f'{stack["proxy"]}/h/pipe/echo/s?{query}&api_token={PIPE_LABEL}', headers=hooks, timeout=10)
    assert unruled.status_code == 200
    before = stack['state']['hits']
    ruled = httpx.get(
        f'{stack["proxy"]}/h/pipe_ruled/echo/s?{query}&api_token={RULED_PIPE_LABEL}', headers=hooks, timeout=10
    )
    assert ruled.status_code == 400
    assert ruled.headers['x-rr-proxy'] == 'refused'
    assert ruled.json()['error'] == 'bad_query'
    # the refusal names the type, never the parameter or the key
    assert ruled.json()['message'] == (
        'A query parameter holds a control character once decoded: the pipe_ruled credential is not used for it'
    )
    assert PIPE_KEY not in ruled.text
    assert stack['state']['hits'] == before
    # a clean query on the ruled type goes on
    clean = httpx.get(
        f'{stack["proxy"]}/h/pipe_ruled/echo/s?term=Acme&api_token={RULED_PIPE_LABEL}', headers=hooks, timeout=10
    )
    assert clean.status_code == 200
    assert clean.json()['query'].split('&') == ['term=Acme', f'api_token={PIPE_KEY}']


@pytest.mark.parametrize('char', ['\n', '\r', '\x00'])
def test_a_header_value_never_carries_a_line_break_or_nul_to_a_rule(stack, char):
    # the HTTP parser refuses the request itself: the relay, its rules and the upstream never see it
    before = stack['state']['hits']
    reply = _raw_request(stack, '/h/store/echo/collections/docs', label=STORE_LABEL, extra=f'x-note: a{char}b\r\n')
    assert reply.startswith(b'HTTP/1.1 400')
    assert b'x-rr-proxy' not in reply.lower()
    assert stack['state']['hits'] == before


@pytest.mark.parametrize('char, hexed', [('\t', '610962'), ('\x7f', '617f62')])
def test_a_header_value_may_carry_a_tab_or_del_which_every_regex_engine_reads_alike(stack, char, hexed):
    # RFC 9110 allows a tab inside a field value, and h11 (the parser the proxy
    # pins) passes DEL too; neither is a line terminator, so a rule's "$" and
    # "." read each as any other character on RE2 and every std::regex
    before = stack['state']['hits']
    reply = _raw_request(stack, '/h/store/echo/collections/docs', label=STORE_LABEL, extra=f'x-note: a{char}b\r\n')
    if char == '\x7f' and stack['parser'] == 'httptools':
        # httptools refuses DEL itself
        assert reply.startswith(b'HTTP/1.1 400') and stack['state']['hits'] == before
        return
    assert reply.startswith(b'HTTP/1.1 200')
    assert f'"x-note":"{hexed}"'.encode() in reply


def test_a_raw_dot_segment_is_refused_before_any_rule(stack):
    # httpx would resolve "..", so the request line is written by hand
    before = stack['state']['hits']
    host, port = stack['proxy'].rsplit('/', 1)[1].split(':')
    request = (
        f'GET /h/store/echo/collections/docs/../secret/points HTTP/1.1\r\nHost: {host}\r\n'
        f'x-rr-credential: {STORE_LABEL}\r\nx-rr-engine: {ENGINE_TOKEN}\r\nConnection: close\r\n\r\n'
    )
    with socket.create_connection((host, int(port)), timeout=10) as sock:
        sock.sendall(request.encode())
        reply = b''
        while chunk := sock.recv(4096):
            reply += chunk
    assert reply.startswith(b'HTTP/1.1 403') and b'request_not_allowed' in reply
    assert stack['state']['hits'] == before


def _raw_request(stack, target, label=LABEL, method='GET', extra=''):
    """
    One request with its head written by hand, so no client rewrites the target or sends a body: the reply's bytes.

    Args:
        stack: The test stack.
        target: The request target, as written.
        label: The label the hook's header carries.
        method: The request's method.
        extra: More header lines, each ending in CRLF.
    """
    host, port = stack['proxy'].rsplit('/', 1)[1].split(':')
    request = (
        f'{method} {target} HTTP/1.1\r\nHost: {host}\r\n'
        f'x-rr-credential: {label}\r\nx-rr-engine: {ENGINE_TOKEN}\r\n{extra}Connection: close\r\n\r\n'
    )
    with socket.create_connection((host, int(port)), timeout=10) as sock:
        sock.sendall(request.encode())
        reply = b''
        while chunk := sock.recv(4096):
            reply += chunk
    return reply


QD_LABEL = str(Label(CONTROL, 'qd'))


@pytest.mark.parametrize(
    'target, status, code',
    [
        # an escaped type name is routed by its decoded name; the path is never
        # decoded for it, so the %3F never becomes the query's start
        ('/h/%71drant/collections/a/points/query/groups%3F', b'400', b'bad_path'),
        ('/h/qdran%74/collections/a/points/query/groups', b'400', b'bad_path'),
        # under the type's own prefix the escape stays one, and the rules refuse it
        ('/h/qdrant/collections/a/points/query/groups%3F', b'403', b'request_not_allowed'),
        ('/h/qdrant/collections/a/points/query/groups', b'403', b'request_not_allowed'),
    ],
)
def test_a_path_not_sent_under_the_types_own_prefix_never_reaches_the_upstream(stack, target, status, code):
    before = stack['state']['hits']
    reply = _raw_request(stack, target, label=QD_LABEL)
    assert reply.startswith(b'HTTP/1.1 ' + status) and code in reply
    # the refusal names no path
    assert b'groups' not in reply.split(b'\r\n\r\n', 1)[1]
    assert stack['state']['hits'] == before


@pytest.mark.parametrize(
    'path, expected',
    [
        # a path the rules allow
        ('/collections/a/points/query', {'h11': (b'400', b'bad_path'), 'httptools': (b'200', b'')}),
        # a path they refuse
        (
            '/collections/a/points/query/groups',
            {'h11': (b'400', b'bad_path'), 'httptools': (b'403', b'request_not_allowed')},
        ),
    ],
)
def test_a_raw_hash_never_ends_a_path_after_the_rules_judged_it(stack, path, expected):
    # h11 keeps a raw "#" in the raw path: refused before any rule, so even an
    # allowed path never goes on. httptools ends the path at it before the app
    # sees the request: the rules judge what is left, and the upstream gets
    # exactly that (under the connection's /echo base), no fragment and no query
    before = stack['state']['hits']
    reply = _raw_request(stack, f'/h/qdrant{path}#x', label=QD_LABEL)
    status, code = expected[stack['parser']]
    assert reply.startswith(b'HTTP/1.1 ' + status) and code in reply
    if status == b'200':
        seen = json.loads(reply.split(b'\r\n\r\n', 1)[1])
        assert seen['raw_path'] == f'/echo{path}' and seen['query'] == ''
        assert stack['state']['hits'] == before + 1
    else:
        assert stack['state']['hits'] == before


def test_a_query_the_type_allows_goes_on_under_its_own_prefix(stack):
    reply = _raw_request(stack, '/h/qdrant/collections/a/points/query', label=QD_LABEL)
    assert reply.startswith(b'HTTP/1.1 200') and b'"/echo/collections/a/points/query"' in reply


@pytest.mark.parametrize(
    'target',
    [
        # a "#" in the query: h11 keeps "#..." in the query string, which a rule would judge
        # (here restype=container) while httpx sends nothing after the "#"
        '/h/qdrant/collections/a/points/query?comp=metadata#&restype=container',
        '/h/qdrant/collections/a/points/query#x',
    ],
    ids=['in-the-query', 'after-the-path'],
)
def test_a_hash_in_the_request_target_never_reaches_the_rules_or_the_upstream(stack, target):
    before = stack['state']['hits']
    reply = _raw_request(stack, target, label=QD_LABEL)
    if stack['parser'] == 'h11':
        # h11 hands the "#" on: refused, never judged
        assert reply.startswith(b'HTTP/1.1 400') and b'bad_path' in reply
        assert stack['state']['hits'] == before
    else:
        # httptools drops the fragment itself: what the rules judged is what went on, and no "#" went
        assert stack['state']['hits'] in (before, before + 1)
        assert b'#' not in reply.split(b'\r\n\r\n', 1)[1]


def test_a_hash_in_the_asgi_query_string_is_refused_whatever_the_server():
    status, body = _asgi_get({'path': '/h/openai/echo/a', 'raw_path': b'/h/openai/echo/a', 'query_string': b'x=1#y'})
    assert status == 400 and body['error'] == 'bad_path'


def test_an_escaped_question_mark_or_hash_stays_an_escape_upstream(stack):
    seen = httpx.get(f'{stack["proxy"]}/h/openai/echo/a%3Fb%23c', headers=_hooks(), timeout=10).json()
    assert seen['raw_path'] == '/echo/a%3Fb%23c' and seen['query'] == ''


def _asgi_get(scope_paths, method='GET', label=LABEL, token='x', headers=(), chunks=(b'',)):
    """
    One request straight into a fresh relay, with the scope's paths as given: a server could hand it any.

    Args:
        scope_paths: The scope's ``path`` and ``raw_path`` entries (either may be left out).
        method: The request's method.
        label: The label the hook's header carries.
        token: The engine's token (``x`` is none the identity knows).
        headers: More ``(name, value)`` header pairs, as bytes.
        chunks: The body, as the server hands it over: one message per chunk.

    Returns:
        ``(status, JSON body)``.
    """
    scope = {
        'type': 'http',
        'asgi': {'version': '3.0'},
        'http_version': '1.1',
        'method': method,
        'scheme': 'http',
        'query_string': b'',
        'root_path': '',
        'headers': [
            (b'host', b'proxy.test'),
            (b'x-rr-credential', label.encode()),
            (b'x-rr-engine', token.encode()),
            *headers,
        ],
        'client': ('127.0.0.1', 5000),
        'server': ('127.0.0.1', 80),
        **scope_paths,
    }
    sent = []
    remaining = list(chunks)

    async def receive():
        chunk = remaining.pop(0) if remaining else b''
        return {'type': 'http.request', 'body': chunk, 'more_body': bool(remaining)}

    async def send(message):
        sent.append(message)

    async def run():
        async with httpx.AsyncClient() as client:
            app = create_http_app(identity=_Identity('http://127.0.0.1:1'), types=TYPES, client=client)
            await app(scope, receive, send)

    asyncio.run(run())
    return sent[0]['status'], json.loads(b''.join(message.get('body', b'') for message in sent[1:]))


@pytest.mark.parametrize(
    'scope_paths',
    [
        # a raw path holding "?" or "#" would end at httpx after the rules judged all of it
        {'path': '/h/openai/echo/a?b', 'raw_path': b'/h/openai/echo/a?b'},
        {'path': '/h/openai/echo/a#b', 'raw_path': b'/h/openai/echo/a#b'},
        # no raw path: the decoded one is never used in its place
        {'path': '/h/openai/echo/a?b'},
    ],
)
def test_a_path_with_a_query_or_fragment_mark_in_it_is_refused(scope_paths):
    status, body = _asgi_get(scope_paths)
    assert status == 400 and body['error'] == 'bad_path'


# ==== Where a body names targets (bodyTargets) ==============================================

#: A keyspace entry that takes two commands only (as Astra DB's), the second naming a target.
_KEYSPACE_ENTRY = parse_body_target(
    {'url': '^/k$', 'method': 'POST', 'members': ['list', 'create'], 'paths': ['/create/name']}, 'entry'
)

#: The type a refusal names; check_body reads only its name.
_KEYSPACE_TYPE = types.SimpleNamespace(name='ks')


@pytest.mark.parametrize(
    'body', [b'{"list": {}}', b'{"create": {"name": "a"}}', b'{"list": 1, "create": {"name": "a"}}']
)
def test_a_body_holding_only_listed_members_goes_on(body):
    http_relay.check_body(_KEYSPACE_TYPE, [_KEYSPACE_ENTRY], ['a'], body)


@pytest.mark.parametrize(
    'body, named',
    [
        (b'{"drop": {"name": "secret-value"}}', 'drop'),
        (b'{"list": {}, "drop": {}}', 'drop'),
        # the name only, escaped and cut: never a value
        (json.dumps({'\x07x': 1}).encode(), '\\u0007x'),
        (('{"' + 'n' * 100 + '": 1}').encode(), 'n' * 64 + '...'),
    ],
)
def test_a_member_the_entry_does_not_list_is_refused_by_its_name_only(body, named):
    with pytest.raises(http_relay.Refused) as refused:
        http_relay.check_body(_KEYSPACE_TYPE, [_KEYSPACE_ENTRY], ['a'], body)
    assert str(refused.value) == f'The ks credential does not allow a body with the member "{named}"'
    assert 'secret-value' not in str(refused.value)


@pytest.mark.parametrize('body', [b'', b'[]', b'[["list", {}]]', b'"list"', b'null', b'1'])
def test_a_body_that_is_not_an_object_is_refused_under_members(body):
    with pytest.raises(http_relay.Refused, match='with a JSON object body only'):
        http_relay.check_body(_KEYSPACE_TYPE, [_KEYSPACE_ENTRY], ['a'], body)


def test_an_entry_without_members_takes_any_body_as_before():
    entry = parse_body_target({'url': '^/k$', 'method': 'POST', 'paths': ['/create/name']}, 'entry')
    for body in (b'', b'{"drop": {}}', b'{"create": {"name": "a"}}'):
        http_relay.check_body(_KEYSPACE_TYPE, [entry], ['a'], body)


def test_a_listed_member_still_names_only_granted_targets():
    with pytest.raises(http_relay.Refused, match='naming that target'):
        http_relay.check_body(_KEYSPACE_TYPE, [_KEYSPACE_ENTRY], ['a'], b'{"create": {"name": "b"}}')


#: A query on a collection the qd grant holds; its grant holds "a" and "b".
QUERY = '/h/qdrant/collections/a/points/query'


def _send(stack, method, target, content, headers=None):
    """One request to the real Qdrant type through the relay; ``content`` as bytes, or chunks sent with no length."""
    return httpx.request(
        method,
        f'{stack["proxy"]}{target}',
        headers={**_hooks(label=QD_LABEL), **(headers or {})},
        content=content,
        timeout=30,
    )


def _chunked(data, size):
    """A body sent chunked, with no length: ``size`` bytes at a time."""
    return (data[start : start + size] for start in range(0, len(data), size))


@pytest.mark.parametrize('sent', ['sized', 'chunked'])
def test_a_query_whose_lookups_name_granted_collections_goes_on_exactly_as_sent(stack, sent):
    # odd spacing, member order and text: the bytes checked are the bytes sent, with their length
    text = (
        '{ "query" : [0.5, 1],\n  "lookup_from": {"collection": "b", "vector": "é"},\n'
        '  "prefetch": [{"prefetch": {"lookup_from": {"collection": "a"}}}] }'
    )
    body = text.encode('utf-8')
    before = stack['state']['hits']
    response = _send(stack, 'POST', QUERY, body if sent == 'sized' else _chunked(body, 7))
    assert response.status_code == 200
    seen = response.json()
    assert seen['raw_path'] == '/echo/collections/a/points/query'
    assert seen['body'] == text
    assert seen['headers']['content-length'] == str(len(body)) and 'transfer-encoding' not in seen['headers']
    assert stack['state']['hits'] == before + 1


@pytest.mark.parametrize(
    'body',
    [
        # a lookup in a collection the grant does not hold
        {'query': [1], 'lookup_from': {'collection': 'payroll'}},
        # a prefetch that is one object (one level)
        {'prefetch': {'lookup_from': {'collection': 'payroll'}}},
        # a prefetch inside a prefetch, beside lookups that are allowed
        {
            'lookup_from': {'collection': 'b'},
            'prefetch': [
                {'lookup_from': {'collection': 'a'}},
                {'prefetch': [{'lookup_from': {'collection': 'payroll'}}]},
            ],
        },
        # a name that is not text
        {'lookup_from': {'collection': ['a']}},
        {'lookup_from': {'collection': None}},
        {'lookup_from': {'collection': 7}},
        # a name no path segment can be, even spelt like a granted one
        {'lookup_from': {'collection': 'a/../payroll'}},
    ],
)
def test_a_query_naming_a_collection_the_grant_does_not_hold_never_reaches_the_upstream(stack, body):
    before = stack['state']['hits']
    response = _send(stack, 'POST', QUERY, json.dumps(body).encode())
    assert response.status_code == 403
    assert response.headers['x-rr-proxy'] == 'refused' and response.json()['error'] == 'request_not_allowed'
    # the refusal names no value
    assert 'payroll' not in response.text and '"a"' not in response.text
    assert stack['state']['hits'] == before


@pytest.mark.parametrize(
    'method, target, body',
    [
        # Qdrant reads an object written as an array of its fields: a lookup, a copy, a prefetch
        ('POST', QUERY, {'lookup_from': ['payroll']}),
        ('POST', QUERY, {'lookup_from': ['payroll', 'vector']}),
        ('PUT', '/h/qdrant/collections/a', {'vectors': {'size': 4, 'distance': 'Cosine'}, 'init_from': ['payroll']}),
        ('POST', QUERY, {'prefetch': [[None, [0.1, 0.2], None, None, None, None, 10, ['payroll']]]}),
        ('POST', QUERY, {'prefetch': [{'lookup_from': ['payroll']}]}),
        ('POST', QUERY, {'prefetch': {'prefetch': [['payroll']]}}),
        ('POST', QUERY, {'prefetch': [{'limit': 3}, None]}),
        # the whole body as an array
        ('POST', QUERY, [{'lookup_from': {'collection': 'payroll'}}]),
        ('PUT', '/h/qdrant/collections/a', [{'size': 4}, None, ['payroll']]),
    ],
    ids=[
        'lookup-array',
        'lookup-array-two-fields',
        'init-from-array',
        'prefetch-array',
        'prefetch-lookup-array',
        'nested-prefetch-array',
        'prefetch-null-element',
        'query-array',
        'create-array',
    ],
)
def test_a_body_in_any_shape_but_objects_where_a_target_may_be_named_never_reaches_the_upstream(
    stack, method, target, body
):
    before = stack['state']['hits']
    response = _send(stack, method, target, json.dumps(body).encode())
    assert response.status_code == 403
    assert response.headers['x-rr-proxy'] == 'refused' and response.json()['error'] == 'request_not_allowed'
    assert 'payroll' not in response.text
    assert stack['state']['hits'] == before


def test_a_query_with_vectors_filters_and_ids_beside_granted_lookups_goes_on(stack):
    """What a query holds besides its lookups (vectors, multivectors, lists of ids or values) is never read as one."""
    body = {
        'query': {'recommend': {'positive': ['3f6c1a52-8c4e-4d2e-9a51-1b2c3d4e5f60', 17], 'negative': [[0.5, 0.25]]}},
        'filter': {'must': [{'key': 'tag', 'match': {'any': ['payroll', 'b']}}]},
        'with_payload': ['title', 'body'],
        'prefetch': [
            {'query': [0.1, 0.2, 0.3], 'using': 'dense', 'lookup_from': {'collection': 'a', 'vector': 'v'}},
            {'query': [[0.1, 0.2], [0.3, 0.4]], 'using': 'colbert', 'limit': 20},
            {'query': {'indices': [1, 7], 'values': [0.5, 0.25]}, 'using': 'sparse', 'prefetch': {'query': [0.9]}},
        ],
        'lookup_from': {'collection': 'b'},
    }
    before = stack['state']['hits']
    response = _send(stack, 'POST', QUERY, json.dumps(body).encode())
    assert response.status_code == 200
    assert stack['state']['hits'] == before + 1


@pytest.mark.parametrize(
    'encoding, encode',
    [
        ('gzip', gzip.compress),
        ('deflate', zlib.compress),
        ('br', lambda data: data),
        ('gzip, identity', gzip.compress),
        ('GZIP', gzip.compress),
    ],
    ids=['gzip', 'deflate', 'br', 'gzip-then-identity', 'upper-case'],
)
def test_an_encoded_body_where_a_target_may_be_named_never_reaches_the_upstream(stack, encoding, encode):
    """The body checked must be the body the server reads: identity only, whatever it would decode to."""
    body = encode(json.dumps({'lookup_from': {'collection': 'b'}}).encode())
    before = stack['state']['hits']
    response = _send(stack, 'POST', QUERY, body, headers={'Content-Encoding': encoding})
    assert response.status_code == 403
    assert response.json()['error'] == 'request_not_allowed' and 'unencoded' in response.json()['message']
    assert stack['state']['hits'] == before


def test_a_body_declared_identity_is_checked_and_goes_on(stack):
    before = stack['state']['hits']
    body = json.dumps({'lookup_from': {'collection': 'b'}}).encode()
    response = _send(stack, 'POST', QUERY, body, headers={'Content-Encoding': 'identity'})
    assert response.status_code == 200
    assert stack['state']['hits'] == before + 1


@pytest.mark.parametrize(
    'method, target, member',
    [
        ('POST', '/h/qdrant/collections/a/points/query/', 'lookup_from'),
        ('PUT', '/h/qdrant/collections/a/', 'init_from'),
    ],
)
@pytest.mark.parametrize('collection, status', [('b', 200), ('payroll', 403)])
def test_a_trailing_slash_is_checked_as_the_path_without_it(stack, method, target, member, collection, status):
    # the allow rule takes a trailing "/", so the body check does too
    before = stack['state']['hits']
    response = _send(stack, method, target, json.dumps({member: {'collection': collection}}).encode())
    assert response.status_code == status
    if status == 403:
        assert response.json()['error'] == 'request_not_allowed' and 'payroll' not in response.text
    assert stack['state']['hits'] == before + (status == 200)


@pytest.mark.parametrize('source, status', [('b', 200), ('payroll', 403)])
def test_a_collection_created_from_another_names_one_the_grant_holds(stack, source, status):
    before = stack['state']['hits']
    body = json.dumps({'vectors': {'size': 4, 'distance': 'Cosine'}, 'init_from': {'collection': source}}).encode()
    response = _send(stack, 'PUT', '/h/qdrant/collections/a', body)
    assert response.status_code == status
    assert stack['state']['hits'] == before + (status == 200)
    if status == 200:
        assert response.json()['body'] == body.decode() and response.json()['method'] == 'PUT'


@pytest.mark.parametrize(
    'text',
    [
        b'not json',
        # a member named twice: Python keeps the last, a server may keep the first
        b'{"lookup_from": {"collection": "b", "collection": "payroll"}}',
        b'{"lookup_from": {"collection": "b"}, "limit": NaN}',
        b'{"lookup_from": {"collection": "b"}, "score_threshold": Infinity}',
        # not UTF-8, which is what a server reads JSON as
        '{"lookup_from": {"collection": "b"}}'.encode('utf-16'),
        b'\xef\xbb\xbf{"lookup_from": {"collection": "b"}}',
        b'{"lookup_from": {"collection": "\xff"}}',
        # nested past the parser's limit
        b'[' * 100_000 + b']' * 100_000,
    ],
    ids=['text', 'member-twice', 'nan', 'infinity', 'utf-16', 'bom', 'bad-utf-8', 'deep'],
)
def test_a_body_that_is_not_json_as_a_server_reads_it_never_reaches_the_upstream(stack, text):
    before = stack['state']['hits']
    response = _send(stack, 'POST', QUERY, text)
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert stack['state']['hits'] == before


def test_an_empty_body_names_no_collection_and_goes_on(stack):
    response = _send(stack, 'POST', QUERY, b'')
    assert response.status_code == 200
    seen = response.json()
    assert seen['body'] == '' and seen['headers']['content-length'] == '0'


def test_a_body_declared_over_the_limit_is_refused_before_it_is_read(stack):
    # the head alone, written by hand: the 8 MiB never has to be sent
    before = stack['state']['hits']
    extra = f'Content-Type: application/json\r\nContent-Length: {MAX_JSON + 1}\r\n'
    reply = _raw_request(stack, QUERY, label=QD_LABEL, method='POST', extra=extra)
    assert reply.startswith(b'HTTP/1.1 413') and b'request_too_large' in reply
    assert stack['state']['hits'] == before


def test_a_chunked_body_found_over_the_limit_is_refused_and_never_sent_in_part():
    # straight into the app, the body as the server hands it over: 8 MiB in
    # 64 KiB chunks, then one byte more, with no length declared
    chunks = [b'x' * 65536] * (MAX_JSON // 65536) + [b'y']
    status, body = _asgi_get(
        {'path': QUERY, 'raw_path': QUERY.encode()},
        method='POST',
        label=QD_LABEL,
        token=ENGINE_TOKEN,
        headers=[(b'transfer-encoding', b'chunked')],
        chunks=chunks,
    )
    assert status == 413 and body['error'] == 'request_too_large'
    # one byte under it is read whole and checked: not JSON, so refused as such
    status, body = _asgi_get(
        {'path': QUERY, 'raw_path': QUERY.encode()},
        method='POST',
        label=QD_LABEL,
        token=ENGINE_TOKEN,
        headers=[(b'transfer-encoding', b'chunked')],
        chunks=chunks[:-1],
    )
    assert status == 403 and body['error'] == 'request_not_allowed'


def test_a_request_no_entry_matches_streams_as_before(stack):
    # a search is no query: its body is neither read whole nor checked, and
    # streams through chunked as it came, whatever it holds
    text = b'not json, and never read whole'
    response = _send(stack, 'POST', '/h/qdrant/collections/a/points/search', _chunked(text, 5))
    assert response.status_code == 200
    seen = response.json()
    assert seen['body'] == text.decode()
    assert seen['headers'].get('transfer-encoding') == 'chunked' and 'content-length' not in seen['headers']
    # nor a query by another method
    response = _send(stack, 'PUT', '/h/qdrant/collections/a/points/query', b'not json either')
    assert response.status_code == 200 and response.json()['body'] == 'not json either'


#: The counting flow's name, and the token it mints.
COUNTING_FLOW = 'body-targets-counting-flow'
COUNTED_TOKEN = 'minted-REAL-token'


class _CountingFlow(TokenFlow):
    """A token flow that mints COUNTED_TOKEN from the connection's apikey and counts each mint."""

    name = COUNTING_FLOW
    required = frozenset({'apikey'})
    secret = frozenset({'apikey'})
    provides = frozenset({'accessToken'})

    def __init__(self) -> None:
        self.mints = 0

    async def fields(self, grant, client):
        self.mints += 1
        return {'accessToken': COUNTED_TOKEN}


@pytest.fixture
def counting_flow():
    """The counting flow, registered for the test and taken out after."""
    made = _CountingFlow()
    previous = FLOWS.get(made.name)
    register(made)
    try:
        yield made
    finally:
        if previous is None:
            FLOWS.pop(made.name, None)
        else:
            FLOWS[made.name] = previous


@pytest.mark.parametrize(
    'collection, status, mints, reached',
    [
        # a body naming a collection the grant does not hold: refused before the token is minted (R291)
        ('payroll', 403, 0, 0),
        # one naming a collection it holds: minted once, and sent with the minted token
        ('a', 200, 1, 1),
    ],
    ids=['refused-mints-nothing', 'allowed-mints-once'],
)
def test_a_body_a_token_flow_type_refuses_is_refused_before_the_token_is_minted(
    counting_flow, collection, status, mints, reached
):
    """A bodyTargets refusal comes before the mint, so a refused body costs no token (or, for Google, no signature)."""
    received = []

    async def upstream(request):
        received.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b'{"ok": true}'))

    class Identity:
        async def engine_for(self, token, peer):
            return EngineRef('e-counting')

        async def grant(self, engine, label, name):
            return Grant(
                label.control_id, label.account, name, 'https://api.example.com', {'apikey': OPENAI_KEY}, (), {}, ('a',)
            )

    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
        'https://api.example.com',
        ('apikey', 'accessToken'),
        scoped=True,
        token=COUNTING_FLOW,
        allow=[{'url': '^/collections/($scopes)/'}],
        bodyTargets=[
            {'url': '^/collections/[^/]+/points/query/?$', 'method': 'POST', 'paths': ['/lookup_from/collection']}
        ],
    )
    for prop in schema['properties']:
        if prop['name'] == 'accessToken':
            prop['secret'] = True

    async def go():
        hooks = {'x-rr-credential': LABEL, 'x-rr-engine': ENGINE_TOKEN}
        body = json.dumps({'query': [1], 'lookup_from': {'collection': collection}}).encode()
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            app = create_http_app(identity=Identity(), types=types_of(t=schema), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.post('/h/t/collections/a/points/query', headers=hooks, content=body)

    response = asyncio.run(go())
    assert response.status_code == status
    assert counting_flow.mints == mints
    assert len(received) == reached
    if status == 403:
        assert response.json()['error'] == 'request_not_allowed'
    else:
        assert received[0].headers['authorization'] == f'Bearer {COUNTED_TOKEN}'


def test_an_allow_rule_on_the_keys_header_judges_the_key_sent_not_the_engines_value(stack):
    # the engine's own x-api-key would pass the rule, but the relay sends the
    # connection's key in that header: the rule judges that key
    before = stack['state']['hits']
    headers = {**_hooks(label=str(Label(CONTROL, 'testkey'))), 'x-api-key': 'live-forged'}
    response = httpx.get(f'{stack["proxy"]}/h/ruled/echo/x', headers=headers, timeout=10)
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    # the refusal names the type, never a header's value
    assert TEST_KEY not in response.text and 'live-forged' not in response.text
    assert stack['state']['hits'] == before

    # a live key goes on, whatever the engine put in its slot
    headers = {**_hooks(label=str(Label(CONTROL, 'live'))), 'x-api-key': 'test-anything'}
    seen = httpx.get(f'{stack["proxy"]}/h/ruled/echo/x', headers=headers, timeout=10).json()
    assert seen['headers']['x-api-key'] == LIVE_KEY


def test_a_deny_rule_on_the_keys_header_judges_the_key_sent_not_the_engines_value(stack):
    # the engine's value matches the deny rule but is never sent: the request goes on
    headers = {**_hooks(label=str(Label(CONTROL, 'live'))), 'x-api-key': 'live-revoked'}
    seen = httpx.get(f'{stack["proxy"]}/h/ruled/echo/x', headers=headers, timeout=10).json()
    assert seen['headers']['x-api-key'] == LIVE_KEY

    # the connection's key matches it: refused, the key never named
    before = stack['state']['hits']
    label = str(Label(CONTROL, 'revoked'))
    response = httpx.get(f'{stack["proxy"]}/h/ruled/echo/x', headers=_hooks(label=label), timeout=10)
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert REVOKED_KEY not in response.text
    assert stack['state']['hits'] == before


def test_a_host_rule_judges_the_upstreams_host_never_the_engines(stack):
    # the engine names another host; the rule sees the stand-in's, which httpx sends
    upstream = stack['identity'].origin.split('//', 1)[1]
    headers = {**_hooks(label=str(Label(CONTROL, 'hosted'))), 'host': 'elsewhere.example'}
    seen = httpx.get(f'{stack["proxy"]}/h/hosted/echo/x', headers=headers, timeout=10).json()
    assert seen['headers']['host'] == upstream

    # a rule naming a host the upstream is not sent refuses, whatever host the engine names
    before = stack['state']['hits']
    headers = {**_hooks(label=str(Label(CONTROL, 'elsewhere'))), 'host': 'api.example'}
    response = httpx.get(f'{stack["proxy"]}/h/elsewhere/echo/x', headers=headers, timeout=10)
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert stack['state']['hits'] == before


def test_an_incomplete_connection_is_refused_before_the_rules_are_tried(stack):
    # the rules judge the headers sent, so the placements are written first: a
    # connection that lacks a field is refused for that, on a path the rules refuse too
    label = str(Label(CONTROL, 'storepart'))
    response = httpx.get(f'{stack["proxy"]}/h/store/echo/collections/secret/points', headers=_hooks(label=label))
    assert response.status_code == 403 and response.json()['error'] == 'credential_incomplete'


def test_the_rules_read_every_value_the_header_list_sends():
    values = http_relay.header_values_in([('X-Api-Key', 'a'), ('accept', 'b'), ('x-api-key', 'c')])
    assert values('x-api-key') == ['a', 'c'] and values('X-API-KEY') == ['a', 'c'] and values('host') == []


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
            types=TYPES,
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
    'hold, status, code',
    [(False, 502, 'upstream_broken'), (True, 504, 'upstream_slow')],
    ids=['closed after the request', 'silent after the request'],
)
def test_a_provider_that_took_the_request_is_told_apart_from_one_never_reached(monkeypatch, hold, status, code):
    """
    Egres's parity point (db_hotdata): a node retries a POST only when nothing reached the provider.

    upstream_unreachable and upstream_timeout say nothing went out (safe to send again);
    upstream_broken and upstream_slow say the request had begun to, and may have been acted on.
    """
    import threading

    from ai.egress import http_relay as relay_module

    monkeypatch.setattr(relay_module, 'upstream_timeout', lambda ctype: httpx.Timeout(5.0, read=0.5))
    listener = socket.create_server(('127.0.0.1', 0))
    release = threading.Event()

    def serve():
        conn, _ = listener.accept()
        with conn:
            data = b''
            while bytes((13, 10, 13, 10)) not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            if hold:
                release.wait(10)  # the request went out; no answer comes

    threading.Thread(target=serve, daemon=True).start()
    core = ProxyCore(workers=1)
    core.start()
    try:

        async def make_client():
            return create_upstream_client(http2=False)

        client = core.call(make_client(), 5)
        try:
            app = create_http_app(
                identity=_Identity(f'http://127.0.0.1:{listener.getsockname()[1]}'), types=TYPES, client=client
            )
            port = core.add_http_app('http', app, '127.0.0.1').port
            # trust_env off: a proxy in this machine's environment never takes the loopback request
            # away from the relay (CodeRabbit #3741 round 2, 4808983868)
            response = httpx.get(
                f'http://127.0.0.1:{port}/h/openai/v1/models', headers=_hooks(), timeout=20, trust_env=False
            )
            assert (response.status_code, response.json()['error']) == (status, code)
        finally:
            # closed on its own loop whether the assertion passed or not, before the core stops
            # (CodeRabbit #3741 round 2, 4808983872)
            core.call(client.aclose(), 5)
    finally:
        release.set()
        core.stop()
        listener.close()


@pytest.mark.parametrize(
    'scheme, reason, code',
    [
        ('https', 'loopback', 'loopback_address'),  # TLS, but an address the cloud's proxy must not reach
        ('http', 'TLS only', 'plain_http'),  # the key would cross the network in the clear
    ],
)
def test_a_public_only_proxy_refuses_an_account_origin_aimed_inward(stack, scheme, reason, code, caplog):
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
            types=TYPES,
            client=client,
        )
        proxy = core.add_http_app('http', app, '127.0.0.1').port
        before = stack['state']['hits']
        response = httpx.get(f'http://127.0.0.1:{proxy}/h/openai/echo/models', headers=_hooks(), timeout=10)
        assert response.status_code == 403
        assert response.json()['error'] == 'destination_refused'
        assert reason in response.json()['message']
        # The connection's name and the class; never the address it reaches (R493)
        assert response.json()['message'].startswith('openai: the proxy does not reach its destination: ')
        assert '127.0.0.1' not in response.json()['message']
        # ... and its class as a stable code, in the body and the header (what a node branches on)
        assert response.json()['reason'] == code == response.headers['x-rr-proxy-reason']
        # The operator's log keeps the whole refusal, its address among it
        assert any('127.0.0.1' in record.getMessage() for record in caplog.records)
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


def test_a_names_addresses_share_one_connect_timeout_never_each_the_whole_of_it():
    """A3: three dead addresses take the connect timeout once, each given what is left of it."""
    # The loop's clock is the test's: each dial spends exactly 0.15 s of it, so
    # no scheduling delay can spend the budget before the third (CodeRabbit
    # #3741 round 3, 4812701702), and elapsed time is read from the same clock
    clock = [1000.0]

    class Dead(httpcore.AsyncNetworkBackend):
        def __init__(self):
            self.hosts = []
            self.timeouts = []

        async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            self.hosts.append(host)
            self.timeouts.append(timeout)
            # each fails well inside what it is given, so every address is dialled (CodeRabbit
            # #3741 round 2, 4808983881: one spending its whole budget left a single dial, and
            # the comparison below passed on nothing)
            clock[0] += min(0.15, timeout)
            raise httpcore.ConnectTimeout(f'{host} did not answer')

    addresses = ['93.184.216.34', '93.184.216.35', '93.184.216.36']

    def resolve(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)) for address in addresses]

    dead = Dead()
    backend = _PublicBackend(resolver=resolve, inner=dead)

    async def connect():
        asyncio.get_running_loop().time = lambda: clock[0]
        await backend.connect_tcp('provider.example', 443, timeout=0.6)

    with pytest.raises(httpcore.ConnectTimeout):
        asyncio.run(connect())
    assert clock[0] - 1000.0 <= 0.6
    # every address, in order, each given what was left: never the whole timeout again
    assert dead.hosts == addresses
    assert dead.timeouts == pytest.approx([0.6, 0.45, 0.3])
    assert all(later <= earlier - 0.1 for earlier, later in zip(dead.timeouts, dead.timeouts[1:]))


def test_a_public_only_connection_to_a_private_answer_is_never_opened():
    resolve, _ = _resolver('169.254.169.254')
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections)
    with pytest.raises(DestinationRefused):
        asyncio.run(backend.connect_tcp('metadata.example', 80))
    assert connections.hosts == []


def _connect(backend, host, scheme='https'):
    """One connect, for a request of that scheme, as the transport sets it."""

    async def connect():
        upstream_module._SCHEME.set(scheme)
        return await backend.connect_tcp(host, 443)

    return asyncio.run(connect())


@pytest.mark.parametrize('address', ['10.0.0.5', '192.168.1.20', '127.0.0.1', 'fd12::5'])
def test_where_private_addresses_are_allowed_a_private_answer_is_opened(address):
    resolve, _ = _resolver(address)
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections, allow_private=True)
    assert _connect(backend, 'qdrant.lan', 'http') == 'stream'
    assert connections.hosts == [address]


@pytest.mark.parametrize('address', ['169.254.169.254', 'fd00:ec2::254', 'fe80::1', '100.100.100.200', '0.0.0.0'])
def test_where_private_addresses_are_allowed_metadata_and_link_local_never_are(address):
    resolve, _ = _resolver(address)
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections, allow_private=True)
    with pytest.raises(DestinationRefused):
        _connect(backend, 'inward.example')
    assert connections.hosts == []


def test_where_private_addresses_are_allowed_plain_http_still_never_reaches_a_public_one():
    resolve, _ = _resolver('93.184.216.34', '93.184.216.34')
    connections = _Connections()
    backend = _PublicBackend(resolver=resolve, inner=connections, allow_private=True)
    with pytest.raises(DestinationRefused, match='TLS only'):
        _connect(backend, 'provider.example', 'http')
    assert _connect(backend, 'provider.example', 'https') == 'stream'
    assert connections.hosts == ['93.184.216.34']


def test_a_proxy_allowing_private_addresses_reaches_a_server_on_its_own_network(stack):
    # the stand-in provider on loopback, in plain http, as a local model server would sit
    core = ProxyCore(workers=1)
    core.start()
    try:

        async def make_client():
            return create_upstream_client(http2=False, public_only=True, allow_private=True)

        client = core.call(make_client(), 5)
        app = create_http_app(identity=_Identity(stack['identity'].origin), types=TYPES, client=client)
        proxy = core.add_http_app('http', app, '127.0.0.1').port
        response = httpx.get(f'http://127.0.0.1:{proxy}/h/openai/echo/models', headers=_hooks(), timeout=10)
        assert response.status_code == 200
        assert response.json()['headers']['authorization'] == f'Bearer {OPENAI_KEY}'
        core.call(client.aclose(), 5)
    finally:
        core.stop()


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


def test_a_by_name_check_that_goes_direct_connects_to_the_addresses_it_checked_within_the_same_timeout():
    # The operator's proxy resolves by name, but this name resolves here to an address NO_PROXY
    # names: it is connected to at the address that check passed, never resolved a second time
    # (CodeRabbit #3741 round 3, 4812701633: a second lookup could fail, or answer otherwise),
    # and the connect gets what the one lookup left of the timeout
    from ai.egress.upstream_proxy import UpstreamProxy

    lookups = []

    def slow(host, port, type=0):
        lookups.append(host)
        time.sleep(0.2)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]

    proxy = UpstreamProxy('HTTPS_PROXY', 'http', '127.0.0.1', 1, no_proxy=('93.184.216.0/24',), by_name=True)
    connections = _Connections()
    backend = _PublicBackend(resolver=slow, inner=connections, proxy=proxy)
    asyncio.run(backend.connect_tcp('provider.example', 443, timeout=1.0))
    assert lookups == ['provider.example'] and connections.hosts == ['93.184.216.34']
    # the lookup spent from the one timeout: the connect gets what is left after it
    assert 0 < connections.timeouts[0] <= 0.85


@pytest.mark.parametrize('status, ends', [(407, True), (403, True), (None, True), ('timeout', True), (502, False)])
def test_a_proxy_refusing_a_tunnel_for_its_own_reasons_ends_the_attempt_before_the_next_address(
    monkeypatch, status, ends
):
    """CodeRabbit #3741 rounds 3 and 4: a 407, a 403, a statusless failure or a timeout never lets a later address go direct.

    A failure with no status is the operator's HTTPS proxy failing TLS verification; a timeout is the
    proxy not answering (ProxyTunnelTimeout). The later address here is a private one, which goes direct.
    """
    from ai.egress.upstream_proxy import ProxyTunnelError, ProxyTunnelTimeout, UpstreamProxy

    tunnelled = []

    async def refused(proxy, inner, target, port, timeout, roots, socket_options):
        tunnelled.append(target)
        if status == 'timeout':
            raise ProxyTunnelTimeout('the proxy at http://127.0.0.1:1 did not answer the tunnel')
        if status is None:
            raise ProxyTunnelError('the proxy at https://127.0.0.1:1 failed TLS verification')
        raise ProxyTunnelError(f'the proxy at http://127.0.0.1:1 refused the tunnel: {status}', status)

    monkeypatch.setattr(upstream_module, 'tunnel_httpcore', refused)

    def resolve(host, port, type=0):
        # a public address (through the proxy) first, then a private one (direct)
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port)) for address in ('93.184.216.34', '10.0.0.5')
        ]

    connections = _Connections()
    proxy = UpstreamProxy('HTTPS_PROXY', 'http', '127.0.0.1', 1)
    backend = _PublicBackend(resolver=resolve, inner=connections, allow_private=True, proxy=proxy)
    if ends:
        expected = {None: 'TLS verification', 'timeout': 'did not answer'}.get(status, str(status))
        with pytest.raises((ProxyTunnelError, ProxyTunnelTimeout), match=expected):
            _connect(backend, 'provider.example')
        assert connections.hosts == []
    else:
        assert _connect(backend, 'provider.example') == 'stream'
        assert connections.hosts == ['10.0.0.5']
    assert tunnelled == ['93.184.216.34']
