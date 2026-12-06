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
The gRPC lane as the server runs it: ``EgressService`` opening the gRPC listener, and an engine's channel built by ``ai.egress.grpc_sdk``.

The engine's side is built the way a node builds it: the service's task-file
block read back as ``ProxyEndpoints``, the node's resolved credential from
``credential_value``, and the channel from the SDK helpers. The provider is
a grpcio server recording the metadata that reached it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from concurrent import futures

import grpc
import pytest

from ai.egress.client import EgressConfigError, ProxyEndpoints, credential, set_binding_source
from ai.egress.grpc_sdk import (
    NO_ENV_PROXY,
    grpc_address,
    grpc_channel,
    grpc_channel_options,
    grpc_hook_metadata,
    grpc_slot_value,
    grpc_target,
)
from ai.egress.identity import Grant
from ai.egress.service import EgressService

from .types_fixture import bearer, kind, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'
APIKEY = 'sk-REAL-service-grpc'  # gitleaks:allow (a fixture: the key the relay writes into the metadata slot)


class _Provider:
    """A grpcio server for /pkg.Echo/* and /pkg.Base/*, recording each call's metadata; Wait streams until cancelled."""

    def __init__(self) -> None:
        self.seen = []
        self.waiting = threading.Event()
        self.ended = threading.Event()
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))
        raw = lambda b: b  # noqa: E731 - raw bytes both ways

        def unary(request, context):
            self.seen.append(dict(context.invocation_metadata()))
            return b'echo:' + request

        def wait(request, context):
            self.seen.append(dict(context.invocation_metadata()))
            self.waiting.set()
            context.add_callback(self.ended.set)
            while context.is_active():
                yield b'tick'
                time.sleep(0.05)

        handlers = {
            'Unary': grpc.unary_unary_rpc_method_handler(unary, raw, raw),
            'Wait': grpc.unary_stream_rpc_method_handler(wait, raw, raw),
        }
        self.server.add_generic_rpc_handlers(
            (
                grpc.method_handlers_generic_handler('pkg.Echo', handlers),
                grpc.method_handlers_generic_handler('pkg.Base', handlers),
            )
        )
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()


class _Store:
    """Every node of CONTROL has a connection of the type asked for, at the provider."""

    def __init__(self, origin: str) -> None:
        self.origin = origin

    async def lookup(self, control_id, account, provider, scopes=()):
        if control_id != CONTROL_ID:
            return None
        return Grant(control_id, account, provider, self.origin, {'apikey': APIKEY})


def _types():
    return types_of(
        echo=kind(
            [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}],
            transport='grpc',
            grpcServices=['pkg.Echo'],
        ),
        based=kind(
            [{'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64'}],
            transport='grpc',
            grpcServices=['pkg.Base'],
        ),
        openai=bearer(),
    )


@pytest.fixture(scope='module')
def stack():
    provider = _Provider()
    held = set()
    metered = []
    # The server's record of each engine's open bindings (R396): (engine, binding) -> control.
    # Engine-level work ('') speaks for CONTROL, as on a private engine CONTROL alone holds
    bindings = {}
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        binding=lambda engine, binding: bindings.get((engine, binding)) if binding else CONTROL_ID,
        accounts=_Store(f'http://127.0.0.1:{provider.port}'),
        types=_types(),
        allow_private=True,
        workers=2,
        meter=lambda grant, traffic: metered.append(traffic),
    )
    service.start()
    try:
        yield {'service': service, 'held': held, 'provider': provider, 'metered': metered, 'bindings': bindings}
    finally:
        service.stop()
        provider.server.stop(0)


def _engine(stack, engine_id, node='store', provider='echo'):
    """An engine holding CONTROL, and its node's credential as ``self.server.credential()`` builds it."""
    service = stack['service']
    stack['held'].add((engine_id, CONTROL_ID))
    token = service.register_engine(engine_id)
    endpoints = ProxyEndpoints.from_task_file(json.loads(json.dumps(service.task_file_block(token))))
    value = json.loads(json.dumps(service.credential_value(CONTROL_ID, node, provider)))
    return credential(endpoints, value)


def test_the_grpc_listener_opens_when_a_served_type_speaks_grpc(stack):
    ports = stack['service'].ports
    assert set(ports) == {'http', 'connect', 'grpc'}
    block = stack['service'].task_file_block('t')
    assert block['ports']['grpc'] == ports['grpc']


def test_no_grpc_type_no_grpc_listener():
    service = EgressService(holds=lambda e, c: False, types=types_of(openai=bearer()), workers=2)
    service.start()
    try:
        assert 'grpc' not in service.ports
    finally:
        service.stop()


def test_a_grpc_types_resolved_value_names_the_grpc_listener(stack):
    value = stack['service'].credential_value(CONTROL_ID, 'store', 'echo')
    port = stack['service'].ports['grpc']
    assert value['url'] == f'http://127.0.0.1:{port}'
    assert (value['host'], value['port'], value['transport']) == ('127.0.0.1', port, 'grpc')
    assert 'transport' not in stack['service'].credential_value(CONTROL_ID, 'chat', 'openai')


def test_a_channel_the_sdk_helper_builds_reaches_the_provider_with_the_key(stack):
    cred = _engine(stack, 'e-hook')
    with grpc_channel(cred) as channel:
        reply = channel.unary_unary('/pkg.Echo/Unary')(b'hi', timeout=10)
    assert reply == b'echo:hi'
    seen = stack['provider'].seen[-1]
    assert seen['authorization'] == f'Bearer {APIKEY}'
    assert 'x-rr-credential' not in seen and 'x-rr-engine' not in seen


def test_a_channel_names_the_binding_current_at_each_call_and_the_proxy_holds_the_label_to_it(stack):
    # R396, through the real service: one channel built once (as in beginGlobal)
    # serves calls of different requests; each call names its own binding
    cred = _engine(stack, 'e-bound')
    other = '=control/' + 'f' * 32
    stack['bindings'][('e-bound', 'a' * 32)] = CONTROL_ID
    stack['bindings'][('e-bound', 'b' * 32)] = other
    current = {'binding': 'a' * 32}
    set_binding_source(lambda: current['binding'])
    try:
        with grpc_channel(cred) as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            assert call(b'own', timeout=10) == b'echo:own'
            assert 'x-rr-binding' not in stack['provider'].seen[-1]
            seen = len(stack['provider'].seen)
            # inside another holder's request, this control's label is refused before the provider
            current['binding'] = 'b' * 32
            with pytest.raises(grpc.RpcError) as refused:
                call(b'foreign', timeout=10)
            assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
            assert len(stack['provider'].seen) == seen
    finally:
        set_binding_source(None)


def test_an_aio_channel_the_sdk_helper_builds_reaches_the_provider(stack):
    cred = _engine(stack, 'e-aio')

    async def call():
        async with grpc_channel(cred, aio=True) as channel:
            return await channel.unary_unary('/pkg.Echo/Unary')(b'aio', timeout=10)

    assert asyncio.run(call()) == b'echo:aio'
    assert stack['provider'].seen[-1]['authorization'] == f'Bearer {APIKEY}'


def test_a_client_with_no_hook_reaches_the_provider_through_its_slot(stack):
    # as pymilvus does: the slot value base64-encoded where its token goes, and no other metadata
    cred = _engine(stack, 'e-slot', provider='based')
    slot = base64.b64encode(grpc_slot_value(cred).encode()).decode()
    with grpc.insecure_channel(grpc_address(cred), options=grpc_channel_options()) as channel:
        reply = channel.unary_unary('/pkg.Base/Unary')(b'slot', metadata=(('authorization', slot),), timeout=10)
    assert reply == b'echo:slot'
    assert stack['provider'].seen[-1]['authorization'] == base64.b64encode(APIKEY.encode()).decode()


def test_a_revoked_engine_loses_its_open_stream_at_once(stack):
    cred = _engine(stack, 'e-revoke')
    provider = stack['provider']
    provider.waiting.clear()
    provider.ended.clear()
    with grpc_channel(cred) as channel:
        stream = channel.unary_stream('/pkg.Echo/Wait')(b'', timeout=30)
        assert next(stream) == b'tick'
        assert provider.waiting.wait(10)
        began = time.monotonic()
        stack['service'].revoke_engine('e-revoke')
        with pytest.raises(grpc.RpcError) as cut:
            for _ in stream:
                pass
        # the revocation drops the engine's connection: never the call's 30 s deadline (R323)
        assert time.monotonic() - began < 10
    assert cut.value.code() == grpc.StatusCode.UNAVAILABLE
    assert provider.ended.wait(10)


def test_a_forgotten_control_loses_its_open_stream_at_once(stack):
    cred = _engine(stack, 'e-forget')
    provider = stack['provider']
    provider.waiting.clear()
    provider.ended.clear()
    with grpc_channel(cred) as channel:
        stream = channel.unary_stream('/pkg.Echo/Wait')(b'', timeout=30)
        assert next(stream) == b'tick'
        assert provider.waiting.wait(10)
        began = time.monotonic()
        stack['service'].forget_control(CONTROL_ID)
        with pytest.raises(grpc.RpcError) as cut:
            for _ in stream:
                pass
        assert time.monotonic() - began < 10
    assert cut.value.code() == grpc.StatusCode.CANCELLED
    assert provider.ended.wait(10)


def test_a_grpc_stream_is_metered_on_its_control(stack):
    stack['metered'].clear()
    cred = _engine(stack, 'e-meter')
    with grpc_channel(cred) as channel:
        channel.unary_unary('/pkg.Echo/Unary')(b'abc', timeout=10)
    deadline = time.monotonic() + 5
    while not stack['metered'] and time.monotonic() < deadline:
        time.sleep(0.01)
    traffic = stack['metered'][-1]
    assert (traffic.provider, traffic.control_id, traffic.node_id, traffic.grpc_status) == (
        'echo',
        CONTROL_ID,
        'store',
        0,
    )


def test_a_grpc_type_is_never_served_over_http_or_a_websocket(stack):
    import httpx
    from httpx_ws import WebSocketUpgradeError, connect_ws

    service = stack['service']
    calls = len(stack['provider'].seen)
    token = service.register_engine('e-http')
    stack['held'].add(('e-http', CONTROL_ID))
    http = service.ports['http']
    hooks = {'x-rr-credential': f'{CONTROL}~store~', 'x-rr-engine': token}
    response = httpx.post(f'http://127.0.0.1:{http}/h/echo/pkg.Echo/Unary', headers=hooks, timeout=10)
    assert response.status_code == 403
    assert response.json()['error'] == 'unsupported_credential_type'
    with httpx.Client() as client:
        with pytest.raises(WebSocketUpgradeError) as refused:
            with connect_ws(f'http://127.0.0.1:{http}/ws/echo/socket', client, headers=hooks) as ws:
                ws.receive_text()
    assert refused.value.response.status_code == 403
    assert len(stack['provider'].seen) == calls


# ==== The SDK helpers ================================================================


def test_the_channel_options_keep_the_environments_proxy_off_first():
    assert grpc_channel_options() == [NO_ENV_PROXY]
    assert grpc_channel_options([('grpc.max_receive_message_length', -1)]) == [
        NO_ENV_PROXY,
        ('grpc.max_receive_message_length', -1),
    ]
    assert grpc_channel_options([('grpc.enable_http_proxy', 0)])[0] == NO_ENV_PROXY
    with pytest.raises(EgressConfigError):
        grpc_channel_options([('grpc.enable_http_proxy', 1)])


def test_the_hook_metadata_and_the_slot_value_carry_the_label_and_the_token():
    from ai.egress.client import Credential, shared_ssl_context

    cred = Credential(url='http://127.0.0.1:7490', key=f'{CONTROL}~store~', verify=shared_ssl_context(), token='tok')
    assert grpc_hook_metadata(cred) == (('x-rr-credential', f'{CONTROL}~store~'), ('x-rr-engine', 'tok'))
    assert grpc_slot_value(cred) == f'{CONTROL}~store~:tok'
    assert grpc_target(cred) == ('127.0.0.1', 7490)
    tokenless = Credential(url=cred.url, key=cred.key, verify=cred.verify, token='')
    assert grpc_hook_metadata(tokenless) == (('x-rr-credential', f'{CONTROL}~store~'),)
    with pytest.raises(EgressConfigError):
        grpc_slot_value(tokenless)
    # metadata an SDK takes once names no binding part: its calls are unhooked (R396)
    assert 'x-rr-binding' not in dict(grpc_hook_metadata(cred))


def test_a_hooked_call_always_names_a_binding_part_and_replaces_the_callers():
    # R396, failing first: with no request current a hooked call used to send no binding part (read as unhooked)
    from ai.egress.grpc_sdk import _merged

    hooks = (('x-rr-credential', f'{CONTROL}~store~'),)
    set_binding_source(None)
    try:
        assert _merged((('x-rr-binding', 'forged'), ('other', 'kept')), hooks) == [
            ('other', 'kept'),
            *hooks,
            ('x-rr-binding', '-'),
        ]
        # the pair: inside a request, its binding
        set_binding_source(lambda: 'a' * 32)
        assert ('x-rr-binding', 'a' * 32) in _merged((), hooks)
    finally:
        set_binding_source(None)


@pytest.mark.parametrize(
    'url', ['http://127.0.0.1:7480/h/openai/v1', 'https://127.0.0.1:7490', 'http://127.0.0.1', 'grpc://x:1']
)
def test_a_credential_that_names_no_grpc_listener_is_refused(url):
    from ai.egress.client import Credential, shared_ssl_context

    cred = Credential(url=url, key=f'{CONTROL}~store~', verify=shared_ssl_context(), token='tok')
    with pytest.raises(EgressConfigError):
        grpc_target(cred)
