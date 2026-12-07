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
End-to-end tests of ai.egress.service over real sockets.

The service runs as the server would run it. An engine-side client is built
exactly as rocketlib builds one: from the task file's ``egress`` section (the
service's own block, through JSON) and an account field's resolved value. A
stand-in provider on a separate core reports what reached it.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
import struct
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, Request, WebSocket
from httpx_ws import connect_ws

import ai.egress.service as service_module
from ai.egress.client import PLACEHOLDER_KEY, ProxyEndpoints, credential, db_params, http_client
from ai.egress.core import ProxyCore, ProxyCoreError
from ai.egress.credential_types import CredentialTypes
from ai.egress.identity import Grant
from ai.egress.label import Label
from ai.egress.service import EgressService

from .types_fixture import bearer, login, types_of

CONTROL = '0123456789abcdef0123456789abcdef'
CONTROL_ID = f'=control/{CONTROL}'

#: The service's types: openai, the connection naming the stand-in provider's origin.
TYPES = types_of(openai=bearer())


class _Store:
    """An account store: the openai accounts in ``accounts`` are open to CONTROL; records what it is asked."""

    def __init__(self, origin: str, accounts) -> None:
        self.origin = origin
        self.accounts = set(accounts)
        self.asked = []

    async def lookup(self, control_id, account, provider, scopes=()):
        self.asked.append((control_id, account, provider))
        if control_id != CONTROL_ID or account not in self.accounts:
            return None
        return Grant(control_id, account, 'openai', self.origin, {'apikey': 'sk-REAL'})


def _upstream(state):
    """A stand-in provider that answers with the headers that reached it."""
    app = FastAPI()

    @app.get('/echo/{rest:path}')
    async def echo(request: Request, rest: str):
        state['hits'] += 1
        return dict(request.headers.items())

    @app.websocket('/socket')
    async def socket_(ws: WebSocket):
        await ws.accept()
        await ws.send_text(ws.headers.get('authorization', ''))
        await ws.close()

    return app


@pytest.fixture(scope='module')
def upstream():
    core = ProxyCore(workers=2, name='egress-service-upstream')
    core.start()
    state = {'hits': 0}
    listener = core.add_http_app('upstream', _upstream(state), '127.0.0.1')
    try:
        yield {'origin': f'http://127.0.0.1:{listener.port}', 'state': state}
    finally:
        core.stop()


@pytest.fixture(scope='module')
def stack(upstream):
    held = set()
    store = _Store(upstream['origin'], {'work', 'rotating'})
    metered = []
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        accounts=store,
        types=TYPES,
        allow_private=True,
        workers=2,
        meter=lambda grant, traffic: metered.append((grant.account, traffic.provider, traffic.status)),
    )
    service.start()
    try:
        yield {'service': service, 'held': held, 'store': store, 'metered': metered, 'state': upstream['state']}
    finally:
        service.stop()


def _endpoints(service: EgressService, token: str) -> ProxyEndpoints:
    """The engine's endpoints, read from the service's task-file block after a trip through JSON."""
    return ProxyEndpoints.from_task_file(json.loads(json.dumps(service.task_file_block(token))))


def _engine_client(service: EgressService, token: str, account: str = 'work') -> httpx.Client:
    """An httpx client built as a base class builds one in the engine."""
    endpoints = _endpoints(service, token)
    value = {'node': account, 'control': CONTROL_ID, 'url': f'http://{endpoints.address("http")}/h/openai'}
    return http_client(credential(endpoints, value), timeout=10)


def _launch(stack, engine_id: str, holds: bool = True) -> str:
    """Register an engine, holding CONTROL or not, and return its token."""
    if holds:
        stack['held'].add((engine_id, CONTROL_ID))
    return stack['service'].register_engine(engine_id)


def _eventually(predicate, timeout: float = 5.0) -> bool:
    """Whether the predicate holds within the timeout (the meter runs after the response ends)."""
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.01)
    return predicate()


# ==== Requests ========================================================================


def test_a_registered_engine_reaches_the_provider_with_the_real_key(stack):
    token = _launch(stack, 'e-ok')
    with _engine_client(stack['service'], token) as client:
        response = client.get('/echo/models', headers={'authorization': f'Bearer {PLACEHOLDER_KEY}'})
    assert response.status_code == 200
    seen = response.json()
    assert seen['authorization'] == 'Bearer sk-REAL'
    assert 'x-rr-engine' not in seen and 'x-rr-credential' not in seen
    assert _eventually(lambda: ('work', 'openai', 200) in stack['metered'])


def test_the_websocket_relay_is_installed(stack):
    token = _launch(stack, 'e-ws')
    endpoints = _endpoints(stack['service'], token)
    base = f'http://{endpoints.address("http")}'
    # the hooks' two headers on the handshake, as the base classes add them
    headers = credential(endpoints, {'node': 'work', 'control': CONTROL_ID, 'url': f'{base}/ws/openai'}).headers()
    with httpx.Client() as client:
        with connect_ws(f'{base}/ws/openai/socket', client, headers=headers) as ws:
            assert ws.receive_text() == 'Bearer sk-REAL'


def test_a_revoked_engine_is_refused_at_once(stack):
    token = _launch(stack, 'e-revoked')
    with _engine_client(stack['service'], token) as client:
        assert client.get('/echo/x').status_code == 200
        hits = stack['state']['hits']
        stack['service'].revoke_engine('e-revoked')
        response = client.get('/echo/x')
    assert response.status_code == 401
    assert response.json()['error'] == 'unknown_engine'
    assert token not in response.text
    assert stack['state']['hits'] == hits


def test_registering_an_engine_again_retires_its_old_token(stack):
    old = _launch(stack, 'e-again')
    with _engine_client(stack['service'], old) as client:
        assert client.get('/echo/x').status_code == 200
    new = stack['service'].register_engine('e-again')
    assert new != old
    with _engine_client(stack['service'], old) as client:
        assert client.get('/echo/x').status_code == 401
    with _engine_client(stack['service'], new) as client:
        assert client.get('/echo/x').status_code == 200


def test_a_control_the_engine_does_not_hold_never_reaches_the_store_or_the_provider(stack):
    token = _launch(stack, 'e-stranger', holds=False)
    hits, asked = stack['state']['hits'], len(stack['store'].asked)
    with _engine_client(stack['service'], token) as client:
        response = client.get('/echo/x')
    assert response.status_code == 403
    assert response.json()['error'] == 'not_held'
    assert stack['state']['hits'] == hits
    assert len(stack['store'].asked) == asked


def test_forgetting_a_control_drops_its_cached_grants(stack):
    token = _launch(stack, 'e-forget')
    with _engine_client(stack['service'], token, account='rotating') as client:
        assert client.get('/echo/x').status_code == 200
        stack['store'].accounts.discard('rotating')
        # still the cached grant: the store is not asked again until the control is forgotten
        assert client.get('/echo/x').status_code == 200
        stack['service'].forget_control(CONTROL_ID)
        response = client.get('/echo/x')
    assert response.status_code == 403
    assert response.json()['error'] == 'no_account'


class _RowStore(_Store):
    """An account store whose grants carry the keyring row they were read from: ``row-<account>``."""

    async def lookup(self, control_id, account, provider, scopes=()):
        found = await super().lookup(control_id, account, provider, scopes)
        return None if found is None else replace(found, row_id=f'row-{account}')


def test_forgetting_a_row_drops_its_cached_grants_and_is_in_effect_when_it_returns(upstream):
    store = _RowStore(upstream['origin'], {'work', 'deleted'})
    held = {('e-row', CONTROL_ID)}
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        accounts=store,
        types=TYPES,
        allow_private=True,
        workers=1,
    )
    service.start()
    try:
        token = service.register_engine('e-row')
        deleted, work = _engine_client(service, token, account='deleted'), _engine_client(service, token)
        with deleted, work:
            assert deleted.get('/echo/x').status_code == 200
            assert work.get('/echo/x').status_code == 200
            store.accounts.discard('deleted')

            # Another row's forget leaves the grant cached: the store is not asked again
            asked = len(store.asked)
            service.forget_row('row-work-not-this-one')
            service.forget_row('')
            assert deleted.get('/echo/x').status_code == 200
            assert len(store.asked) == asked

            # The row's own forget: the very next request asks the store, which no longer has it
            service.forget_row('row-deleted')
            response = deleted.get('/echo/x')
            assert response.status_code == 403
            assert response.json()['error'] == 'no_account'
            # The other row's grant is still served from the cache
            assert work.get('/echo/x').status_code == 200
            assert len(store.asked) == asked + 1
    finally:
        service.stop()


class _Flow:
    """A token flow stand-in recording the rows it was told to forget."""

    def __init__(self) -> None:
        self.forgotten = []

    def forget_row(self, row_id):
        self.forgotten.append(row_id)


def test_forgetting_a_row_tells_each_distinct_served_flow_once_and_runs_at_once_before_start_and_after_stop():
    shared, other = _Flow(), _Flow()
    types = [
        SimpleNamespace(name='gcs', token_flow=shared),
        SimpleNamespace(name='gcs-read', token_flow=shared),
        SimpleNamespace(name='graph', token_flow=other),
        SimpleNamespace(name='openai', token_flow=None),
    ]
    service = EgressService(holds=lambda engine, control: False, types=types, workers=1)

    # Never started: no proxy loop, so it runs here, at once
    service._identity._grants[('e1', 'label', 'gcs')] = (float('inf'), SimpleNamespace(control_id='c', row_id='row-A'))
    service.forget_row('row-A')
    assert (shared.forgotten, other.forgotten) == (['row-A'], ['row-A'])
    assert service._identity._grants == {}

    # An empty row id tells no one
    service.forget_row('')
    assert (shared.forgotten, other.forgotten) == (['row-A'], ['row-A'])

    # Stopped: the same, and the lane gone with the listeners is not needed
    service.stop()
    service.forget_row('row-B')
    assert (shared.forgotten, other.forgotten) == (['row-A', 'row-B'], ['row-A', 'row-B'])


def test_the_connect_listener_refuses_a_bare_library_call(stack):
    with socket.create_connection(('127.0.0.1', stack['service'].ports['connect']), timeout=10) as sock:
        sock.sendall(b'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n')
        reply = b''
        while chunk := sock.recv(4096):
            reply += chunk
    assert reply.startswith(b'HTTP/1.1 403')
    assert b'egress_refused' in reply


def test_the_connect_listener_refuses_a_label_for_a_control_the_engine_does_not_hold(stack):
    token = _launch(stack, 'e-connect-stranger', holds=False)
    label = str(Label(CONTROL, 'web'))
    with socket.create_connection(('127.0.0.1', stack['service'].ports['connect']), timeout=10) as sock:
        sock.sendall(
            (
                'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n'
                f'Proxy-Authorization: Bearer {label}\r\nx-rr-engine: {token}\r\n\r\n'
            ).encode()
        )
        reply = b''
        while chunk := sock.recv(4096):
            reply += chunk
    assert reply.startswith(b'HTTP/1.1 403')
    assert b'not_held' in reply


@pytest.mark.parametrize('hosted', [False, True])
def test_the_doors_gates_are_told_whether_the_server_is_hosted_and_fail_closed_once_stopped(upstream, hosted):
    # The gate's TLS rule: a process setting must fail closed. The service with doors says it at its
    # start, False on a server of one's own (explicitly, the only lenient value) and True on the hosted one; its
    # stop unsays it, so a gate opened after takes the hosted rule, as one opened before anything said it does
    from ai.egress.doors import pg_gate

    pg_gate.set_hosted(None)
    assert pg_gate.hosted_rule() is True, 'never said: the hosted rule'
    service = EgressService(
        holds=lambda engine, control: True,
        types=TYPES,
        allow_private=True,
        workers=1,
        hosted=hosted,
        engine_of=lambda engine: None,
    )

    async def run():
        # Started from the server's loop, as the server starts it: the doors decide there
        service.start()
        try:
            assert pg_gate._HOSTED is hosted
            assert pg_gate.hosted_rule() is hosted
        finally:
            service.stop()

    asyncio.run(run())
    assert pg_gate._HOSTED is None and pg_gate.hosted_rule() is True


def test_the_doors_do_not_open_when_the_service_is_started_from_no_loop(upstream):
    # The doors decide on bindings and ask the account on the server's loop; started from none, they would decide on
    # the proxy's thread, so the start is refused, nothing is said about hosting, and nothing is left running
    from ai.egress.doors import pg_gate
    from ai.egress.service import DOORS_NEED_THE_SERVER_LOOP

    pg_gate.set_hosted(None)
    service = EgressService(
        holds=lambda engine, control: True,
        types=TYPES,
        allow_private=True,
        workers=1,
        hosted=False,
        engine_of=lambda engine: None,
    )
    with pytest.raises(ProxyCoreError, match=re.escape(DOORS_NEED_THE_SERVER_LOOP)):
        service.start()
    assert pg_gate._HOSTED is None and pg_gate.hosted_rule() is True
    service.stop()


def test_stopping_drops_every_cached_grant(upstream):
    service = EgressService(holds=lambda engine, control: True, types=TYPES, allow_private=True, workers=1)
    service.start()
    service._identity._grants[('e1', 'label', 'openai')] = (float('inf'), object())
    service.stop()
    assert not service._identity._grants


def test_stopping_closes_each_connections_own_tls_client(upstream):
    # O7: a connection's own CA (or its check off) has a client of its own; the stop closes it
    # beside the shared ones, and none is built after
    class _OwnClient:
        """A stand-in for a connection's own client, its close observed."""

        def __init__(self) -> None:
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    service = EgressService(holds=lambda engine, control: True, types=TYPES, allow_private=True, workers=1)
    service.start()
    clients = service._tls_clients
    assert clients is not None
    # One connection's own client, kept by its CA's digest and verify switch as TlsClients keeps it
    own = _OwnClient()
    clients._clients[(hashlib.sha256(b'a CA').hexdigest(), True)] = own
    assert list(clients._clients.values()) == [own] and not own.closed
    service.stop()
    assert own.closed
    assert clients._closed and not clients._clients


def test_by_default_a_connection_cannot_aim_the_proxy_at_its_own_machine(upstream):
    # no doors setting reaches the service: a private or loopback origin is refused
    held = {('e1', CONTROL_ID)}
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        accounts=_Store(upstream['origin'], {'work'}),
        types=TYPES,
        workers=1,
    )
    service.start()
    try:
        hits = upstream['state']['hits']
        with _engine_client(service, service.register_engine('e1')) as client:
            response = client.get('/echo/x')
        assert response.status_code == 403
        assert response.json()['error'] == 'destination_refused'
        assert upstream['state']['hits'] == hits
    finally:
        service.stop()


def test_the_clusters_own_ranges_are_refused_where_private_addresses_are_allowed(upstream, monkeypatch):
    # R98 item 32: the hosted server names its pod and service ranges, and no
    # lane reaches them, though private addresses are allowed
    given = []
    real = service_module.default_checker
    monkeypatch.setattr(
        service_module, 'default_checker', lambda refused: given.append(tuple(refused)) or real(refused)
    )
    clients = []
    real_client = service_module.create_upstream_client
    monkeypatch.setattr(
        service_module,
        'create_upstream_client',
        lambda **kwargs: clients.append(kwargs) or real_client(**kwargs),
    )
    held = {('e1', CONTROL_ID)}
    service = EgressService(
        holds=lambda engine, control: (engine, control) in held,
        accounts=_Store(upstream['origin'], {'work'}),
        types=TYPES,
        allow_private=True,
        extra_refused=['127.0.0.0/8'],
        workers=1,
    )
    service.start()
    try:
        hits = upstream['state']['hits']
        with _engine_client(service, service.register_engine('e1')) as client:
            response = client.get('/echo/x')
        assert response.status_code == 403
        assert response.json()['error'] == 'destination_refused'
        assert upstream['state']['hits'] == hits
        # both upstream clients (HTTP/2 and the WebSocket relay's HTTP/1.1), the
        # CONNECT listener's check and the login lane are given the same ranges
        assert [(c.get('http2', True), c['extra_refused'], c['public_only']) for c in clients] == [
            (True, ('127.0.0.0/8',), True),
            (False, ('127.0.0.0/8',), True),
        ]
        assert given == [('127.0.0.0/8',)]
        assert service._lane._extra_refused == ('127.0.0.0/8',)
    finally:
        service.stop()


@pytest.mark.parametrize('ranges', [['10.0.0.5/8'], ['not-a-range'], [8], '10.0.0.0/8', 8, None])
def test_a_refused_range_that_is_not_a_cidr_block_stops_the_service_being_built(ranges):
    with pytest.raises(ValueError, match='CIDR block'):
        EgressService(holds=lambda engine, control: False, extra_refused=ranges)


def test_refused_ranges_are_kept_in_their_canonical_form():
    service = EgressService(holds=lambda engine, control: False, extra_refused=[' 10.0.0.0/8', 'FD00::/8'])
    assert service._extra_refused == ('10.0.0.0/8', 'fd00::/8')


def test_with_no_account_store_every_label_is_refused(upstream):
    service = EgressService(holds=lambda engine, control: True, types=TYPES, allow_private=True, workers=1)
    service.start()
    try:
        hits = upstream['state']['hits']
        with _engine_client(service, service.register_engine('e1')) as client:
            response = client.get('/echo/x')
        assert response.status_code == 403
        assert response.json()['error'] == 'no_account'
        assert upstream['state']['hits'] == hits
    finally:
        service.stop()


# ==== Lifecycle and the task file =====================================================


def test_stop_is_safe_before_start_and_twice():
    service = EgressService(holds=lambda engine, control: False, workers=1)
    service.stop()
    service.start()
    with pytest.raises(ProxyCoreError):
        service.start()
    port = service.ports['http']
    service.stop()
    service.stop()
    with pytest.raises(ProxyCoreError):
        service.ports
    with pytest.raises(OSError):
        socket.create_connection(('127.0.0.1', port), timeout=2).close()


def test_the_cache_sweeper_runs_while_started_and_ends_with_the_service():
    service = EgressService(holds=lambda engine, control: False, workers=1)
    service.start()
    sweeper = service._sweeper
    assert sweeper is not None and not sweeper.done()
    service.stop()
    assert service._sweeper is None
    # cancelled on its own loop before that loop stopped
    assert sweeper.cancelled() or sweeper.done()


@pytest.mark.parametrize('host', ['192.168.1.5', '10.0.0.1', 'proxy.example', '2001:db8::1'])
def test_a_bind_address_engines_could_not_be_recognised_from_is_refused(host):
    with pytest.raises(ValueError):
        EgressService(holds=lambda engine, control: False, host=host)


@pytest.mark.parametrize(
    'host, engine_host',
    [('127.0.0.1', '127.0.0.1'), ('::1', '::1'), ('localhost', 'localhost'), ('0.0.0.0', '127.0.0.1'), ('::0', '::1')],
)
def test_a_wildcard_is_reached_at_loopback_whatever_its_spelling(host, engine_host):
    assert EgressService(holds=lambda engine, control: False, host=host)._engine_host == engine_host


def test_a_configured_port_is_used_as_is():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    service = EgressService(holds=lambda engine, control: False, ports={'connect': port}, workers=1)
    service.start()
    try:
        assert service.ports['connect'] == port
        assert service.ports['http'] not in (0, port)
    finally:
        service.stop()


def test_a_port_for_a_listener_the_service_does_not_open_is_refused():
    # redis is a login-lane protocol the proxy has no terminator for yet
    with pytest.raises(ValueError, match='redis'):
        EgressService(holds=lambda engine, control: False, ports={'redis': 7481})


def test_a_login_lane_listener_takes_a_configured_port():
    service = EgressService(holds=lambda engine, control: False, ports={'postgres': 0, 'mysql': 0, 'mariadb': 0})
    assert service._configured['postgres'] == 0


def test_the_task_file_block_round_trips(stack):
    service = stack['service']
    token = service.register_engine('e-block')
    block = service.task_file_block(token)
    assert set(block) == {'runtime', 'host', 'ports', 'token'}
    endpoints = _endpoints(service, token)
    assert (endpoints.runtime, endpoints.host, endpoints.token, endpoints.ca) == ('spawn', '127.0.0.1', token, None)
    assert dict(endpoints.ports) == service.ports
    assert endpoints.address('connect') == f'127.0.0.1:{service.ports["connect"]}'
    service.revoke_engine('e-block')


@pytest.mark.parametrize('runtime', ['docker', 'k8s'])
def test_docker_and_k8s_are_not_wired_yet(stack, runtime):
    with pytest.raises(ValueError, match='not wired'):
        stack['service'].task_file_block('token', runtime)


def test_an_unknown_runtime_is_refused(stack):
    with pytest.raises(ValueError, match='Unknown'):
        stack['service'].task_file_block('token', 'vm')


# ==== A node's credential value =======================================================


def test_a_credentials_resolved_value_names_the_proxy_the_control_and_the_node(stack):
    service = stack['service']
    port = service.ports['http']

    value = service.credential_value(CONTROL_ID, 'store_1', 'openai', ('read', 'chat'))

    assert value == {
        'node': 'store_1',
        'control': CONTROL_ID,
        'url': f'http://127.0.0.1:{port}/h/openai',
        'host': '127.0.0.1',
        'port': port,
        'user': '',
        'verify': None,
        'scopes': ['read', 'chat'],
    }
    # It survives the trip into the engine's config, and the engine builds its label from it
    endpoints = _endpoints(service, 'token')
    assert credential(endpoints, json.loads(json.dumps(value))).key == f'{CONTROL}~store_1~chat.read'


@pytest.mark.parametrize(
    'arguments, error',
    [
        ((CONTROL_ID, 'n' * 65, 'openai'), 'An account name'),
        ((CONTROL_ID, 'store.1', 'openai'), 'An account name'),
        ((CONTROL_ID, 'store_1', 'openai', ('my-collection',)), 'A scope'),
        (('control-1', 'store_1', 'openai'), 'A control id'),
        ((CONTROL_ID, 'store_1', 'qdrant'), 'knows no'),
        ((CONTROL_ID, 'store_1', 'openai', (), 'docker'), 'not wired'),
    ],
    ids=[
        'a node id too long',
        'a node id with a dot',
        'a scope no label carries',
        'no control id',
        'an unknown type',
        'docker',
    ],
)
def test_a_value_the_proxy_could_not_serve_is_refused(stack, arguments, error):
    with pytest.raises(ValueError, match=error):
        stack['service'].credential_value(*arguments)


def test_a_value_for_a_declared_type_the_proxy_cannot_serve_says_why():
    types = CredentialTypes(refused={'s3': 'Credential type s3 needs the aws-sigv4 signer'})
    service = EgressService(holds=lambda engine, control: False, types=types, workers=1)
    service.start()
    try:
        with pytest.raises(ValueError, match='aws-sigv4'):
            service.credential_value(CONTROL_ID, 'store_1', 's3')
    finally:
        service.stop()


# ==== The login lane (E6) =============================================================

#: Two login types beside an HTTP one: their protocols' listeners open, mariadb's does not
LOGIN_TYPES = types_of(openai=bearer(), postgres=login('postgres'), mysql=login('mysql'))


def test_a_served_login_type_opens_its_protocols_listener_and_its_credential_names_it():
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    try:
        ports = service.ports
        assert {'http', 'connect', 'postgres', 'mysql'} <= set(ports) and 'mariadb' not in ports
        label = Label.for_control(CONTROL_ID, 'db_node', ('write',))
        assert service.credential_value(CONTROL_ID, 'db_node', 'postgres', ('write',)) == {
            'node': 'db_node',
            'control': CONTROL_ID,
            'url': '',
            'host': '127.0.0.1',
            'port': ports['postgres'],
            'user': f'postgres/{label}',
            'verify': None,
            'scopes': ['write'],
            'protocol': 'postgres',
            'type': 'postgres',
        }
        # The listener is the Postgres terminator: an SSLRequest is answered N (loopback is plain)
        with socket.create_connection(('127.0.0.1', ports['postgres']), timeout=5) as sock:
            sock.sendall(struct.pack('!II', 8, 80877103))
            assert sock.recv(1) == b'N'
        # And mysql's greets first, as a MySQL server
        with socket.create_connection(('127.0.0.1', ports['mysql']), timeout=5) as sock:
            assert b'8.0.40-rocketride-login' in sock.recv(256)
    finally:
        service.stop()


class _Writer:
    """A writer the lane tracks in its sets (hashed by identity), recording an abort."""

    def __init__(self):
        self.transport = SimpleNamespace(aborted=False, is_closing=lambda: False)
        self.transport.abort = lambda: setattr(self.transport, 'aborted', True)


def test_revoking_an_engine_and_forgetting_a_control_cut_their_open_database_sessions():
    writer = _Writer

    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    try:
        mine, theirs = (writer(), writer()), (writer(),)
        service._lane.track('e1', CONTROL_ID, *mine)
        service._lane.track('e2', '=control/other', *theirs)

        # a revocation is in effect when it returns; a forget is queued (R98 item 30)
        service.revoke_engine('e1')
        assert all(w.transport.aborted for w in mine) and not theirs[0].transport.aborted
        service.forget_control('=control/other')
        assert _eventually(lambda: theirs[0].transport.aborted and service._lane.open_sessions() == 0)
    finally:
        service.stop()


def test_forgetting_a_row_cuts_its_open_database_sessions_before_it_returns_and_leaves_another_rows():
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    try:
        mine, theirs = (_Writer(), _Writer()), (_Writer(),)
        service._lane.track('e1', CONTROL_ID, *mine, row_id='row-A')
        service._lane.track('e1', CONTROL_ID, *theirs, row_id='row-B')

        # In effect when it returns: no waiting for the loop to get to it
        service.forget_row('row-A')
        assert all(w.transport.aborted for w in mine) and not theirs[0].transport.aborted
        assert service._lane.open_sessions() == 1
    finally:
        service.stop()


def test_forgetting_a_row_waits_for_the_proxys_loop_and_its_change_still_runs_when_the_wait_times_out(monkeypatch):
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    release = threading.Event()
    try:
        session = _Writer()
        service._lane.track('e1', CONTROL_ID, session, row_id='row-A')
        monkeypatch.setattr(service_module, '_CALL_WAIT', 0.05)
        service._core.call_soon(release.wait, 5)

        # It waits (unlike forget_control): a busy loop past the bound is the caller's TimeoutError
        with pytest.raises(TimeoutError):
            service.forget_row('row-A')
        assert not session.transport.aborted

        release.set()
        assert _eventually(lambda: session.transport.aborted)
    finally:
        release.set()
        service.stop()


def test_a_row_forget_waiting_on_a_busy_proxy_does_not_hold_up_a_control_forget(monkeypatch):
    # the independent review of R312: forget_row waits on the proxy's loop
    # from a worker thread; a forget_control (queued from the server's loop,
    # R98 item 30) must still return at once, not wait behind it on a lock
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    release = threading.Event()
    try:
        monkeypatch.setattr(service_module, '_CALL_WAIT', 5.0)
        service._core.call_soon(release.wait, 10)
        waiting = threading.Thread(target=service.forget_row, args=('row-A',), daemon=True)
        waiting.start()
        time.sleep(0.3)  # the row's forget is waiting on the loop by now

        started = time.monotonic()
        service.forget_control(CONTROL_ID)
        assert time.monotonic() - started < 1.0
        release.set()
        waiting.join(10)
        assert not waiting.is_alive()
    finally:
        release.set()
        service.stop()


def test_a_row_forget_step_that_fails_leaves_the_others_to_run_and_is_raised_after():
    # one flow failing never leaves the row's sessions or streams relaying
    class Failing:
        def forget_row(self, row_id):
            raise RuntimeError('a flow failed')

    types = [SimpleNamespace(name='gcs', token_flow=Failing()), SimpleNamespace(name='graph', token_flow=_Flow())]
    service = EgressService(holds=lambda engine, control: False, types=types, workers=1)
    closed, cut = [], []
    service._lane = SimpleNamespace(close_row=closed.append)
    service._grpc = SimpleNamespace(close_row=cut.append)
    with pytest.raises(RuntimeError):
        service.forget_row('row-A')
    assert types[1].token_flow.forgotten == ['row-A']
    assert (closed, cut) == (['row-A'], ['row-A'])


def test_a_revocation_a_control_release_and_a_row_forget_close_the_websockets_they_reach():
    # R328: a handshake key's socket is cut as the login lane's sessions and gRPC streams are
    service = EgressService(holds=lambda engine, control: False, types=[], workers=1)
    cut = []
    service._sockets = SimpleNamespace(
        close_engine=lambda key: cut.append(('engine', key)),
        close_control=lambda key: cut.append(('control', key)),
        close_row=lambda key: cut.append(('row', key)),
    )
    service.revoke_engine('e1')
    service.forget_control(CONTROL_ID)
    service.forget_row('row-A')
    assert cut == [('engine', 'e1'), ('control', CONTROL_ID), ('row', 'row-A')]


def test_a_started_service_hands_its_websocket_relay_the_cuts_it_closes(monkeypatch):
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    handed = []
    real = service_module.install_websocket_relay
    monkeypatch.setattr(
        service_module, 'install_websocket_relay', lambda app, **kw: (handed.append(kw.get('cuts')), real(app, **kw))
    )
    service.start()
    try:
        assert handed == [service._sockets] and service._sockets is not None
    finally:
        service.stop()
    assert service._sockets is None


def test_a_revocation_whose_caller_times_out_still_cuts_the_sessions_when_the_loop_runs_it(monkeypatch):
    # The proxy's loop is busy past the caller's wait: the call times out, but
    # the work it queued drops the cache AND cuts the session when it runs
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    release = threading.Event()
    try:
        session = _Writer()
        service._lane.track('e1', CONTROL_ID, session)
        forgotten = []
        monkeypatch.setattr(service._identity, 'forget_engine', forgotten.append)
        monkeypatch.setattr(service_module, '_CALL_WAIT', 0.05)
        service._core.call_soon(release.wait, 5)

        with pytest.raises(TimeoutError):
            service.revoke_engine('e1')
        assert not session.transport.aborted

        release.set()
        assert _eventually(lambda: session.transport.aborted)
        assert forgotten == ['e1']
    finally:
        release.set()
        service.stop()


def test_forgetting_a_control_returns_at_once_and_runs_before_anything_queued_after_it():
    # R98 item 30: the server's loop never waits on a busy proxy to forget a
    # control, and the order holds: the change runs, cache and sessions, ahead
    # of anything that reaches the proxy's loop once forget_control has returned
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    release = threading.Event()
    try:
        session = _Writer()
        service._lane.track('e1', CONTROL_ID, session)
        service._identity._grants[('e1', 'label', 'postgres')] = (float('inf'), SimpleNamespace(control_id=CONTROL_ID))
        service._core.call_soon(release.wait, 5)

        started = time.monotonic()
        service.forget_control(CONTROL_ID)
        assert time.monotonic() - started < 1.0
        assert not session.transport.aborted

        # queued after the forget returned: by the time it runs, the forget has
        seen = []
        service._core.call_soon(lambda: seen.append((dict(service._identity._grants), session.transport.aborted)))
        release.set()
        assert _eventually(lambda: seen)
        assert seen == [({}, True)]
    finally:
        release.set()
        service.stop()


def test_a_queued_change_that_fails_is_logged_by_its_type_alone(caplog, monkeypatch):
    # its caller has returned; the message could quote what the change held,
    # so only its type is logged, from the proxy's loop where it ran
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    try:

        def failing(kind, key):
            raise RuntimeError(f'held {key} and sk-REAL')

        monkeypatch.setattr(service, '_withdraw', failing)
        with caplog.at_level('ERROR', logger='ai.egress.service'):
            service.forget_control(CONTROL_ID)
            assert _eventually(lambda: 'RuntimeError' in caplog.text)
        assert 'sk-REAL' not in caplog.text and CONTROL_ID not in caplog.text
    finally:
        service.stop()


def _closed_by_peer(sock: socket.socket) -> bool:
    """Whether the other end closed the connection: EOF or a reset, read within 5 s, with nothing sent."""
    sock.settimeout(5)
    try:
        while True:
            data = sock.recv(4096)
            if not data:
                return True
    except (ConnectionResetError, ConnectionAbortedError):
        return True
    except socket.timeout:
        return False


@pytest.mark.parametrize('protocol', ['postgres', 'mysql'])
def test_stopping_closes_a_login_still_proving_its_engine(protocol):
    # The node connected and sent no login: its handler waits on the lane
    # until stop cancels it, and its socket closes then, well inside the
    # lane's own pre-proof timeout (PRE_PROOF_TIMEOUT, 5 s)
    service = EgressService(holds=lambda engine, control: True, types=LOGIN_TYPES, allow_private=True, workers=1)
    service.start()
    try:
        sock = socket.create_connection(('127.0.0.1', service.ports[protocol]), timeout=5)
        if protocol == 'mysql':
            assert b'rocketride-login' in sock.recv(256)
        else:
            sock.sendall(struct.pack('!II', 8, 80877103))
            assert sock.recv(1) == b'N'
        began = time.monotonic()
        service.stop()
        assert time.monotonic() - began < 2
        with sock:
            assert _closed_by_peer(sock)
    finally:
        service.stop()


def test_a_localhost_service_binds_its_login_listeners_where_the_login_client_dials():
    # Bound by name with port 0, IPv4 and IPv6 could each get a port of their
    # own; the login client dials 127.0.0.1 for localhost (hostaddr), so that
    # is where the published port must listen
    service = EgressService(
        holds=lambda engine, control: True, types=LOGIN_TYPES, host='localhost', allow_private=True, workers=1
    )
    service.start()
    try:
        endpoints = _endpoints(service, 'token')
        value = service.credential_value(CONTROL_ID, 'db_node', 'postgres', ('write',))
        params = db_params(endpoints, value, 'db')
        assert (params['host'], params['hostaddr']) == ('localhost', '127.0.0.1')
        with socket.create_connection((params['hostaddr'], params['port']), timeout=5) as sock:
            sock.sendall(struct.pack('!II', 8, 80877103))
            assert sock.recv(1) == b'N'
        # A MySQL driver dials the name: whichever address answers is the listener
        value = service.credential_value(CONTROL_ID, 'db_node', 'mysql', ('write',))
        with socket.create_connection((value['host'], value['port']), timeout=5) as sock:
            assert b'8.0.40-rocketride-login' in sock.recv(256)
        assert {listener.host for listener in service._core.listeners if listener.name in ('postgres', 'mysql')} == {
            '127.0.0.1'
        }
    finally:
        service.stop()
