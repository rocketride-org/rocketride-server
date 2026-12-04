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
A type's ``hostPattern`` on both relays: a request naming its host in ``x-rr-host`` (Pinecone's per-index data plane).

Pinecone's control plane is fixed (``api.pinecone.io``); each index has its
own data-plane host, which the node learns at run time and names per request.
Through the HTTP relay the upstream is a stand-in transport recording each
request; through the gRPC relay it is a grpcio server over TLS whose
certificate names the Pinecone hosts, reached at 127.0.0.1 by a stand-in
resolver and a redirected port (the relay dials 443). A matching host is
reached with the key; a look-alike, or a host on a type that takes none, is
refused before anything is sent; ``x-rr-host`` never goes upstream; and the
named host meets the destination check as any host does.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import itertools
import socket
from concurrent import futures

import grpc
import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.egress import grpc_relay
from ai.egress.core import ProxyCore
from ai.egress.credential_types import CredentialTypes, parse_type
from ai.egress.grpc_relay import GrpcRelay
from ai.egress.http_relay import _PublicBackend, create_http_app, create_upstream_client
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label

from .types_fixture import bearer, kind

CONTROL = '0123456789abcdef0123456789abcdef'
LABEL = str(Label(CONTROL, 'index'))
TOKEN = 'engine-token-host-pattern'
KEY = 'pcsk-REAL-pinecone-key'  # gitleaks:allow (a fixture: the key the relay writes into the Api-Key slot)

#: Pinecone's data-plane patterns, public and PrivateLink.
PATTERNS = ['*.svc.*.pinecone.io', '*.svc.private.*.pinecone.io']

#: Pinecone's control plane: where a request that names no host goes.
CONTROL_PLANE = 'https://api.pinecone.io'

#: An index's data-plane host, as Pinecone's describe_index answers it.
INDEX_HOST = 'idx-abc123.svc.us-east1-gcp.pinecone.io'

#: Its PrivateLink twin.
PRIVATE_HOST = 'idx-abc123.svc.private.us-east-1.pinecone.io'

#: Pinecone's key placement: the Api-Key header, written as gRPC metadata api-key on the gRPC relay.
API_KEY = [{'type': 'header', 'name': 'Api-Key', 'value': '$apikey'}]

#: The HTTP type: its control plane fixed, its data plane named per request.
PINECONE = parse_type('pinecone', kind(API_KEY, CONTROL_PLANE, names=('apikey',), hostPattern=PATTERNS))

#: A type with no hostPattern, beside it.
PLAIN = parse_type('acme', bearer('https://api.example.com'))

#: Hosts both relays refuse for Pinecone's patterns: look-alikes, and what is no host name.
LOOK_ALIKES = [
    'svc.us.pinecone.io.evil.example',
    'a.svc.us.pinecone.io.',
    'x..svc.us.pinecone.io',
    'evil.example/.svc.us.pinecone.io',
    'a.svc.us.pinecone.io:443',
    '93.184.216.34',
    '[::1]',
    'a.svc.us.xn--pinecne-xkb.io',
    'a.b.svc.us.pinecone.io',
    'svc.us.pinecone.io',
]


# ==== The HTTP relay ==========================================================================


class _Upstream(httpx.AsyncBaseTransport):
    """A stand-in for every upstream host: it answers 200 and records each request's host and headers."""

    def __init__(self) -> None:
        self.seen = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.host, request.url.port, dict(request.headers)))
        return httpx.Response(200, json={'host': request.url.host})


class _Identity:
    """Knows one engine; grants each type's connection its origin and key."""

    def __init__(self, origins) -> None:
        self.origins = origins

    async def engine_for(self, token, peer):
        if token != TOKEN:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        if label.control != CONTROL:
            raise IdentityError(403, 'not_held', 'no')
        return Grant(label.control_id, label.account, provider, self.origins[provider], {'apikey': KEY})

    async def admits(self, engine, label):
        return None


def _http(client, named=None, provider='pinecone', path='/describe_index_stats'):
    """One request through the relay app on ``client``; the response, and the traffic metered."""
    metered = []
    app = create_http_app(
        identity=_Identity({'pinecone': CONTROL_PLANE, 'acme': 'https://api.example.com'}),
        types=CredentialTypes([PINECONE, PLAIN]),
        client=client,
        meter=lambda grant, traffic: metered.append(traffic),
    )
    headers = {'x-rr-credential': LABEL, 'x-rr-engine': TOKEN}
    if named is not None:
        headers['x-rr-host'] = named

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy') as engine:
            return await engine.get(f'/h/{provider}{path}', headers=headers)

    return asyncio.run(run()), metered


@pytest.mark.parametrize(
    'named, sent',
    [(INDEX_HOST, INDEX_HOST), (PRIVATE_HOST, PRIVATE_HOST), ('A.SVC.US.PINECONE.IO', 'a.svc.us.pinecone.io')],
)
def test_a_host_matching_a_pattern_is_reached_with_the_key_and_the_header_is_stripped(named, sent):
    upstream = _Upstream()
    response, metered = _http(httpx.AsyncClient(transport=upstream), named)
    assert response.status_code == 200
    ((host, port, headers),) = upstream.seen
    # https://<host> on 443, the encoded lower-case name; the key in its slot, x-rr-host never forwarded
    assert (host, port) == (sent, None)
    assert headers['api-key'] == KEY
    assert 'x-rr-host' not in headers and 'x-rr-credential' not in headers and 'x-rr-engine' not in headers
    # The usage and the audit line name the host used
    (traffic,) = metered
    assert traffic.origin == f'https://{sent}'
    assert f'origin=https://{sent} ' in traffic.audit() and KEY not in traffic.audit()


def test_a_request_naming_no_host_goes_to_the_types_own_origin():
    upstream = _Upstream()
    response, metered = _http(httpx.AsyncClient(transport=upstream))
    assert response.status_code == 200
    assert [host for host, _, _ in upstream.seen] == ['api.pinecone.io']
    assert metered[0].origin == CONTROL_PLANE


@pytest.mark.parametrize('named', LOOK_ALIKES + ['a.svc.us.pinecоne.io'])
def test_a_look_alike_host_is_refused_naming_the_patterns_and_nothing_is_sent(named):
    upstream = _Upstream()
    value = named.encode('utf-8') if not named.isascii() else named
    response, metered = _http(httpx.AsyncClient(transport=upstream), value)
    assert response.status_code == 403
    assert response.json()['error'] == 'host_not_allowed'
    message = response.json()['message']
    assert '*.svc.*.pinecone.io, *.svc.private.*.pinecone.io' in message
    # the refusal names the patterns, never the request's value
    assert 'evil' not in message and 'xn--' not in message and '93.184' not in message
    assert upstream.seen == [] and metered == []


def test_a_type_with_no_host_pattern_refuses_a_request_that_names_a_host():
    upstream = _Upstream()
    response, metered = _http(httpx.AsyncClient(transport=upstream), INDEX_HOST, provider='acme')
    assert response.status_code == 403
    assert response.json()['error'] == 'host_not_allowed'
    assert 'declares no hostPattern' in response.json()['message']
    assert upstream.seen == [] and metered == []


def test_a_host_named_twice_is_refused():
    upstream = _Upstream()
    app = create_http_app(
        identity=_Identity({'pinecone': CONTROL_PLANE}),
        types=CredentialTypes([PINECONE]),
        client=httpx.AsyncClient(transport=upstream),
    )
    headers = [
        ('x-rr-credential', LABEL),
        ('x-rr-engine', TOKEN),
        ('x-rr-host', INDEX_HOST),
        ('x-rr-host', PRIVATE_HOST),
    ]

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://proxy') as engine:
            return await engine.get('/h/pinecone/query', headers=headers)

    response = asyncio.run(run())
    assert response.status_code == 403 and response.json()['error'] == 'host_not_allowed'
    assert upstream.seen == []


class _Connections(httpcore.AsyncNetworkBackend):
    """Records each address and port a connection is opened to, and refuses it."""

    def __init__(self) -> None:
        self.opened = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.opened.append((host, port))
        raise httpcore.ConnectError('a test refuses every upstream connection')


def _checked_client(address):
    """The server's public-only upstream client, its names resolved to ``address`` and no connection opened."""
    lookups = []

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]

    client = create_upstream_client(http2=False, public_only=True)
    connections = _Connections()
    client._transport._pool._network_backend = _PublicBackend(resolver=resolve, inner=connections)
    return client, lookups, connections


@pytest.mark.parametrize('address', ['10.0.0.5', '169.254.169.254', '127.0.0.1'])
def test_a_named_host_meets_the_destination_check_as_any_host_does(address):
    client, lookups, connections = _checked_client(address)
    response, metered = _http(client, INDEX_HOST)
    assert response.status_code == 403
    assert response.json()['error'] == 'destination_refused'
    # the named host was the one resolved and checked, and nothing was opened
    assert lookups == [INDEX_HOST] and connections.opened == []
    assert metered[0].origin == f'https://{INDEX_HOST}'


def test_a_named_host_at_a_public_address_is_connected_to_on_443():
    client, lookups, connections = _checked_client('93.184.216.34')
    response, _ = _http(client, INDEX_HOST)
    assert response.status_code == 502 and response.json()['error'] == 'upstream_unreachable'
    assert lookups == [INDEX_HOST] and connections.opened == [('93.184.216.34', 443)]


# ==== The gRPC relay ==========================================================================

APIKEY_GRPC = [{'type': 'header', 'name': 'Api-Key', 'value': '$apikey'}]

#: The listeners' names, each one new (a core holds one listener per name).
_names = itertools.count()


def _grpc_types():
    """Pinecone's gRPC type (its data plane named per call), and one with no hostPattern."""
    pinecone = kind(
        APIKEY_GRPC,
        CONTROL_PLANE,
        names=('apikey',),
        transport='grpc',
        grpcServices=['pkg.Echo'],
        hostPattern=PATTERNS,
    )
    plain = kind(APIKEY_GRPC, CONTROL_PLANE, names=('apikey',), transport='grpc', grpcServices=['pkg.Plain'])
    return CredentialTypes.from_mapping({'pinecone': pinecone, 'plain': plain}, strict=True)


def _make_cert(directory):
    """A self-signed cert naming the control plane and the data-plane hosts (DNS SANs); returns (cert, key) paths."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'pinecone.test')])
    now = datetime.datetime.now(datetime.timezone.utc)
    names = [x509.DNSName(host) for host in ('api.pinecone.io', INDEX_HOST, PRIVATE_HOST, 'a.svc.us.pinecone.io')]
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([*names, x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / 'cert.pem'
    key_path = directory / 'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return str(cert_path), str(key_path)


class _Provider:
    """A grpcio server over TLS answering /pkg.Echo/Unary and /pkg.Plain/Unary, recording each call's metadata."""

    def __init__(self, cert, key) -> None:
        self.seen = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
        identity = lambda b: b  # noqa: E731 - raw bytes both ways

        def unary(request, context):
            self.seen.append(dict(context.invocation_metadata()))
            return b'echo:' + request

        handler = grpc.unary_unary_rpc_method_handler(unary, identity, identity)
        self.server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': handler}),
                grpc.method_handlers_generic_handler('pkg.Plain', {'Unary': handler}),
            )
        )
        with open(cert, 'rb') as f:
            cert_pem = f.read()
        with open(key, 'rb') as f:
            key_pem = f.read()
        self.port = self.server.add_secure_port('127.0.0.1:0', grpc.ssl_server_credentials([(key_pem, cert_pem)]))
        self.server.start()


@pytest.fixture(scope='module')
def tls_files(tmp_path_factory):
    return _make_cert(tmp_path_factory.mktemp('host-pattern-tls'))


@pytest.fixture(scope='module')
def provider(tls_files):
    made = _Provider(*tls_files)
    try:
        yield made
    finally:
        made.server.stop(0)


@pytest.fixture(scope='module')
def core():
    made = ProxyCore(workers=2, name='egress-host-pattern-test')
    made.start()
    try:
        yield made
    finally:
        made.stop()


@pytest.fixture
def redirected(monkeypatch, provider):
    """Every upstream connection to 127.0.0.1:443 opened to the TLS provider instead; each (address, port) recorded."""
    real = grpc_relay.asyncio.open_connection
    opened = []

    async def open_connection(host, port, **kwargs):
        opened.append((str(host), port))
        if str(host) == '127.0.0.1' and port == 443:
            port = provider.port
        return await real(host, port, **kwargs)

    monkeypatch.setattr(grpc_relay.asyncio, 'open_connection', open_connection)
    return opened


def _relay(core, tls_files, address='127.0.0.1'):
    """A gRPC relay trusting the provider's certificate, its names resolved to ``address``; (its port, lookups, metered)."""
    lookups, metered = [], []

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]

    relay = GrpcRelay(
        identity=_Identity({'pinecone': CONTROL_PLANE, 'plain': CONTROL_PLANE}),
        types=_grpc_types(),
        meter=lambda grant, traffic: metered.append(traffic),
        allow_private=True,
        resolver=resolve,
        context=grpc_relay.upstream_context(ca=tls_files[0]),
    )
    port = core.add_tcp_listener(f'grpc-host-pattern-{next(_names)}', relay.handle, '127.0.0.1').port
    return port, lookups, metered


def _call(port, named=None, path='/pkg.Echo/Unary'):
    """One unary call through the relay; (its answer, None) or (None, its status code)."""
    metadata = [('x-rr-credential', LABEL), ('x-rr-engine', TOKEN)]
    if named is not None:
        metadata.append(('x-rr-host', named))
    with grpc.insecure_channel(f'127.0.0.1:{port}', options=[('grpc.enable_http_proxy', 0)]) as channel:
        try:
            return channel.unary_unary(path)(b'hi', metadata=metadata, timeout=20), None
        except grpc.RpcError as error:
            return None, error.code()


@pytest.mark.parametrize(
    'named, sent',
    [(INDEX_HOST, INDEX_HOST), (PRIVATE_HOST, PRIVATE_HOST), ('A.SVC.US.PINECONE.IO', 'a.svc.us.pinecone.io')],
)
def test_a_grpc_call_naming_a_matching_host_reaches_it_with_the_key_as_api_key_metadata(
    core, tls_files, provider, redirected, named, sent
):
    port, lookups, metered = _relay(core, tls_files)
    seen = len(provider.seen)
    answer, status = _call(port, named)
    assert (answer, status) == (b'echo:hi', None)
    # the named host resolved and checked, reached on 443, its certificate checked for that name
    assert lookups == [sent] and redirected == [('127.0.0.1', 443)]
    metadata = provider.seen[seen]
    assert metadata['api-key'] == KEY
    assert 'x-rr-host' not in metadata and 'x-rr-credential' not in metadata and 'x-rr-engine' not in metadata
    # the usage and the audit line name the host used
    assert metered[-1].origin == f'https://{sent}'


def test_a_grpc_call_naming_no_host_goes_to_the_types_own_origin(core, tls_files, provider, redirected):
    port, lookups, metered = _relay(core, tls_files)
    answer, status = _call(port)
    assert (answer, status) == (b'echo:hi', None)
    assert lookups == ['api.pinecone.io'] and metered[-1].origin == CONTROL_PLANE


@pytest.mark.parametrize('named', LOOK_ALIKES)
def test_a_grpc_call_naming_a_look_alike_is_permission_denied_and_nothing_is_sent(
    core, tls_files, provider, redirected, named
):
    port, lookups, metered = _relay(core, tls_files)
    seen = len(provider.seen)
    answer, status = _call(port, named)
    assert (answer, status) == (None, grpc.StatusCode.PERMISSION_DENIED)
    assert lookups == [] and redirected == [] and metered == [] and len(provider.seen) == seen


def test_a_grpc_type_with_no_host_pattern_refuses_a_call_that_names_a_host(core, tls_files, provider, redirected):
    port, lookups, _ = _relay(core, tls_files)
    seen = len(provider.seen)
    answer, status = _call(port, INDEX_HOST, path='/pkg.Plain/Unary')
    assert (answer, status) == (None, grpc.StatusCode.PERMISSION_DENIED)
    assert lookups == [] and redirected == [] and len(provider.seen) == seen


@pytest.mark.parametrize('address', ['169.254.169.254', '10.9.0.5'])
def test_a_grpc_named_host_meets_the_destination_check(core, tls_files, provider, redirected, address):
    lookups, metered = [], []

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]

    # private addresses refused, as the cloud runs the relay; the metadata address always
    relay = GrpcRelay(
        identity=_Identity({'pinecone': CONTROL_PLANE}),
        types=_grpc_types(),
        meter=lambda grant, traffic: metered.append(traffic),
        resolver=resolve,
        context=grpc_relay.upstream_context(ca=tls_files[0]),
    )
    port = core.add_tcp_listener(f'grpc-host-pattern-{next(_names)}', relay.handle, '127.0.0.1').port
    answer, status = _call(port, INDEX_HOST)
    assert (answer, status) == (None, grpc.StatusCode.PERMISSION_DENIED)
    assert lookups == [INDEX_HOST] and redirected == []
    assert metered[-1].origin == f'https://{INDEX_HOST}'
