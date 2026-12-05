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
Tests for ai.egress.client.NodeGateway: what a node's ``self.server`` calls.

The open-egress cases send through a real CONNECT listener, so the client the
gateway builds is checked against the proxy that reads it.
"""

from __future__ import annotations

import ipaddress

import httpx
import pytest

from ai.egress.client import EgressConfigError, NodeGateway, ProxyEndpoints, shared_ssl_context
from ai.egress.connect import connect_handler
from ai.egress.core import ProxyCore
from ai.egress.destination import DestinationRefused
from ai.egress.identity import EngineRef, IdentityError

HEX = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{HEX}'
TOKEN = 'per-launch-token'


def _section(**overrides):
    section = {
        'runtime': 'spawn',
        'host': '127.0.0.1',
        'ports': {'http': 7480, 'connect': 7489, 'postgres': 7481},
        'token': TOKEN,
    }
    section.update(overrides)
    return section


def _account(**overrides):
    value = {
        'node': 'work',
        'control': CONTROL_ID,
        'url': 'http://127.0.0.1:7480/h/openai/v1',
        'host': '127.0.0.1',
        'port': 7481,
        'user': 'work',
    }
    value.update(overrides)
    return value


def _gateway(**overrides):
    return NodeGateway(ProxyEndpoints.from_task_file(_section(**overrides)))


# ==== From the task file ========================================================


def test_a_task_file_without_an_egress_section_has_no_gateway():
    assert NodeGateway.from_task({'taskId': 't', 'config': {}}) is None


def test_a_task_files_section_builds_the_gateway_and_its_repr_hides_the_token():
    gateway = NodeGateway.from_task({'taskId': 't', 'egress': _section()})
    assert isinstance(gateway, NodeGateway)
    assert TOKEN not in repr(gateway)


@pytest.mark.parametrize('section', ['spawn', ['spawn'], _section(token='')])
def test_a_section_that_cannot_be_used_is_refused(section):
    with pytest.raises(EgressConfigError):
        NodeGateway.from_task({'egress': section})


def test_the_proxy_origins_are_each_listeners_scheme_host_and_port_and_hold_no_token():
    # what the engine-wide botocore hook (R401) names the binding to, and nothing else
    origins = _gateway().proxy_origins()
    assert origins == {('http', '127.0.0.1', 7480), ('http', '127.0.0.1', 7489), ('http', '127.0.0.1', 7481)}
    assert TOKEN not in repr(origins)
    # an IPv6 host as the hooks read a URL's: no brackets
    assert _gateway(host='::1', ports={'http': 7480}).proxy_origins() == {('http', '::1', 7480)}


# ==== credential and db_url =====================================================


def test_a_credential_is_built_from_the_resolved_value_with_the_scopes():
    cred = _gateway().credential(_account(), ['write', 'read'])
    assert cred.url == 'http://127.0.0.1:7480/h/openai/v1'
    assert cred.key == f'{HEX}~work~read.write'
    assert cred.headers() == {'x-rr-credential': f'{HEX}~work~read.write', 'x-rr-engine': TOKEN}
    assert TOKEN not in repr(cred)


def test_every_credential_shares_the_processs_tls_context():
    gateway = _gateway()
    assert gateway.credential(_account()).verify is gateway.credential(_account(account='b')).verify
    assert gateway.credential(_account()).verify is shared_ssl_context()


@pytest.mark.parametrize('method', ['credential', 'db_url', 'http', 'async_http'])
def test_a_bare_account_name_is_refused_without_repeating_it(method):
    args = ('secret-looking-name', 'sales') if method == 'db_url' else ('secret-looking-name',)
    with pytest.raises(EgressConfigError) as raised:
        getattr(_gateway(), method)(*args)
    assert 'secret-looking-name' not in str(raised.value)
    assert 'str' in str(raised.value)


def test_a_database_url_carries_the_label_as_user_and_no_password():
    url = _gateway().db_url(_account(), 'sales', ['read'])
    assert url == f'postgresql+psycopg2://{HEX}~work~read@127.0.0.1:7481/sales'
    assert TOKEN not in url


def test_a_database_url_takes_another_driver():
    url = _gateway().db_url(_account(port=7482), 'crm', driver='mysql+pymysql')
    assert url == f'mysql+pymysql://{HEX}~work~@127.0.0.1:7482/crm'


# ==== http and async_http for an account ========================================


def _recording_transport(seen):
    def handler(request):
        seen.append((str(request.url), dict(request.headers)))
        return httpx.Response(200, json={'ok': True})

    return handler


def test_an_account_client_aims_at_the_proxy_and_adds_both_headers():
    seen = []
    with _gateway().http(_account(), ['read'], transport=httpx.MockTransport(_recording_transport(seen))) as client:
        assert client.trust_env is False
        client.get('/models')
    url, headers = seen[0]
    assert url == 'http://127.0.0.1:7480/h/openai/v1/models'
    assert headers['x-rr-credential'] == f'{HEX}~work~read'
    assert headers['x-rr-engine'] == TOKEN


async def test_an_async_account_client_aims_at_the_proxy_and_adds_both_headers():
    seen = []
    transport = httpx.MockTransport(_recording_transport(seen))
    async with _gateway().async_http(_account(), transport=transport) as client:
        assert isinstance(client, httpx.AsyncClient)
        assert client.trust_env is False
        await client.get('/models')
    url, headers = seen[0]
    assert url == 'http://127.0.0.1:7480/h/openai/v1/models'
    assert headers['x-rr-credential'] == f'{HEX}~work~'
    assert headers['x-rr-engine'] == TOKEN


# ==== http and async_http with no account: open egress ==========================


class _Identity:
    async def engine_for(self, token, peer):
        if token != TOKEN:
            raise IdentityError(401, 'unknown_engine', 'not an engine of this server')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        raise AssertionError('open egress never asks for a grant')


@pytest.fixture(scope='module')
def connect():
    """A CONNECT listener whose destination check sends pypi.org and echo.test to a local echo."""
    core = ProxyCore(workers=2, name='egress-gateway-test')
    core.start()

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

    echo = core.add_tcp_listener('http-echo', http_echo, '127.0.0.1').port

    async def checker(host, port):
        if host in ('pypi.org', 'echo.test'):
            return [ipaddress.ip_address('127.0.0.1')]
        raise DestinationRefused(f'{host} is not a test host')

    port = core.add_tcp_listener('connect', connect_handler(identity=_Identity(), checker=checker), '127.0.0.1').port
    try:
        yield {'port': port, 'echo': echo}
    finally:
        core.stop()


def test_open_egress_reaches_a_platform_host_through_the_listener(connect, monkeypatch):
    # The engine's HTTPS_PROXY must not take over the gateway's own proxy
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')
    with _gateway(ports={'connect': connect['port']}).http() as client:
        response = client.get(f'http://pypi.org:{connect["echo"]}/simple/')
    assert response.status_code == 200
    assert response.text.startswith('GET /simple/ HTTP/1.1')
    assert TOKEN not in response.text


def test_open_egress_with_no_account_carries_no_label(connect):
    # No label, so only the platform hosts: a public host is refused
    with _gateway(ports={'connect': connect['port']}).http() as client:
        response = client.get(f'http://echo.test:{connect["echo"]}/')
    assert response.status_code == 403
    assert response.json()['error'] == 'egress_refused'


async def test_async_open_egress_reaches_a_platform_host_through_the_listener(connect):
    async with _gateway(ports={'connect': connect['port']}).async_http() as client:
        response = await client.get(f'http://pypi.org:{connect["echo"]}/simple/')
    assert response.status_code == 200
    assert response.text.startswith('GET /simple/ HTTP/1.1')
    assert TOKEN not in response.text


def test_open_egress_needs_a_connect_listener():
    with pytest.raises(EgressConfigError):
        _gateway(ports={'http': 7480}).http()
