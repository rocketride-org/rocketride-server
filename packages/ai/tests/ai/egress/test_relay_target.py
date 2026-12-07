# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
The request line goes upstream byte for byte as the rules judged it, for every HTTP transport shape (R261).

httpx resolves dot segments and escapes ``"``, ``<``, ``>``, ``{``, ``}``,
a backtick and a space again as it builds a URL, so the relay hands
httpcore the target itself (its ``target`` extension): the path the engine
sent, after the origin's base path and a url placement's prefix, then the
query as the rules judged it. Each shape is checked here on the bytes the
upstream's transport receives: a plain header type, a query placement, a
url placement on an origin with a base path, and a token flow; the two
signers' shapes (S3, Azure Blob) are checked with their signatures in
their own suites. The objectPaths type sends a dot segment untouched.
"""

import asyncio
from urllib.parse import unquote_plus

import httpx
import pytest

from ai.egress.flows import FLOWS, TokenFlow, register
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant
from ai.egress.label import Label

from .types_fixture import RAW_PATH_HEADER, kind, raw_paths, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
ENGINE = 'engine-token-target'
APIKEY = 'sk-target-test'
MINTED = 'minted-token'
FLOW_NAME = 'target-test-flow'

#: A path the engine sends that httpx, building a URL, would send another way.
ODD_PATH = '/v1/x{y}/"q"/a`b'


class _Minter(TokenFlow):
    """A token flow that mints MINTED from the connection's apikey."""

    name = FLOW_NAME
    required = frozenset({'apikey'})
    secret = frozenset({'apikey'})
    provides = frozenset({'accessToken'})

    async def fields(self, grant, client):
        return {'accessToken': MINTED}


@pytest.fixture
def minter():
    """The flow, registered for the test and taken out after."""
    made = _Minter()
    previous = FLOWS.get(made.name)
    register(made)
    try:
        yield made
    finally:
        if previous is None:
            FLOWS.pop(made.name, None)
        else:
            FLOWS[made.name] = previous


async def _send(schema, path, *, origin='https://api.example.com', fields=None, targets=()):
    """
    One GET from the engine through the relay; what the upstream's transport received.

    Returns:
        (the engine's response, the targets the upstream received, the requests it received)
    """
    received = []

    async def upstream(request):
        received.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b'{"ok": true}'))

    class Identity:
        async def engine_for(self, token, peer):
            assert token == ENGINE
            return EngineRef('e-target')

        async def grant(self, engine, label, name):
            return Grant(
                label.control_id,
                label.account,
                name,
                origin,
                {'apikey': APIKEY},
                fields=fields or {},
                targets=targets,
            )

    hooks = {
        'x-rr-credential': str(Label(CONTROL, 'n1')),
        'x-rr-engine': ENGINE,
        RAW_PATH_HEADER: f'/h/t{path}'.split('?', 1)[0],
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
        app = raw_paths(create_http_app(identity=Identity(), types=types_of(t=schema), client=client))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy.test') as engine:
            response = await engine.get(f'/h/t{path}', headers=hooks)
    return response, [request.extensions.get('target') for request in received], received


def test_a_header_type_sends_the_engines_path_byte_for_byte():
    schema = kind([{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}], names=('url', 'apikey'))
    response, targets, received = asyncio.run(
        _send(schema, ODD_PATH + '?k=v', origin='https://api.example.com', fields={'url': 'https://api.example.com'})
    )
    assert response.status_code == 200
    assert targets == [(ODD_PATH + '?k=v').encode('ascii')]
    assert received[0].headers['authorization'] == f'Bearer {APIKEY}'


def test_a_query_placement_sends_the_path_as_sent_and_the_query_as_judged():
    schema = kind([{'type': 'query', 'name': 'api_key', 'value': '$apikey'}], 'https://api.example.com', ('apikey',))
    response, targets, _ = asyncio.run(_send(schema, ODD_PATH + '?term=a%20b'))
    assert response.status_code == 200
    # the engine's own parameters as it sent them, then the slot
    assert targets == [f'{ODD_PATH}?term=a%20b&api_key={APIKEY}'.encode('ascii')]


@pytest.mark.parametrize(
    'query',
    [
        'term=a%20b+c%2Bd',
        'a=1&&b=2',
        'flag&x=',
        'q=%7Bx%7D&q=%22y%22',
        'k=v&api_key=engine-own&z=1',
        'api%5Fkey=engine-own&k=1',
        'Api_Key=other-name',
    ],
)
def test_the_engines_query_goes_on_byte_for_byte_around_the_slot(query):
    # A provider that reads "+" literally, or a SigV4 canonical query, sees what the engine sent
    schema = kind([{'type': 'query', 'name': 'api_key', 'value': '$apikey'}], 'https://api.example.com', ('apikey',))
    response, targets, _ = asyncio.run(_send(schema, f'/v1/x?{query}'))
    assert response.status_code == 200
    # the engine's own api_key, in any spelling a server reads as that name, gives way to the slot
    kept = '&'.join(part for part in query.split('&') if unquote_plus(part.partition('=')[0]) != 'api_key')
    expected = f'{kept}&api_key={APIKEY}' if kept else f'api_key={APIKEY}'
    assert targets == [f'/v1/x?{expected}'.encode('ascii')]


@pytest.mark.parametrize('query', ['term=a%20b+c%2Bd', 'a=1&&b=2', 'flag&x=', 'q=%7Bx%7D', '=v&k'])
def test_a_type_without_a_slot_sends_the_engines_query_exactly(query):
    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}], 'https://api.example.com', ('apikey',)
    )
    response, targets, _ = asyncio.run(_send(schema, f'/v1/x?{query}'))
    assert response.status_code == 200
    assert targets == [f'/v1/x?{query}'.encode('ascii')]


def test_a_url_placement_sends_the_base_path_its_prefix_and_the_path_as_sent():
    schema = kind([{'type': 'url', 'value': '/bot$apikey'}], '$url', ('url', 'apikey'))
    response, targets, _ = asyncio.run(
        _send(schema, ODD_PATH, origin='https://api.example.com/base', fields={'url': 'https://api.example.com/base'})
    )
    assert response.status_code == 200
    assert targets == [f'/base/bot{APIKEY}{ODD_PATH}'.encode('ascii')]


def test_a_token_flow_type_sends_the_path_as_sent_with_the_minted_token(minter):
    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
        'https://api.example.com',
        ('apikey', 'accessToken'),
        token=FLOW_NAME,
    )
    for prop in schema['properties']:
        if prop['name'] in ('apikey', 'accessToken'):
            prop['secret'] = True
    response, targets, received = asyncio.run(_send(schema, ODD_PATH + '?q=a%20b+c'))
    assert response.status_code == 200
    assert targets == [(ODD_PATH + '?q=a%20b+c').encode('ascii')]
    assert received[0].headers['authorization'] == f'Bearer {MINTED}'


def test_an_object_path_type_sends_a_dot_segment_httpx_would_resolve():
    schema = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        'https://store.example.com',
        ('apikey',),
        scoped=True,
        allow=[{'url': '^/($scopes)/.'}],
        objectPaths=['/{scope}/{object*}'],
    )
    response, targets, _ = asyncio.run(_send(schema, '/b/a/../c/./d//e', targets=('b',)))
    assert response.status_code == 200
    assert targets == [b'/b/a/../c/./d//e']


def test_an_upstreams_own_proxy_marks_are_dropped_so_only_the_proxy_can_say_refused():
    # x-rr-proxy and x-rr-proxy-error are the proxy's alone: a node believes them (proxy_refusal, objstore, azure)
    received = []

    async def go():
        async def upstream(request):
            received.append(request)
            return httpx.Response(
                401,
                headers={'x-rr-proxy': 'refused', 'x-rr-proxy-error': 'fake: not the proxy', 'x-other': 'kept'},
                stream=httpx.ByteStream(b'{"error": "invalid key"}'),
            )

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e-marks')

            async def grant(self, engine, label, name):
                return Grant(label.control_id, label.account, name, 'https://api.example.com', {'apikey': APIKEY})

        schema = kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
            'https://api.example.com',
            ('apikey',),
        )
        hooks = {'x-rr-credential': str(Label(CONTROL, 'n1')), 'x-rr-engine': ENGINE}
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            app = create_http_app(identity=Identity(), types=types_of(t=schema), client=client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://proxy.test'
            ) as engine:
                return await engine.get('/h/t/v1/x', headers=hooks)

    response = asyncio.run(go())
    assert response.status_code == 401 and received
    assert 'x-rr-proxy' not in response.headers and 'x-rr-proxy-error' not in response.headers
    assert response.headers['x-other'] == 'kept'


def test_the_grpc_lane_drops_an_upstreams_proxy_marks_too():
    from ai.egress.grpc_relay import _Stream
    from ai.egress.http_relay import secret_texts

    leaks = secret_texts(Grant(CONTROL, 'n1', 't', 'https://api.example.com', {'apikey': APIKEY}))
    kept, withheld = _Stream._filter(
        [(b':status', b'200'), (b'x-rr-proxy', b'refused'), (b'x-rr-proxy-error', b'fake'), (b'x-other', b'kept')],
        leaks,
        response=True,
    )
    assert kept == [(b':status', b'200'), (b'x-other', b'kept')] and not withheld
