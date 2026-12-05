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
Tests for ai.egress.connect: open egress through CONNECT, over real sockets.

A stand-in checker maps test names to a local echo server, because the real
destination check refuses every loopback address; tests of the real check use
literal addresses, so no test resolves a name on the network.
"""

from __future__ import annotations

import ipaddress
import json
import socket
import struct
import threading

import pytest

from ai.egress.client import ProxyEndpoints, open_egress_client, set_binding_source
from ai.egress.connect import DefaultPolicy, _forward_head, connect_handler, default_checker, host_matches
from ai.egress.core import ProxyCore
from ai.egress.destination import DestinationRefused
from ai.egress.identity import CONNECT_CARRIER, EngineRef, IdentityError
from ai.egress.label import Label, parse_label

LABEL = str(Label('0123456789abcdef0123456789abcdef', 'web'))
NOT_HELD = 'fedcba9876543210fedcba9876543210'
TOKEN = 'engine-token-1'

# Bindings (requests' correlationIds, R396): this control's own, and another holder's, which the identity refuses
BINDING = 'a' * 32
FOREIGN_BINDING = 'b' * 32

# The binding of every labelled request the stand-in identity was asked about, in order
ADMITTED = []

# And what carried each (R396): the CONNECT lane names no credential type
CARRIERS = []

# And whether each named a binding part at all (R396)
HOOKED = []


class _Identity:
    async def engine_for(self, token, peer):
        if token != TOKEN:
            raise IdentityError(401, 'unknown_engine', 'not an engine of this server')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        raise AssertionError('open egress never asks for a grant')

    async def admits(self, engine, label):
        ADMITTED.append(engine.binding)
        CARRIERS.append(engine.carrier)
        HOOKED.append(engine.hooked)
        if label.control == NOT_HELD:
            raise IdentityError(403, 'not_held', 'no')
        if engine.binding == FOREIGN_BINDING:
            raise IdentityError(403, 'not_bound', 'not this control')


@pytest.fixture(scope='module')
def stack():
    core = ProxyCore(workers=2, name='egress-connect-test')
    core.start()

    async def echo(reader, writer):
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data.upper())
            await writer.drain()
        writer.write(b'BYE')
        await writer.drain()
        writer.close()

    echo_port = core.add_tcp_listener('echo', echo, '127.0.0.1').port

    async def http_echo(reader, writer):
        # a plain-HTTP destination that answers with the request head it received
        head = await reader.readuntil(b'\r\n\r\n')
        writer.write(
            b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\n'
            + f'Content-Length: {len(head)}\r\nConnection: close\r\n\r\n'.encode()
            + head
        )
        await writer.drain()
        writer.close()

    http_port = core.add_tcp_listener('http-echo', http_echo, '127.0.0.1').port

    # a destination that resets the connection once a request arrives. A plain
    # socket, because asyncio's abort() shuts the socket down (a FIN) before it
    # closes it; SO_LINGER 0 and a bare close send the reset alone
    reset_server = socket.create_server(('127.0.0.1', 0))

    def reset_loop():
        while True:
            try:
                conn, _ = reset_server.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))

    threading.Thread(target=reset_loop, name='egress-connect-test-reset', daemon=True).start()
    reset_port = reset_server.getsockname()[1]
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        dead_port = probe.getsockname()[1]

    asked = []

    async def checker(host, port):
        asked.append((host, port))
        if host in ('echo.test', 'reset.test', 'pypi.org'):
            return [ipaddress.ip_address('127.0.0.1')]
        raise DestinationRefused(f'{host} is not a test host')

    handler = connect_handler(identity=_Identity(), checker=checker)
    port = core.add_tcp_listener('connect', handler, '127.0.0.1').port
    real_port = core.add_tcp_listener('connect-real', connect_handler(identity=_Identity()), '127.0.0.1').port
    try:
        yield {
            'port': port,
            'real_port': real_port,
            'echo': echo_port,
            'http': http_port,
            'reset': reset_port,
            'dead': dead_port,
            'asked': asked,
        }
    finally:
        reset_server.close()
        core.stop()


def _send(port, head):
    """Send a request head; return the socket and the proxy's reply head and body."""
    conn = socket.create_connection(('127.0.0.1', port), timeout=10)
    conn.sendall(head.encode('latin-1'))
    data = b''
    while b'\r\n\r\n' not in data:
        chunk = conn.recv(4096)
        if not chunk:
            break
        data += chunk
    reply, _, rest = data.partition(b'\r\n\r\n')
    return conn, reply.decode('latin-1'), rest


def _refusal(port, head):
    conn, reply, rest = _send(port, head)
    try:
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            rest += chunk
    finally:
        conn.close()
    status = int(reply.split(' ')[1])
    return status, (json.loads(rest) if rest else {})


def _connect(target, *, label=LABEL, token=TOKEN, binding=None):
    lines = [f'CONNECT {target} HTTP/1.1', f'Host: {target}']
    if label is not None:
        lines.append(f'Proxy-Authorization: Bearer {label}')
    if token is not None:
        lines.append(f'x-rr-engine: {token}')
    if binding is not None:
        lines.append(f'x-rr-binding: {binding}')
    return '\r\n'.join(lines) + '\r\n\r\n'


def test_the_connects_binding_reaches_the_identity(stack):
    # R396: the CONNECT's x-rr-binding is what its label is checked against
    ADMITTED.clear()
    conn, reply, _ = _send(stack['port'], _connect(f'echo.test:{stack["echo"]}', binding=BINDING))
    conn.close()
    assert reply.startswith('HTTP/1.1 200')
    conn, reply, _ = _send(stack['port'], _connect(f'echo.test:{stack["echo"]}'))
    conn.close()
    assert reply.startswith('HTTP/1.1 200')
    assert ADMITTED == [BINDING, '']
    assert CARRIERS[-1] == CONNECT_CARRIER


@pytest.mark.parametrize(
    ('binding', 'admitted', 'hooked'),
    [
        pytest.param(BINDING, BINDING, True, id='bound'),
        pytest.param('-', '', True, id='explicit-none'),
        pytest.param(None, '', False, id='no-part'),
    ],
)
def test_the_connect_maps_each_binding_part_to_its_state(stack, binding, admitted, hooked):
    # R396: a binding, the explicit none (the C++ tunnel or a hooked client outside any request) and no part
    ADMITTED.clear()
    HOOKED.clear()
    conn, reply, _ = _send(stack['port'], _connect(f'echo.test:{stack["echo"]}', binding=binding))
    conn.close()
    assert reply.startswith('HTTP/1.1 200')
    assert (ADMITTED, HOOKED) == ([admitted], [hooked])


def test_a_label_inside_another_holders_binding_opens_no_tunnel(stack):
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["echo"]}', binding=FOREIGN_BINDING))
    assert (status, body['error'], body['message']) == (403, 'not_bound', 'not this control')
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["echo"]}', binding='not/a/binding'))
    assert (status, body['error']) == (407, 'bad_credential')


def test_a_labelled_open_egress_client_names_the_binding_it_was_built_in_and_the_destination_never_sees_it(stack):
    endpoints = ProxyEndpoints.from_task_file(
        {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'connect': stack['port']}, 'token': TOKEN}
    )
    ADMITTED.clear()
    set_binding_source(lambda: BINDING)
    try:
        client = open_egress_client(endpoints, parse_label(LABEL))
    finally:
        set_binding_source(None)
    with client:
        response = client.get(f'http://echo.test:{stack["http"]}/hello')
    assert response.status_code == 200
    assert 'x-rr-binding' not in response.text.lower() and BINDING not in response.text
    assert ADMITTED == [BINDING]


def test_a_labelled_open_egress_client_built_outside_any_request_names_the_explicit_none(stack):
    # R396, failing first: it used to send no binding part, which the proxy now reads as unhooked
    endpoints = ProxyEndpoints.from_task_file(
        {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'connect': stack['port']}, 'token': TOKEN}
    )
    ADMITTED.clear()
    HOOKED.clear()
    set_binding_source(None)
    with open_egress_client(endpoints, parse_label(LABEL)) as client:
        response = client.get(f'http://echo.test:{stack["http"]}/hello')
    assert response.status_code == 200
    assert (ADMITTED, HOOKED) == ([''], [True])


def test_a_tunnel_carries_bytes_both_ways_and_half_closes(stack):
    conn, reply, rest = _send(stack['port'], _connect(f'echo.test:{stack["echo"]}'))
    with conn:
        assert reply.startswith('HTTP/1.1 200')
        conn.sendall(b'hello through the tunnel')
        got = rest
        while len(got) < len(b'HELLO THROUGH THE TUNNEL'):
            got += conn.recv(4096)
        assert got == b'HELLO THROUGH THE TUNNEL'
        conn.shutdown(socket.SHUT_WR)
        tail = b''
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            tail += chunk
        assert tail == b'BYE'


def test_an_upstream_reset_ends_the_tunnel_for_the_waiting_client(stack):
    # the client sends a request and waits; the upstream resets instead of
    # answering, and the proxy must close the client's side rather than leave
    # it waiting on a tunnel that has lost its other end
    conn, reply, rest = _send(stack['port'], _connect(f'reset.test:{stack["reset"]}'))
    with conn:
        assert reply.startswith('HTTP/1.1 200') and rest == b''
        conn.sendall(b'GET / HTTP/1.1\r\n\r\n')
        conn.settimeout(5)
        try:
            assert conn.recv(4096) == b''
        except ConnectionResetError:
            pass  # closed either way; a timeout is the failure


def test_a_request_with_no_label_reaches_only_the_platform_hosts(stack):
    before = len(stack['asked'])
    status, body = _refusal(stack['port'], _connect('example.com:443', label=None, token=None))
    assert (status, body['error']) == (403, 'egress_refused')
    # refused by the policy before any name was resolved
    assert len(stack['asked']) == before

    conn, reply, _ = _send(stack['port'], _connect(f'pypi.org:{stack["echo"]}', label=None, token=None))
    conn.close()
    assert reply.startswith('HTTP/1.1 200')


@pytest.mark.parametrize('target', ['169.254.169.254:80', '10.0.0.1:443', '[::1]:443', '127.0.0.1:22'])
def test_the_real_destination_check_refuses_addresses_that_are_not_public(stack, target):
    status, body = _refusal(stack['real_port'], _connect(target))
    assert (status, body['error']) == (403, 'destination_refused')


@pytest.mark.parametrize(
    'label, token',
    [('not-a-label', TOKEN), (LABEL, 'stolen'), (LABEL, None)],
)
def test_a_credential_that_does_not_check_out_is_a_407(stack, label, token):
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["echo"]}', label=label, token=token))
    assert (status, body['error']) == (407, 'bad_credential')


def test_a_label_for_a_control_the_engine_does_not_hold_opens_no_tunnel(stack):
    other = str(Label(NOT_HELD, 'web'))
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["echo"]}', label=other))
    assert (status, body['error']) == (403, 'not_held')


def test_a_plain_http_request_is_forwarded_once_without_the_proxys_headers(stack):
    head = (
        f'GET http://echo.test:{stack["http"]}/path?q=1 HTTP/1.1\r\n'
        f'Host: echo.test:{stack["http"]}\r\n'
        f'Proxy-Authorization: Bearer {LABEL}\r\n'
        f'x-rr-engine: {TOKEN}\r\n'
        'Proxy-Connection: keep-alive\r\n'
        'Accept: */*\r\n\r\n'
    )
    conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=10)
    with conn:
        conn.sendall(head.encode())
        data = b''
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break  # the proxy ends the connection with the response
            data += chunk
    reply, _, seen = data.partition(b'\r\n\r\n')
    assert reply.startswith(b'HTTP/1.1 200')
    seen = seen.decode()
    assert seen.startswith('GET /path?q=1 HTTP/1.1\r\n')
    assert f'Host: echo.test:{stack["http"]}' in seen
    assert 'Accept: */*' in seen
    assert 'Connection: close' in seen
    for gone in ('Proxy-Authorization', 'x-rr-engine', 'Proxy-Connection', TOKEN, LABEL):
        assert gone not in seen


def test_a_plain_http_request_sends_the_targets_host_not_the_clients(stack):
    # the policy and the destination check judged echo.test; a Host naming
    # another site would reach that site on the same address
    head = (
        f'GET http://echo.test:{stack["http"]}/ HTTP/1.1\r\n'
        'Host: other.example\r\n'
        'host: second.example\r\n'
        f'Proxy-Authorization: Bearer {LABEL}\r\n'
        f'x-rr-engine: {TOKEN}\r\n\r\n'
    )
    conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=10)
    with conn:
        conn.sendall(head.encode())
        data = b''
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
    seen = data.partition(b'\r\n\r\n')[2].decode()
    hosts = [line for line in seen.split('\r\n') if line.lower().startswith('host:')]
    assert hosts == [f'Host: echo.test:{stack["http"]}']


@pytest.mark.parametrize(
    'target, host, port, sent',
    [
        ('http://Example.COM/a?b=1', 'example.com', 80, 'Host: example.com'),
        ('http://example.com:80/', 'example.com', 80, 'Host: example.com:80'),
        ('http://user:secret@example.com:8080/', 'example.com', 8080, 'Host: example.com:8080'),
        ('http://[2606:4700::1111]:8080/', '2606:4700::1111', 8080, 'Host: [2606:4700::1111]:8080'),
        ('http://[2606:4700::1111]/', '2606:4700::1111', 80, 'Host: [2606:4700::1111]'),
    ],
)
def test_the_forwarded_head_carries_one_host_from_the_target(target, host, port, sent):
    head = f'GET {target} HTTP/1.1\r\nHost: other.example\r\nAccept: */*'.encode('latin-1')
    got_host, got_port, out = _forward_head('GET', target, head)
    lines = out.decode('latin-1').split('\r\n')
    assert (got_host, got_port) == (host, port)
    assert [line for line in lines if line.lower().startswith('host:')] == [sent]
    assert 'secret' not in out.decode('latin-1')
    assert 'Accept: */*' in lines


def test_an_explicit_port_zero_is_refused_not_read_as_80():
    with pytest.raises(ValueError):
        _forward_head('GET', 'http://example.com:0/', b'GET http://example.com:0/ HTTP/1.1')


def test_a_plain_http_request_with_no_label_reaches_only_the_platform_hosts(stack):
    status, body = _refusal(stack['port'], 'GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n')
    assert (status, body['error']) == (403, 'egress_refused')


def test_an_https_url_in_absolute_form_must_use_connect(stack):
    status, body = _refusal(stack['port'], 'GET https://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n')
    assert (status, body['error']) == (400, 'bad_target')


def test_the_open_egress_client_goes_through_the_listener(stack):
    endpoints = ProxyEndpoints.from_task_file(
        {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'connect': stack['port']}, 'token': TOKEN}
    )
    with open_egress_client(endpoints, parse_label(LABEL)) as client:
        response = client.get(f'http://echo.test:{stack["http"]}/hello')
    assert response.status_code == 200
    assert response.text.startswith('GET /hello HTTP/1.1')
    assert TOKEN not in response.text


@pytest.mark.parametrize(
    'head, code',
    [
        ('CONNECT echo.test HTTP/1.1\r\n\r\n', 'bad_target'),
        ('CONNECT echo.test:99999 HTTP/1.1\r\n\r\n', 'bad_target'),
        ('CONNECT [nope]:443 HTTP/1.1\r\n\r\n', 'bad_target'),
        ('HELLO\r\n\r\n', 'bad_request'),
    ],
)
def test_a_malformed_request_is_a_400(stack, head, code):
    status, body = _refusal(stack['port'], head)
    assert (status, body['error']) == (400, code)


def test_an_unreachable_destination_is_a_502(stack):
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["dead"]}'))
    assert (status, body['error']) == (502, 'upstream_unreachable')


def test_host_patterns_match_a_name_or_everything_under_a_dotted_one():
    assert host_matches('pypi.org', ('pypi.org',))
    assert not host_matches('evil-pypi.org', ('pypi.org',))
    assert host_matches('huggingface.co', ('.huggingface.co',))
    assert host_matches('cdn-lfs.huggingface.co', ('.huggingface.co',))
    assert not host_matches('huggingface.co.evil.com', ('.huggingface.co',))


async def test_the_default_policy_lets_a_label_anywhere_public():
    policy = DefaultPolicy()
    assert (
        await policy.refusal(EngineRef('e1'), Label('0123456789abcdef0123456789abcdef', 'web'), 'example.com', 443)
        is None
    )
    assert await policy.refusal(None, None, 'files.pythonhosted.org', 443) is None
    assert await policy.refusal(None, None, 'example.com', 443) is not None


async def test_the_default_checker_resolves_on_the_worker_pool_and_refuses_loopback():
    check = default_checker()
    with pytest.raises(DestinationRefused):
        await check('127.0.0.1', 80)
    assert await check('1.1.1.1', 443) == [ipaddress.ip_address('1.1.1.1')]
