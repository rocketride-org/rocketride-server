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
The gRPC relay (``ai.egress.grpc_relay``), past the plain relay: TLS upstreams, one engine per connection, destination checks, a provider's GOAWAY and token flows.

The provider is a grpcio server with generic handlers (raw bytes, no protos),
over TLS where a test needs it, or a raw h2 server where a test needs frames
grpcio would never send (a GOAWAY after one call); the engine is a grpcio
channel, or a raw h2 connection where a test needs two streams on one
connection.
"""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import itertools
import socket
import ssl
import threading
import time
from concurrent import futures
from dataclasses import replace
from pathlib import Path

import grpc
import h2.config
import h2.connection
import h2.events
import h2.exceptions
import h2.settings
import httpx
import pytest
from cryptography import x509
from hyperframe.frame import GoAwayFrame
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.egress import grpc_relay
from ai.egress.core import ProxyCore
from ai.egress.flows import FLOWS, TokenFlow, register
from ai.egress.grpc_relay import GrpcRelay
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label
from ai.egress.trust import operator_roots

from .types_fixture import kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
LABEL = str(Label(HEX, 'store'))
TOKEN = 'engine-token-1'
TOKEN_B = 'engine-token-2'
APIKEY = 'sk-REAL-grpc-key'  # gitleaks:allow (a fixture: the key the relay writes into the metadata slot)
MINTED = 'at-MINTED-grpc-access-token'  # gitleaks:allow (a fixture: the token the test flow mints)
FLOW_NAME = 'test-grpc-mint'

#: Options every engine-side channel gets, as the nodes give theirs: never the environment's proxy
OPTIONS = [('grpc.enable_http_proxy', 0)]

#: The listeners' names, each one new (a core holds one listener per name)
_names = itertools.count()


# ==== The providers ======================================================================


class _Provider:
    """A grpcio server answering /pkg.Echo/Unary, /pkg.Minted/Unary and /pkg.Minted/Drop, recording each call's metadata."""

    def __init__(self, credentials=None) -> None:
        """
        Args:
            credentials: ``grpc.ssl_server_credentials`` for a TLS port, or None for cleartext.
        """
        self.seen = []
        self.calls = 0
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
        identity = lambda b: b  # noqa: E731 - raw bytes both ways

        def unary(request, context):
            self.calls += 1
            self.seen.append(dict(context.invocation_metadata()))
            return b'echo:' + request

        handler = grpc.unary_unary_rpc_method_handler(unary, identity, identity)
        self.server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': handler}),
                grpc.method_handlers_generic_handler('pkg.Minted', {'Unary': handler, 'Drop': handler}),
            )
        )
        if credentials is None:
            self.port = self.server.add_insecure_port('127.0.0.1:0')
        else:
            self.port = self.server.add_secure_port('127.0.0.1:0', credentials)
        self.server.start()


class _H2Provider:
    """
    A raw h2 server: it answers each call ``echo:<body>``; on its first connection it then sends GOAWAY naming that call's stream and keeps the socket open.

    It counts the sockets it accepted and the ones the relay closed (it never
    closes one first), and records each call's connection.
    """

    def __init__(self, mid_call: bool = False) -> None:
        """
        Args:
            mid_call: Send the GOAWAY between the call's response headers and the rest of it, as a server
                shutting down gracefully does, rather than after its trailers.
        """
        self.mid_call = mid_call
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.accepted = 0
        self.closed = 0
        self.calls = []
        self._lock = threading.Lock()
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        """Stop accepting."""
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            with self._lock:
                index = self.accepted
                self.accepted += 1
            threading.Thread(target=self._serve, args=(sock, index), daemon=True).start()

    def _serve(self, sock: socket.socket, index: int) -> None:
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        bodies = {}
        goaway_sent = False
        try:
            sock.sendall(conn.data_to_send())
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                if goaway_sent:
                    # the socket stays open, and nothing more is answered on it
                    continue
                try:
                    events = conn.receive_data(data)
                except h2.exceptions.ProtocolError:
                    continue
                for event in events:
                    if isinstance(event, h2.events.RequestReceived):
                        bodies[event.stream_id] = b''
                        with self._lock:
                            self.calls.append((index, dict(event.headers)))
                    elif isinstance(event, h2.events.DataReceived):
                        bodies[event.stream_id] = bodies.get(event.stream_id, b'') + event.data
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, h2.events.StreamEnded):
                        body = bodies.pop(event.stream_id, b'')[5:]
                        conn.send_headers(
                            event.stream_id, [(b':status', b'200'), (b'content-type', b'application/grpc')]
                        )
                        if index == 0 and self.mid_call:
                            # h2 sends nothing after its own GOAWAY, so this one is built by hand
                            goaway = GoAwayFrame(0)
                            goaway.last_stream_id = event.stream_id
                            sock.sendall(conn.data_to_send() + goaway.serialize())
                        conn.send_data(event.stream_id, _message(b'echo:' + body))
                        conn.send_headers(event.stream_id, [(b'grpc-status', b'0')], end_stream=True)
                        if index == 0:
                            if not self.mid_call:
                                conn.close_connection(last_stream_id=event.stream_id)
                            goaway_sent = True
                            break
                sock.sendall(conn.data_to_send())
        except OSError:
            pass
        finally:
            with self._lock:
                self.closed += 1
            sock.close()


class _Http1TlsServer:
    """A TLS server whose ALPN offers only http/1.1: it completes each handshake, records what the client sends, and closes."""

    def __init__(self, cert: str, key: str) -> None:
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(cert, key)
        self.context.set_alpn_protocols(['http/1.1'])
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        self.handshakes = []
        self.received = []
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self) -> None:
        """Stop accepting."""
        self.listener.close()

    def _run(self) -> None:
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                tls = self.context.wrap_socket(raw, server_side=True)
            except (ssl.SSLError, OSError):
                raw.close()
                continue
            self.handshakes.append(tls.selected_alpn_protocol())
            got = b''
            tls.settimeout(3)
            try:
                while True:
                    chunk = tls.recv(65536)
                    if not chunk:
                        break
                    got += chunk
            except (ssl.SSLError, OSError):
                pass
            self.received.append(got)
            try:
                tls.close()
            except OSError:
                pass


class _Identity:
    """Engines by token (TOKEN is ``e1`` unless told otherwise), and every label of HEX granted with one origin."""

    def __init__(self, origin: str, engines=None) -> None:
        self.origin = origin
        self.engines = engines or {TOKEN: 'e1'}

    async def engine_for(self, token, peer):
        if token not in self.engines:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef(self.engines[token])

    async def grant(self, engine, label, provider):
        if label.control != HEX:
            raise IdentityError(403, 'not_held', 'no')
        return Grant(label.control_id, label.account, provider, self.origin, {'apikey': APIKEY}, targets=())

    async def admits(self, engine, label):
        return None


def _types():
    bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
    return types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo']))


def _make_cert(directory):
    """A self-signed cert and key for 127.0.0.1 (an IP SAN), written into ``directory``; returns (cert, key) paths."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, '127.0.0.1')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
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


@pytest.fixture(scope='module')
def core():
    made = ProxyCore(workers=2, name='egress-grpc-more-test')
    made.start()
    try:
        yield made
    finally:
        made.stop()


@pytest.fixture(scope='module')
def provider():
    made = _Provider()
    try:
        yield made
    finally:
        made.server.stop(0)


@pytest.fixture(scope='module')
def tls_files(tmp_path_factory):
    return _make_cert(tmp_path_factory.mktemp('grpc-tls'))


def _listen(core, relay):
    """The relay on a listener of its own; returns its port."""
    return core.add_tcp_listener(f'grpc-more-{next(_names)}', relay.handle, '127.0.0.1').port


def _channel(port, options=OPTIONS):
    return grpc.insecure_channel(f'127.0.0.1:{port}', options=options)


def _hooks(label=LABEL, token=TOKEN):
    return (('x-rr-credential', label), ('x-rr-engine', token))


def _unary(channel, path, body=b'hi', metadata=_hooks(), timeout=20):
    call = channel.unary_unary(path)
    return call.with_call(body, metadata=metadata, timeout=timeout)


def _refused(port, path='/pkg.Echo/Unary'):
    """The status a call through the relay on ``port`` is refused with."""
    with _channel(port) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, path)
    return refused.value.code()


def _wait(condition, seconds=5.0):
    """Wait until ``condition()`` holds or the time is up; returns whether it held."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


# ==== Raw HTTP/2 on the engine's side ==========================================================


def _message(body):
    """A gRPC message: a 5-byte prefix (uncompressed, length), then the body."""
    return b'\x00' + len(body).to_bytes(4, 'big') + body


def _raw(port):
    """A raw h2 client connection: (socket, connection), the preface sent."""
    sock = socket.create_connection(('127.0.0.1', port), timeout=10)
    conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding=None))
    conn.initiate_connection()
    sock.sendall(conn.data_to_send())
    return sock, conn


def _request_headers(path=b'/pkg.Echo/Unary', token=TOKEN):
    return [
        (b':method', b'POST'),
        (b':scheme', b'http'),
        (b':authority', b'relay'),
        (b':path', path),
        (b'content-type', b'application/grpc'),
        (b'te', b'trailers'),
        (b'x-rr-credential', LABEL.encode()),
        (b'x-rr-engine', token.encode()),
    ]


def _events_until(sock, conn, done, seconds=10):
    """Read events until ``done(events)`` holds, the connection ends, or the time is up; returns every event."""
    seen = []
    deadline = time.monotonic() + seconds
    sock.settimeout(0.5)
    while time.monotonic() < deadline:
        try:
            data = sock.recv(65536)
        except socket.timeout:
            continue
        except OSError:
            break
        if not data:
            break
        try:
            seen.extend(conn.receive_data(data))
        except h2.exceptions.ProtocolError:
            break
        out = conn.data_to_send()
        if out:
            try:
                sock.sendall(out)
            except OSError:
                break
        if done(seen):
            break
    return seen


def _raw_call(sock, conn, stream_id, token=TOKEN, body=b'hi'):
    """One unary call on a raw connection: (its headers and trailers merged, its data)."""
    conn.send_headers(stream_id, _request_headers(token=token))
    conn.send_data(stream_id, _message(body), end_stream=True)
    sock.sendall(conn.data_to_send())

    def ended(events):
        return any(
            isinstance(e, (h2.events.StreamEnded, h2.events.StreamReset)) and e.stream_id == stream_id for e in events
        )

    seen = _events_until(sock, conn, ended)
    assert ended(seen), f'stream {stream_id} did not end'
    headers = {}
    for event in seen:
        if isinstance(event, (h2.events.ResponseReceived, h2.events.TrailersReceived)) and event.stream_id == stream_id:
            headers.update(dict(event.headers))
    data = b''.join(e.data for e in seen if isinstance(e, h2.events.DataReceived) and e.stream_id == stream_id)
    return headers, data


# ==== A TLS upstream ================================================================================


def test_a_tls_upstream_trusted_by_the_relays_context_gets_the_call_with_the_key(core, tls_files):
    cert, key = tls_files
    with open(cert, 'rb') as f:
        cert_pem = f.read()
    with open(key, 'rb') as f:
        key_pem = f.read()
    tls = _Provider(grpc.ssl_server_credentials([(key_pem, cert_pem)]))
    try:
        origin = f'https://127.0.0.1:{tls.port}'
        trusted = GrpcRelay(
            identity=_Identity(origin),
            types=_types(),
            allow_private=True,
            context=grpc_relay.upstream_context(ca=cert),
        )
        with _channel(_listen(core, trusted)) as channel:
            response, _ = _unary(channel, '/pkg.Echo/Unary')
        assert response == b'echo:hi'
        assert tls.calls == 1
        assert tls.seen[-1]['authorization'] == f'Bearer {APIKEY}'

        # the same provider through a relay that does not trust its certificate: refused, its handler never runs
        untrusted = GrpcRelay(identity=_Identity(origin), types=_types(), allow_private=True)
        assert _refused(_listen(core, untrusted)) == grpc.StatusCode.UNAVAILABLE
        assert tls.calls == 1
    finally:
        tls.server.stop(0)


def test_a_tls_upstream_that_negotiates_no_h2_is_unavailable_and_is_sent_no_http2(core, tls_files):
    cert, key = tls_files
    server = _Http1TlsServer(cert, key)
    try:
        relay = GrpcRelay(
            identity=_Identity(f'https://127.0.0.1:{server.port}'),
            types=_types(),
            allow_private=True,
            context=grpc_relay.upstream_context(ca=cert),
        )
        assert _refused(_listen(core, relay)) == grpc.StatusCode.UNAVAILABLE
        assert _wait(lambda: len(server.received) >= 1)
    finally:
        server.stop()
    # the handshake completed with no protocol chosen, and the relay sent no HTTP/2 over it
    assert server.handshakes[0] is None
    assert all(b'PRI * HTTP/2.0' not in got for got in server.received)


# ==== One engine per connection ======================================================================


def test_a_connection_serves_the_first_engine_it_proves_and_refuses_another(core, provider):
    identity = _Identity(f'http://127.0.0.1:{provider.port}', {TOKEN: 'engine-a', TOKEN_B: 'engine-b'})
    relay = GrpcRelay(identity=identity, types=_types(), allow_private=True)
    calls = provider.calls
    sock, conn = _raw(_listen(core, relay))
    with sock:
        headers, data = _raw_call(sock, conn, 1, token=TOKEN)
        assert headers.get(b'grpc-status') == b'0'
        assert data == _message(b'echo:hi')
        assert provider.calls == calls + 1

        # a valid token of another engine, on the same connection
        headers, _ = _raw_call(sock, conn, 3, token=TOKEN_B)
    assert headers.get(b'grpc-status') == str(grpc_relay.UNAUTHENTICATED).encode()
    assert provider.calls == calls + 1


# ==== Destination checks ===============================================================================


def _resolver(address):
    """A resolver that answers every lookup with one address, recording the names asked."""
    lookups = []

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (address, port))]

    return resolve, lookups


@pytest.fixture
def connects(monkeypatch):
    """Every connection the relay opens upstream, recorded and refused (no socket is opened)."""
    attempts = []

    async def refuse(host, port, **kwargs):
        attempts.append((str(host), port))
        raise ConnectionRefusedError('a test refuses every upstream connection')

    monkeypatch.setattr(grpc_relay.asyncio, 'open_connection', refuse)
    return attempts


def test_a_name_resolving_to_the_metadata_address_is_permission_denied_with_no_connection(core, connects):
    resolve, lookups = _resolver('169.254.169.254')
    relay = GrpcRelay(identity=_Identity('https://metadata.example.test'), types=_types(), resolver=resolve)
    assert _refused(_listen(core, relay)) == grpc.StatusCode.PERMISSION_DENIED
    assert lookups == ['metadata.example.test']
    assert connects == []

    # a public answer is connected to: the stand-in sees it, so the refusal above was the check's
    public, _ = _resolver('93.184.216.34')
    relay = GrpcRelay(identity=_Identity('https://public.example.test'), types=_types(), resolver=public)
    assert _refused(_listen(core, relay)) == grpc.StatusCode.UNAVAILABLE
    assert connects == [('93.184.216.34', 443)]


def test_an_extra_refused_range_is_permission_denied_where_private_addresses_are_allowed(core, connects):
    resolve, lookups = _resolver('10.9.0.5')
    relay = GrpcRelay(
        identity=_Identity('https://cluster.example.test'),
        types=_types(),
        resolver=resolve,
        allow_private=True,
        extra_refused=('10.9.0.0/16',),
    )
    assert _refused(_listen(core, relay)) == grpc.StatusCode.PERMISSION_DENIED
    assert lookups == ['cluster.example.test']
    assert connects == []

    # without the range, the same private address is connected to
    relay = GrpcRelay(
        identity=_Identity('https://cluster.example.test'), types=_types(), resolver=resolve, allow_private=True
    )
    assert _refused(_listen(core, relay)) == grpc.StatusCode.UNAVAILABLE
    assert connects == [('10.9.0.5', 443)]


# ==== A provider's GOAWAY ===============================================================================


def test_after_a_providers_goaway_the_next_call_opens_a_new_connection_and_none_is_leaked(core):
    upstream = _H2Provider()
    try:
        relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{upstream.port}'), types=_types(), allow_private=True)
        sock, conn = _raw(_listen(core, relay))
        with sock:
            headers, data = _raw_call(sock, conn, 1, body=b'one')
            assert headers.get(b'grpc-status') == b'0'
            assert data == _message(b'echo:one')
            # the relay has read the GOAWAY that followed the answer
            assert _wait(
                lambda: any(
                    up.goaway_id is not None for down in list(relay.connections) for up in list(down.upstreams.values())
                )
            )

            headers, data = _raw_call(sock, conn, 3, body=b'two')
            assert headers.get(b'grpc-status') == b'0'
            assert data == _message(b'echo:two')
            assert upstream.accepted == 2
            assert [index for index, _ in upstream.calls] == [0, 1]
            assert all(seen[b'authorization'] == f'Bearer {APIKEY}'.encode() for _, seen in upstream.calls)

        # the engine hung up: the relay closes every provider socket it opened
        assert _wait(lambda: upstream.closed == upstream.accepted, seconds=5)
        assert upstream.accepted == 2
    finally:
        upstream.stop()


def test_a_call_a_providers_goaway_lets_finish_finishes_and_then_the_relay_closes_that_connection(core):
    # h2 alone refuses every frame after a GOAWAY, which would cut off the call it names
    upstream = _H2Provider(mid_call=True)
    try:
        relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{upstream.port}'), types=_types(), allow_private=True)
        sock, conn = _raw(_listen(core, relay))
        with sock:
            headers, data = _raw_call(sock, conn, 1, body=b'one')
            assert headers.get(b'grpc-status') == b'0'
            assert data == _message(b'echo:one')
            # its last stream ended: the relay closes the connection with the engine still on
            assert _wait(lambda: upstream.closed == 1, seconds=5)

            headers, data = _raw_call(sock, conn, 3, body=b'two')
            assert headers.get(b'grpc-status') == b'0' and data == _message(b'echo:two')
            assert [index for index, _ in upstream.calls] == [0, 1]
    finally:
        upstream.stop()


# ==== A token flow on a gRPC type ===========================================================================


class _Minter(TokenFlow):
    """A token flow that mints MINTED from the connection's apikey, counting its mints."""

    name = FLOW_NAME
    required = frozenset({'apikey'})
    provides = frozenset({'accessToken'})

    def __init__(self) -> None:
        self.minted = 0
        self.forgotten = []

    async def fields(self, grant, client):
        self.minted += 1
        assert grant.secrets['apikey'] == APIKEY
        return {'accessToken': MINTED}

    def forget(self, grant):
        self.forgotten.append(grant.secrets.get('accessToken'))


@pytest.fixture
def minter():
    """The flow, registered for the test and taken out after (what was registered before comes back)."""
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


def test_a_grpc_type_with_a_token_flow_sends_the_minted_token_and_a_denied_call_mints_nothing(core, provider, minter):
    types = types_of(
        minted=kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
            names=('url', 'apikey', 'accessToken'),
            transport='grpc',
            grpcServices=['pkg.Minted'],
            token=FLOW_NAME,
            deny=[{'url': r'^/pkg\.Minted/Drop$'}],
        )
    )
    flow_client = httpx.AsyncClient()
    try:
        relay = GrpcRelay(
            identity=_Identity(f'http://127.0.0.1:{provider.port}'),
            types=types,
            flow_client=flow_client,
            allow_private=True,
        )
        port = _listen(core, relay)
        calls = provider.calls
        with _channel(port) as channel:
            response, _ = _unary(channel, '/pkg.Minted/Unary')
            assert response == b'echo:hi'
            assert minter.minted == 1
            assert provider.calls == calls + 1
            assert provider.seen[-1]['authorization'] == f'Bearer {MINTED}'

            # the type's deny rule refuses the call before any token is minted
            with pytest.raises(grpc.RpcError) as refused:
                _unary(channel, '/pkg.Minted/Drop')
        assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
        assert minter.minted == 1
        assert provider.calls == calls + 1
    finally:
        asyncio.run(flow_client.aclose())


@pytest.mark.parametrize(
    ('code', 'forgets'),
    [
        (grpc.StatusCode.UNAUTHENTICATED, True),
        (grpc.StatusCode.PERMISSION_DENIED, False),
        (grpc.StatusCode.UNAVAILABLE, False),
    ],
)
def test_a_provider_refusing_the_minted_token_makes_the_flow_forget_it(core, minter, code, forgets):
    # Status's read of #3674: as the HTTP relay does on a 401, a provider's
    # UNAUTHENTICATED tells the flow its token was refused, so the next call
    # mints anew; PERMISSION_DENIED and UNAVAILABLE say nothing about the token
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))

    def refuse(request, context):
        context.abort(code, 'refused by the provider')

    identity = lambda b: b  # noqa: E731 - raw bytes both ways
    handler = grpc.unary_unary_rpc_method_handler(refuse, identity, identity)
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler('pkg.Minted', {'Unary': handler}),))
    port = server.add_insecure_port('127.0.0.1:0')
    server.start()
    types = types_of(
        minted=kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}],
            names=('url', 'apikey', 'accessToken'),
            transport='grpc',
            grpcServices=['pkg.Minted'],
            token=FLOW_NAME,
        )
    )
    flow_client = httpx.AsyncClient()
    try:
        relay = GrpcRelay(
            identity=_Identity(f'http://127.0.0.1:{port}'), types=types, flow_client=flow_client, allow_private=True
        )
        with _channel(_listen(core, relay)) as channel:
            with pytest.raises(grpc.RpcError) as refused:
                _unary(channel, '/pkg.Minted/Unary')
        assert refused.value.code() == code
        assert minter.forgotten == ([MINTED] if forgets else [])
    finally:
        server.stop(0)
        asyncio.run(flow_client.aclose())


def test_a_control_released_while_its_grant_is_looked_up_resets_the_stream_and_sends_nothing(core, provider):
    # CodeRabbit T7 on #3674: the stream answers for its label's control before
    # the lookup, so a release while the grant is awaited cuts it
    import concurrent.futures

    asking, release = threading.Event(), threading.Event()

    class SlowIdentity(_Identity):
        async def grant(self, engine, label, provider_name):
            asking.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            return await super().grant(engine, label, provider_name)

    relay = GrpcRelay(identity=SlowIdentity(f'http://127.0.0.1:{provider.port}'), types=_types(), allow_private=True)
    port = _listen(core, relay)
    calls = provider.calls
    with _channel(port) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        call = pool.submit(_unary, channel, '/pkg.Echo/Unary')
        assert asking.wait(10)
        closed = threading.Event()
        core.call_soon(lambda: (relay.close_control(f'=control/{HEX}'), closed.set()))
        assert closed.wait(10)
        release.set()
        with pytest.raises(grpc.RpcError) as cut:
            call.result(timeout=20)
    assert cut.value.code() in (grpc.StatusCode.CANCELLED, grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.INTERNAL)
    assert provider.calls == calls


def test_a_cancelled_rpc_leaves_a_shared_connect_to_the_rpc_still_waiting(core, provider, monkeypatch):
    # CodeRabbit N3 on #3674: two RPCs wait on one connect to the provider; the
    # first one's deadline cancels it mid-connect; the second still gets through
    import concurrent.futures

    started, release = threading.Event(), threading.Event()
    real = grpc_relay.asyncio.open_connection

    async def slow(*args, **kwargs):
        started.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return await real(*args, **kwargs)

    monkeypatch.setattr(grpc_relay.asyncio, 'open_connection', slow)
    relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{provider.port}'), types=_types(), allow_private=True)
    port = _listen(core, relay)
    with _channel(port) as channel, concurrent.futures.ThreadPoolExecutor(2) as pool:
        first = pool.submit(_unary, channel, '/pkg.Echo/Unary', b'one', _hooks(), 0.5)
        assert started.wait(10)
        second = pool.submit(_unary, channel, '/pkg.Echo/Unary', b'two', _hooks(), 20)
        with pytest.raises(grpc.RpcError) as cancelled:
            first.result(timeout=10)
        assert cancelled.value.code() == grpc.StatusCode.DEADLINE_EXCEEDED
        release.set()
        response, _ = second.result(timeout=20)
    assert response == b'echo:two'


class _HoldingProvider:
    """A raw h2 server: it answers each call with its headers and one DATA frame of ``size`` bytes, then holds the stream open."""

    def __init__(self, size: int) -> None:
        self.size = size
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        """Stop accepting."""
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        try:
            sock.sendall(conn.data_to_send())
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                try:
                    events = conn.receive_data(data)
                except h2.exceptions.ProtocolError:
                    break
                for event in events:
                    if isinstance(event, h2.events.DataReceived):
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, h2.events.StreamEnded):
                        conn.send_headers(
                            event.stream_id, [(b':status', b'200'), (b'content-type', b'application/grpc')]
                        )
                        conn.send_data(event.stream_id, b'x' * self.size)
                sock.sendall(conn.data_to_send())
        except OSError:
            pass
        finally:
            sock.close()


def test_data_the_engine_resets_while_its_window_is_shut_gives_the_provider_its_window_back(core, monkeypatch):
    # CodeRabbit on #3674 (T8, T13): the reverse pump has taken the provider's
    # DATA from the queue and waits for the engine's window when the engine
    # resets the stream; the provider's window for that DATA still goes back,
    # else each such reset shrinks the provider connection's window for good
    size = 1000
    upstream = _HoldingProvider(size)
    acked = []
    blocked = threading.Event()
    real_ack = grpc_relay._Upstream.ack
    real_send = grpc_relay._Downstream.send_data

    def ack(self, stream_id, count):
        acked.append(count)
        real_ack(self, stream_id, count)

    async def send_data(self, stream_id, data):
        blocked.set()
        await real_send(self, stream_id, data)

    monkeypatch.setattr(grpc_relay._Upstream, 'ack', ack)
    monkeypatch.setattr(grpc_relay._Downstream, 'send_data', send_data)
    try:
        relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{upstream.port}'), types=_types(), allow_private=True)
        sock, conn = _raw(_listen(core, relay))
        with sock:
            # the engine's streams open with no window: the relay can send it no DATA
            conn.update_settings({h2.settings.SettingCodes.INITIAL_WINDOW_SIZE: 0})
            conn.send_headers(1, _request_headers())
            conn.send_data(1, _message(b'hi'), end_stream=True)
            sock.sendall(conn.data_to_send())
            seen = _events_until(
                sock, conn, lambda events: any(isinstance(e, h2.events.ResponseReceived) for e in events)
            )
            assert any(isinstance(e, h2.events.ResponseReceived) for e in seen)
            assert blocked.wait(10)

            conn.reset_stream(1)
            sock.sendall(conn.data_to_send())
            assert _wait(lambda: sum(acked) == size), f'the provider got back {sum(acked)} of {size} bytes of window'
    finally:
        upstream.stop()


# ==== A keyring row cut (R312) ===============================================================================


class _RowIdentity(_Identity):
    """Every grant read from keyring row ``row-A``."""

    async def grant(self, engine, label, provider):
        return replace(await super().grant(engine, label, provider), row_id='row-A')


class _RecordingProvider:
    """A raw h2 server that answers nothing: it records each stream's request bytes and whether it was reset."""

    def __init__(self) -> None:
        self.received = {}
        self.reset = set()
        self.listener = socket.socket()
        self.listener.bind(('127.0.0.1', 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        """Stop accepting."""
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock: socket.socket) -> None:
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        try:
            sock.sendall(conn.data_to_send())
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                try:
                    events = conn.receive_data(data)
                except h2.exceptions.ProtocolError:
                    break
                for event in events:
                    if isinstance(event, h2.events.RequestReceived):
                        self.received[event.stream_id] = b''
                    elif isinstance(event, h2.events.DataReceived):
                        self.received[event.stream_id] = self.received.get(event.stream_id, b'') + event.data
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, h2.events.StreamReset):
                        self.reset.add(event.stream_id)
                sock.sendall(conn.data_to_send())
        except OSError:
            pass
        finally:
            sock.close()


def _on_loop(core, fn, *args):
    """Run ``fn(*args)`` on the proxy's loop and wait until it has run."""
    done = threading.Event()
    core.call_soon(lambda: (fn(*args), done.set()))
    assert done.wait(10)


def test_a_cut_keyring_row_resets_its_streams_and_nothing_more_goes_upstream(core):
    upstream = _RecordingProvider()
    try:
        relay = GrpcRelay(
            identity=_RowIdentity(f'http://127.0.0.1:{upstream.port}'), types=_types(), allow_private=True
        )
        sock, conn = _raw(_listen(core, relay))
        with sock:
            conn.send_headers(1, _request_headers())
            conn.send_data(1, _message(b'one'))
            sock.sendall(conn.data_to_send())
            assert _wait(lambda: any(body == _message(b'one') for body in upstream.received.values()))

            # another row's cut leaves the stream relaying
            _on_loop(core, relay.close_row, 'row-B')
            conn.send_data(1, _message(b'two'))
            sock.sendall(conn.data_to_send())
            assert _wait(lambda: any(body.endswith(_message(b'two')) for body in upstream.received.values()))

            # its own row's cut resets it toward the engine and the provider
            _on_loop(core, relay.close_row, 'row-A')
            seen = _events_until(sock, conn, lambda events: any(isinstance(e, h2.events.StreamReset) for e in events))
            assert any(isinstance(e, h2.events.StreamReset) and e.stream_id == 1 for e in seen)
            assert _wait(lambda: len(upstream.reset) == 1)
            sent = dict(upstream.received)
        time.sleep(0.2)
        assert upstream.received == sent
    finally:
        upstream.stop()


def test_a_keyring_row_cut_while_a_stream_looks_up_its_grant_refuses_the_stream(core, provider):
    # the grant a lookup begun before the cut returns may be the row's old one
    import concurrent.futures

    asking, release = threading.Event(), threading.Event()

    class SlowRowIdentity(_RowIdentity):
        async def grant(self, engine, label, provider_name):
            asking.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            return await super().grant(engine, label, provider_name)

    relay = GrpcRelay(identity=SlowRowIdentity(f'http://127.0.0.1:{provider.port}'), types=_types(), allow_private=True)
    port = _listen(core, relay)
    calls = provider.calls
    with _channel(port) as channel, concurrent.futures.ThreadPoolExecutor(1) as pool:
        call = pool.submit(_unary, channel, '/pkg.Echo/Unary')
        assert asking.wait(10)
        _on_loop(core, relay.close_row, 'row-A')
        release.set()
        with pytest.raises(grpc.RpcError) as refused:
            call.result(timeout=20)
        assert refused.value.code() == grpc.StatusCode.UNAVAILABLE
        assert provider.calls == calls

        # a lookup begun after the cut is served
        response, _ = _unary(channel, '/pkg.Echo/Unary')
    assert response == b'echo:hi'
    assert provider.calls == calls + 1


# ==== Robustness (R323: CodeRabbit's round 1 on #3674) ==================================================

#: A call's headers as the relay sends them upstream.
_UPSTREAM_HEADERS = [
    (b':method', b'POST'),
    (b':scheme', b'http'),
    (b':authority', b'provider'),
    (b':path', b'/pkg.Echo/Unary'),
    (b'content-type', b'application/grpc'),
    (b'te', b'trailers'),
]


async def _h2_server(serve, streams=None):
    """
    A raw h2 server on the test's own loop; ``serve(reader, writer, conn)`` runs each connection.

    Args:
        serve: The connection's script, after the server's preface is sent.
        streams: The MAX_CONCURRENT_STREAMS it announces, or None for h2's default.

    Returns:
        (the server, its origin).
    """

    async def handle(reader, writer):
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        if streams is not None:
            conn.update_settings({h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: streams})
        writer.write(conn.data_to_send())
        try:
            await serve(reader, writer, conn)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, '127.0.0.1', 0)
    return server, f'http://127.0.0.1:{server.sockets[0].getsockname()[1]}'


async def _until(reader, writer, conn, done, seen=None, seconds=5.0):
    """Read the relay's frames, sending what h2 queues in answer, until ``done(seen)`` holds; returns ``seen``."""
    seen = [] if seen is None else seen

    async def read():
        while not done(seen):
            data = await reader.read(65536)
            if not data:
                return
            seen.extend(conn.receive_data(data))
            writer.write(conn.data_to_send())

    await asyncio.wait_for(read(), seconds)
    return seen


def _count(kind):
    """A ``done`` for :func:`_until`: at least ``n`` events of a kind."""
    return lambda n: lambda seen: sum(isinstance(e, kind) for e in seen) >= n


def _upstream(origin):
    """An upstream connection of a relay that lets private addresses through."""
    relay = GrpcRelay(identity=_Identity(origin), types=_types(), allow_private=True)
    return grpc_relay._Upstream(relay, origin)


async def test_a_settings_frame_read_together_with_a_providers_goaway_is_still_acknowledged():
    # h2 empties its send queue on a GOAWAY: the SETTINGS ack queued from the
    # same read would be lost, and the call the GOAWAY lets finish needs it
    acks = _count(h2.events.SettingsAcknowledged)
    acked = asyncio.Event()

    async def serve(reader, writer, conn):
        seen = await _until(reader, writer, conn, _count(h2.events.RequestReceived)(1))
        conn.update_settings({h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: 7})
        goaway = GoAwayFrame(0)
        goaway.last_stream_id = 1
        writer.write(conn.data_to_send() + goaway.serialize())  # one write: the settings, then the GOAWAY
        await _until(reader, writer, conn, acks(2), seen)  # the preface's settings, then these
        acked.set()
        await reader.read()

    server, origin = await _h2_server(serve)
    up = _upstream(origin)
    try:
        await up.connect()
        assert await up.open_stream(_UPSTREAM_HEADERS) == 1
        await asyncio.wait_for(acked.wait(), 5)
        assert up.goaway_id == 1 and not up.closed  # the call under the GOAWAY still runs
    finally:
        await up.close()
        server.close()


async def test_a_call_waiting_for_a_slot_hears_a_providers_goaway_at_once():
    # the provider takes one stream at a time; a call waiting for the slot has
    # sent nothing, so a GOAWAY sends it on to a replacement at once
    go = asyncio.Event()

    async def serve(reader, writer, conn):
        await _until(reader, writer, conn, _count(h2.events.RequestReceived)(1))
        await go.wait()
        goaway = GoAwayFrame(0)
        goaway.last_stream_id = 1
        writer.write(goaway.serialize())
        await reader.read()

    server, origin = await _h2_server(serve, streams=1)
    up = _upstream(origin)
    try:
        await up.connect()
        for _ in range(250):
            if up.h2.remote_settings.max_concurrent_streams == 1:
                break
            await asyncio.sleep(0.01)
        await up.open_stream(_UPSTREAM_HEADERS)
        waiting = asyncio.ensure_future(up.open_stream(_UPSTREAM_HEADERS))
        await asyncio.sleep(0.1)
        assert not waiting.done()
        go.set()
        with pytest.raises(grpc_relay._Unopened):
            await asyncio.wait_for(waiting, 2)
        assert list(up.queues) == [1]  # the waiting call opened nothing
    finally:
        await up.close()
        server.close()


async def test_a_stream_whose_open_is_cancelled_after_its_headers_went_is_reset_and_dropped():
    # the caller never learns the id of a stream cancelled while its headers
    # drain: open_stream resets it and drops its queue itself
    reset = asyncio.Event()

    async def serve(reader, writer, conn):
        await _until(reader, writer, conn, _count(h2.events.StreamReset)(1))
        reset.set()
        await reader.read()

    server, origin = await _h2_server(serve)
    up = _upstream(origin)
    try:
        await up.connect()
        stuck = asyncio.Event()

        async def never():
            await stuck.wait()

        up.drain = never
        opening = asyncio.ensure_future(up.open_stream(_UPSTREAM_HEADERS))
        for _ in range(100):
            if up.queues:
                break
            await asyncio.sleep(0)
        assert list(up.queues) == [1]
        opening.cancel()
        with pytest.raises(asyncio.CancelledError):
            await opening
        assert up.queues == {}
        await asyncio.wait_for(reset.wait(), 5)
    finally:
        await up.close()
        server.close()


class _ScriptedProvider:
    """A raw h2 server that answers every call by ``answer(conn, stream_id)``, on threads, as long as the relay keeps the socket."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock,), daemon=True).start()

    def _serve(self, sock) -> None:
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        try:
            sock.sendall(conn.data_to_send())
            while True:
                data = sock.recv(65536)
                if not data:
                    return
                for event in conn.receive_data(data):
                    if isinstance(event, h2.events.DataReceived):
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, h2.events.StreamEnded):
                        self.answer(conn, event.stream_id)
                sock.sendall(conn.data_to_send())
        except (OSError, h2.exceptions.ProtocolError):
            pass
        finally:
            sock.close()


def test_a_withheld_response_is_metered_with_the_providers_status(core):
    # its representation header held the key: the engine hears UNAVAILABLE,
    # and the meter still records what the provider answered
    def answer(conn, stream_id):
        conn.send_headers(
            stream_id,
            [(b':status', b'200'), (b'content-type', b'application/grpc+' + APIKEY.encode())],
            end_stream=True,
        )

    upstream = _ScriptedProvider(answer)
    metered = []
    try:
        relay = GrpcRelay(
            identity=_Identity(f'http://127.0.0.1:{upstream.port}'),
            types=_types(),
            allow_private=True,
            meter=lambda grant, traffic: metered.append(traffic),
        )
        assert _refused(_listen(core, relay)) == grpc.StatusCode.UNAVAILABLE
        assert _wait(lambda: metered)
    finally:
        upstream.stop()
    assert (metered[0].status, metered[0].grpc_status) == (200, grpc_relay.UNAVAILABLE)


def _metered_call(core, answer):
    """One call to a provider answering with ``answer``: the engine's status and what the meter recorded."""
    upstream = _ScriptedProvider(answer)
    metered = []
    try:
        relay = GrpcRelay(
            identity=_Identity(f'http://127.0.0.1:{upstream.port}'),
            types=_types(),
            allow_private=True,
            meter=lambda grant, traffic: metered.append(traffic),
        )
        status = _refused(_listen(core, relay))
        assert _wait(lambda: metered)
    finally:
        upstream.stop()
    return status, metered[0]


def test_a_status_of_digits_that_is_no_status_is_metered_as_none(core):
    # CodeRabbit on #3704: a provider's numeric :status can equal a numeric key;
    # the response is withheld, and the audit line must never carry the digits
    def answer(conn, stream_id):
        conn.send_headers(
            stream_id, [(b':status', b'23456789'), (b'content-type', b'application/grpc')], end_stream=True
        )

    status, traffic = _metered_call(core, answer)
    assert status == grpc.StatusCode.UNAVAILABLE
    assert traffic.status == 0


@pytest.mark.parametrize('ending', ['trailers', 'headers'])
def test_a_grpc_status_that_is_no_code_is_metered_as_the_unknown_the_engine_hears(core, ending):
    # CodeRabbit on #3704: the meter read the provider's own grpc-status, not the one sent on
    def answer(conn, stream_id):
        start = [(b':status', b'200'), (b'content-type', b'application/grpc')]
        if ending == 'headers':
            conn.send_headers(stream_id, [*start, (b'grpc-status', b'not-a-code')], end_stream=True)
        else:
            conn.send_headers(stream_id, start)
            conn.send_headers(stream_id, [(b'grpc-status', b'not-a-code')], end_stream=True)

    status, traffic = _metered_call(core, answer)
    assert status == grpc.StatusCode.UNKNOWN
    assert traffic.grpc_status == grpc_relay.UNKNOWN


class _OneSlotProvider:
    """
    A raw h2 server taking one stream at a time.

    On its first connection it holds the first call until :attr:`go` is
    set, then sends GOAWAY naming it and answers it; later connections and
    calls are answered at once, ``echo:<body>``.
    """

    def __init__(self) -> None:
        self.go = threading.Event()
        self.held = threading.Event()
        self.calls = []
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        self._index = itertools.count()
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self) -> None:
        self.listener.close()

    def _accept(self) -> None:
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(sock, next(self._index)), daemon=True).start()

    @staticmethod
    def _answer(conn, stream_id, body) -> None:
        conn.send_headers(stream_id, [(b':status', b'200'), (b'content-type', b'application/grpc')])
        conn.send_data(stream_id, _message(b'echo:' + body[5:]))
        conn.send_headers(stream_id, [(b'grpc-status', b'0')], end_stream=True)

    def _serve(self, sock, index) -> None:
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        conn.update_settings({h2.settings.SettingCodes.MAX_CONCURRENT_STREAMS: 1})
        bodies, held = {}, None
        sock.settimeout(0.05)
        try:
            sock.sendall(conn.data_to_send())
            while True:
                if held is not None and self.go.is_set():
                    goaway = GoAwayFrame(0)
                    goaway.last_stream_id = held
                    sock.sendall(conn.data_to_send() + goaway.serialize())
                    self._answer(conn, held, bodies.pop(held))
                    sock.sendall(conn.data_to_send())
                    held = None
                try:
                    data = sock.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    return
                for event in conn.receive_data(data):
                    if isinstance(event, h2.events.RequestReceived):
                        bodies[event.stream_id] = b''
                        self.calls.append(index)
                    elif isinstance(event, h2.events.DataReceived):
                        bodies[event.stream_id] += event.data
                        conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                    elif isinstance(event, h2.events.StreamEnded):
                        if index == 0 and not self.held.is_set():
                            held = event.stream_id
                            self.held.set()
                        else:
                            self._answer(conn, event.stream_id, bodies.pop(event.stream_id))
                sock.sendall(conn.data_to_send())
        except (OSError, h2.exceptions.ProtocolError):
            pass
        finally:
            sock.close()


def test_a_call_waiting_for_the_providers_one_slot_goes_to_a_new_connection_on_its_goaway(core):
    upstream = _OneSlotProvider()
    try:
        relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{upstream.port}'), types=_types(), allow_private=True)
        with _channel(_listen(core, relay)) as channel, futures.ThreadPoolExecutor(2) as pool:
            first = pool.submit(_unary, channel, '/pkg.Echo/Unary', b'one')
            assert upstream.held.wait(10)
            second = pool.submit(_unary, channel, '/pkg.Echo/Unary', b'two')
            time.sleep(0.3)  # the second call waits for the slot the first holds
            assert upstream.calls == [0]
            upstream.go.set()
            assert first.result(10)[0] == b'echo:one'
            assert second.result(10)[0] == b'echo:two'
        # the second call never reached the first connection
        assert upstream.calls == [0, 1]
    finally:
        upstream.stop()


async def test_the_linger_after_a_goaway_never_waits_past_its_deadline_on_an_engine_that_stopped_reading(
    monkeypatch,
):
    monkeypatch.setattr(grpc_relay, 'LINGER', 0.2)
    aborted = []

    class _Stuck:
        """A writer whose buffer never drains: the engine reads nothing."""

        transport = type('T', (), {'abort': lambda self: aborted.append(True)})()

        async def drain(self):
            await asyncio.Event().wait()

        def can_write_eof(self):
            return True

    down = grpc_relay._Downstream(
        GrpcRelay(identity=_Identity('http://127.0.0.1:1'), types=_types()), asyncio.StreamReader(), _Stuck(), None
    )
    await asyncio.wait_for(down._linger(), 2)
    assert aborted == [True]


@pytest.mark.parametrize(
    ('secret', 'header'),
    [('0', (b'grpc-status', b'0')), ('14', (b'grpc-status', b'14')), ('200', (b':status', b'200'))],
)
def test_a_short_secret_equal_to_a_status_never_takes_the_status_away(secret, header):
    from ai.egress.http_relay import secret_texts

    leaks = secret_texts(Grant(f'=control/{HEX}', 'n', 'echo', 'http://o', {'apikey': secret}))
    # the secret is found as free text ...
    assert grpc_relay._holds_secret(b'x-plain', secret.encode(), leaks)
    # ... and a status field equal to it goes on, as a number
    kept, withheld = grpc_relay._Stream._filter([header], leaks, response=header[0] == b':status')
    assert kept == [header] and not withheld


def test_a_status_field_that_is_no_number_never_goes_on_as_it_came():
    from ai.egress.http_relay import secret_texts

    leaks = secret_texts(Grant(f'=control/{HEX}', 'n', 'echo', 'http://o', {'apikey': APIKEY}))
    kept, _ = grpc_relay._Stream._filter([(b'grpc-status', APIKEY.encode())], leaks, response=False)
    assert kept == [(b'grpc-status', str(grpc_relay.UNKNOWN).encode())]
    kept, withheld = grpc_relay._Stream._filter([(b':status', b'2x0')], leaks, response=True)
    assert kept == [] and withheld


# ==== A server's private CA (R365): the connection's own, and the operator's ===========


class _CaIdentity(_Identity):
    """Every label granted with one origin and, when given, the connection's own CA in its plain fields."""

    def __init__(self, origin: str, ca: str = '') -> None:
        super().__init__(origin)
        self.ca = ca

    async def grant(self, engine, label, provider):
        granted = await super().grant(engine, label, provider)
        return replace(granted, fields={'ca': self.ca} if self.ca else {})


def _ca_types():
    bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
    return types_of(
        echo=kind(bearer, names=('url', 'apikey', 'ca'), transport='grpc', grpcServices=['pkg.Echo'], tls={'ca': '$ca'})
    )


def _tls_provider(tls_files):
    cert, key = tls_files
    with open(cert, 'rb') as f:
        cert_pem = f.read()
    with open(key, 'rb') as f:
        key_pem = f.read()
    return _Provider(grpc.ssl_server_credentials([(key_pem, cert_pem)])), cert_pem.decode('ascii')


def _refusal(port, path='/pkg.Echo/Unary'):
    """A call's refused status and its details."""
    with _channel(port) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, path)
    return refused.value.code(), refused.value.details()


def test_a_connections_own_ca_reaches_a_milvus_behind_it_and_none_is_named_as_untrusted(core, tls_files):
    tls, cert_pem = _tls_provider(tls_files)
    try:
        origin = f'https://127.0.0.1:{tls.port}'
        # the relay's own context trusts only the usual roots: the connection's CA is what reaches it
        relay = GrpcRelay(identity=_CaIdentity(origin, cert_pem), types=_ca_types(), allow_private=True)
        with _channel(_listen(core, relay)) as channel:
            response, _ = _unary(channel, '/pkg.Echo/Unary')
        assert response == b'echo:hi' and tls.calls == 1

        # without it: unavailable, the cause named, the handler never run
        bare = GrpcRelay(identity=_CaIdentity(origin), types=_ca_types(), allow_private=True)
        code, details = _refusal(_listen(core, bare))
        assert code == grpc.StatusCode.UNAVAILABLE and 'certificate' in details
        assert tls.calls == 1
    finally:
        tls.server.stop(0)


def test_a_ca_stored_before_the_check_that_is_not_pem_is_refused_before_anything_is_sent(core, provider):
    origin = f'http://127.0.0.1:{provider.port}'
    calls = provider.calls
    relay = GrpcRelay(identity=_CaIdentity(origin, 'not a certificate'), types=_ca_types(), allow_private=True)
    code, details = _refusal(_listen(core, relay))
    assert code == grpc.StatusCode.PERMISSION_DENIED
    assert 'The echo connection cannot be used: ca is not the PEM text of a certificate' in details
    assert provider.calls == calls


def test_each_ca_has_its_own_context_and_its_connections_are_pooled_apart(tls_files, tmp_path):
    cert_pem = Path(tls_files[0]).read_text(encoding='ascii')
    relay = GrpcRelay(identity=_CaIdentity('https://127.0.0.1:1'), types=_ca_types(), allow_private=True)
    echo = _ca_types().get('echo')
    plain = Grant(HEX, 'store', 'echo', 'https://127.0.0.1:1', {'apikey': APIKEY}, targets=())
    with_ca = replace(plain, fields={'ca': cert_pem})
    # no CA: the relay's own context, pooled under the origin alone
    assert relay.context_for(echo, plain) == ('', relay.context)
    # a CA: a context of its own, the same one each time, keyed by the PEM's digest
    key, context = relay.context_for(echo, with_ca)
    assert key and context is not relay.context and relay.context_for(echo, with_ca) == (key, context)
    # another CA, in the test's own directory (pytest removes it): never the module's tls_files
    other_pem = Path(_make_cert(tmp_path)[0]).read_text(encoding='ascii')
    other_key, other_context = relay.context_for(echo, replace(plain, fields={'ca': other_pem}))
    assert other_key != key and other_context is not context


def test_the_operators_bundle_reaches_a_milvus_behind_a_private_ca_with_no_field(core, tls_files):
    # Before the conversion, GRPC_DEFAULT_SSL_ROOTS_FILE_PATH on the engine did this for every node
    tls, _ = _tls_provider(tls_files)
    try:
        origin = f'https://127.0.0.1:{tls.port}'
        roots = operator_roots({'GRPC_DEFAULT_SSL_ROOTS_FILE_PATH': tls_files[0]})
        relay = GrpcRelay(identity=_CaIdentity(origin), types=_ca_types(), allow_private=True, roots=roots)
        with _channel(_listen(core, relay)) as channel:
            response, _ = _unary(channel, '/pkg.Echo/Unary')
        assert response == b'echo:hi'
    finally:
        tls.server.stop(0)


def test_one_origin_reached_with_two_cas_never_shares_a_tls_session(core, tls_files, tmp_path):
    # On one engine connection: a call whose CA the provider's certificate is issued by succeeds;
    # a call to the same origin with another CA is refused, never sent on the first call's connection
    tls, cert_pem = _tls_provider(tls_files)
    other_pem = Path(_make_cert(tmp_path)[0]).read_text(encoding='ascii')
    try:
        origin = f'https://127.0.0.1:{tls.port}'

        class ByAccount(_CaIdentity):
            async def grant(self, engine, label, provider):
                granted = await _Identity.grant(self, engine, label, provider)
                return replace(granted, fields={'ca': cert_pem if label.account == 'store' else other_pem})

        relay = GrpcRelay(identity=ByAccount(origin), types=_ca_types(), allow_private=True)
        with _channel(_listen(core, relay)) as channel:
            response, _ = _unary(channel, '/pkg.Echo/Unary')
            assert response == b'echo:hi' and tls.calls == 1
            with pytest.raises(grpc.RpcError) as refused:
                _unary(channel, '/pkg.Echo/Unary', metadata=_hooks(label=str(Label(HEX, 'other'))))
        assert refused.value.code() == grpc.StatusCode.UNAVAILABLE and tls.calls == 1
    finally:
        tls.server.stop(0)


async def test_an_origins_idle_connections_past_the_bound_close_and_one_carrying_a_stream_never(monkeypatch):
    # An origin whose CA changes gets a new pool entry each time: the old ones, idle, are closed past
    # the bound, least recently used first; one still carrying a stream is never closed for it
    monkeypatch.setattr(grpc_relay, 'MAX_IDLE_UPSTREAMS', 2)

    async def connected(self, timeout=None):
        self._connected.set()

    monkeypatch.setattr(grpc_relay._Upstream, 'connect', connected)
    origin = 'https://milvus.example.com:443'
    down = grpc_relay._Downstream(
        GrpcRelay(identity=_Identity(origin), types=_ca_types()), asyncio.StreamReader(), None, None
    )
    busy = await down.upstream_for(origin, 'ca-0')
    busy.queues[1] = asyncio.Queue()  # a stream on it
    one = await down.upstream_for(origin, 'ca-1')
    two = await down.upstream_for(origin, 'ca-2')
    three = await down.upstream_for(origin, 'ca-3')
    assert one.closed and not two.closed and not three.closed
    # ca-2 used again is the most recent: the next new CA puts out ca-3, not it
    assert await down.upstream_for(origin, 'ca-2') is two
    four = await down.upstream_for(origin, 'ca-4')
    assert three.closed and not two.closed and not four.closed
    assert not busy.closed and list(down.upstreams) == [(origin, 'ca-0'), (origin, 'ca-2'), (origin, 'ca-4')]


async def test_connections_all_carrying_streams_at_the_last_open_are_trimmed_as_their_streams_end(monkeypatch):
    # Past the bound while every one carries a stream, nothing closes; as each last stream ends, the pool
    # is trimmed back to the bound then, least recently used first, never waiting for another open
    monkeypatch.setattr(grpc_relay, 'MAX_IDLE_UPSTREAMS', 2)

    async def connected(self, timeout=None):
        self._connected.set()

    monkeypatch.setattr(grpc_relay._Upstream, 'connect', connected)
    origin = 'https://milvus.example.com:443'
    down = grpc_relay._Downstream(
        GrpcRelay(identity=_Identity(origin), types=_ca_types()), asyncio.StreamReader(), None, None
    )
    pooled = []
    for n in range(4):
        upstream = await down.upstream_for(origin, f'ca-{n}')
        upstream.queues[1] = asyncio.Queue()  # a stream on it
        pooled.append(upstream)
    assert not any(upstream.closed for upstream in pooled)

    # two idle: at the bound, nothing closes
    pooled[0].forget(1)
    pooled[1].forget(1)
    assert not any(upstream.closed for upstream in pooled) and len(down.upstreams) == 4
    # a third idle: the least recently used idle one (ca-0) closes, at once
    pooled[2].forget(1)
    assert pooled[0].closed and not any(upstream.closed for upstream in pooled[1:])
    assert list(down.upstreams) == [(origin, 'ca-1'), (origin, 'ca-2'), (origin, 'ca-3')]
    # the last: ca-1 goes; the two most recent stay pooled, idle, at the bound
    pooled[3].forget(1)
    assert pooled[1].closed and not pooled[2].closed and not pooled[3].closed
    assert list(down.upstreams) == [(origin, 'ca-2'), (origin, 'ca-3')]


async def test_a_dial_whose_stream_was_cancelled_still_trims_the_pool_when_it_opens(monkeypatch):
    # The stream that started a dial is cancelled while it waits; the dial goes on (shielded) and opens.
    # The pool trims then, not the stream, so the idle connection past the bound closes all the same
    monkeypatch.setattr(grpc_relay, 'MAX_IDLE_UPSTREAMS', 1)
    dials, held = [], asyncio.Event()

    async def connected(self, timeout=None):
        dials.append(self)
        if len(dials) > 1:
            await held.wait()
        self._connected.set()

    monkeypatch.setattr(grpc_relay._Upstream, 'connect', connected)
    origin = 'https://milvus.example.com:443'
    down = grpc_relay._Downstream(
        GrpcRelay(identity=_Identity(origin), types=_ca_types()), asyncio.StreamReader(), None, None
    )
    first = await down.upstream_for(origin, 'ca-0')
    waiting = asyncio.get_running_loop().create_task(down.upstream_for(origin, 'ca-1'))
    while len(dials) < 2:
        await asyncio.sleep(0)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    held.set()
    for _ in range(50):
        if first.closed:
            break
        await asyncio.sleep(0)
    second = dials[1]
    assert first.closed and not second.closed and second.usable
    assert list(down.upstreams) == [(origin, 'ca-1')]


async def test_a_dial_that_opens_after_newer_idle_connections_is_not_trimmed_before_its_stream_opens(monkeypatch):
    # A dial begun first and done last: idle connections opened meanwhile are older than it by use, so
    # the trim at its opening closes one of them, never the connection its own stream is about to use
    monkeypatch.setattr(grpc_relay, 'MAX_IDLE_UPSTREAMS', 1)
    dials, held = [], asyncio.Event()

    async def connected(self, timeout=None):
        dials.append(self)
        if len(dials) == 1:
            await held.wait()
        self._connected.set()

    monkeypatch.setattr(grpc_relay._Upstream, 'connect', connected)
    origin = 'https://milvus.example.com:443'
    down = grpc_relay._Downstream(
        GrpcRelay(identity=_Identity(origin), types=_ca_types()), asyncio.StreamReader(), None, None
    )
    slow = asyncio.get_running_loop().create_task(down.upstream_for(origin, 'ca-0'))
    while not dials:
        await asyncio.sleep(0)
    newer = await down.upstream_for(origin, 'ca-1')
    held.set()
    upstream = await slow
    assert upstream.usable and not upstream.closed
    assert newer.closed and list(down.upstreams) == [(origin, 'ca-0')]


async def test_the_last_address_is_given_what_is_left_of_the_connect_budget(monkeypatch):
    # A type's connect budget past ADDRESS_TIMEOUT: an address with another after it is still given up on
    # at the per-address cap, and the last one (here, after a dead one) gets the rest of the budget
    monkeypatch.setattr(grpc_relay, 'ADDRESS_TIMEOUT', 0.2)
    waits = []

    class _Writer:
        def close(self):
            pass

    async def dial(self, address, host, port, secure, tunnelled, wait):
        waits.append(wait)
        if len(waits) == 1:
            await asyncio.sleep(3600)  # the first address never answers
        await asyncio.sleep(0.5)  # the last one's TLS is slower than the per-address cap
        self.writer = _Writer()

    async def speak(self, host, secure=True):
        pass

    def resolve(host, port, type=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (a, port)) for a in ('93.184.216.34', '93.184.216.35')]

    monkeypatch.setattr(grpc_relay._Upstream, '_dial', dial)
    monkeypatch.setattr(grpc_relay._Upstream, '_speak_h2', speak)
    relay = GrpcRelay(identity=_Identity('https://milvus.example.test'), types=_types(), resolver=resolve)
    upstream = grpc_relay._Upstream(relay, 'https://milvus.example.test')
    await upstream.connect(3.0)
    assert len(waits) == 2 and waits[0] == 0.2 and waits[1] > 2
    assert not upstream.closed


async def test_by_name_a_name_checked_here_that_goes_direct_is_dialled_at_its_checked_address(monkeypatch):
    # CodeRabbit #3741 round 3, 4812701633: the operator's proxy resolves by name, but the name resolves
    # here into a NO_PROXY block: dialled direct at the address the by-name check passed, never resolved again
    from ai.egress.upstream_proxy import UpstreamProxy

    lookups, dials = [], []

    class _Writer:
        def close(self):
            pass

    async def dial(self, address, host, port, secure, tunnelled, wait):
        dials.append((str(address), tunnelled))
        self.writer = _Writer()

    async def speak(self, host, secure=True):
        pass

    def resolve(host, port, type=0):
        lookups.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('93.184.216.34', port))]

    monkeypatch.setattr(grpc_relay._Upstream, '_dial', dial)
    monkeypatch.setattr(grpc_relay._Upstream, '_speak_h2', speak)
    proxy = UpstreamProxy('HTTPS_PROXY', 'http', '127.0.0.1', 1, no_proxy=('93.184.216.0/24',), by_name=True)
    relay = GrpcRelay(identity=_Identity('https://milvus.example.test'), types=_types(), resolver=resolve, proxy=proxy)
    upstream = grpc_relay._Upstream(relay, 'https://milvus.example.test')
    await upstream.connect(3.0)
    assert lookups == ['milvus.example.test'] and dials == [('93.184.216.34', False)]


def test_a_types_own_connect_timeout_bounds_its_upstream_connect(core):
    # A provider that accepts TCP and never answers TLS: refused at the type's 1 s, not the relay's 10 s
    background = asyncio.new_event_loop()
    thread = threading.Thread(target=background.run_forever, daemon=True)
    thread.start()
    # Each accepted connection's handler and writer, so the test ends them on the loop before stopping it
    handlers, writers = [], []
    # When the relay closed the stalled connection: the dial's own end, apart from the call's answer
    ended, closed = [], threading.Event()

    async def never_answers(reader, writer):
        handlers.append(asyncio.current_task())
        writers.append(writer)
        # it answers nothing, and reads until the relay closes the connection (its EOF or its reset)
        try:
            while await reader.read(65536):
                pass
        except ConnectionError:
            pass
        ended.append(time.monotonic())
        closed.set()

    async def shut(server):
        # on the loop, while it runs: the handlers cancelled and awaited, their
        # connections closed, the listener closed and waited for
        for handler in handlers:
            handler.cancel()
        await asyncio.gather(*handlers, return_exceptions=True)
        for writer in writers:
            writer.close()
        server.close()
        await server.wait_closed()

    # The loop is stopped and its thread joined whatever fails: the startup, the call, or the shutdown
    try:
        starting = asyncio.run_coroutine_threadsafe(asyncio.start_server(never_answers, '127.0.0.1', 0), background)
        try:
            server = starting.result(5)
        except BaseException:
            # a startup that timed out is cancelled, so no listener comes up after the test
            starting.cancel()
            raise
        try:
            origin = f'https://127.0.0.1:{server.sockets[0].getsockname()[1]}'
            bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
            types = types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'], timeouts={'connect': 1}))
            relay = GrpcRelay(identity=_Identity(origin), types=types, allow_private=True)
            started = time.monotonic()
            code, details = _refusal(_listen(core, relay))
            assert code == grpc.StatusCode.UNAVAILABLE and 'could not be reached in time' in details
            assert time.monotonic() - started < 6
            # the dial itself ends at the type's bound, not only the call: a dial left running to the
            # relay's 10 s would still hold the provider's connection here
            assert closed.wait(5) and ended[0] - started < 5
        finally:
            asyncio.run_coroutine_threadsafe(shut(server), background).result(5)
    finally:
        background.call_soon_threadsafe(background.stop)
        thread.join(5)
        # a loop still running (its thread did not end in time) cannot be closed: the first failure stands
        if not thread.is_alive():
            background.close()
