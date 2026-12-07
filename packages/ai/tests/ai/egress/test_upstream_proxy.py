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
The operator's outbound proxy (R368): HTTPS_PROXY and NO_PROXY, honoured by both relays.

A stand-in CONNECT proxy on this machine records each tunnel asked of it and
forwards it to a local server, whatever address it was asked for: so a test
sees exactly what the relay asks the proxy, and that TLS to the provider runs
inside the tunnel, naming the provider's host. The provider's name resolves
(through a stand-in resolver) to a public address, since a private one goes
direct (Rod's decision c, upstream_proxy.PRIVATE_GOES_DIRECT).
"""

import asyncio
import datetime
import ipaddress
import logging
import socket
import ssl
import tempfile
import threading
from pathlib import Path

import anyio
import grpc
import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ai.connections import upstream as upstream_module
from ai.connections.upstream import create_upstream_client
from ai.egress import destination, upstream_proxy
from ai.egress.destination import DestinationRefused
from ai.egress.http_relay import unreachable_cause
from ai.egress.trust import OperatorRoots, http_context
from ai.egress.upstream_proxy import (
    PRIVATE_GOES_DIRECT,
    ProxyTunnelError,
    ProxyTunnelTimeout,
    TunnelRefused,
    UpstreamProxy,
    UpstreamProxyError,
    bypasses,
    connect_request,
    proxy_settings,
    through_proxy,
    tunnel_answer,
    tunnel_httpcore,
    tunnels_by_name,
)

#: A global address the provider's name resolves to (never connected to: the stand-in proxy goes to the local server).
PUBLIC = '93.184.216.34'


def _proxy(**fields) -> UpstreamProxy:
    base = dict(variable='HTTPS_PROXY', scheme='http', host='127.0.0.1', port=3128)
    base.update(fields)
    return UpstreamProxy(**base)


# ==== Reading the environment ===========================================================


def test_https_proxy_is_read_lower_case_first_then_all_proxy():
    assert proxy_settings({}) is None
    assert proxy_settings({'HTTPS_PROXY': 'http://upper:1', 'https_proxy': 'http://lower:2'}).host == 'lower'
    assert proxy_settings({'ALL_PROXY': 'http://all:3'}).host == 'all'
    assert proxy_settings({'HTTPS_PROXY': 'http://first:1', 'ALL_PROXY': 'http://all:3'}).host == 'first'
    # HTTP_PROXY is not read: nothing reaches a provider in cleartext through a proxy
    assert proxy_settings({'HTTP_PROXY': 'http://plain:8080'}) is None


def test_a_proxy_url_is_read_as_requests_reads_one():
    proxy = proxy_settings({'HTTPS_PROXY': 'proxy.corp'})
    assert (proxy.scheme, proxy.host, proxy.port, proxy.authorization) == ('http', 'proxy.corp', 80, None)
    assert proxy_settings({'HTTPS_PROXY': 'https://proxy.corp'}).port == 443
    secret = proxy_settings({'HTTPS_PROXY': 'http://me%40corp:p%3Ass@proxy.corp:3128'})
    assert secret.authorization == 'Basic bWVAY29ycDpwOnNz'  # me@corp:p:ss
    # its display, its repr: never the user part
    assert secret.display == 'http://proxy.corp:3128' and 'p:ss' not in repr(secret) and 'me' not in secret.display
    assert proxy_settings({'HTTPS_PROXY': 'http://[fd00::1]:3128'}).display == 'http://[fd00::1]:3128'


def test_http_proxy_is_read_only_for_plain_http_else_all_proxy():
    environ = {'HTTP_PROXY': 'http://plain:1', 'HTTPS_PROXY': 'http://tls:2', 'ALL_PROXY': 'http://all:3'}
    assert proxy_settings(environ).host == 'tls'
    assert proxy_settings(environ, for_scheme='http').host == 'plain'
    assert proxy_settings({'HTTPS_PROXY': 'http://tls:2'}, for_scheme='http') is None
    assert proxy_settings({'ALL_PROXY': 'http://all:3'}, for_scheme='http').host == 'all'


def test_no_proxy_and_the_by_name_opt_in_are_read():
    proxy = proxy_settings({'HTTPS_PROXY': 'http://p:1', 'no_proxy': ' .Corp.Example , 10.0.0.0/8,', 'NO_PROXY': 'x'})
    assert proxy.no_proxy == ('.corp.example', '10.0.0.0/8') and proxy.by_name is False
    assert proxy_settings({'HTTPS_PROXY': 'http://p:1', 'RR_EGRESS_PROXY_RESOLVES': 'true'}).by_name is True


@pytest.mark.parametrize(
    'value, problem',
    [
        ('socks5://p:1080', 'the proxy in HTTPS_PROXY is socks5, which is not supported'),
        ('http://:3128', 'the proxy in HTTPS_PROXY names no host'),
        # a port the URL names that is out of range is refused, never read as the default 80
        ('http://proxy.example:99999', 'the proxy in HTTPS_PROXY names a port that is not 1 to 65535'),
        ('http://proxy.example:0', 'the proxy in HTTPS_PROXY names a port that is not 1 to 65535'),
        ('http://proxy.example:abc', 'the proxy in HTTPS_PROXY names a port that is not 1 to 65535'),
    ],
)
def test_a_proxy_the_relays_cannot_use_is_an_error_line_and_its_destinations_are_refused(caplog, value, problem):
    with caplog.at_level(logging.ERROR, logger='ai.egress.upstream_proxy'):
        proxy = proxy_settings({'HTTPS_PROXY': value})
    assert proxy.problem == problem and problem in caplog.text
    # never sent around the proxy the operator asked for
    with pytest.raises(UpstreamProxyError, match=problem):
        through_proxy(proxy, 'api.example.com', 443, ipaddress.ip_address(PUBLIC))
    # ... though NO_PROXY's and private destinations still go direct
    assert through_proxy(proxy, 'api.example.com', 443, ipaddress.ip_address('10.1.2.3')) is False


def test_a_proxy_url_that_does_not_parse_is_refused_in_words_never_a_crash_and_never_its_value(caplog):
    """CodeRabbit #3741 round 2 (4808979214): an unclosed IPv6 bracket made urlsplit raise out of proxy_settings."""
    environ = {'HTTPS_PROXY': 'http://me:secret@[fd00::1:3128', 'NO_PROXY': 'direct.example'}
    with caplog.at_level(logging.ERROR, logger='ai.egress.upstream_proxy'):
        proxy = proxy_settings(environ)
    assert proxy.problem == 'the proxy in HTTPS_PROXY is not a URL that parses'
    # the value holds the proxy's credentials: never logged, kept or shown
    assert 'secret' not in caplog.text and 'secret' not in repr(proxy) and proxy.authorization is None
    # what it would carry is refused, never sent around it; NO_PROXY's destinations still go direct
    with pytest.raises(UpstreamProxyError, match='not a URL that parses'):
        through_proxy(proxy, 'api.example.com', 443, ipaddress.ip_address(PUBLIC))
    assert through_proxy(proxy, 'direct.example', 443, ipaddress.ip_address(PUBLIC)) is False
    # a bracket that closes parses as before
    assert proxy_settings({'HTTPS_PROXY': 'http://me:secret@[fd00::1]:3128'}).problem is None


# ==== NO_PROXY, as requests reads it ====================================================


@pytest.mark.parametrize(
    'entry, host, port, address, direct',
    [
        ('*', 'anything.example', 443, PUBLIC, True),
        ('example.com', 'example.com', 443, PUBLIC, True),
        ('example.com', 'api.example.com', 443, PUBLIC, True),
        ('.example.com', 'api.example.com', 443, PUBLIC, True),
        ('example.com', 'notexample.com', 443, PUBLIC, False),
        ('example.com:8443', 'example.com', 8443, PUBLIC, True),
        ('example.com:8443', 'example.com', 443, PUBLIC, False),
        ('93.184.216.0/24', 'api.example.com', 443, PUBLIC, True),
        ('198.51.100.0/24', 'api.example.com', 443, PUBLIC, False),
        ('2001:db8::/32', 'v6.example.com', 443, '2001:db8::5', True),
        (PUBLIC, 'api.example.com', 443, PUBLIC, True),
        ('[2001:db8::5]:443', 'v6.example.com', 443, '2001:db8::5', True),
        ('API.EXAMPLE.COM', 'api.example.com', 443, PUBLIC, True),
        # review item 8: a malformed port matches nothing, as requests' match would not
        ('example.com:0443', 'example.com', 443, PUBLIC, False),
        ('example.com:', 'example.com', 443, PUBLIC, False),
        ('example.com:70000', 'example.com', 443, PUBLIC, False),
        ('[2001:db8::5]x', 'v6.example.com', 443, '2001:db8::5', False),
        # a bare IPv6 address is never split: 2001:db8::1:443 is that address, not 2001:db8::1 on 443
        ('2001:db8::1:443', 'v6.example.com', 443, '2001:db8::1', False),
        ('2001:db8::1:443', 'v6.example.com', 8443, '2001:db8::1:443', True),
        # an IPv4-mapped address is matched as the IPv4 address it carries
        ('10.0.0.0/8', 'mapped.example.com', 443, '::ffff:10.0.0.5', True),
        ('10.0.0.5', 'mapped.example.com', 443, '::ffff:10.0.0.5', True),
        ('::ffff:10.0.0.5', 'mapped.example.com', 443, '10.0.0.5', True),
    ],
)
def test_no_proxy_matches_by_name_suffix_port_address_and_block(entry, host, port, address, direct):
    assert bypasses(_proxy(no_proxy=(entry.lower(),)), host, port, ipaddress.ip_address(address)) is direct


def test_a_malformed_no_proxy_entry_is_named_at_the_start(caplog):
    with caplog.at_level(logging.ERROR, logger='ai.egress.upstream_proxy'):
        proxy = proxy_settings(
            {'HTTPS_PROXY': 'http://p:1', 'NO_PROXY': 'ok.example, bad.example:0443, x:, 10.0.0.0/99'}
        )
    assert proxy.no_proxy == ('ok.example', 'bad.example:0443', 'x:', '10.0.0.0/99')
    (record,) = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert record.getMessage() == (
        'NO_PROXY entries bad.example:0443, x:, 10.0.0.0/99 are malformed: they send nothing direct'
    )


def test_a_private_or_loopback_destination_always_goes_direct():
    # Rod's decision (c): a key for a LAN host does not leave the network
    assert PRIVATE_GOES_DIRECT is True
    for address in ('10.0.0.5', '192.168.1.9', '127.0.0.1', '::1', 'fd00::7'):
        assert through_proxy(_proxy(), 'lan.example', 443, ipaddress.ip_address(address)) is False
    assert through_proxy(_proxy(), 'api.example.com', 443, ipaddress.ip_address(PUBLIC)) is True
    assert through_proxy(None, 'api.example.com', 443, ipaddress.ip_address(PUBLIC)) is False


def test_by_name_a_name_resolving_here_to_a_private_address_is_resolved_and_goes_direct():
    # Rod's decision (c) holds under PROXY_RESOLVES: a name this server resolves to a private
    # address is never tunnelled by name (the proxy would carry the LAN host's key); its
    # addresses then meet through_proxy, which sends a private one direct
    proxy = _proxy(by_name=True)
    for address in ('10.0.0.5', '127.0.0.1', 'fd00::7'):
        assert tunnels_by_name(proxy, 'lan.example', 443, [ipaddress.ip_address(address)]) is False
        assert (
            tunnels_by_name(proxy, 'lan.example', 443, [ipaddress.ip_address(PUBLIC), ipaddress.ip_address(address)])
            is False
        )
    # a public name, or one only the proxy resolves, still goes by name
    assert tunnels_by_name(proxy, 'api.example.com', 443, [ipaddress.ip_address(PUBLIC)]) is True
    assert tunnels_by_name(proxy, 'api.example.com', 443, None) is True


# ==== CONNECT ===========================================================================


def test_connect_names_the_checked_address_and_carries_the_proxys_credentials_only_there():
    proxy = _proxy(authorization='Basic dTpw')
    assert connect_request(proxy, PUBLIC, 443) == (
        f'CONNECT {PUBLIC}:443 HTTP/1.1\r\nHost: {PUBLIC}:443\r\nProxy-Authorization: Basic dTpw\r\n\r\n'.encode()
    )
    assert connect_request(_proxy(), '2001:db8::5', 443).startswith(b'CONNECT [2001:db8::5]:443 HTTP/1.1\r\n')
    # by name (Rod's decision b), the ASCII form the name was checked in (destination.host_name), as given;
    # a raw IDN is refused here, never encoded after the checks into a name they did not see
    assert connect_request(_proxy(), 'xn--bcher-kva.example', 443).startswith(b'CONNECT xn--bcher-kva.example:443 ')
    with pytest.raises(UpstreamProxyError, match='not ASCII'):
        connect_request(_proxy(), 'bücher.example', 443)


@pytest.mark.parametrize(
    'answer, refusal',
    [
        (b'HTTP/1.1 200 Connection established\r\n\r\n', None),
        (b'HTTP/1.0 200 OK\r\nVia: x\r\n\r\n', None),
        (
            b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n',
            'refused the tunnel: 407 Proxy Authentication Required',
        ),
        (b'HTTP/1.1 403 Forbidden\r\n\r\n', 'refused the tunnel: 403 Forbidden'),
        (b'SSH-2.0-OpenSSH\r\n\r\n', 'answered the tunnel with no HTTP status'),
        # CodeRabbit #3741 round 2 (4808979219): RFC 9112's status line, exactly: HTTP/DIGIT.DIGIT and
        # three ASCII digits. "20" passed as a 2xx; a superscript digit passed isdigit and broke int()
        (b'HTTP/1.1 200\r\n\r\n', None),
        (b'HTTP/1.1 20 OK\r\n\r\n', 'answered the tunnel with no HTTP status'),
        (b'HTTP/1.1 2000 OK\r\n\r\n', 'answered the tunnel with no HTTP status'),
        (b'HTTP/1.1 \xb200 OK\r\n\r\n', 'answered the tunnel with no HTTP status'),
        (b'HTTP/x 200 OK\r\n\r\n', 'answered the tunnel with no HTTP status'),
        (b'HTTP/1.1  200 OK\r\n\r\n', 'answered the tunnel with no HTTP status'),
    ],
)
def test_the_proxys_answer_opens_the_tunnel_or_is_named(answer, refusal):
    if refusal is None:
        tunnel_answer(_proxy(), answer)
        return
    with pytest.raises(UpstreamProxyError, match=refusal) as refused:
        tunnel_answer(_proxy(), answer)
    assert str(refused.value).startswith('the proxy at http://127.0.0.1:3128 ')


@pytest.mark.parametrize(
    'answer, words',
    [
        (b'HTTP/1.1 403 Blocked for user alice token=s3cret\r\n\r\n', 'refused the tunnel: 403 Forbidden'),
        (
            b'HTTP/1.1 407 see https://proxy.corp/login?key=s3cret\r\n\r\n',
            'refused the tunnel: 407 Proxy Authentication Required',
        ),
        (b'HTTP/1.1 599 internal s3cret\r\n\r\n', 'refused the tunnel: 599'),
    ],
    ids=['403', '407', 'unknown status'],
)
def test_a_refusal_is_named_in_its_standard_words_never_the_proxys(answer, words):
    """
    CodeRabbit #3741 round 3 (4812701652): the proxy's own reason phrase was repeated to the engine.

    The proxy chooses those words (a credential or a private diagnostic may be
    among them); the status is kept, for the next-address decision, and named
    in its standard words, or by its number alone when it has none.
    """
    with pytest.raises(TunnelRefused) as refused:
        tunnel_answer(_proxy(), answer)
    assert str(refused.value) == f'the proxy at http://127.0.0.1:3128 {words}'
    assert 's3cret' not in str(refused.value) and refused.value.status == int(answer[9:12])


@pytest.mark.parametrize('status', [502, 503, 504, 407])
def test_a_valid_refusal_keeps_its_status_for_the_next_address_decision(status):
    # the strict status line still reads a refusal's status, which the gRPC relay's retry decides on
    with pytest.raises(TunnelRefused) as refused:
        tunnel_answer(_proxy(), f'HTTP/1.1 {status} Whatever\r\n\r\n'.encode('ascii'))
    assert refused.value.status == status


# ==== Through a stand-in proxy ==========================================================


def _pki(folder: Path, name: str):
    """A CA, and a certificate for ``name`` it signed: (CA path, leaf PEM-with-key path)."""
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'proxy test CA')])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_path, leaf_path = folder / 'ca.pem', folder / 'leaf.pem'
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    leaf_path.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return ca_path, leaf_path


class _Background:
    """
    An asyncio loop of its own on a thread, for servers the tests' clients reach.

    Its servers are started through :meth:`start_server`, so :meth:`stop` can
    end them on the running loop: the listeners closed, every handler still
    running cancelled and awaited, its connection closed, and only then the
    loop stopped, joined and closed (CodeRabbit #3741 round 2, 4808983914).
    """

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.servers = []
        # (task, writer) for each connection a handler is serving
        self.handlers = set()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(10)

    def start_server(self, handle, *args, **kwargs):
        """``asyncio.start_server`` on this loop, its listener and handlers kept for :meth:`stop`."""

        async def tracked(reader, writer):
            entry = (asyncio.current_task(), writer)
            self.handlers.add(entry)
            try:
                await handle(reader, writer)
            finally:
                self.handlers.discard(entry)

        server = self.run(asyncio.start_server(tracked, *args, **kwargs))
        self.servers.append(server)
        return server

    async def _shutdown(self):
        for server in self.servers:
            server.close()
        running = list(self.handlers)
        for task, _ in running:
            task.cancel()
        await asyncio.gather(*(task for task, _ in running), return_exceptions=True)
        for _, writer in running:
            writer.close()
        # one turn of the loop, so the closes just started finish on it
        await asyncio.sleep(0)
        for server in self.servers:
            await asyncio.wait_for(server.wait_closed(), 5)

    def stop(self):
        try:
            if self.thread.is_alive():
                self.run(self._shutdown())
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(5)
            if not self.thread.is_alive():
                self.loop.close()


class _ConnectProxy:
    """A CONNECT proxy that records each request's head and forwards the tunnel to ``forward``, whatever it was asked."""

    def __init__(
        self,
        background,
        forward_port,
        answer=b'HTTP/1.1 200 Connection established\r\n\r\n',
        hang_first=0,
        refuse_first=(),
    ):
        self.background = background
        self.forward_port = forward_port
        self.answer = answer
        # the first this many tunnels are taken and never answered, as a stuck proxy does
        self.hang_first = hang_first
        # the first tunnels are answered with these, in order (a refusal), then with ``answer``
        self.refuse_first = list(refuse_first)
        self.heads = []
        self.server = background.start_server(self._handle, '127.0.0.1', 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        head = await reader.readuntil(b'\r\n\r\n')
        self.heads.append(head.decode('latin-1'))
        if self.hang_first:
            self.hang_first -= 1
            # no answer: held until the client gives up and closes
            await reader.read()
            writer.close()
            return
        answer = self.refuse_first.pop(0) if self.refuse_first else self.answer
        writer.write(answer)
        await writer.drain()
        if not answer.split(b' ', 2)[1].startswith(b'2'):
            writer.close()
            return
        up_reader, up_writer = await asyncio.open_connection('127.0.0.1', self.forward_port)

        async def pump(source, sink):
            try:
                while data := await source.read(65536):
                    sink.write(data)
                    await sink.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                sink.close()

        await asyncio.gather(pump(reader, up_writer), pump(up_reader, writer))


class _TlsHttpServer:
    """An HTTPS server for ``name``: answers 200 "ok" and records each request's head."""

    def __init__(self, background, leaf):
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(leaf)
        context.set_alpn_protocols(['http/1.1'])
        self.heads = []
        self.server = background.start_server(self._handle, '127.0.0.1', 0, ssl=context)
        self.port = self.server.sockets[0].getsockname()[1]

    async def _handle(self, reader, writer):
        try:
            head = await reader.readuntil(b'\r\n\r\n')
        except (asyncio.IncompleteReadError, ConnectionError):
            writer.close()
            return
        self.heads.append(head.decode('latin-1'))
        writer.write(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok')
        await writer.drain()
        writer.close()


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A provider at store.example.com (resolving to a public address), its CA, and a loop for servers."""
    ca, leaf = _pki(tmp_path, 'store.example.com')
    background = _Background()
    resolved = []

    def resolve(host, port, **_kwargs):
        resolved.append(host)
        return [ipaddress.ip_address(PUBLIC)]

    # The by-name check, with this machine's DNS standing in: a name in `answers` resolves here, any other does not
    checked, answers = [], {}

    def by_name(host, port, **kwargs):
        checked.append(host)

        def getaddrinfo(name, port, **_kwargs):
            if name not in answers:
                raise socket.gaierror(socket.EAI_NONAME, 'Name or service not known')
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (answers[name], port))]

        return destination.check_proxy_name(host, port, **{**kwargs, 'resolver': getaddrinfo})

    monkeypatch.setattr(upstream_module, 'resolve_destination', resolve)
    monkeypatch.setattr(upstream_module, 'check_proxy_name', by_name)
    try:
        yield {
            'ca': ca,
            'leaf': leaf,
            'background': background,
            'resolved': resolved,
            'checked': checked,
            'answers': answers,
        }
    finally:
        background.stop()


def _get(world, proxy, port):
    """One GET to the provider through the HTTP relay's upstream client and the proxy."""
    context = http_context(OperatorRoots((str(world['ca']),)))

    async def go():
        async with create_upstream_client(public_only=True, verify=context, proxy=proxy, http2=False) as client:
            return await client.get(f'https://store.example.com:{port}/x')

    return asyncio.run(go())


def test_the_http_relay_tunnels_to_the_checked_address_and_verifies_the_providers_name(world):
    provider = _TlsHttpServer(world['background'], world['leaf'])
    stand_in = _ConnectProxy(world['background'], provider.port)
    proxy = _proxy(port=stand_in.port, authorization='Basic dTpzZWNyZXQ=')
    response = _get(world, proxy, provider.port)
    assert response.status_code == 200 and response.text == 'ok'
    (head,) = stand_in.heads
    # the checked address, never the name: a name the proxy's DNS would point elsewhere is never reached
    assert head.startswith(f'CONNECT {PUBLIC}:{provider.port} HTTP/1.1\r\n') and 'store.example.com' not in head
    assert 'Proxy-Authorization: Basic dTpzZWNyZXQ=' in head
    # the credentials ride on the CONNECT only, never on the request inside the tunnel
    (request,) = provider.heads
    assert 'proxy-authorization' not in request.lower() and 'Host: store.example.com' in request


def test_a_proxy_that_refuses_the_tunnel_is_named_and_nothing_goes_around_it(world):
    provider = _TlsHttpServer(world['background'], world['leaf'])
    stand_in = _ConnectProxy(
        world['background'], provider.port, answer=b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n'
    )
    proxy = _proxy(port=stand_in.port, authorization='Basic dTpzZWNyZXQ=')
    with pytest.raises(httpx.ConnectError) as refused:
        _get(world, proxy, provider.port)
    cause = unreachable_cause(refused.value)
    assert (
        cause == f'the proxy at http://127.0.0.1:{stand_in.port} refused the tunnel: 407 Proxy Authentication Required'
    )
    assert provider.heads == [] and 'secret' not in cause and 'dTpzZWNyZXQ' not in cause


def test_a_proxy_that_does_not_answer_is_named(world):
    # A port held bound and not listening for the test's length (CodeRabbit #3741 round 2,
    # 4808983923): nothing answers there, where port 1 may be some local service's
    with socket.socket() as held:
        held.bind(('127.0.0.1', 0))
        port = held.getsockname()[1]
        with pytest.raises(httpx.ConnectError) as refused:
            _get(world, _proxy(port=port), 443)
    assert unreachable_cause(refused.value) == f'the proxy at http://127.0.0.1:{port} did not answer'


def test_a_proxy_silent_past_the_connect_timeout_is_a_timeout_naming_it(world):
    """
    CodeRabbit #3741 round 2 (4808983847): a proxy that took the CONNECT and said nothing was a connect error (502).

    A timeout, as a direct connection's is (httpx's ConnectTimeout: the relay's
    504 upstream_timeout), its words still naming the proxy.
    """
    stand_in = _ConnectProxy(world['background'], 9, hang_first=1)
    context = http_context(OperatorRoots((str(world['ca']),)))

    async def go():
        proxy = _proxy(port=stand_in.port)
        async with create_upstream_client(public_only=True, verify=context, proxy=proxy, http2=False) as client:
            return await client.get('https://store.example.com:443/x', timeout=0.5)

    with pytest.raises(httpx.ConnectTimeout) as silent:
        asyncio.run(go())
    assert str(silent.value) == f'the proxy at http://127.0.0.1:{stand_in.port} did not answer the tunnel'
    assert len(stand_in.heads) == 1


@pytest.mark.parametrize(
    'failure, kind',
    [(httpcore.ReadTimeout, ProxyTunnelTimeout), (httpcore.ReadError, ProxyTunnelError)],
    ids=['silent until the timeout', 'closed'],
)
def test_a_tunnels_timeout_is_a_timeout_and_its_other_failures_are_not(failure, kind):
    """A proxy silent until the budget ends is a connect timeout; one that closed or broke stays a connect error."""
    stream = _ProxyStream(failure=failure)
    with pytest.raises(kind, match='^the proxy at http://127.0.0.1:3128 did not answer the tunnel$') as caught:
        asyncio.run(tunnel_httpcore(_proxy(), _Backend(stream), PUBLIC, 443, 5.0, OperatorRoots()))
    assert isinstance(caught.value, httpcore.ConnectTimeout) is (kind is ProxyTunnelTimeout)
    assert stream.closed


class _ProxyStream(httpcore.AsyncNetworkStream):
    """A stand-in proxy connection: answers CONNECT with ``answer``, or fails its read with ``failure``, or is silent."""

    def __init__(self, answer=None, failure=None):
        self.answer = answer
        self.failure = failure
        self.closed = False
        self.reading = None

    async def write(self, buffer, timeout=None):
        pass

    async def read(self, max_bytes, timeout=None):
        if self.answer is not None:
            answer, self.answer = self.answer, b''
            return answer
        if self.failure is not None:
            raise self.failure('stand-in')
        # silent: held until cancelled
        self.reading.set()
        await asyncio.sleep(3600)

    async def aclose(self):
        self.closed = True


class _Backend(httpcore.AsyncNetworkBackend):
    """Hands out one stand-in proxy connection."""

    def __init__(self, stream):
        self.stream = stream

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        return self.stream


def test_an_http_tunnel_cancelled_while_the_proxy_is_silent_closes_its_stream():
    """CodeRabbit #3741 round 2 (4808979252): a cancellation passed both handlers; the pool never had the stream to close."""
    silent = _ProxyStream()

    async def cancelled():
        silent.reading = asyncio.Event()
        task = asyncio.ensure_future(tunnel_httpcore(_proxy(), _Backend(silent), PUBLIC, 443, 30.0, OperatorRoots()))
        await asyncio.wait_for(silent.reading.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancelled())
    assert silent.closed
    # a tunnel that opens is the caller's, open
    opened = _ProxyStream(answer=b'HTTP/1.1 200 Connection established\r\n\r\n')
    stream = asyncio.run(tunnel_httpcore(_proxy(), _Backend(opened), PUBLIC, 443, 5.0, OperatorRoots()))
    assert stream is opened and not opened.closed


class _AwaitingCloseStream(_ProxyStream):
    """A silent proxy connection whose close awaits before it is done, as AnyIO's aborts its transport after a checkpoint."""

    async def aclose(self):
        await asyncio.sleep(0.01)
        self.closed = True


def test_an_http_tunnel_cancelled_by_an_anyio_scope_still_closes_its_stream():
    """
    CodeRabbit #3741 round 3 (4812701656): inside a cancelled AnyIO scope the close's own await was cancelled too.

    The scope cancels every await within it, so the stream's close stopped at
    its first checkpoint, before the transport was aborted, and the socket to
    the proxy stayed open. The close is shielded now and runs to its end; the
    cancellation still goes on (the scope ends the call).
    """
    silent = _AwaitingCloseStream()

    async def cancelled():
        silent.reading = asyncio.Event()
        with anyio.move_on_after(0.2) as scope:
            await tunnel_httpcore(_proxy(), _Backend(silent), PUBLIC, 443, 30.0, OperatorRoots())
        assert scope.cancelled_caught and silent.reading.is_set()

    anyio.run(cancelled)
    assert silent.closed


def test_a_socks_proxy_refuses_the_request_never_sends_it_direct(world):
    socks = _proxy(scheme='socks5', port=1080, problem='the proxy in HTTPS_PROXY is socks5, which is not supported')
    with pytest.raises(httpx.ConnectError) as refused:
        _get(world, socks, 443)
    assert unreachable_cause(refused.value) == 'the proxy in HTTPS_PROXY is socks5, which is not supported'


def test_by_name_the_tunnel_names_the_host_and_nothing_is_resolved_here(world):
    # Rod's decision (b): only the proxy resolves public names on this network
    provider = _TlsHttpServer(world['background'], world['leaf'])
    stand_in = _ConnectProxy(world['background'], provider.port)
    response = _get(world, _proxy(port=stand_in.port, by_name=True), provider.port)
    assert response.status_code == 200
    assert stand_in.heads[0].startswith(f'CONNECT store.example.com:{provider.port} HTTP/1.1\r\n')
    # The name was looked at here, found only by the proxy, and tunnelled by name; never resolved to connect
    assert world['checked'] == ['store.example.com'] and world['resolved'] == []


def _get_host(world, proxy, host, port):
    """One GET to ``host`` through the HTTP relay's upstream client and the proxy."""

    async def go():
        async with create_upstream_client(
            public_only=True, verify=http_context(OperatorRoots()), proxy=proxy, http2=False
        ) as client:
            return await client.get(f'https://{host}:{port}/x')

    return asyncio.run(go())


@pytest.mark.parametrize(
    'host, answer, words',
    [
        ('metadata.google.internal', None, 'a cloud metadata service'),
        ('db.internal', None, 'a name that is never public'),
        ('innocent.example.com', '169.254.169.254', '169.254.169.254'),
    ],
    ids=['metadata name', 'never public', 'resolves to metadata'],
)
def test_by_name_what_this_server_can_tell_is_still_refused_and_nothing_reaches_the_proxy(world, host, answer, words):
    # Item 7 (R365/R368 review): the by-name opt-in no longer skips every destination rule
    stand_in = _ConnectProxy(world['background'], 9)
    if answer:
        world['answers'][host] = answer
    with pytest.raises(DestinationRefused, match=words):
        _get_host(world, _proxy(port=stand_in.port, by_name=True), host, 443)
    assert stand_in.heads == []


def test_by_name_a_name_resolving_here_meets_no_proxys_address_entries():
    proxy = _proxy(no_proxy=('93.184.216.0/24',), by_name=True)
    # resolving here into a NO_PROXY block: direct, as any resolved destination
    assert tunnels_by_name(proxy, 'api.example.com', 443, [ipaddress.ip_address('93.184.216.34')]) is False
    # elsewhere, or only the proxy resolves it: by name
    assert tunnels_by_name(proxy, 'api.example.com', 443, [ipaddress.ip_address('8.8.8.8')]) is True
    assert tunnels_by_name(proxy, 'api.example.com', 443, None) is True


def test_the_grpc_relay_tunnels_to_the_checked_address(tmp_path):
    from concurrent import futures

    from ai.egress.core import ProxyCore
    from ai.egress.grpc_relay import GrpcRelay, upstream_context
    from ai.egress.identity import EngineRef, Grant
    from ai.egress.label import Label

    from .types_fixture import kind, types_of

    ca, leaf = _pki(tmp_path, 'milvus.example.com')
    pem = leaf.read_bytes()
    cert_pem = pem.split(b'-----END CERTIFICATE-----')[0] + b'-----END CERTIFICATE-----\n'
    key_pem = pem[len(cert_pem) - 1 :].lstrip()

    def unary(request, context):
        return b'echo:' + request

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    handler = grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': grpc.unary_unary_rpc_method_handler(unary)})
    server.add_generic_rpc_handlers((handler,))
    provider_port = server.add_secure_port('127.0.0.1:0', grpc.ssl_server_credentials([(key_pem, cert_pem)]))
    server.start()
    background = _Background()
    core = ProxyCore(workers=1, name='egress-proxy-tunnel-test')
    core.start()
    try:
        stand_in = _ConnectProxy(background, provider_port)
        origin = f'https://milvus.example.com:{provider_port}'

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(label.control_id, label.account, provider, origin, {'apikey': 'k'}, targets=())

            async def admits(self, engine, label):
                return None

        bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
        relay = GrpcRelay(
            identity=Identity(),
            types=types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'])),
            context=upstream_context(ca=str(ca)),
            resolver=lambda host, port, *args, **kwargs: [(2, 1, 6, '', (PUBLIC, port))],
            proxy=_proxy(port=stand_in.port),
        )
        port = core.add_tcp_listener('grpc-tunnel', relay.handle, '127.0.0.1').port
        label = str(Label('0123456789abcdef0123456789abcdef', 'store'))
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            assert (
                call(b'hi', metadata=(('x-rr-credential', label), ('x-rr-engine', 'token')), timeout=20) == b'echo:hi'
            )
        assert stand_in.heads[0].startswith(f'CONNECT {PUBLIC}:{provider_port} HTTP/1.1\r\n')
        assert 'milvus.example.com' not in stand_in.heads[0]
    finally:
        core.stop()
        background.stop()
        server.stop(0)
        _ = tempfile  # the CA files live in tmp_path


def test_the_grpc_relay_by_name_refuses_a_name_resolving_here_to_a_metadata_address():
    """Item 7 on the gRPC relay: by name, a name this server resolves to 169.254.169.254 is refused, never tunnelled."""
    from ai.egress.core import ProxyCore
    from ai.egress.grpc_relay import GrpcRelay, upstream_context
    from ai.egress.identity import Grant
    from ai.egress.label import Label

    from .types_fixture import kind, types_of

    background = _Background()
    core = ProxyCore(workers=1, name='egress-proxy-by-name-test')
    core.start()
    try:
        stand_in = _ConnectProxy(background, 9)
        origin = 'https://milvus.example.com:19530'

        class Identity:
            async def engine_for(self, token, peer):
                from ai.egress.identity import EngineRef

                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(label.control_id, label.account, provider, origin, {'apikey': 'k'}, targets=())

            async def admits(self, engine, label):
                return None

        bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
        relay = GrpcRelay(
            identity=Identity(),
            types=types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'])),
            context=upstream_context(),
            resolver=lambda host, port, *args, **kwargs: [(2, 1, 6, '', ('169.254.169.254', port))],
            proxy=_proxy(port=stand_in.port, by_name=True),
        )
        port = core.add_tcp_listener('grpc-by-name', relay.handle, '127.0.0.1').port
        label = str(Label('0123456789abcdef0123456789abcdef', 'store'))
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            with pytest.raises(grpc.RpcError) as refused:
                call(b'hi', metadata=(('x-rr-credential', label), ('x-rr-engine', 'token')), timeout=20)
        # the destination rule's refusal, not any RPC error (a relay that is down records no CONNECT
        # either): CodeRabbit #3741 round 2, 4808983929
        assert refused.value.code() == grpc.StatusCode.PERMISSION_DENIED
        # The class and the connection's name; never the host or the address it resolved to (R493)
        details = refused.value.details()
        assert (
            details == 'echo: the proxy does not reach its destination: its host name resolves to a link-local address'
        )
        assert 'milvus.example.com' not in details and '169.254' not in details
        assert stand_in.heads == []
    finally:
        core.stop()
        background.stop()


def test_a_hung_proxy_fails_one_grpc_attempt_in_time_and_the_next_stream_connects_afresh(tmp_path, monkeypatch):
    """Item 5: a proxy that takes the connection and never answers CONNECT; the attempt is bounded and leaves the pool."""
    import time
    from concurrent import futures

    from ai.egress import grpc_relay
    from ai.egress.core import ProxyCore
    from ai.egress.grpc_relay import GrpcRelay, upstream_context
    from ai.egress.identity import EngineRef, Grant
    from ai.egress.label import Label

    from .types_fixture import kind, types_of

    # the type's connect timeout, short (the relay reads it per stream)
    monkeypatch.setattr(grpc_relay, 'CONNECT_TIMEOUT', 1.0)
    ca, leaf = _pki(tmp_path, 'milvus.example.com')
    pem = leaf.read_bytes()
    cert_pem = pem.split(b'-----END CERTIFICATE-----')[0] + b'-----END CERTIFICATE-----\n'
    key_pem = pem[len(cert_pem) - 1 :].lstrip()

    def unary(request, context):
        return b'echo:' + request

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    handler = grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': grpc.unary_unary_rpc_method_handler(unary)})
    server.add_generic_rpc_handlers((handler,))
    provider_port = server.add_secure_port('127.0.0.1:0', grpc.ssl_server_credentials([(key_pem, cert_pem)]))
    server.start()
    background = _Background()
    core = ProxyCore(workers=1, name='egress-proxy-hung-test')
    core.start()
    try:
        stand_in = _ConnectProxy(background, provider_port, hang_first=1)
        origin = f'https://milvus.example.com:{provider_port}'

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(label.control_id, label.account, provider, origin, {'apikey': 'k'}, targets=())

            async def admits(self, engine, label):
                return None

        bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
        relay = GrpcRelay(
            identity=Identity(),
            types=types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'])),
            context=upstream_context(ca=str(ca)),
            resolver=lambda host, port, *args, **kwargs: [(2, 1, 6, '', (PUBLIC, port))],
            proxy=_proxy(port=stand_in.port),
        )
        port = core.add_tcp_listener('grpc-hung', relay.handle, '127.0.0.1').port
        label = str(Label('0123456789abcdef0123456789abcdef', 'store'))
        metadata = (('x-rr-credential', label), ('x-rr-engine', 'token'))
        # One engine connection for both calls: the second must not wait on the first's attempt
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            started = time.monotonic()
            with pytest.raises(grpc.RpcError) as hung:
                call(b'hi', metadata=metadata, timeout=20)
            assert hung.value.code() == grpc.StatusCode.UNAVAILABLE
            assert time.monotonic() - started < 5
            assert call(b'again', metadata=metadata, timeout=20) == b'echo:again'
        assert len(stand_in.heads) == 2
    finally:
        # the provider and the relay first; then the stand-in's stop ends its tunnels on its loop
        server.stop(0).wait(5)
        core.stop()
        background.stop()


def test_a_proxy_sending_bytes_after_its_answer_has_the_tunnel_refused():
    """Review item 6: bytes after the CONNECT answer's head would pass as the provider's; refused, as tunnel_httpcore refuses them."""
    from ai.egress.upstream_proxy import tunnel_streams

    async def scenario(answer):
        async def serve(reader, writer):
            await reader.readuntil(b'\r\n\r\n')
            # the answer and what follows it in one write, as one segment
            writer.write(answer)
            await writer.drain()
            await reader.read()
            writer.close()

        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            _, writer = await tunnel_streams(_proxy(port=port), PUBLIC, 443, 5.0, OperatorRoots())
            writer.close()
        finally:
            server.close()

    with pytest.raises(UpstreamProxyError, match='sent data before the tunnel opened'):
        asyncio.run(scenario(b'HTTP/1.1 200 Connection established\r\n\r\n\x16\x03\x01forged'))
    asyncio.run(scenario(b'HTTP/1.1 200 Connection established\r\n\r\n'))


async def _answering_proxy(delay):
    """A proxy on this machine answering CONNECT 200 after ``delay`` seconds; (server, port)."""

    async def serve(reader, writer):
        await reader.readuntil(b'\r\n\r\n')
        await asyncio.sleep(delay)
        writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
        await writer.drain()
        await reader.read()
        writer.close()

    server = await asyncio.start_server(serve, '127.0.0.1', 0)
    return server, server.sockets[0].getsockname()[1]


def test_the_grpc_tunnel_has_one_deadline_from_the_dial_to_the_answer(monkeypatch):
    """CodeRabbit #3741 round 2 (4808979238): the dial and the CONNECT's answer each got the whole timeout."""
    real_open = upstream_proxy.open_proxy

    async def slow_open(proxy, timeout, roots):
        # the dial takes most of the timeout, inside it
        await asyncio.sleep(0.3)
        return await real_open(proxy, timeout, roots)

    monkeypatch.setattr(upstream_proxy, 'open_proxy', slow_open)

    async def scenario(delay):
        server, port = await _answering_proxy(delay)
        try:
            _, writer = await upstream_proxy.tunnel_streams(_proxy(port=port), PUBLIC, 443, 0.5, OperatorRoots())
            writer.close()
        finally:
            server.close()

    # 0.3 s to dial and 0.3 s to answer: each inside 0.5 s, the two together past it
    with pytest.raises(UpstreamProxyError, match='did not answer the tunnel'):
        asyncio.run(scenario(0.3))
    # an answer inside what is left opens the tunnel
    asyncio.run(scenario(0.0))


def test_a_grpc_tunnel_cancelled_while_the_proxy_is_silent_closes_its_connection(monkeypatch):
    """CodeRabbit #3741 round 2 (4808979245): a cancellation passed the handler, and the caller never had the writer."""
    real_open = upstream_proxy.open_proxy
    opened = []

    async def recording_open(proxy, timeout, roots):
        reader, writer = await real_open(proxy, timeout, roots)
        opened.append(writer)
        return reader, writer

    monkeypatch.setattr(upstream_proxy, 'open_proxy', recording_open)

    async def cancelled():
        server, port = await _answering_proxy(3600)
        try:
            task = asyncio.ensure_future(
                upstream_proxy.tunnel_streams(_proxy(port=port), PUBLIC, 443, 30.0, OperatorRoots())
            )
            # Bounded (CodeRabbit #3741 round 3, 4812701731): a tunnel that ends before it reaches the
            # proxy has its error raised here, and one that never reaches it is cancelled, never waited on
            for _ in range(500):
                if opened:
                    break
                if task.done():
                    task.result()
                    pytest.fail('the tunnel ended before it reached the proxy')
                await asyncio.sleep(0.01)
            else:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                pytest.fail('the tunnel did not reach the proxy in 5 seconds')
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            server.close()

    async def answered():
        server, port = await _answering_proxy(0.0)
        try:
            _, writer = await upstream_proxy.tunnel_streams(_proxy(port=port), PUBLIC, 443, 5.0, OperatorRoots())
            # a tunnel that opens is the caller's, open
            assert writer is opened[1] and not writer.is_closing()
            writer.close()
        finally:
            server.close()

    asyncio.run(cancelled())
    (writer,) = opened
    assert writer.is_closing()
    asyncio.run(answered())


def test_a_dead_address_is_given_up_on_within_the_attempt_and_the_next_one_reached(tmp_path, monkeypatch):
    """A2: each address waits at most ADDRESS_TIMEOUT (grpcio's own per-try bound) within the attempt's."""
    from concurrent import futures

    from ai.egress import grpc_relay
    from ai.egress.core import ProxyCore
    from ai.egress.grpc_relay import GrpcRelay, upstream_context
    from ai.egress.identity import EngineRef, Grant
    from ai.egress.label import Label

    from .types_fixture import kind, types_of

    monkeypatch.setattr(grpc_relay, 'CONNECT_TIMEOUT', 3.0)
    monkeypatch.setattr(grpc_relay, 'ADDRESS_TIMEOUT', 0.5)
    dead = PUBLIC  # never dialled: the intercept below holds it
    real_open = asyncio.open_connection
    dialled = []

    async def open_connection(host, port, *args, **kwargs):
        # the first address's packets are dropped: its dial never answers
        dialled.append(host)
        if host == dead:
            await asyncio.sleep(3600)
        return await real_open(host, port, *args, **kwargs)

    monkeypatch.setattr(grpc_relay.asyncio, 'open_connection', open_connection)
    ca, leaf = _pki(tmp_path, 'milvus.example.com')
    pem = leaf.read_bytes()
    cert_pem = pem.split(b'-----END CERTIFICATE-----')[0] + b'-----END CERTIFICATE-----\n'
    key_pem = pem[len(cert_pem) - 1 :].lstrip()

    def unary(request, context):
        return b'echo:' + request

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    handler = grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': grpc.unary_unary_rpc_method_handler(unary)})
    server.add_generic_rpc_handlers((handler,))
    provider_port = server.add_secure_port('127.0.0.1:0', grpc.ssl_server_credentials([(key_pem, cert_pem)]))
    server.start()
    core = ProxyCore(workers=1, name='egress-grpc-address-test')
    core.start()
    try:
        origin = f'https://milvus.example.com:{provider_port}'

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(label.control_id, label.account, provider, origin, {'apikey': 'k'}, targets=())

            async def admits(self, engine, label):
                return None

        bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
        relay = GrpcRelay(
            identity=Identity(),
            types=types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'])),
            context=upstream_context(ca=str(ca)),
            resolver=lambda host, port, *args, **kwargs: [
                (2, 1, 6, '', (dead, port)),
                (2, 1, 6, '', ('127.0.0.1', port)),
            ],
            allow_private=True,
        )
        port = core.add_tcp_listener('grpc-address', relay.handle, '127.0.0.1').port
        label = str(Label('0123456789abcdef0123456789abcdef', 'store'))
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            answer = call(b'hi', metadata=(('x-rr-credential', label), ('x-rr-engine', 'token')), timeout=20)
        assert answer == b'echo:hi' and dialled[:2] == [dead, '127.0.0.1']
    finally:
        core.stop()
        server.stop(0).wait(5)


def test_a_proxy_answering_in_slow_fragments_fails_at_the_one_connect_timeout():
    """Each read of the CONNECT answer gets what is left of the timeout, never the whole of it again."""
    import time

    import httpcore

    async def scenario():
        async def serve(reader, writer):
            await reader.readuntil(b'\r\n\r\n')
            # each fragment well inside the timeout; all of them well past it
            for fragment in (b'HTTP/1.1 200 ', b'Connection ', b'established', b'\r\n\r\n'):
                writer.write(fragment)
                await writer.drain()
                await asyncio.sleep(0.4)
            await reader.read()
            writer.close()

        server = await asyncio.start_server(serve, '127.0.0.1', 0)
        port = server.sockets[0].getsockname()[1]
        try:
            stream = await tunnel_httpcore(
                _proxy(port=port), httpcore.AnyIOBackend(), PUBLIC, 443, 0.6, OperatorRoots()
            )
            await stream.aclose()
        finally:
            server.close()

    started = time.monotonic()
    # the timeout ran out while the proxy was still answering: a timeout (4808983847)
    with pytest.raises(ProxyTunnelTimeout, match='did not answer the tunnel'):
        asyncio.run(scenario())
    assert time.monotonic() - started < 1.0


@pytest.mark.parametrize(
    'refusal, reached',
    [
        (b'HTTP/1.1 503 Service Unavailable\r\n\r\n', True),
        (b'HTTP/1.1 502 Bad Gateway\r\n\r\n', True),
        (b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n', False),
        (b'HTTP/1.1 403 Forbidden\r\n\r\n', False),
    ],
    ids=['503', '502', '407', '403'],
)
def test_the_grpc_relay_tries_the_next_address_after_a_refusal_of_this_one_and_stops_at_any_other(
    tmp_path, refusal, reached
):
    """The proxy could not reach one address (502, 503, 504): the next is tried, through it. Its credentials or its policy (407, 403): the call ends."""
    from concurrent import futures

    from ai.egress.core import ProxyCore
    from ai.egress.grpc_relay import GrpcRelay, upstream_context
    from ai.egress.identity import EngineRef, Grant
    from ai.egress.label import Label

    from .types_fixture import kind, types_of

    second = '93.184.216.35'
    ca, leaf = _pki(tmp_path, 'milvus.example.com')
    pem = leaf.read_bytes()
    cert_pem = pem.split(b'-----END CERTIFICATE-----')[0] + b'-----END CERTIFICATE-----\n'
    key_pem = pem[len(cert_pem) - 1 :].lstrip()

    def unary(request, context):
        return b'echo:' + request

    server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
    handler = grpc.method_handlers_generic_handler('pkg.Echo', {'Unary': grpc.unary_unary_rpc_method_handler(unary)})
    server.add_generic_rpc_handlers((handler,))
    provider_port = server.add_secure_port('127.0.0.1:0', grpc.ssl_server_credentials([(key_pem, cert_pem)]))
    server.start()
    background = _Background()
    core = ProxyCore(workers=1, name='egress-proxy-refusal-test')
    core.start()
    try:
        stand_in = _ConnectProxy(background, provider_port, refuse_first=(refusal,))
        origin = f'https://milvus.example.com:{provider_port}'

        class Identity:
            async def engine_for(self, token, peer):
                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(label.control_id, label.account, provider, origin, {'apikey': 'k'}, targets=())

            async def admits(self, engine, label):
                return None

        bearer = [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $apikey'}]
        relay = GrpcRelay(
            identity=Identity(),
            types=types_of(echo=kind(bearer, transport='grpc', grpcServices=['pkg.Echo'])),
            context=upstream_context(ca=str(ca)),
            resolver=lambda host, port, *args, **kwargs: [
                (2, 1, 6, '', (PUBLIC, port)),
                (2, 1, 6, '', (second, port)),
            ],
            proxy=_proxy(port=stand_in.port),
        )
        port = core.add_tcp_listener('grpc-refusal', relay.handle, '127.0.0.1').port
        label = str(Label('0123456789abcdef0123456789abcdef', 'store'))
        metadata = (('x-rr-credential', label), ('x-rr-engine', 'token'))
        with grpc.insecure_channel(f'127.0.0.1:{port}') as channel:
            call = channel.unary_unary('/pkg.Echo/Unary')
            if reached:
                assert call(b'hi', metadata=metadata, timeout=20) == b'echo:hi'
            else:
                with pytest.raises(grpc.RpcError) as refused:
                    call(b'hi', metadata=metadata, timeout=20)
                assert refused.value.code() == grpc.StatusCode.UNAVAILABLE
        # through the proxy each time, never direct; the second address only after a refusal of the first
        targets = [head.split(' ', 2)[1] for head in stand_in.heads]
        expected = [f'{PUBLIC}:{provider_port}', f'{second}:{provider_port}']
        assert targets == (expected if reached else expected[:1])
    finally:
        server.stop(0).wait(5)
        core.stop()
        background.stop()
