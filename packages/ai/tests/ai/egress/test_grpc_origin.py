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
A type's ``grpcOrigin``: an HTTP type serving its gRPC address too (Weaviate's v4 client, REST and gRPC).

The grant carries the gRPC address: the connection's own gRPC URL, else the
one the type's rules derive from its REST origin, as the unconverted weaviate
node's client did. The gRPC relay sends the type's calls there, its one key
written as metadata; the HTTP relay still sends REST to the REST origin. A
connection's Test checks both, each reported apart: REST readiness through
the HTTP relay and gRPC's health service through the gRPC relay. The gRPC
provider is a grpcio server on 127.0.0.1 (cleartext, the relay allowing
private addresses); REST's is a stand-in transport.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from concurrent import futures

import grpc
import httpx
import pytest

from ai.egress.connection_test import run_connection_test
from ai.egress.core import ProxyCore
from ai.egress.credential_types import CredentialTypes, parse_type
from ai.egress.grpc_relay import GrpcRelay
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.keyring import AccountRef, set_keyring_backend
from ai.egress.label import Label
from ai.egress.task_identity import grant_for_row

from .types_fixture import bearer

CONTROL = '0123456789abcdef0123456789abcdef'
LABEL = str(Label(CONTROL, 'store'))
TOKEN = 'engine-token-grpc-origin'
KEY = 'wv-REAL-weaviate-key'  # gitleaks:allow (a fixture: the key the relay writes as metadata)

#: Weaviate's REST origin on its cloud, as a connection names it.
REST = 'https://abc123.c0.europe-west3.gcp.weaviate.cloud'

#: Weaviate's gRPC address as its type would declare it (test_credential_types.WEAVIATE_GRPC).
WEAVIATE_GRPC = {
    'field': '$grpcUrl',
    'derive': [
        {'hostSuffixes': ['.weaviate.cloud'], 'hostPrefix': 'grpc-', 'port': 443, 'tls': True},
        {'hostSuffixes': ['.weaviate.network'], 'hostInsert': 'grpc', 'port': 443, 'tls': True},
        {'port': 50051},
    ],
}

#: Weaviate's key: Authorization, written as gRPC metadata authorization on the gRPC relay.
WEAVIATE = parse_type(
    'weaviate',
    {
        **bearer(names=('url', 'apikey', 'grpcUrl'), grpcServices=['weaviate.v1.Weaviate'], grpcOrigin=WEAVIATE_GRPC),
        'auth': [{'type': 'header', 'name': 'Authorization', 'value': 'Bearer $apikey'}],
    },
)

#: The listeners' names, each one new (a core holds one listener per name).
_names = itertools.count()


# ==== The grant: the connection's own gRPC URL, else derived from its REST origin =========


class _Keyring:
    """The connection row-1 of the weaviate type, with the given plain fields."""

    def __init__(self, fields):
        self.row = AccountRef('row-1', 'user', 'weaviate', 'work', '', fields, ())

    def get(self, row_id):
        return self.row if row_id == 'row-1' else None

    def secret(self, row_id):
        if row_id != 'row-1':
            raise KeyError(row_id)
        return json.dumps({'apikey': KEY})


def _grant(fields):
    """The grant row-1 gets, its keyring holding ``fields``."""
    set_keyring_backend(_Keyring(fields))
    try:
        return asyncio.run(grant_for_row(WEAVIATE, 'row-1', control_id='=control/x', account='work'))
    finally:
        set_keyring_backend(None)


@pytest.mark.parametrize(
    'fields, grpc_origin',
    [
        # a cloud host derives grpc-<host>:443 (connect_to_weaviate_cloud)
        ({'url': REST}, 'https://grpc-abc123.c0.europe-west3.gcp.weaviate.cloud'),
        ({'url': 'https://sandbox-1.weaviate.network'}, 'https://sandbox-1.grpc.weaviate.network'),
        # another host derives <host>:50051 (connect_to_local), the REST origin's scheme
        ({'url': 'http://weaviate.internal:8080'}, 'http://weaviate.internal:50051'),
        ({'url': 'https://weaviate.example.com'}, 'https://weaviate.example.com:50051'),
        # an empty field derives
        ({'url': REST, 'grpcUrl': ''}, 'https://grpc-abc123.c0.europe-west3.gcp.weaviate.cloud'),
        # an explicit field wins
        ({'url': REST, 'grpcUrl': 'grpcs://grpc.example.com:9443'}, 'https://grpc.example.com:9443'),
        ({'url': 'http://weaviate.internal:8080', 'grpcUrl': 'grpc://10.0.0.5:6000'}, 'http://10.0.0.5:6000'),
    ],
)
def test_a_grant_carries_the_grpc_address_its_field_names_or_its_rest_origin_derives(fields, grpc_origin):
    grant = _grant(fields)
    assert grant.grpc_origin == grpc_origin
    # the REST origin is the grant's origin, as it always was
    assert grant.origin == fields['url']


def test_a_field_holding_no_grpc_url_refuses_the_grant_naming_the_field_never_its_value():
    with pytest.raises(IdentityError) as refused:
        _grant({'url': REST, 'grpcUrl': 'grpc.example.com:9443/secret-path'})
    assert refused.value.code == 'bad_origin'
    assert 'grpcUrl' in str(refused.value) and 'secret-path' not in str(refused.value)


def test_a_type_with_no_grpc_origin_grants_none():
    set_keyring_backend(_Keyring({'url': REST}))
    try:
        plain = parse_type('weaviate', bearer())
        grant = asyncio.run(grant_for_row(plain, 'row-1', control_id='=control/x', account='work'))
    finally:
        set_keyring_backend(None)
    assert grant.grpc_origin == ''


# ==== The relays: gRPC to the gRPC address, REST to the REST origin =========================


class _Provider:
    """A grpcio server answering /weaviate.v1.Weaviate/Search and gRPC's health check, recording each call's metadata."""

    def __init__(self) -> None:
        self.seen = []
        self.health = b'\x08\x01'  # SERVING
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        identity = lambda b: b  # noqa: E731 - raw bytes both ways

        def search(request, context):
            self.seen.append(('search', dict(context.invocation_metadata())))
            return b'found:' + request

        def check(request, context):
            self.seen.append(('health', dict(context.invocation_metadata())))
            return self.health

        self.server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler(
                    'weaviate.v1.Weaviate', {'Search': grpc.unary_unary_rpc_method_handler(search, identity, identity)}
                ),
                grpc.method_handlers_generic_handler(
                    'grpc.health.v1.Health', {'Check': grpc.unary_unary_rpc_method_handler(check, identity, identity)}
                ),
            )
        )
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()

    @property
    def address(self) -> str:
        """Where the provider answers, as a grant's grpc_origin names it."""
        return f'http://127.0.0.1:{self.port}'


@pytest.fixture
def provider():
    made = _Provider()
    try:
        yield made
    finally:
        made.server.stop(0)


@pytest.fixture(scope='module')
def core():
    made = ProxyCore(workers=2, name='egress-grpc-origin-test')
    made.start()
    try:
        yield made
    finally:
        made.stop()


class _Identity:
    """Knows one engine; grants the weaviate connection its REST origin and its gRPC address."""

    def __init__(self, grpc_origin: str) -> None:
        self.grpc_origin = grpc_origin

    async def engine_for(self, token, peer):
        if token != TOKEN:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        return Grant(label.control_id, label.account, provider, REST, {'apikey': KEY}, grpc_origin=self.grpc_origin)

    async def admits(self, engine, label):
        return None


def _call(core, grpc_origin, metered):
    """One Search call through a gRPC relay granting ``grpc_origin``; (its answer, None) or (None, its status code)."""
    relay = GrpcRelay(
        identity=_Identity(grpc_origin),
        types=CredentialTypes([WEAVIATE]),
        meter=lambda grant, traffic: metered.append(traffic),
        allow_private=True,
    )
    port = core.add_tcp_listener(f'grpc-origin-{next(_names)}', relay.handle, '127.0.0.1').port
    metadata = (('x-rr-credential', LABEL), ('x-rr-engine', TOKEN))
    with grpc.insecure_channel(f'127.0.0.1:{port}', options=[('grpc.enable_http_proxy', 0)]) as channel:
        try:
            return channel.unary_unary('/weaviate.v1.Weaviate/Search')(b'q', metadata=metadata, timeout=20), None
        except grpc.RpcError as error:
            return None, error.code()


def test_the_grpc_relay_sends_the_types_calls_to_its_grpc_address_with_the_key_as_metadata(core, provider):
    metered = []
    answer, status = _call(core, provider.address, metered)
    assert (answer, status) == (b'found:q', None)
    ((kind, metadata),) = provider.seen
    # the header placement written as gRPC metadata, its name lower-cased
    assert kind == 'search' and metadata['authorization'] == f'Bearer {KEY}'
    assert 'x-rr-credential' not in metadata and 'x-rr-engine' not in metadata
    # booked and audited at the gRPC address, never the REST origin
    assert metered[-1].origin == provider.address


def test_a_grant_with_no_grpc_address_is_permission_denied(core, provider):
    metered = []
    assert _call(core, '', metered) == (None, grpc.StatusCode.PERMISSION_DENIED)
    assert provider.seen == [] and metered == []


def test_the_http_relay_still_sends_rest_to_the_rest_origin():
    seen = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.host, request.url.path, request.headers.get('authorization')))
        return httpx.Response(200, json={})

    app = create_http_app(
        identity=_Identity('http://127.0.0.1:1'),
        types=CredentialTypes([WEAVIATE]),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy') as engine:
            headers = {'x-rr-credential': LABEL, 'x-rr-engine': TOKEN}
            return await engine.get('/h/weaviate/v1/schema', headers=headers)

    assert asyncio.run(run()).status_code == 200
    assert seen == [('abc123.c0.europe-west3.gcp.weaviate.cloud', '/v1/schema', f'Bearer {KEY}')]


# ==== The Test: REST readiness and gRPC health, each reported apart ========================


def _test(provider, rest_status=200, relay=True):
    """Run the weaviate connection's Test: REST at REST through a stand-in, gRPC at the provider; (answer, REST paths, lines)."""
    paths, lines = [], []

    async def handler(request: httpx.Request) -> httpx.Response:
        paths.append((request.method, request.url.host, request.url.path, request.headers.get('authorization')))
        return httpx.Response(rest_status, json={})

    async def grant_for(scope):
        return Grant(
            '=control/' + '0' * 32, 'connection-test', 'weaviate', REST, {'apikey': KEY}, grpc_origin=provider.address
        )

    def relay_for(identity, types, meter):
        return GrpcRelay(identity=identity, types=types, meter=meter, allow_private=True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_connection_test(
                WEAVIATE,
                [],
                grant_for=grant_for,
                client=client,
                grpc_relay=relay_for if relay else None,
                audit=lines.append,
            )

    return asyncio.run(run()), paths, lines


def test_a_connections_test_checks_rest_readiness_and_grpc_health_apart(provider):
    answer, paths, lines = _test(provider)
    assert answer['ok'] is True
    rest, grpc_check = answer['results']
    host = 'abc123.c0.europe-west3.gcp.weaviate.cloud'
    # REST: Weaviate's readiness, the type declaring no test, with the key
    assert paths == [('GET', host, '/v1/.well-known/ready', f'Bearer {KEY}')]
    assert rest == {'ok': True, 'status': 200, 'check': 'rest', 'address': REST, 'message': f'REST at {REST}: HTTP 200'}
    # gRPC: the health service at the gRPC address, with the key as metadata
    assert grpc_check == {
        'ok': True,
        'check': 'grpc',
        'address': provider.address,
        'message': f'gRPC at {provider.address}: gRPC OK',
    }
    ((kind, metadata),) = provider.seen
    assert kind == 'health' and metadata['authorization'] == f'Bearer {KEY}'
    assert len(lines) == 2 and KEY not in json.dumps(answer) and KEY not in ''.join(lines)


def test_a_rest_failure_names_the_rest_address_and_the_grpc_check_still_runs(provider):
    answer, _, _ = _test(provider, rest_status=503)
    rest, grpc_check = answer['results']
    assert answer['ok'] is False
    assert rest['ok'] is False and rest['message'] == f'REST at {REST}: HTTP 503'
    assert grpc_check['ok'] is True
    assert answer['message'] == f'failed: REST at {REST}: HTTP 503'


@pytest.mark.parametrize(
    'health, said', [(b'\x08\x02', 'NOT_SERVING'), (b'', 'UNKNOWN'), (b'\x08\x03', 'SERVICE_UNKNOWN')]
)
def test_a_grpc_health_that_is_not_serving_fails_naming_the_grpc_address(provider, health, said):
    provider.health = health
    answer, _, _ = _test(provider)
    rest, grpc_check = answer['results']
    assert rest['ok'] is True and grpc_check['ok'] is False
    assert grpc_check['code'] == 'health'
    assert grpc_check['message'] == f'gRPC at {provider.address}: gRPC OK, but the health service answered {said}'
    assert KEY not in json.dumps(answer)


def test_a_grpc_address_that_cannot_be_reached_fails_naming_it(provider):
    provider.server.stop(0)
    answer, _, _ = _test(provider)
    rest, grpc_check = answer['results']
    assert rest['ok'] is True and grpc_check['ok'] is False
    assert grpc_check['message'].startswith(f'gRPC at {provider.address}: ')
    assert KEY not in json.dumps(answer)


def test_where_the_proxy_runs_no_grpc_listener_the_grpc_check_fails_saying_so(provider):
    answer, _, _ = _test(provider, relay=False)
    rest, grpc_check = answer['results']
    assert rest['ok'] is True
    assert grpc_check == {
        'ok': False,
        'code': 'unavailable',
        'check': 'grpc',
        'address': provider.address,
        'message': (
            f'gRPC at {provider.address}: this egress proxy runs no gRPC listener, '
            'so the gRPC address cannot be tested here'
        ),
    }
