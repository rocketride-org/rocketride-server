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
The gRPC relay (``ai.egress.grpc_relay``): a real grpcio client and server on either side of it.

The provider is a grpcio server with generic handlers (raw bytes, no protos)
that records what reached it; the engine is a grpcio channel, as a node's SDK
builds one, or a raw h2 connection where a test needs frames grpcio would
never send (a reset flood, a header list past the limit).
"""

from __future__ import annotations

import base64
import os
import socket
import threading
import time
from concurrent import futures
from unittest import mock

import grpc
import h2.config
import h2.connection
import h2.errors
import h2.events
import pytest

from ai.egress import grpc_relay
from ai.egress.core import ProxyCore
from ai.egress.grpc_relay import GrpcRelay, _PendingPool, is_loopback
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import Label

from .types_fixture import kind, types_of

HEX = '0123456789abcdef0123456789abcdef'
LABEL = str(Label(HEX, 'store'))
TOKEN = 'engine-token-1'
# Bindings (requests' correlationIds, R396): this control's own, and another holder's, which the identity refuses
BINDING = 'a' * 32
FOREIGN_BINDING = 'b' * 32
APIKEY = 'sk-REAL-grpc-key'  # gitleaks:allow (a fixture: the key the relay writes into the metadata slot)

#: Options every engine-side channel gets, as the nodes give theirs: never the environment's proxy
OPTIONS = [('grpc.enable_http_proxy', 0)]


# ==== The provider =====================================================================


class _Provider:
    """A grpcio server answering /pkg.Echo/*, /pkg.Base/Unary and /pkg.Locked/*, recording each call's metadata."""

    def __init__(self) -> None:
        self.seen = []
        self.calls = 0
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=16))
        identity = lambda b: b  # noqa: E731 - raw bytes both ways

        def record(context):
            self.calls += 1
            self.seen.append(dict(context.invocation_metadata()))

        def unary(request, context):
            record(context)
            if request == b'fail':
                context.set_trailing_metadata((('x-reason-bin', b'\x00\x01\xff'),))
                context.abort(grpc.StatusCode.NOT_FOUND, 'nothing here')
            if request == b'echo-key-message':
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, f'bad key {APIKEY}')
            # one trailer list, sent once: a later set_trailing_metadata would
            # replace the leaking trailers the tests check (CodeRabbit on #3674)
            trailers = [('x-trailer-bin', b'\xde\xad\xbe\xef'), ('x-trailer', 'kept')]
            if request == b'echo-key-trailer':
                trailers.append(('x-echo', APIKEY))
            if request == b'echo-key-bin':
                # the key inside binary metadata: gRPC sends it as unpadded base64
                trailers.append(('x-detail-bin', b'invalid token ' + APIKEY.encode()))
            context.set_trailing_metadata(tuple(trailers))
            return b'echo:' + request

        def server_stream(request, context):
            record(context)
            count, size = (int(x) for x in request.decode().split(','))
            for _ in range(count):
                yield b'x' * size

        def client_stream(requests, context):
            record(context)
            total = 0
            for chunk in requests:
                total += len(chunk)
            return str(total).encode()

        def bidi(requests, context):
            record(context)
            for chunk in requests:
                yield b'echo:' + chunk

        handlers = {
            'Unary': grpc.unary_unary_rpc_method_handler(unary, identity, identity),
            'ServerStream': grpc.unary_stream_rpc_method_handler(server_stream, identity, identity),
            'ClientStream': grpc.stream_unary_rpc_method_handler(client_stream, identity, identity),
            'Bidi': grpc.stream_stream_rpc_method_handler(bidi, identity, identity),
        }
        self.server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler('pkg.Echo', handlers),
                grpc.method_handlers_generic_handler('pkg.Base', handlers),
                grpc.method_handlers_generic_handler('pkg.Locked', {**handlers, 'Drop': handlers['Unary']}),
                grpc.method_handlers_generic_handler('pkg.Meta', handlers),
                grpc.method_handlers_generic_handler('grpc.health.v1.Health', {'Check': handlers['Unary']}),
            )
        )
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()


class _Identity:
    """The engine holding TOKEN, and every label of HEX granted with the provider's origin."""

    def __init__(self, origin: str) -> None:
        self.origin = origin
        self.asked = 0
        # The binding each grant was asked inside (R396)
        self.bindings = []
        # Whether each grant's call named a binding part at all (R396)
        self.hooked = []

    async def engine_for(self, token, peer):
        self.asked += 1
        if token != TOKEN:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        self.asked += 1
        self.bindings.append(engine.binding)
        self.hooked.append(engine.hooked)
        if label.control != HEX:
            raise IdentityError(403, 'not_held', 'no')
        if engine.binding == FOREIGN_BINDING:
            raise IdentityError(403, 'not_bound', 'not this control')
        return Grant(label.control_id, label.account, provider, self.origin, {'apikey': APIKEY}, targets=())

    async def admits(self, engine, label):
        return None


def _types():
    bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
    return types_of(
        echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo']),
        based=kind(
            [{'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64'}],
            transport='grpc',
            grpcServices=['pkg.Base'],
        ),
        locked=kind(bearer, transport='grpc', grpcServices=['pkg.Locked'], deny=[{'url': r'^/pkg\.Locked/Drop$'}]),
        # a type that lets one piece of the engine's own metadata through
        meta=kind(bearer, transport='grpc', grpcServices=['pkg.Meta'], grpcMetadata=['x-custom']),
    )


@pytest.fixture(scope='module')
def stack():
    provider = _Provider()
    origin = f'http://127.0.0.1:{provider.port}'
    core = ProxyCore(workers=2, name='egress-grpc-test')
    core.start()
    identity = _Identity(origin)
    metered = []
    relay = GrpcRelay(
        identity=identity,
        types=_types(),
        meter=lambda grant, traffic: metered.append(traffic),
        allow_private=True,
    )
    listener = core.add_tcp_listener('grpc', relay.handle, '127.0.0.1')
    # the same relay with private addresses refused, as the cloud runs it
    strict = GrpcRelay(identity=identity, types=_types())
    strict_listener = core.add_tcp_listener('grpc-strict', strict.handle, '127.0.0.1')
    try:
        yield {
            'provider': provider,
            'port': listener.port,
            'strict_port': strict_listener.port,
            'identity': identity,
            'metered': metered,
            'relay': relay,
            'core': core,
        }
    finally:
        core.stop()
        provider.server.stop(0)


def _channel(port, options=OPTIONS):
    return grpc.insecure_channel(f'127.0.0.1:{port}', options=options)


def _hooks(label=LABEL, token=TOKEN):
    return (('x-rr-credential', label), ('x-rr-engine', token))


def _unary(channel, path, body=b'hi', metadata=_hooks(), timeout=10):
    call = channel.unary_unary(path)
    return call.with_call(body, metadata=metadata, timeout=timeout)


# ==== Relaying ============================================================================


def test_a_unary_call_reaches_the_provider_with_the_key_and_its_trailers_come_back(stack):
    with _channel(stack['port']) as channel:
        response, call = _unary(channel, '/pkg.Echo/Unary')
    assert response == b'echo:hi'
    trailers = dict(call.trailing_metadata())
    assert trailers['x-trailer'] == 'kept'
    assert trailers['x-trailer-bin'] == b'\xde\xad\xbe\xef'
    seen = stack['provider'].seen[-1]
    assert seen['authorization'] == f'Bearer {APIKEY}'
    assert 'x-rr-credential' not in seen and 'x-rr-engine' not in seen


def test_a_providers_error_status_message_and_binary_trailer_come_back(stack):
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as failed:
            _unary(channel, '/pkg.Echo/Unary', b'fail')
    assert failed.value.code() == grpc.StatusCode.NOT_FOUND
    assert failed.value.details() == 'nothing here'
    assert dict(failed.value.trailing_metadata())['x-reason-bin'] == b'\x00\x01\xff'


def test_server_client_and_bidirectional_streams_are_relayed(stack):
    with _channel(stack['port']) as channel:
        replies = list(channel.unary_stream('/pkg.Echo/ServerStream')(b'5,1000', metadata=_hooks(), timeout=10))
        assert [len(r) for r in replies] == [1000] * 5
        total = channel.stream_unary('/pkg.Echo/ClientStream')(
            iter([b'a' * 10, b'b' * 20]), metadata=_hooks(), timeout=10
        )
        assert total == b'30'
        echoed = list(channel.stream_stream('/pkg.Echo/Bidi')(iter([b'1', b'2', b'3']), metadata=_hooks(), timeout=10))
        assert echoed == [b'echo:1', b'echo:2', b'echo:3']


def test_a_large_stream_is_relayed_whole_with_buffering_bounded_by_the_windows(stack):
    # 48 MiB down and 24 MiB up, far past every window; the relay holds no more than its windows meanwhile
    peak = {'held': 0}
    stop = threading.Event()

    def sample():
        while not stop.is_set():
            held = 0
            for conn in list(stack['relay'].connections):
                for stream in list(conn.streams.values()):
                    held += sum(len(item[0]) for item in list(stream.inbox._queue) if item)
                for upstream in list(conn.upstreams.values()):
                    for queue in list(upstream.queues.values()):
                        held += sum(len(item[1]) for item in list(queue._queue) if item and item[0] == 'data')
            peak['held'] = max(peak['held'], held)
            time.sleep(0.005)

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()
    try:
        with _channel(stack['port'], OPTIONS + [('grpc.max_receive_message_length', -1)]) as channel:
            received = 0
            for reply in channel.unary_stream('/pkg.Echo/ServerStream')(b'48,1048576', metadata=_hooks(), timeout=120):
                received += len(reply)
                time.sleep(0.002)  # a slow reader: the relay must not buffer what the engine has not taken
            assert received == 48 * 1048576
            chunks = (b'z' * 1048576 for _ in range(24))
            total = channel.stream_unary('/pkg.Echo/ClientStream')(chunks, metadata=_hooks(), timeout=120)
            assert total == str(24 * 1048576).encode()
    finally:
        stop.set()
        sampler.join(5)
    assert peak['held'] <= 2 * grpc_relay.CONNECTION_WINDOW


def test_a_label_in_a_message_body_reaches_the_provider_unreplaced(stack):
    with _channel(stack['port']) as channel:
        response, _ = _unary(channel, '/pkg.Echo/Unary', f'please use {LABEL}'.encode())
    assert response == f'echo:please use {LABEL}'.encode()
    assert APIKEY.encode() not in response


def test_a_slot_carrying_label_and_token_gets_the_key_in_base64(stack):
    slot = base64.b64encode(f'{LABEL}:{TOKEN}'.encode()).decode()
    with _channel(stack['port']) as channel:
        response, _ = _unary(channel, '/pkg.Base/Unary', metadata=(('authorization', slot),))
    assert response == b'echo:hi'
    assert stack['provider'].seen[-1]['authorization'] == base64.b64encode(APIKEY.encode()).decode()


@pytest.mark.parametrize(
    'slot, extra',
    [
        (base64.b64encode(LABEL.encode()).decode(), ()),  # no token
        (base64.b64encode(f'{LABEL}:{TOKEN}:more'.encode()).decode(), ()),  # more than label:token
        ('not base64 at all!', ()),
        (base64.b64encode(f'{LABEL}:{TOKEN}'.encode()).decode(), (('x-rr-engine', 'another-token'),)),
    ],
)
def test_a_slot_that_is_not_exactly_label_and_token_is_unauthenticated(stack, slot, extra):
    calls = stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Base/Unary', metadata=(('authorization', slot), *extra))
    assert refused.value.code() == grpc.StatusCode.UNAUTHENTICATED
    assert stack['provider'].calls == calls


@pytest.mark.parametrize(
    'path',
    [
        '/pkg.Unknown/Unary',
        '/grpc.health.v1.Health/Check',
        '/grpc.reflection.v1alpha.ServerReflection/ServerReflectionInfo',
    ],
)
def test_a_service_no_type_lists_is_unimplemented_before_any_label_is_read(stack, path):
    asked, calls = stack['identity'].asked, stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, path)
    assert refused.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert stack['identity'].asked == asked
    assert stack['provider'].calls == calls


@pytest.mark.parametrize(
    'metadata, code',
    [
        ((), grpc.StatusCode.UNAUTHENTICATED),
        (_hooks(token='wrong'), grpc.StatusCode.UNAUTHENTICATED),
        (_hooks(label='not-a-label'), grpc.StatusCode.UNAUTHENTICATED),
        (_hooks(label=str(Label('f' * 32, 'store'))), grpc.StatusCode.PERMISSION_DENIED),
    ],
)
def test_a_call_whose_label_does_not_check_out_is_refused_before_the_provider(stack, metadata, code):
    calls = stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Echo/Unary', metadata=metadata)
    assert refused.value.code() == code
    assert stack['provider'].calls == calls


def test_the_calls_binding_metadata_reaches_the_identity_and_never_the_provider(stack):
    # R396: a call's x-rr-binding is what its label is checked against
    stack['identity'].bindings.clear()
    with _channel(stack['port']) as channel:
        _unary(channel, '/pkg.Echo/Unary', metadata=(*_hooks(), ('x-rr-binding', BINDING)))
        _unary(channel, '/pkg.Echo/Unary')
    assert 'x-rr-binding' not in stack['provider'].seen[-2]
    assert stack['identity'].bindings == [BINDING, '']


def test_each_binding_part_of_a_call_reaches_the_identity_in_its_state(stack):
    # R396: a binding, the explicit none (a hooked channel outside any request) and no part (static metadata)
    identity = stack['identity']
    identity.bindings.clear()
    identity.hooked.clear()
    with _channel(stack['port']) as channel:
        _unary(channel, '/pkg.Echo/Unary', metadata=(*_hooks(), ('x-rr-binding', BINDING)))
        _unary(channel, '/pkg.Echo/Unary', metadata=(*_hooks(), ('x-rr-binding', '-')))
        _unary(channel, '/pkg.Echo/Unary', metadata=_hooks())
    assert identity.bindings == [BINDING, '', '']
    assert identity.hooked == [True, True, False]
    assert all('x-rr-binding' not in seen for seen in stack['provider'].seen[-3:])


def test_a_call_inside_another_holders_binding_is_refused_before_the_provider(stack):
    calls = stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Echo/Unary', metadata=(*_hooks(), ('x-rr-binding', FOREIGN_BINDING)))
        malformed = (*_hooks(), ('x-rr-binding', 'not/a/binding'))
        with pytest.raises(grpc.RpcError) as bad:
            _unary(channel, '/pkg.Echo/Unary', metadata=malformed)
    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert bad.value.code() == grpc.StatusCode.UNAUTHENTICATED
    assert stack['provider'].calls == calls


def test_a_method_the_rules_deny_is_refused_and_another_passes(stack):
    calls = stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Locked/Drop')
        assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
        assert stack['provider'].calls == calls
        assert _unary(channel, '/pkg.Locked/Unary')[0] == b'echo:hi'


def test_a_key_in_a_providers_trailer_or_message_never_reaches_the_engine(stack):
    with _channel(stack['port']) as channel:
        _, call = _unary(channel, '/pkg.Echo/Unary', b'echo-key-trailer')
        assert 'x-echo' not in dict(call.trailing_metadata())
        with pytest.raises(grpc.RpcError) as failed:
            _unary(channel, '/pkg.Echo/Unary', b'echo-key-message')
    assert failed.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    assert APIKEY not in failed.value.details()
    assert APIKEY not in str(failed.value.trailing_metadata())


def test_the_meter_hears_each_call_once_with_its_bytes_and_grpc_status(stack):
    stack['metered'].clear()
    with _channel(stack['port']) as channel:
        _unary(channel, '/pkg.Echo/Unary', b'12345')
        with pytest.raises(grpc.RpcError):
            _unary(channel, '/pkg.Echo/Unary', b'fail')
    deadline = time.monotonic() + 5
    while len(stack['metered']) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    ok, failed = stack['metered'][:2]
    assert (ok.provider, ok.method, ok.path, ok.status, ok.grpc_status) == ('echo', 'POST', '/pkg.Echo/Unary', 200, 0)
    assert ok.bytes_out == 5 + 5 and ok.bytes_in == len(b'echo:12345') + 5  # each message has a 5-byte gRPC prefix
    assert failed.grpc_status == grpc.StatusCode.NOT_FOUND.value[0]
    assert APIKEY not in ok.audit() and LABEL not in ok.audit()
    assert 'grpc_status=0' in ok.audit()
    assert len(stack['metered']) == 2


def test_a_cleartext_origin_is_refused_where_private_addresses_are_not_allowed(stack):
    calls = stack['provider'].calls
    with _channel(stack['strict_port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Echo/Unary')
    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert stack['provider'].calls == calls


def _relay_to(core, origin, name):
    """A relay whose every grant names one origin, on a listener of its own."""
    relay = GrpcRelay(identity=_Identity(origin), types=_types(), allow_private=True)
    return core.add_tcp_listener(name, relay.handle, '127.0.0.1').port


@pytest.mark.parametrize(
    'suffix',
    ['/prefix', '/?x=1', '/#f'],
)
def test_an_origin_with_a_path_query_or_fragment_is_not_used(stack, suffix):
    calls = stack['provider'].calls
    port = _relay_to(stack['core'], f'http://127.0.0.1:{stack["provider"].port}{suffix}', f'grpc-path-{suffix}')
    with _channel(port) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Echo/Unary')
    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
    assert stack['provider'].calls == calls


def test_an_origin_with_user_info_is_not_used(stack):
    port = _relay_to(stack['core'], f'http://u:p@127.0.0.1:{stack["provider"].port}', 'grpc-userinfo')
    with _channel(port) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, '/pkg.Echo/Unary')
    assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED


def test_an_unreachable_provider_is_unavailable_and_concurrent_calls_all_hear_so(stack):
    # nothing listens there: every call fails, none waits on a connection that never opened
    dead = socket.socket()
    dead.bind(('127.0.0.1', 0))
    port_dead = dead.getsockname()[1]
    dead.close()
    port = _relay_to(stack['core'], f'http://127.0.0.1:{port_dead}', 'grpc-dead')
    with _channel(port) as channel:
        futures_ = [
            channel.unary_unary('/pkg.Echo/Unary').future(b'x', metadata=_hooks(), timeout=20) for _ in range(5)
        ]
        codes = []
        for future in futures_:
            with pytest.raises(grpc.RpcError) as failed:
                future.result()
            codes.append(failed.value.code())
    assert codes == [grpc.StatusCode.UNAVAILABLE] * 5


def test_only_grpcs_own_metadata_and_what_the_type_lists_reach_the_provider(stack):
    # Milvus's sourceid (CVE-2025-64513) and a database pick never leave the proxy;
    # a name the type lists does
    extra = (
        ('sourceid', 'QEBtaWx2dXMtbWVtYmVyQEA='),
        ('dbname', 'other_db'),
        ('x-custom', 'kept-when-listed'),
        ('x-other', 'never'),
    )
    with _channel(stack['port']) as channel:
        _unary(channel, '/pkg.Echo/Unary', metadata=(*_hooks(), *extra))
        echoed = stack['provider'].seen[-1]
        _unary(channel, '/pkg.Meta/Unary', metadata=(*_hooks(), *extra))
        listed = stack['provider'].seen[-1]
    for name in ('sourceid', 'dbname', 'x-custom', 'x-other'):
        assert name not in echoed
    assert listed['x-custom'] == 'kept-when-listed'
    for name in ('sourceid', 'dbname', 'x-other'):
        assert name not in listed
    # and what gRPC itself needs still goes: the provider read the call and its deadline
    assert echoed['authorization'] == f'Bearer {APIKEY}' and 'user-agent' in echoed


def test_a_key_inside_binary_metadata_never_reaches_the_engine(stack):
    with _channel(stack['port']) as channel:
        _, call = _unary(channel, '/pkg.Echo/Unary', b'echo-key-bin')
    trailers = dict(call.trailing_metadata())
    assert 'x-detail-bin' not in trailers
    assert APIKEY.encode() not in b''.join(v if isinstance(v, bytes) else v.encode() for v in trailers.values())


@pytest.mark.parametrize('secret', ['a/b c%d-e-f', 'k?y&x=1-long', 'plain-key-value'])
def test_the_filter_finds_a_secret_in_every_form_a_header_or_trailer_carries_it(secret):
    from urllib.parse import quote

    from ai.egress.http_relay import secret_texts

    leaks = secret_texts(Grant(f'=control/{HEX}', 'n', 'echo', 'http://o', {'apikey': secret}))
    raw = secret.encode()
    padded = base64.b64encode(b'x ' + raw)
    for key, value in (
        (b'x-plain', raw),
        (b'x-detail-bin', padded),
        (b'x-detail-bin', padded.rstrip(b'=')),
        (b'x-detail-bin', base64.urlsafe_b64encode(b'x ' + raw).rstrip(b'=')),
        (b'grpc-message', quote(f'bad {secret}', safe=grpc_relay._MESSAGE_SAFE).encode()),
        # several binary values of one key, comma-joined: each member decoded on its own
        (b'x-detail-bin', base64.b64encode(b'harmless').rstrip(b'=') + b',' + padded.rstrip(b'=')),
    ):
        assert grpc_relay._holds_secret(key, value, leaks), (key, value)
    assert not grpc_relay._holds_secret(b'x-detail-bin', base64.b64encode(b'harmless'), leaks)


def test_a_base64_placement_with_text_around_the_secret_is_found_as_it_is_written():
    # "Bearer $apikey" base64-encoded whole: not the base64 of the key alone (CodeRabbit on #3674)
    from ai.egress.credential_types import parse_type
    from ai.egress.http_relay import secret_texts

    ctype = parse_type(
        'b64',
        kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey', 'encoding': 'base64'}],
            transport='grpc',
            grpcServices=['pkg.B'],
        ),
    )
    grant = Grant(f'=control/{HEX}', 'n', 'b64', 'http://o', {'apikey': APIKEY})
    written = base64.b64encode(f'Bearer {APIKEY}'.encode()).decode()
    assert secret_texts(grant, ctype).found_in(f'echo {written}')
    assert not secret_texts(grant).found_in(f'echo {written}')


@pytest.mark.parametrize(
    'path', ['/pkg.Echo/Un%61ry', '/pkg.Echo/Unary?x=1', '/pkg..Echo/Unary', '/pkg.Echo/Unary/extra', '/pkg.Echo/1x']
)
def test_a_method_path_that_is_not_service_and_method_identifiers_is_unimplemented(stack, path):
    asked, calls = stack['identity'].asked, stack['provider'].calls
    with _channel(stack['port']) as channel:
        with pytest.raises(grpc.RpcError) as refused:
            _unary(channel, path)
    assert refused.value.code() == grpc.StatusCode.UNIMPLEMENTED
    assert (stack['identity'].asked, stack['provider'].calls) == (asked, calls)


def test_the_environments_proxies_change_nothing(stack, monkeypatch):
    # a dead proxy in every variable grpcio and the relay could read: the call goes as before
    for name in ('HTTPS_PROXY', 'HTTP_PROXY', 'GRPC_PROXY', 'https_proxy', 'http_proxy', 'grpc_proxy'):
        monkeypatch.setenv(name, 'http://127.0.0.1:9')
    with _channel(stack['port']) as channel:
        assert _unary(channel, '/pkg.Echo/Unary')[0] == b'echo:hi'
    assert os.environ['GRPC_PROXY'] == 'http://127.0.0.1:9'


# ==== Hardening (raw HTTP/2) ==================================================================


def _raw(port):
    """A raw h2 client connection: (socket, connection), the preface sent and the server's settings read."""
    sock = socket.create_connection(('127.0.0.1', port), timeout=10)
    conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding=None))
    conn.initiate_connection()
    sock.sendall(conn.data_to_send())
    return sock, conn


def _request_headers(path=b'/pkg.Echo/Unary', extra=()):
    return [
        (b':method', b'POST'),
        (b':scheme', b'http'),
        (b':authority', b'relay'),
        (b':path', path),
        (b'content-type', b'application/grpc'),
        (b'te', b'trailers'),
        (b'x-rr-credential', LABEL.encode()),
        (b'x-rr-engine', TOKEN.encode()),
        *extra,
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


def test_a_reset_flood_ends_the_connection_with_enhance_your_calm(stack):
    # rapid reset (CVE-2023-44487): streams opened and reset at once, past the cap
    sock, conn = _raw(stack['port'])
    with sock:
        for index in range(grpc_relay.MAX_RESETS + 20):
            stream_id = 1 + 2 * index
            conn.send_headers(stream_id, _request_headers())
            conn.reset_stream(stream_id, h2.errors.ErrorCodes.CANCEL)
        sock.sendall(conn.data_to_send())
        seen = _events_until(sock, conn, lambda evs: any(isinstance(e, h2.events.ConnectionTerminated) for e in evs))
    ended = [e for e in seen if isinstance(e, h2.events.ConnectionTerminated)]
    assert ended and ended[0].error_code == h2.errors.ErrorCodes.ENHANCE_YOUR_CALM


def test_streams_past_the_cap_are_refused_before_the_settings_are_acknowledged(stack, monkeypatch):
    # The client never acknowledges the relay's settings: the cap holds from the
    # first byte. Before the acknowledgement h2 enforces its own default (100,
    # the relay's MAX_STREAMS too) by ending the connection with a protocol
    # error; the relay's own count refuses a stream past the cap. Either way no
    # stream past the cap is relayed
    assert grpc_relay.MAX_STREAMS <= 100
    # the most streams any connection of the relay held at once, read after each engine event
    most = {'streams': 0}
    original = grpc_relay._Downstream._event

    def counting(self, event):
        original(self, event)
        most['streams'] = max(most['streams'], len(self.streams))

    monkeypatch.setattr(grpc_relay._Downstream, '_event', counting)
    sock = socket.create_connection(('127.0.0.1', stack['port']), timeout=10)
    conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=True, header_encoding=None))
    conn.initiate_connection()
    with sock:
        for index in range(grpc_relay.MAX_STREAMS + 5):
            conn.send_headers(1 + 2 * index, _request_headers(b'/pkg.Echo/ClientStream'))
        sock.sendall(conn.data_to_send())

        def capped(events):
            refused = sum(
                isinstance(e, h2.events.StreamReset) and e.error_code == h2.errors.ErrorCodes.REFUSED_STREAM
                for e in events
            )
            return refused >= 5 or any(isinstance(e, h2.events.ConnectionTerminated) for e in events)

        seen = _events_until(sock, conn, capped, seconds=10)
    ended = [e for e in seen if isinstance(e, h2.events.ConnectionTerminated)]
    refused = [
        e for e in seen if isinstance(e, h2.events.StreamReset) and e.error_code == h2.errors.ErrorCodes.REFUSED_STREAM
    ]
    assert len(refused) >= 5 or (ended and ended[0].error_code != h2.errors.ErrorCodes.NO_ERROR)
    # no connection of the relay ever held a stream past the cap
    assert most['streams'] <= grpc_relay.MAX_STREAMS


def test_a_flood_of_empty_data_frames_from_the_engine_ends_the_connection(stack):
    # an empty DATA frame costs no window: none is queued, and a burst ends the connection
    sock, conn = _raw(stack['port'])
    with sock:
        conn.send_headers(1, _request_headers(b'/pkg.Echo/ClientStream'))
        for _ in range(grpc_relay.MAX_EMPTY_FRAMES + 20):
            conn.send_data(1, b'')
        sock.sendall(conn.data_to_send())
        seen = _events_until(sock, conn, lambda evs: any(isinstance(e, h2.events.ConnectionTerminated) for e in evs))
    ended = [e for e in seen if isinstance(e, h2.events.ConnectionTerminated)]
    assert ended and ended[0].error_code == h2.errors.ErrorCodes.ENHANCE_YOUR_CALM
    # nothing was queued for the stream meanwhile
    for down in list(stack['relay'].connections):
        for stream in list(down.streams.values()):
            assert stream.inbox.qsize() <= 1


def test_an_unfinished_header_block_held_open_ends_the_connection_before_it_is_buffered(stack):
    # HEADERS without END_HEADERS, then CONTINUATION frames: h2 would buffer up to
    # 64 of them; the relay ends a connection that sends more than a request's
    # worth of bytes before its first complete request
    from hyperframe.frame import ContinuationFrame, HeadersFrame

    sock, conn = _raw(stack['port'])
    with sock:
        first = HeadersFrame(1)
        first.data = b'\x00' * 1000
        sock.sendall(first.serialize())
        for _ in range(8):
            more = ContinuationFrame(1)
            more.data = b'\x00' * 16000
            try:
                sock.sendall(more.serialize())
            except OSError:
                break
        seen = _events_until(sock, conn, lambda evs: any(isinstance(e, h2.events.ConnectionTerminated) for e in evs))
    ended = [e for e in seen if isinstance(e, h2.events.ConnectionTerminated)]
    assert ended and ended[0].error_code == h2.errors.ErrorCodes.ENHANCE_YOUR_CALM


def _message(body):
    """A gRPC message: a 5-byte prefix (uncompressed, length), then the body."""
    return b'\x00' + len(body).to_bytes(4, 'big') + body


def _unknown_frame(size):
    """A frame of a type HTTP/2 does not define, which h2 ignores: ``size`` bytes of payload on stream 0."""
    return size.to_bytes(3, 'big') + b'\xee\x00' + b'\x00\x00\x00\x00' + b'\x00' * size


def test_the_read_that_completes_the_first_request_is_not_charged_for_the_data_after_it(stack):
    # R323 (CodeRabbit on #3674): most of the pre-request cap goes on frames
    # before the request, and the request comes with its DATA; the read that
    # completes the request may carry past the cap, and the call still runs
    sock, conn = _raw(stack['port'])
    body = b'x' * 9000
    with sock:
        conn.send_headers(1, _request_headers())
        conn.send_data(1, _message(body), end_stream=True)
        sock.sendall(b''.join(_unknown_frame(15000) for _ in range(4)) + conn.data_to_send())
        seen = _events_until(
            sock,
            conn,
            lambda evs: any(isinstance(e, (h2.events.StreamEnded, h2.events.ConnectionTerminated)) for e in evs),
        )
    assert not any(isinstance(e, h2.events.ConnectionTerminated) for e in seen)
    data = b''.join(e.data for e in seen if isinstance(e, h2.events.DataReceived) and e.stream_id == 1)
    assert data == _message(b'echo:' + body)


def test_a_provider_flooding_empty_data_frames_loses_its_connection_and_the_call_ends(stack):
    """A provider that sends response headers and then only empty DATA frames: the relay drops it, queuing nothing."""
    listener = socket.create_server(('127.0.0.1', 0))
    sent = threading.Event()
    # the relay must close the connection itself: the provider never does (R323)
    relay_closed = threading.Event()

    def serve():
        raw, _ = listener.accept()
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        raw.sendall(conn.data_to_send())
        raw.settimeout(10)
        try:
            while not sent.is_set():
                data = raw.recv(65536)
                if not data:
                    return
                for event in conn.receive_data(data):
                    if isinstance(event, h2.events.RequestReceived):
                        conn.send_headers(
                            event.stream_id, [(b':status', b'200'), (b'content-type', b'application/grpc')]
                        )
                        for _ in range(grpc_relay.MAX_EMPTY_FRAMES * 50):
                            conn.send_data(event.stream_id, b'')
                        sent.set()
                raw.sendall(conn.data_to_send())
            # read until the relay hangs up; a timeout here leaves relay_closed unset
            try:
                while raw.recv(65536):
                    pass
            except ConnectionResetError:
                pass
            relay_closed.set()
        except OSError:
            return
        finally:
            raw.close()

    threading.Thread(target=serve, daemon=True).start()
    port = listener.getsockname()[1]
    relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{port}'), types=_types(), allow_private=True)
    relay_port = stack['core'].add_tcp_listener('grpc-empty-flood', relay.handle, '127.0.0.1').port
    try:
        with _channel(relay_port) as channel:
            with pytest.raises(grpc.RpcError) as ended:
                _unary(channel, '/pkg.Echo/Unary', timeout=20)
        assert ended.value.code() in (grpc.StatusCode.UNAVAILABLE, grpc.StatusCode.CANCELLED, grpc.StatusCode.INTERNAL)
        assert sent.is_set()
        assert relay_closed.wait(10)
    finally:
        listener.close()


def test_a_provider_lost_after_its_answer_began_ends_the_call_unavailable_as_a_direct_channel_would(stack):
    """
    The pymilvus question: the provider sends its response headers and then its connection ends.

    A direct grpcio channel reports that UNAVAILABLE (its transport closed under the call), which
    pymilvus's retry decorator retries; the relay ends the call with trailers of UNAVAILABLE, never a
    reset with CANCEL, which grpcio reads as CANCELLED and no SDK retries.
    """
    listener = socket.create_server(('127.0.0.1', 0))

    def serve():
        raw, _ = listener.accept()
        conn = h2.connection.H2Connection(h2.config.H2Configuration(client_side=False, header_encoding=None))
        conn.initiate_connection()
        raw.sendall(conn.data_to_send())
        raw.settimeout(10)
        try:
            while True:
                data = raw.recv(65536)
                if not data:
                    return
                events = conn.receive_data(data)
                raw.sendall(conn.data_to_send())
                if any(isinstance(event, h2.events.RequestReceived) for event in events):
                    stream_id = next(e.stream_id for e in events if isinstance(e, h2.events.RequestReceived))
                    # a marker in its initial metadata: the client seeing it proves the answer began through the relay
                    conn.send_headers(
                        stream_id,
                        [(b':status', b'200'), (b'content-type', b'application/grpc'), (b'x-answer', b'began')],
                    )
                    raw.sendall(conn.data_to_send())
                    # The answer began; then the connection is gone, with no trailers. It ends with a FIN,
                    # and what the relay still sends is read until it hangs up: a close with the request's
                    # DATA unread can reset the socket and drop the headers before the relay reads them
                    raw.shutdown(socket.SHUT_WR)
                    while raw.recv(65536):
                        pass
                    return
        except OSError:
            return
        finally:
            raw.close()

    threading.Thread(target=serve, daemon=True).start()
    port = listener.getsockname()[1]
    relay = GrpcRelay(identity=_Identity(f'http://127.0.0.1:{port}'), types=_types(), allow_private=True)
    relay_port = stack['core'].add_tcp_listener('grpc-lost-after-answer', relay.handle, '127.0.0.1').port
    try:
        with _channel(relay_port) as channel:
            with pytest.raises(grpc.RpcError) as ended:
                _unary(channel, '/pkg.Echo/Unary', timeout=20)
        assert ended.value.code() == grpc.StatusCode.UNAVAILABLE
        assert 'closed the connection' in ended.value.details()
        # the after-the-answer branch, never the before-headers one (the same code and words, as a
        # trailers-only refusal with no initial metadata): the provider's headers reached the client
        assert dict(ended.value.initial_metadata() or ()).get('x-answer') == 'began'
    finally:
        listener.close()


def test_a_header_list_past_the_limit_ends_the_connection(stack):
    sock, conn = _raw(stack['port'])
    with sock:
        big = [(f'x-pad-{i}'.encode(), b'v' * 1000) for i in range(grpc_relay.MAX_HEADER_LIST // 1000 + 4)]
        conn.send_headers(1, _request_headers(extra=big))
        sock.sendall(conn.data_to_send())
        seen = _events_until(sock, conn, lambda evs: any(isinstance(e, h2.events.ConnectionTerminated) for e in evs))
    ended = [e for e in seen if isinstance(e, h2.events.ConnectionTerminated)]
    assert ended and ended[0].error_code != h2.errors.ErrorCodes.NO_ERROR


def test_a_connection_that_proves_no_engine_in_time_is_closed(stack, monkeypatch):
    monkeypatch.setattr(grpc_relay, 'PRE_PROOF_TIMEOUT', 0.3)
    sock, conn = _raw(stack['port'])
    with sock:
        seen = _events_until(
            sock, conn, lambda evs: any(isinstance(e, h2.events.ConnectionTerminated) for e in evs), seconds=5
        )
    assert any(isinstance(e, h2.events.ConnectionTerminated) for e in seen)


def test_the_pending_pool_closes_the_oldest_to_admit_a_new_one():
    closed = []

    class Conn:
        def __init__(self, name):
            self.name = name

        def abort(self):
            closed.append(self.name)

    pool = _PendingPool(2)
    a, b, c = Conn('a'), Conn('b'), Conn('c')
    pool.add(a)
    pool.add(b)
    pool.add(c)
    assert closed == ['a'] and len(pool) == 2
    pool.discard(b)
    pool.add(Conn('d'))
    assert closed == ['a'] and len(pool) == 2


@pytest.mark.parametrize(
    'peer, loopback',
    [
        ('127.0.0.1', True),
        ('127.5.6.7', True),
        ('::1', True),
        ('::ffff:127.0.0.1', True),
        ('10.0.0.5', False),
        ('', False),
        (None, False),
        ('nope', False),
    ],
)
def test_only_a_loopback_peer_is_served(peer, loopback):
    assert is_loopback(peer) is loopback


def test_a_peer_that_is_not_loopback_is_closed_at_accept_before_anything_is_read():
    relay = GrpcRelay(identity=_Identity('http://127.0.0.1:1'), types=_types())
    transport = mock.Mock()
    writer = mock.Mock(transport=transport)
    writer.get_extra_info.return_value = ('10.0.0.5', 50000)
    reader = mock.Mock()
    import asyncio

    asyncio.run(relay.handle(reader, writer))
    transport.abort.assert_called_once()
    reader.read.assert_not_called()
    assert len(relay.pending) == 0
