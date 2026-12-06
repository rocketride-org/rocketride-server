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
import logging
import socket
import struct
import threading

import pytest

from ai.egress.client import ProxyEndpoints, open_egress_client, set_binding_source
from ai.egress.connect import (
    _CHUNK,
    DefaultPolicy,
    TypeConnectPolicy,
    _forward_body,
    _forward_head,
    connect_handler,
    default_checker,
    host_matches,
)
from ai.egress.core import ProxyCore
from ai.egress.destination import REFUSAL_REASONS, DestinationRefused
from ai.egress.identity import CONNECT_CARRIER, EngineRef, Grant, IdentityError
from ai.egress.label import Label, parse_label

from .types_fixture import bearer, connecting, types_of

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


async def _quiet_read(reader, quiet=0.5):
    """Every byte that arrives until none has for ``quiet`` seconds, or the sender closes: what reached a destination."""
    import asyncio

    data = b''
    while True:
        try:
            chunk = await asyncio.wait_for(reader.read(65536), quiet)
        except asyncio.TimeoutError:
            return data
        if not chunk:
            return data
        data += chunk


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

    async def http_all(reader, writer):
        # a plain-HTTP destination that answers, once the bytes stop coming, with every byte it received
        data = await _quiet_read(reader)
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % len(data) + data)
        await writer.drain()
        writer.close()

    http_all_port = core.add_tcp_listener('http-all', http_all, '127.0.0.1').port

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
            'http_all': http_all_port,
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
    # The class of the refusal, never the address (R493)
    host = target.rsplit(':', 1)[0].strip('[]')
    assert body['message'].startswith('The proxy does not reach this destination: its address is ')
    assert host not in body['message']
    assert body['reason'] in REFUSAL_REASONS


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
        # RFC 9112 5.1: whitespace between a header name and its colon is a 400
        ('CONNECT echo.test:443 HTTP/1.1\r\nHost : echo.test:443\r\n\r\n', 'bad_request'),
        ('CONNECT echo.test:443 HTTP/1.1\r\nHost\t: echo.test:443\r\n\r\n', 'bad_request'),
    ],
)
def test_a_malformed_request_is_a_400(stack, head, code):
    status, body = _refusal(stack['port'], head)
    assert (status, body['error']) == (400, code)


def test_an_unreachable_destination_is_a_502(stack):
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["dead"]}'))
    assert (status, body['error']) == (502, 'upstream_unreachable')


def test_an_unreachable_destination_is_named_in_the_operators_log_never_to_the_node(stack, caplog):
    caplog.set_level(logging.WARNING, logger='ai.egress.connect')
    status, body = _refusal(stack['port'], _connect(f'echo.test:{stack["dead"]}'))
    assert (status, body['error']) == (502, 'upstream_unreachable')
    assert 'echo.test' not in body['message'] and str(stack['dead']) not in body['message']
    logged = [record.getMessage() for record in caplog.records if record.name == 'ai.egress.connect']
    assert any(f'could not reach echo.test:{stack["dead"]}' in line for line in logged)


def test_a_host_with_a_bare_newline_cannot_start_an_operator_log_line(stack, caplog):
    # The request line is split on CRLF only: a bare LF rides in the host, and the refusal logs it
    caplog.set_level(logging.WARNING, logger='ai.egress.connect')
    status, body = _refusal(stack['port'], _connect('nowhere.test\nFORGED-operator-line:443'))
    assert (status, body['error']) == (403, 'destination_refused')
    logged = [record.getMessage() for record in caplog.records if record.name == 'ai.egress.connect']
    assert logged and all('\n' not in line for line in logged)
    assert any('nowhere.test\\nforged-operator-line' in line for line in logged)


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


# ==== Behind the operator's own proxy (R368, review item 2) ==================================

#: A public address the listener's checker answers for far.test: never dialled, the stand-in proxy goes local.
PUBLIC = '93.184.216.34'

CRLF = chr(13) + chr(10)


@pytest.fixture(scope='module')
def behind_proxy(stack):
    """A listener whose server sits behind an operator's proxy: a stand-in that records each head."""
    from ai.egress.upstream_proxy import UpstreamProxy

    core = ProxyCore(workers=1, name='egress-connect-proxy-test')
    core.start()
    heads = []

    async def operator_proxy(reader, writer):
        import asyncio

        head = (await reader.readuntil(b'\r\n\r\n')).decode('latin-1')
        heads.append(head)
        if head.startswith('CONNECT '):
            # every tunnel goes to the local echo server, whatever address it names
            up_reader, up_writer = await asyncio.open_connection('127.0.0.1', stack['echo'])
            writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
            await writer.drain()

            async def pipe(source, sink):
                while data := await source.read(65536):
                    sink.write(data)
                    await sink.drain()
                if sink.can_write_eof():
                    sink.write_eof()

            await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))
            writer.close()
            return
        # a request in absolute form: answered here, once the bytes stop coming, with every byte received
        body = head.encode('latin-1') + await _quiet_read(reader)
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % len(body) + body)
        await writer.drain()
        writer.close()

    proxy_port = core.add_tcp_listener('operator-proxy', operator_proxy, '127.0.0.1').port

    async def checker(host, port):
        if host == 'far.test':
            return [ipaddress.ip_address(PUBLIC)]
        raise DestinationRefused(f'{host} is not a test host')

    def listener(name, http=True, **fields):
        settings = {
            'variable': 'HTTPS_PROXY',
            'scheme': 'http',
            'host': '127.0.0.1',
            'port': proxy_port,
            'authorization': 'Basic dTpzZWNyZXQ=',
        }
        proxy = UpstreamProxy(**{**settings, **fields})
        handler = connect_handler(
            identity=_Identity(), checker=checker, proxy=proxy, http_proxy=proxy if http else None
        )
        return core.add_tcp_listener(name, handler, '127.0.0.1').port

    try:
        yield {
            'port': listener('connect-proxied'),
            'socks': listener(
                'connect-socks', scheme='socks5', problem='the proxy in ALL_PROXY is socks5, which is not supported'
            ),
            'bypass': listener('connect-bypass', no_proxy=('93.184.216.0/24',)),
            'https_only': listener('connect-https-only', http=False),
            'heads': heads,
            'echo': stack['echo'],
        }
    finally:
        core.stop()


def test_behind_the_operators_proxy_a_tunnel_connects_to_the_checked_address_through_it(behind_proxy):
    before = len(behind_proxy['heads'])
    conn, reply, rest = _send(behind_proxy['port'], _connect('far.test:443'))
    with conn:
        assert reply.startswith('HTTP/1.1 200')
        conn.sendall(b'through both')
        got = rest
        while len(got) < len(b'THROUGH BOTH'):
            # EOF before the whole echo ends the loop (a read at EOF returns at once, never
            # timing out): the exact assertion below reports the short echo
            chunk = conn.recv(4096)
            if not chunk:
                break
            got += chunk
        assert got == b'THROUGH BOTH'
    (head,) = behind_proxy['heads'][before:]
    # the address the check let through, never the name; the operator's credentials on CONNECT only
    assert head.startswith(f'CONNECT {PUBLIC}:443 HTTP/1.1\r\n') and 'far.test' not in head
    assert 'Proxy-Authorization: Basic dTpzZWNyZXQ=' in head and LABEL not in head and TOKEN not in head


def test_behind_the_operators_proxy_a_plain_http_request_goes_to_it_in_absolute_form(behind_proxy):
    before = len(behind_proxy['heads'])
    head = (
        'GET http://far.test/path?q=1 HTTP/1.1\r\n'
        'Host: far.test\r\n'
        f'Proxy-Authorization: Bearer {LABEL}\r\n'
        f'x-rr-engine: {TOKEN}\r\n'
        'Accept: */*\r\n\r\n'
    )
    conn = socket.create_connection(('127.0.0.1', behind_proxy['port']), timeout=10)
    with conn:
        conn.sendall(head.encode())
        data = b''
        while chunk := conn.recv(65536):
            data += chunk
    assert data.startswith(b'HTTP/1.1 200')
    (sent,) = behind_proxy['heads'][before:]
    # the checked address in the request line, the site in Host, the operator's credentials; the node's never
    assert sent.startswith(f'GET http://{PUBLIC}/path?q=1 HTTP/1.1\r\n')
    assert 'Host: far.test\r\n' in sent and 'Proxy-Authorization: Basic dTpzZWNyZXQ=' in sent
    for gone in (LABEL, TOKEN, 'x-rr-engine'):
        assert gone not in sent


def test_behind_a_socks_proxy_open_egress_is_refused_never_sent_around_it(behind_proxy):
    before = len(behind_proxy['heads'])
    status, body = _refusal(behind_proxy['socks'], _connect('far.test:443'))
    assert (status, body['error']) == (502, 'upstream_unreachable')
    assert body['message'] == 'the proxy in ALL_PROXY is socks5, which is not supported'
    assert behind_proxy['heads'][before:] == []


def test_no_proxy_sends_a_destination_direct(behind_proxy, monkeypatch):
    import asyncio

    import ai.egress.connect as connect_module

    real_open = asyncio.open_connection
    dialled = []

    async def open_connection(host, port, *args, **kwargs):
        # the listener's direct dial to the checked address, recorded and sent to the local echo server
        if host == PUBLIC:
            dialled.append((host, port))
            return await real_open('127.0.0.1', behind_proxy['echo'], *args, **kwargs)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(connect_module.asyncio, 'open_connection', open_connection)
    before = len(behind_proxy['heads'])
    conn, reply, _ = _send(behind_proxy['bypass'], _connect('far.test:443'))
    conn.close()
    # NO_PROXY names the checked address's block: direct, the operator's proxy never asked
    assert reply.startswith('HTTP/1.1 200') and dialled == [(PUBLIC, 443)]
    assert behind_proxy['heads'][before:] == []


def test_a_plain_http_request_goes_direct_when_only_https_proxy_is_set(behind_proxy, monkeypatch):
    """An http:// URL took HTTP_PROXY (else ALL_PROXY) in the nodes' libraries: HTTPS_PROXY alone sent it direct."""
    import asyncio

    import ai.egress.connect as connect_module

    real_open = asyncio.open_connection
    dialled = []

    async def open_connection(host, port, *args, **kwargs):
        if host == PUBLIC:
            dialled.append((host, port))
            return await real_open('127.0.0.1', behind_proxy['echo'], *args, **kwargs)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(connect_module.asyncio, 'open_connection', open_connection)
    before = len(behind_proxy['heads'])
    head = 'GET http://far.test/x HTTP/1.1' + CRLF + 'Host: far.test' + CRLF
    head += f'Proxy-Authorization: Bearer {LABEL}' + CRLF + f'x-rr-engine: {TOKEN}' + CRLF + CRLF
    conn = socket.create_connection(('127.0.0.1', behind_proxy['https_only']), timeout=10)
    with conn:
        conn.sendall(head.encode())
        conn.recv(65536)
    assert dialled == [(PUBLIC, 80)] and behind_proxy['heads'][before:] == []


@pytest.mark.parametrize(
    'answer, ends',
    [
        (b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n', True),
        (b'HTTP/1.1 403 Forbidden\r\n\r\n', True),
        (b'', True),
        (b'HTTP/1.1 502 Bad Gateway\r\n\r\n', False),
    ],
    ids=['407 ends the attempt', '403 ends the attempt', 'no answer ends the attempt', '502 tries the next address'],
)
def test_a_proxy_refusing_a_tunnel_for_its_own_reasons_ends_the_attempt_before_the_next_address(stack, answer, ends):
    from ai.egress.upstream_proxy import UpstreamProxy

    core = ProxyCore(workers=1, name='egress-connect-refusal-test')
    core.start()
    heads = []

    async def refusing(reader, writer):
        heads.append((await reader.readuntil(b'\r\n\r\n')).decode('latin-1'))
        writer.write(answer)
        await writer.drain()
        writer.close()

    proxy = UpstreamProxy(
        'HTTPS_PROXY', 'http', '127.0.0.1', core.add_tcp_listener('refusing', refusing, '127.0.0.1').port
    )

    async def checker(host, port):
        # a public address (through the proxy) first, then a loopback one (direct): the local echo server
        return [ipaddress.ip_address(PUBLIC), ipaddress.ip_address('127.0.0.1')]

    handler = connect_handler(identity=_Identity(), checker=checker, proxy=proxy)
    port = core.add_tcp_listener('connect-refused', handler, '127.0.0.1').port
    try:
        target = f'mixed.test:{stack["echo"]}'
        if ends:
            status, body = _refusal(port, _connect(target))
            # the proxy's refusal, named; the loopback address never dialled around it
            assert (status, body['error']) == (502, 'upstream_unreachable') and answer[9:12].decode() in body['message']
        else:
            conn, reply, _ = _send(port, _connect(target))
            conn.close()
            assert reply.startswith('HTTP/1.1 200')
        (head,) = heads
        assert head.startswith(f'CONNECT {PUBLIC}:{stack["echo"]} HTTP/1.1\r\n')
    finally:
        core.stop()


def test_by_name_a_name_checked_here_that_goes_direct_is_connected_to_at_its_checked_addresses(stack, monkeypatch):
    """CodeRabbit #3741 round 3, 4812701633: never a second lookup, which could fail or answer otherwise."""
    import ai.egress.connect as connect_module
    from ai.egress.upstream_proxy import UpstreamProxy

    asked = []

    async def checker(host, port):
        asked.append(host)
        raise DestinationRefused(f'{host} was resolved a second time')

    # the by-name check, this machine's DNS standing in: the name resolves here to loopback, which goes direct
    monkeypatch.setattr(
        connect_module, 'check_proxy_name', lambda host, port, **kwargs: (host, [ipaddress.ip_address('127.0.0.1')])
    )
    core = ProxyCore(workers=1, name='egress-connect-by-name-test')
    core.start()
    # a proxy nothing listens for: the name goes direct, never through it
    proxy = UpstreamProxy('HTTPS_PROXY', 'http', '127.0.0.1', stack['dead'], by_name=True)
    handler = connect_handler(identity=_Identity(), checker=checker, proxy=proxy)
    port = core.add_tcp_listener('connect-by-name', handler, '127.0.0.1').port
    try:
        conn, reply, _ = _send(port, _connect(f'named.test:{stack["echo"]}'))
        conn.close()
        assert reply.startswith('HTTP/1.1 200') and asked == []
    finally:
        core.stop()


@pytest.mark.parametrize(
    'head',
    [
        'CONNECT meta\xaddata.goog:443 HTTP/1.1\r\nHost: x\r\n\r\n',
        'GET http://meta\xaddata.goog/ HTTP/1.1\r\nHost: x\r\n\r\n',
    ],
    ids=['connect', 'forward'],
)
def test_a_host_that_is_not_ascii_is_refused_before_any_check(stack, head):
    # the head is read as latin-1: a soft hyphen arrives as itself, and IDNA would drop it after the checks
    conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=10)
    with conn:
        conn.sendall(head.encode('latin-1'))
        data = b''
        while chunk := conn.recv(65536):
            data += chunk
    assert data.startswith(b'HTTP/1.1 400') and b'ASCII host' in data


def test_a_tunnel_never_names_a_host_other_than_the_one_given():
    from ai.egress.upstream_proxy import UpstreamProxy, UpstreamProxyError, connect_request

    proxy = UpstreamProxy('HTTPS_PROXY', 'http', 'p', 1)
    assert connect_request(proxy, 'api.example.com', 443).startswith(b'CONNECT api.example.com:443 HTTP/1.1')
    with pytest.raises(UpstreamProxyError, match='not ASCII'):
        connect_request(proxy, 'meta\xaddata.goog', 443)


# ==== A forwarded plain-HTTP request: exactly its framed body (item 2, Egres's audit) ===================

#: A second request pipelined after the first: a forward proxy would route it by its own line, unchecked
_SMUGGLED = 'GET http://169.254.169.254/latest/meta-data/ HTTP/1.1' + CRLF + 'Host: 169.254.169.254' + CRLF + CRLF


def _forwarded(port, payload):
    """Send a payload, half-close, and return what the destination saw (its answer's body) and the status line."""
    conn = socket.create_connection(('127.0.0.1', port), timeout=10)
    with conn:
        conn.sendall(payload.encode('latin-1'))
        conn.shutdown(socket.SHUT_WR)
        data = b''
        while chunk := conn.recv(65536):
            data += chunk
    head, _, body = data.partition(b'\r\n\r\n')
    return head.split(b'\r\n')[0].decode(), body.decode('latin-1')


@pytest.fixture(params=['direct', 'through the operators proxy'])
def forward_path(request, stack, behind_proxy):
    if request.param == 'direct':
        return stack['port'], f'echo.test:{stack["http_all"]}'
    return behind_proxy['port'], 'far.test'


def _request(method, host, *headers):
    lines = [f'{method} http://{host}/a HTTP/1.1', f'Host: {host}', f'Proxy-Authorization: Bearer {LABEL}']
    return CRLF.join([*lines, f'x-rr-engine: {TOKEN}', *headers]) + CRLF + CRLF


@pytest.mark.parametrize(
    'headers, body, sent',
    [
        ((), '', ''),
        (('Content-Length: 5',), 'hello', 'hello'),
        # what the colon rule must still allow: no space after the colon, and spaces around the value
        (('Content-Length:5',), 'hello', 'hello'),
        (('Content-Length:   5  ',), 'hello', 'hello'),
        (('Transfer-Encoding: chunked',), '5\r\nhello\r\n0\r\nX-T: 1\r\n\r\n', '5\r\nhello\r\n0\r\nX-T: 1\r\n\r\n'),
    ],
    ids=['no body', 'content-length', 'no space after the colon', 'spaces around the value', 'chunked'],
)
def test_a_pipelined_second_request_never_reaches_the_destination(forward_path, headers, body, sent):
    port, host = forward_path
    status, seen = _forwarded(port, _request('POST' if body else 'GET', host, *headers) + body + _SMUGGLED)
    assert status.startswith('HTTP/1.1 200')
    # exactly one request line and its body; the second request, and the metadata address, never
    assert seen.count('HTTP/1.1' + CRLF) == 1 and seen.endswith(CRLF + CRLF + sent)
    assert '169.254.169.254' not in seen and 'meta-data' not in seen


@pytest.mark.parametrize(
    'headers, words',
    [
        (('Content-Length: 5', 'Transfer-Encoding: chunked'), 'both Content-Length and Transfer-Encoding'),
        (('Transfer-Encoding: gzip, chunked',), 'chunked or with a Content-Length'),
        (('Content-Length: 5', 'Content-Length: 6'), 'not one number'),
        # an empty Transfer-Encoding is still the field: beside a Content-Length it is both headers
        (('Content-Length: 5', 'Transfer-Encoding: '), 'both Content-Length and Transfer-Encoding'),
        (('Transfer-Encoding: ',), 'chunked or with a Content-Length'),
    ],
    ids=['cl and te', 'another coding', 'two lengths', 'cl and an empty te', 'an empty te alone'],
)
def test_a_request_whose_body_framing_is_ambiguous_is_refused_before_anything_is_sent(
    forward_path, behind_proxy, headers, words
):
    port, host = forward_path
    before = len(behind_proxy['heads'])
    status, body = _forwarded(port, _request('POST', host, *headers) + 'hello' + _SMUGGLED)
    assert status.startswith('HTTP/1.1 400') and words in body
    assert behind_proxy['heads'][before:] == []


def test_no_fin_follows_a_forwarded_body_so_a_destination_that_drops_a_half_closed_client_still_answers(stack):
    """Egres's audit, gap 1: nginx and Squid by default drop a client that half-closes; the listener sends no FIN."""
    import asyncio

    from ai.egress.core import ProxyCore

    core = ProxyCore(workers=1, name='egress-connect-nofin-test')
    core.start()

    async def strict(reader, writer):
        # answers only while its client has not half-closed: a FIN first and it drops the request, as nginx does
        head = await reader.readuntil(b'\r\n\r\n')
        body = await reader.readexactly(5)
        try:
            await asyncio.wait_for(reader.read(1), 0.5)
            writer.close()  # EOF (or a byte): the client is taken as gone
            return
        except asyncio.TimeoutError:
            pass
        writer.write(
            b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % len(head + body) + head + body
        )
        await writer.drain()
        writer.close()

    strict_port = core.add_tcp_listener('nginx-like', strict, '127.0.0.1').port
    try:
        conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=10)
        with conn:
            conn.sendall((_request('POST', f'echo.test:{strict_port}', 'Content-Length: 5') + 'hello').encode())
            data = b''
            while chunk := conn.recv(65536):
                data += chunk
        assert data.startswith(b'HTTP/1.1 200') and data.endswith(b'hello')
    finally:
        core.stop()


def test_a_destination_silent_after_the_whole_request_is_closed_on_both_sides_but_a_slow_upload_is_not(
    stack, monkeypatch
):
    """A destination that never answers a whole request ends the handler after the bound; an upload is never timed."""
    import time

    from ai.egress import connect
    from ai.egress.core import ProxyCore

    monkeypatch.setattr(connect, 'RESPONSE_IDLE_TIMEOUT', 0.5)
    core = ProxyCore(workers=1, name='egress-connect-idle-test')
    core.start()
    closed = []

    async def silent(reader, writer):
        # reads the whole request, then never answers and never closes: only the listener ends it
        await reader.readuntil(b'\r\n\r\n')
        await reader.readexactly(5)
        if not await reader.read(1):
            closed.append(time.monotonic())
        writer.close()

    async def answers(reader, writer):
        head = await reader.readuntil(b'\r\n\r\n')
        body = await reader.readexactly(5)
        writer.write(
            b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n' % len(head + body) + head + body
        )
        await writer.drain()
        writer.close()

    silent_port = core.add_tcp_listener('silent', silent, '127.0.0.1').port
    answers_port = core.add_tcp_listener('answers', answers, '127.0.0.1').port
    try:
        # the engine sends a whole request and stays connected: the listener closes both sides after the bound
        conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=5)
        with conn:
            conn.sendall((_request('POST', f'echo.test:{silent_port}', 'Content-Length: 5') + 'hello').encode())
            sent = time.monotonic()
            assert conn.recv(65536) == b''
            ended = time.monotonic() - sent
        assert 0.4 <= ended < 4.0
        deadline = time.monotonic() + 5
        while not closed and time.monotonic() < deadline:
            time.sleep(0.05)
        assert closed and closed[0] - sent < 4.0

        # an upload slower than the bound is never cut: the bound starts once the body is sent
        conn = socket.create_connection(('127.0.0.1', stack['port']), timeout=5)
        with conn:
            conn.sendall(_request('POST', f'echo.test:{answers_port}', 'Content-Length: 5').encode())
            time.sleep(1.0)
            conn.sendall(b'hello')
            data = b''
            while chunk := conn.recv(65536):
                data += chunk
        assert data.startswith(b'HTTP/1.1 200') and data.endswith(b'hello')
    finally:
        core.stop()


@pytest.mark.parametrize(
    'payload',
    [
        # a bare LF hides a Transfer-Encoding a lenient downstream would read beside Content-Length
        'POST http://{host}/ HTTP/1.1\r\nHost: a\r\nContent-Length: 60\r\nX: y\nTransfer-Encoding: chunked\r\n\r\n'
        '0\r\n\r\n',
        'POST http://{host}/ HTTP/1.1\r\nHost: a\r\nX: y\rTransfer-Encoding: chunked\r\nContent-Length: 1\r\n\r\nx',
        # obs-fold: a header continued on the next line
        'POST http://{host}/ HTTP/1.1\r\nHost: a\r\nX: y\r\n Transfer-Encoding: chunked\r\nContent-Length: 1\r\n\r\nx',
        # whitespace before a colon (RFC 9112 5.1): framed here by the stripped name, sent on as written
        'POST http://{host}/ HTTP/1.1\r\nHost: a\r\nContent-Length : 5\r\n\r\nhello',
        'POST http://{host}/ HTTP/1.1\r\nHost: a\r\nTransfer-Encoding\t: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n',
    ],
    ids=['bare lf in the head', 'bare cr in the head', 'obs-fold', 'a space before a colon', 'a tab before a colon'],
)
def test_a_head_a_downstream_could_frame_otherwise_is_refused_before_anything_is_sent(
    forward_path, behind_proxy, payload
):
    port, host = forward_path
    before = len(behind_proxy['heads'])
    head, rest = payload.format(host=host).split('\r\n\r\n', 1)
    # the node's credentials, so the refusal is the framing's, never the policy's
    head += f'\r\nProxy-Authorization: Bearer {LABEL}\r\nx-rr-engine: {TOKEN}'
    status, body = _forwarded(port, head + '\r\n\r\n' + rest + _SMUGGLED)
    words = ('bare CR or LF', 'obs-fold', 'whitespace before its colon')
    assert status.startswith('HTTP/1.1 400') and any(word in body for word in words)
    assert behind_proxy['heads'][before:] == []


@pytest.mark.parametrize(
    'chunks',
    [
        '0x5\r\nhello\r\n0\r\n\r\n',
        '+5\r\nhello\r\n0\r\n\r\n',
        '0_5\r\nhello\r\n0\r\n\r\n',
        '5\r\nhello\r\n0\r\nX: a\nY: b\r\n\r\n',
    ],
    ids=['0x prefix', 'plus sign', 'underscore', 'bare lf in a trailer'],
)
def test_a_chunked_body_framed_loosely_never_reaches_the_destination_as_a_request(forward_path, chunks):
    port, host = forward_path
    status, seen = _forwarded(port, _request('POST', host, 'Transfer-Encoding: chunked') + chunks + _SMUGGLED)
    # the destination's side is closed mid-body: no answer, or nothing past the head; never the second request
    assert '169.254.169.254' not in seen and 'meta-data' not in seen
    assert 'hello' not in seen or chunks.startswith('5\r\n')


class _Recorder:
    """A destination's writer that records each write and drain, in order."""

    def __init__(self):
        self.events = []
        self.closed = False

    def write(self, data):
        self.events.append(('write', bytes(data)))

    async def drain(self):
        self.events.append(('drain', b''))

    def close(self):
        self.closed = True


async def _forward_chunked(body):
    """Forward one chunked body from a stream holding it, and return the writer's record."""
    import asyncio

    reader = asyncio.StreamReader()
    reader.feed_data(body)
    reader.feed_eof()
    writer = _Recorder()
    await _forward_body(reader, writer, ('chunked', 0))
    return writer


async def test_a_large_chunk_is_forwarded_in_drained_blocks_never_held_whole():
    size = 3 * _CHUNK + 1
    body = b'%x\r\n' % size + b'a' * size + b'\r\n0\r\n\r\n'
    writer = await _forward_chunked(body)
    writes = [data for kind, data in writer.events if kind == 'write']
    assert not writer.closed and b''.join(writes) == body
    # no write holds more than one block, and each block is drained before the next is read
    assert max(len(data) for data in writes) <= _CHUNK
    for i, (kind, data) in enumerate(writer.events):
        if kind == 'write' and data.startswith(b'a'):
            assert writer.events[i + 1][0] == 'drain'


async def test_a_chunk_that_does_not_end_with_crlf_closes_the_destinations_side():
    writer = await _forward_chunked(b'5\r\nhelloXX0\r\n\r\n')
    assert writer.closed


async def test_a_trailer_with_a_bare_lf_closes_the_destinations_side_with_no_trailer_sent():
    writer = await _forward_chunked(b'5\r\nhello\r\n0\r\nX: a\nY: b\r\n\r\n')
    assert writer.closed
    # the chunks before it went on; the malformed trailer, and the blank line that would end the request, never
    assert b''.join(data for kind, data in writer.events if kind == 'write') == b'5\r\nhello\r\n0\r\n'


@pytest.mark.parametrize(
    'size_line',
    [b'5;a=b', b'5 ;a=b', b'5\t;a', b'5 \t ;a="x y"'],
    ids=['no whitespace', 'a space', 'a tab', 'spaces and a tab'],
)
async def test_whitespace_before_a_chunk_extension_is_accepted_and_the_body_forwarded_as_sent(size_line):
    # RFC 9112 7.1.1: BWS before a chunk extension's ';' is allowed; the size is read apart from it
    body = size_line + b'\r\nhello\r\n0\r\n\r\n'
    writer = await _forward_chunked(body)
    assert not writer.closed
    assert b''.join(data for kind, data in writer.events if kind == 'write') == body


@pytest.mark.parametrize(
    'size_line',
    [b'5 ', b'5\t', b' 5', b'5 x', b'0x5 ;a', b'+5 ;a'],
    ids=[
        'a space and no extension',
        'a tab and no extension',
        'a space first',
        'no semicolon',
        '0x prefix',
        'plus sign',
    ],
)
async def test_whitespace_with_no_extension_after_it_is_still_no_chunk_size(size_line):
    # what the rule must still refuse: whitespace that leads no extension, or a size that is not bare hex
    writer = await _forward_chunked(size_line + b'\r\nhello\r\n0\r\n\r\n')
    assert writer.closed
    assert b'hello' not in b''.join(data for kind, data in writer.events if kind == 'write')


async def test_each_trailer_line_is_drained_before_the_next_is_read():
    writer = await _forward_chunked(b'5\r\nhello\r\n0\r\nX-A: 1\r\nX-B: 2\r\n\r\n')
    assert not writer.closed
    trailers = [b'X-A: 1\r\n', b'X-B: 2\r\n', b'\r\n']
    # every trailer line written, in order, after the last chunk's size line: none dropped
    after = writer.events[writer.events.index(('write', b'0\r\n')) + 1 :]
    assert [data for kind, data in after if kind == 'write'] == trailers
    # and each one drained before the next is read: write, drain, write, drain, write, drain
    assert after[: 2 * len(trailers)] == [event for line in trailers for event in (('write', line), ('drain', b''))]


# ==== A labelled tunnel bound to its connection type's hosts (R295) =================================

#: The control every typed test label names: one the stand-in's engine holds.
CONTROL = '0123456789abcdef0123456789abcdef'

#: The tenant each test account's SharePoint-like connection holds.
_TENANTS = {'sp': 'contoso', 'dotted': 'con.toso', 'empty': ''}

#: The calling engine the stand-in recognises.
E1 = EngineRef('e1')


def _label(account):
    """A label for the test control and one account: the node whose connection it names."""
    return Label(CONTROL, account)


class _TypedIdentity(_Identity):
    """
    A stand-in whose accounts each hold one connection, by the label's account.

    ``sp``, ``dotted`` and ``empty``: a ``sharepoint`` connection with that
    tenant (:data:`_TENANTS`); ``od``: a ``onedrive`` one, whose other types
    answer ``wrong_provider``; ``web``: none of a type that lists hosts
    (``no_account``); ``gone``: no grant at all (None); ``broken``: the
    keyring does not answer (503).
    """

    def __init__(self):
        self.asked = []

    async def grant(self, engine, label, provider):
        self.asked.append((label.account, provider))
        account = label.account
        if account == 'broken':
            raise IdentityError(503, 'keyring_unavailable', 'The keyring could not be read; try again')
        if account == 'gone':
            return None
        if account == 'od' and provider != 'onedrive':
            raise IdentityError(403, 'wrong_provider', f'The credential of node {account!r} is not a {provider} one')
        if (account == 'od' and provider == 'onedrive') or (account in _TENANTS and provider == 'sharepoint'):
            fields = {'tenant': _TENANTS[account]} if account in _TENANTS else {}
            return Grant(
                f'=control/{CONTROL}', account, provider, 'https://graph.microsoft.com', {'apikey': 'k'}, (), fields
            )
        raise IdentityError(403, 'no_account', f'Node {account!r} has no {provider} credential open to this control')


def _typed_types():
    """A plain type, a SharePoint-like one bound to its tenant's two hosts, and a OneDrive-like suffix."""
    return types_of(plain=bearer(), sharepoint=connecting(), onedrive=bearer(connect=['.files.1drv.com']))


@pytest.fixture
def typed():
    identity = _TypedIdentity()
    return identity, TypeConnectPolicy(identity, _typed_types())


async def test_a_label_whose_connection_lists_hosts_reaches_its_own_tenants_two_on_443(typed):
    identity, policy = typed
    for host in ('contoso.sharepoint.com', 'contoso-my.sharepoint.com'):
        assert await policy.refusal(E1, _label('sp'), host, 443) is None
    # the plain type lists no hosts, so it is never asked
    assert ('sp', 'plain') not in identity.asked


@pytest.mark.parametrize(
    'host, port, words',
    [
        ('fabrikam.sharepoint.com', 443, 'fabrikam.sharepoint.com is not a host a sharepoint connection may reach'),
        (
            'fabrikam-my.sharepoint.com',
            443,
            'fabrikam-my.sharepoint.com is not a host a sharepoint connection may reach',
        ),
        ('evil.com', 443, 'evil.com is not a host a sharepoint connection may reach'),
        ('x.contoso.sharepoint.com', 443, 'x.contoso.sharepoint.com is not a host a sharepoint connection may reach'),
        ('sharepoint.com', 443, 'sharepoint.com is not a host a sharepoint connection may reach'),
        ('contoso.sharepoint.com', 80, 'A sharepoint connection opens a tunnel on port 443 only, not 80'),
        ('contoso-my.sharepoint.com', 8443, 'A sharepoint connection opens a tunnel on port 443 only, not 8443'),
    ],
)
async def test_a_label_whose_connection_lists_hosts_is_refused_any_other_host_or_port(typed, host, port, words):
    _, policy = typed
    assert await policy.refusal(E1, _label('sp'), host, port) == words


@pytest.mark.parametrize('account', ['dotted', 'empty'])
@pytest.mark.parametrize(
    'host',
    [
        'con.toso.sharepoint.com',
        'con.toso-my.sharepoint.com',
        'toso.sharepoint.com',
        'sharepoint.com',
        '-my.sharepoint.com',
    ],
)
async def test_a_tenant_field_that_is_not_one_dns_label_matches_nothing(typed, account, host):
    # A dot in the value would reach another name under the suffix, an empty one the suffix itself
    _, policy = typed
    reason = await policy.refusal(E1, _label(account), host, 443)
    assert reason == f'{host} is not a host a sharepoint connection may reach'


async def test_a_suffix_pattern_reaches_the_name_and_every_name_under_it(typed):
    # od's sharepoint lookup says another type's: the next type that lists hosts is asked
    identity, policy = typed
    assert await policy.refusal(E1, _label('od'), 'a.b.files.1drv.com', 443) is None
    assert identity.asked == [('od', 'sharepoint'), ('od', 'onedrive')]
    assert await policy.refusal(E1, _label('od'), 'files.1drv.com.evil.com', 443) == (
        'files.1drv.com.evil.com is not a host a onedrive connection may reach'
    )


@pytest.mark.parametrize('account', ['web', 'gone'])
async def test_a_label_with_no_connection_that_lists_hosts_keeps_the_default_policy(typed, account):
    # Open egress for a labelled control, as before R295 (E8 replaces it per org)
    identity, policy = typed
    assert await policy.refusal(E1, _label(account), 'example.com', 443) is None
    assert await policy.refusal(E1, _label(account), 'example.com', 80) is None
    assert {provider for _, provider in identity.asked} == {'sharepoint', 'onedrive'}


async def test_a_request_with_no_label_reaches_only_the_platform_hosts_and_asks_for_no_grant(typed):
    identity, policy = typed
    assert await policy.refusal(None, None, 'pypi.org', 443) is None
    assert await policy.refusal(None, None, 'contoso.sharepoint.com', 443) == (
        'contoso.sharepoint.com is reachable only through rocketlib (self.server.http), not a bare library call'
    )
    assert identity.asked == []


async def test_a_lookup_that_fails_refuses_the_tunnel_with_its_words(typed):
    # Fail closed: a connection that could not be read never falls back to open egress
    _, policy = typed
    assert await policy.refusal(E1, _label('broken'), 'example.com', 443) == 'The keyring could not be read; try again'


async def test_a_label_with_no_engine_is_refused(typed):
    _, policy = typed
    assert await policy.refusal(None, _label('sp'), 'contoso.sharepoint.com', 443) is not None


async def test_the_types_are_read_at_each_request_so_a_table_that_fills_later_is_served():
    # The engine's table fills as the engine answers: the policy keeps the object, never a copy
    identity = _TypedIdentity()
    table = []
    policy = TypeConnectPolicy(identity, table)
    assert await policy.refusal(E1, _label('sp'), 'evil.com', 443) is None
    table.extend(_typed_types())
    assert await policy.refusal(E1, _label('sp'), 'evil.com', 443) is not None


@pytest.fixture(scope='module')
def typed_listener():
    """A CONNECT listener under TypeConnectPolicy, whose destination check records and refuses every host."""
    core = ProxyCore(workers=1, name='egress-connect-typed-test')
    core.start()
    asked = []

    async def checker(host, port):
        # past the policy: recorded, then refused here, so no test dials out
        asked.append((host, port))
        raise DestinationRefused(f'{host} is not a test host')

    identity = _TypedIdentity()
    handler = connect_handler(identity=identity, policy=TypeConnectPolicy(identity, _typed_types()), checker=checker)
    try:
        yield {'port': core.add_tcp_listener('connect-typed', handler, '127.0.0.1').port, 'asked': asked}
    finally:
        core.stop()


@pytest.mark.parametrize(
    'account, target, error',
    [
        ('sp', 'contoso.sharepoint.com:443', 'destination_refused'),
        ('sp', 'contoso-my.sharepoint.com:443', 'destination_refused'),
        ('sp', 'fabrikam.sharepoint.com:443', 'egress_refused'),
        ('sp', 'contoso.sharepoint.com:80', 'egress_refused'),
        ('sp', 'evil.com:443', 'egress_refused'),
        ('dotted', 'con.toso.sharepoint.com:443', 'egress_refused'),
        ('empty', 'sharepoint.com:443', 'egress_refused'),
        ('web', 'example.com:443', 'destination_refused'),
        ('broken', 'contoso.sharepoint.com:443', 'egress_refused'),
        (None, 'example.com:443', 'egress_refused'),
        (None, 'pypi.org:443', 'destination_refused'),
    ],
)
def test_through_the_listener_a_labelled_tunnel_reaches_only_its_connections_hosts(
    typed_listener, account, target, error
):
    # destination_refused: the policy let it through to the destination check; egress_refused: the policy refused
    label = None if account is None else str(_label(account))
    token = None if account is None else TOKEN
    before = len(typed_listener['asked'])
    status, body = _refusal(typed_listener['port'], _connect(target, label=label, token=token))
    assert (status, body['error']) == (403, error)
    assert len(typed_listener['asked']) == before + (error == 'destination_refused')


def test_through_the_listener_a_plain_http_request_for_a_connections_host_is_refused(typed_listener):
    # http:// goes on port 80: a type's hosts are reached on 443 only
    head = (
        'GET http://contoso.sharepoint.com/ HTTP/1.1\r\nHost: contoso.sharepoint.com\r\n'
        f'Proxy-Authorization: Bearer {_label("sp")}\r\nx-rr-engine: {TOKEN}\r\n\r\n'
    )
    status, body = _refusal(typed_listener['port'], head)
    assert (status, body['error'], body['message']) == (
        403,
        'egress_refused',
        'A sharepoint connection opens a tunnel on port 443 only, not 80',
    )
