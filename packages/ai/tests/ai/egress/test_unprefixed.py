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
The HTTP relay's unprefixed route (E4): a type that opts in (``unprefixed``) is served at a path with no ``/h/<type>/``.

For an SDK that cannot put a prefix in its base URL (weaviate-client's REST
half). The request names no type: its label comes from the hooks' header,
the engine's token is required, and the type is the opted-in one the label's
connection is of. Every other check is the prefixed route's.
"""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from ai.connections.upstream import create_upstream_client
from ai.egress.core import ProxyCore
from ai.egress.credential_types import CredentialTypeError, parse_type
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label

from .types_fixture import bearer, kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'engine-token-1'
APIKEY = 'sk-REAL-unprefixed'  # gitleaks:allow (a fixture: the key the relay writes into the bearer header)


def _label(node: str) -> str:
    return str(Label(HEX, node))


@pytest.fixture(scope='module')
def stack():
    core = ProxyCore(workers=2, name='egress-unprefixed-test')
    core.start()
    state = {'hits': [], 'engines': [], 'admitted': []}
    upstream = FastAPI()

    @upstream.api_route('/{rest:path}', methods=['GET', 'POST', 'DELETE'])
    async def echo(rest: str, request: Request) -> Response:
        state['hits'].append((request.method, '/' + rest))
        if rest == 'v1/moved':
            return Response(status_code=302, headers={'location': f'{origin}/v1/schema'})
        return JSONResponse({'path': '/' + rest, 'authorization': request.headers.get('authorization')})

    listener = core.add_http_app('upstream', upstream, '127.0.0.1')
    origin = f'http://127.0.0.1:{listener.port}'

    # node 'weave' has a connection of the opted-in type, node 'chat' one of a prefixed type
    providers = {'weave': 'weave', 'chat': 'chat', 'other': 'weave2'}

    class Identity:
        async def engine_for(self, token, peer):
            if token != TOKEN:
                raise IdentityError(401, 'unknown_engine', 'no')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            # each grant's engine, with the binding part its request named (R396)
            state['engines'].append(engine)
            if label.control != HEX:
                raise IdentityError(403, 'not_held', 'no')
            if providers.get(label.account) != provider:
                raise IdentityError(403, 'no_account', 'no')
            return Grant(label.control_id, label.account, provider, origin, {'apikey': APIKEY})

        async def admits(self, engine, label):
            # the route's one counted admission of the request (R396), with the carrier it is counted under
            state['admitted'].append(engine)
            if label.control != HEX:
                raise IdentityError(403, 'not_held', 'no')

    types = types_of(
        weave=bearer(unprefixed=True, deny=[{'url': '^/v1/nodes'}]),
        weave2=bearer(unprefixed=True),
        chat=bearer(),
    )

    async def make_client():
        return create_upstream_client(http2=False)

    client = core.call(make_client(), 5)
    app = create_http_app(identity=Identity(), types=types, client=client)
    proxy = core.add_http_app('proxy', app, '127.0.0.1')
    # the same app with no opted-in type: the route serves nothing
    plain = core.add_http_app(
        'plain', create_http_app(identity=Identity(), types=types_of(chat=bearer()), client=client), '127.0.0.1'
    )
    try:
        yield {'proxy': f'http://127.0.0.1:{proxy.port}', 'plain': f'http://127.0.0.1:{plain.port}', 'state': state}
    finally:
        core.call(client.aclose(), 5)
        core.stop()


def _hooks(node='weave', token=TOKEN):
    headers = {'x-rr-engine': token} if token is not None else {}
    if node is not None:
        headers['x-rr-credential'] = _label(node)
    return headers


def test_an_opted_in_type_is_served_with_no_prefix_and_the_key_written(stack):
    response = httpx.get(
        f'{stack["proxy"]}/v1/schema?limit=5', headers={**_hooks(), 'authorization': 'Bearer placeholder'}
    )
    assert response.status_code == 200
    assert response.json() == {'path': '/v1/schema', 'authorization': f'Bearer {APIKEY}'}


def test_the_type_is_the_one_the_labels_connection_is_of(stack):
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers=_hooks('other'))
    assert response.status_code == 200 and response.json()['authorization'] == f'Bearer {APIKEY}'


def test_a_prefixed_type_is_never_reached_unprefixed(stack):
    hits = len(stack['state']['hits'])
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers=_hooks('chat'))
    assert response.status_code == 403 and response.json()['error'] == 'no_account'
    assert len(stack['state']['hits']) == hits
    # and it is still served under its prefix
    assert httpx.get(f'{stack["proxy"]}/h/chat/v1/schema', headers=_hooks('chat')).status_code == 200


@pytest.mark.parametrize(
    'headers, status, code',
    [
        ({'x-rr-engine': TOKEN}, 401, 'no_credential'),
        ({'x-rr-credential': _label('weave')}, 401, 'unknown_engine'),
        ({'x-rr-credential': 'not-a-label', 'x-rr-engine': TOKEN}, 401, 'bad_credential'),
        ({'x-rr-credential': _label('weave'), 'x-rr-engine': 'wrong'}, 401, 'unknown_engine'),
        # a label in the slot alone is not read: the route takes the hooks' header only
        ({'authorization': f'Bearer {_label("weave")}', 'x-rr-engine': TOKEN}, 401, 'no_credential'),
    ],
)
def test_a_request_without_the_hooks_label_and_token_is_refused_before_the_provider(stack, headers, status, code):
    hits = len(stack['state']['hits'])
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers=headers)
    assert (response.status_code, response.json()['error']) == (status, code)
    assert len(stack['state']['hits']) == hits


@pytest.mark.parametrize(
    ('sent', 'binding', 'hooked'),
    [
        pytest.param({'x-rr-binding': 'a' * 32}, 'a' * 32, True, id='bound'),
        pytest.param({'x-rr-binding': '-'}, '', True, id='explicit-none'),
        pytest.param({}, '', False, id='no-part'),
    ],
)
def test_the_unprefixed_route_maps_each_binding_part_to_its_state(stack, sent, binding, hooked):
    # R396: the raw route reads x-rr-binding as the prefixed route does; the type asked is the request's carrier
    stack['state']['engines'].clear()
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers={**_hooks(), **sent})
    assert response.status_code == 200
    ((engine,),) = (stack['state']['engines'],)
    assert (engine.binding, engine.hooked, engine.carrier) == (binding, hooked, 'weave')


def test_each_type_tried_is_asked_uncounted_and_the_request_is_counted_once_under_the_type_that_serves_it(stack):
    # Failing first (CodeRabbit on #3746): each candidate's grant counted the request, so 'other', whose connection
    # is the second opted-in type's, was counted once under 'weave', which never served it, and once under 'weave2'
    stack['state']['engines'].clear()
    stack['state']['admitted'].clear()
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers={**_hooks('other'), 'x-rr-binding': '-'})
    assert response.status_code == 200
    assert [(engine.carrier, engine.counted) for engine in stack['state']['engines']] == [
        ('weave', False),
        ('weave2', False),
    ]
    assert [(engine.carrier, engine.counted, engine.hooked) for engine in stack['state']['admitted']] == [
        ('weave2', True, True)
    ]


def test_a_request_no_type_serves_is_still_counted_once(stack):
    # the pair: the prefixed route counts a request its admission passed whatever the store answers; so does this one
    stack['state']['admitted'].clear()
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers=_hooks('chat'))
    assert response.status_code == 403 and response.json()['error'] == 'no_account'
    assert [(engine.carrier, engine.counted) for engine in stack['state']['admitted']] == [('weave', True)]


def test_a_refusal_of_the_request_itself_is_answered_once_and_counted_once(stack):
    # a label the engine does not hold: the first type's ask refuses it, no other type is asked, and the counted
    # admission refuses it again, so the refusal is counted once
    stack['state']['engines'].clear()
    stack['state']['admitted'].clear()
    foreign = {'x-rr-credential': str(Label('f' * 32, 'weave')), 'x-rr-engine': TOKEN}
    response = httpx.get(f'{stack["proxy"]}/v1/schema', headers=foreign)
    assert (response.status_code, response.json()['error']) == (403, 'not_held')
    assert [engine.carrier for engine in stack['state']['engines']] == ['weave']
    assert [(engine.carrier, engine.counted) for engine in stack['state']['admitted']] == [('weave', True)]


def test_with_the_real_identity_an_unprefixed_request_is_counted_once_under_its_own_type():
    # The real TaskIdentity behind the real cache, on a shared engine where the explicit none is served on its hold
    # and counted: two opted-in types, the label's connection of the second
    import asyncio

    from ai.egress.identity import CachedIdentity
    from ai.egress.task_identity import STATE_NONE, TaskIdentity, unbound_accepted

    engine_id = 'e-unprefixed-count'
    control_id = f'=control/{HEX}'

    class Store:
        async def lookup(self, control, account, provider, scopes=()):
            if (control, account, provider) != (control_id, 'other', 'weave2'):
                return None
            return Grant(control, account, provider, 'http://upstream.test', {'apikey': APIKEY})

    identity = TaskIdentity(
        holds=lambda engine, control: (engine, control) == (engine_id, control_id),
        binding=lambda engine, binding: None,
        accounts=Store(),
    )
    identity.register(engine_id, TOKEN)
    # weave2's rules refuse the path, so the request ends at the type that serves it, before any upstream
    types = types_of(weave=bearer(unprefixed=True), weave2=bearer(unprefixed=True, deny=[{'url': '^/v1/nodes'}]))

    def upstream(request):
        raise AssertionError('nothing goes upstream here')

    async def call():
        client = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app = create_http_app(identity=CachedIdentity(identity), types=types, client=client)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=('127.0.0.1', 50000)), base_url='http://relay'
            ) as engine:
                return await engine.get('/v1/nodes', headers={**_hooks('other'), 'x-rr-binding': '-'})
        finally:
            await client.aclose()

    before = unbound_accepted()
    response = asyncio.run(call())
    after = unbound_accepted()
    # weave2's own rule answered: the request was served as weave2's
    assert (response.status_code, response.json()['error']) == (403, 'request_not_allowed')

    def grew(carrier):
        key = (STATE_NONE, carrier, engine_id)
        return after.get(key, 0) - before.get(key, 0)

    assert (grew('weave'), grew('weave2')) == (0, 1)


def test_the_types_rules_judge_the_unprefixed_path(stack):
    hits = len(stack['state']['hits'])
    response = httpx.get(f'{stack["proxy"]}/v1/nodes', headers=_hooks())
    assert response.status_code == 403 and response.json()['error'] == 'request_not_allowed'
    assert len(stack['state']['hits']) == hits


def test_a_redirect_on_the_origin_comes_back_on_the_proxys_root(stack):
    response = httpx.get(f'{stack["proxy"]}/v1/moved', headers=_hooks())
    assert response.status_code == 302
    assert response.headers['location'] == f'{stack["proxy"]}/v1/schema'


def test_with_no_opted_in_type_the_route_serves_nothing(stack):
    response = httpx.get(f'{stack["plain"]}/v1/schema', headers=_hooks('chat'))
    assert response.status_code == 404


@pytest.mark.parametrize('base', ['proxy', 'plain'])
def test_a_typed_path_with_no_trailing_slash_is_still_redirected_to_its_root(stack, base):
    # the catch-all matches /h/chat before the router's slash redirect could
    # (CodeRabbit on #3674): it gives the same 307, query kept
    response = httpx.get(f'{stack[base]}/h/chat?x=1', headers=_hooks('chat'))
    assert response.status_code == 307
    assert response.headers['location'].endswith('/h/chat/?x=1')


def test_an_escaped_question_mark_is_path_text_and_a_raw_hash_never_reaches_the_provider(stack):
    with httpx.Client() as client:
        request = client.build_request('GET', f'{stack["proxy"]}/v1/a%3Fb', headers=_hooks())
        response = client.send(request)
    assert response.status_code == 200 and response.json()['path'] == '/v1/a?b'
    # A raw "#" in the request line: h11 keeps it (refused, 400); httptools,
    # which this listener runs, drops the fragment, so the rules judge the
    # path the provider gets. Either way no "#" reaches the provider
    import socket

    host, port = stack['proxy'].removeprefix('http://').split(':')
    hooks = ''.join(f'{k}: {v}\r\n' for k, v in _hooks().items())
    with socket.create_connection((host, int(port)), timeout=10) as raw:
        raw.sendall(f'GET /v1/a#b HTTP/1.1\r\nHost: {host}\r\n{hooks}Connection: close\r\n\r\n'.encode())
        status = raw.recv(4096).split(b'\r\n', 1)[0]
    assert b' 400 ' in status or b' 200 ' in status
    assert not any('#' in path for _, path in stack['state']['hits'])


# ==== The member ======================================================================


def test_unprefixed_is_a_flag_on_a_type_whose_key_goes_in_headers_only():
    assert parse_type('w', bearer(unprefixed=True)).unprefixed is True
    assert parse_type('w', bearer()).unprefixed is False
    with pytest.raises(CredentialTypeError, match='unprefixed is true or false'):
        parse_type('w', bearer(unprefixed='yes'))
    with pytest.raises(CredentialTypeError, match='headers only, not query'):
        parse_type('w', kind([{'type': 'query', 'name': 'k', 'value': '$apikey'}], unprefixed=True))
    with pytest.raises(CredentialTypeError, match='headers only, not url'):
        parse_type('w', kind([{'type': 'url', 'value': '/k$apikey'}], unprefixed=True))
    # a gRPC type is never served unprefixed: that route is HTTP's, and would
    # carry a query its rules never judge (Weaviate's two lanes come with its own design)
    grpc = kind(
        [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
        transport='grpc',
        grpcServices=['weaviate.v1.Weaviate'],
        unprefixed=True,
    )
    with pytest.raises(CredentialTypeError, match='not served unprefixed'):
        parse_type('weaviate', grpc)


def test_the_unprefixed_route_never_serves_a_grpc_type_even_from_a_table_built_another_way():
    # the parser refuses the combination; the route checks the transport as well
    import dataclasses

    from ai.egress.credential_types import CredentialTypes

    grpc = parse_type(
        'g',
        kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
            transport='grpc',
            grpcServices=['pkg.Svc'],
        ),
    )
    table = CredentialTypes([dataclasses.replace(grpc, unprefixed=True)])
    app = create_http_app(identity=None, types=table, client=None)

    async def call():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://relay') as engine:
            return await engine.post(
                '/pkg.Svc/Read', headers={'x-rr-credential': _label('weave'), 'x-rr-engine': TOKEN}
            )

    import asyncio

    response = asyncio.run(call())
    assert response.status_code == 404 and response.json()['error'] == 'unknown_provider'
