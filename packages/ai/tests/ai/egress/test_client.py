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
Tests for ai.egress.client: what an engine's clients are built with.

The end-to-end case builds a client exactly as a base class would and sends it
through a real relay to a stand-in provider, so the hooks are checked against
the proxy that reads them.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
import requests
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from ai.connections.upstream import create_upstream_client
from ai.egress.client import (
    PLACEHOLDER_KEY,
    Credential,
    EgressAuth,
    EgressConfigError,
    EgressRequestsAuth,
    ProxyEndpoints,
    async_http_client,
    credential,
    current_binding,
    db_connect,
    db_url,
    http_client,
    login_with_binding,
    proxy_refusal,
    proxy_refusal_reason,
    sent_binding,
    set_binding_source,
    shared_ssl_context,
    sqlalchemy_login_hook,
)
from ai.egress.core import ProxyCore
from ai.egress.http_relay import create_http_app
from ai.egress.identity import EngineRef, Grant, IdentityError
from ai.egress.label import NO_BINDING

from .types_fixture import bearer, types_of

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


def test_the_task_files_section_is_read():
    endpoints = ProxyEndpoints.from_task_file(_section())
    assert endpoints.address('connect') == '127.0.0.1:7489'
    assert endpoints.scheme == 'http'
    assert TOKEN not in repr(endpoints)


def test_an_ipv6_host_is_bracketed():
    endpoints = ProxyEndpoints.from_task_file(_section(host='fd00::5'))
    assert endpoints.address('http') == '[fd00::5]:7480'


@pytest.mark.parametrize(
    'overrides',
    [
        {'runtime': 'vm'},
        {'host': ''},
        {'token': ''},
        {'ports': {'nope': 1}},
        {'ports': {'http': 0}},
        {'ports': ['http']},  # not a mapping: dict() raises ValueError
        {'runtime': 'k8s'},  # k8s needs its CA
        {'ca': '/etc/ca.pem'},  # and only k8s has one
    ],
)
def test_a_section_that_cannot_be_used_is_refused(overrides):
    with pytest.raises(EgressConfigError):
        ProxyEndpoints.from_task_file(_section(**overrides))


def test_a_missing_field_is_refused():
    section = _section()
    del section['ports']
    with pytest.raises(EgressConfigError, match='ports'):
        ProxyEndpoints.from_task_file(section)


def test_k8s_uses_tls_with_its_ca():
    endpoints = ProxyEndpoints.from_task_file(_section(runtime='k8s', ca='/etc/rr/egress-ca.pem'))
    assert endpoints.scheme == 'https'


def test_an_unknown_listener_is_refused():
    with pytest.raises(EgressConfigError):
        ProxyEndpoints.from_task_file(_section()).address('mongo')


def test_a_credential_carries_the_url_and_the_label():
    cred = credential(ProxyEndpoints.from_task_file(_section()), _account(), ['read'])
    assert cred.url == 'http://127.0.0.1:7480/h/openai/v1'
    assert cred.key == f'{HEX}~work~read'
    assert cred.headers() == {'x-rr-credential': f'{HEX}~work~read', 'x-rr-engine': TOKEN}
    assert TOKEN not in repr(cred)


def test_a_credential_names_the_connection_it_runs_on_when_the_server_did():
    # R377: a node keys its own state by it; a value without one gives none
    assert credential(ProxyEndpoints.from_task_file(_section()), _account(connection='0' * 31 + 'a')).connection == (
        '0' * 31 + 'a'
    )
    assert credential(ProxyEndpoints.from_task_file(_section()), _account()).connection == ''


def test_a_credential_carries_what_its_node_keys_state_by_when_it_declares_a_carry_and_never_shows_it():
    # R379: the digest the server computed; none declared (or not text), none; never in the repr.
    # Not a run of HEX, which the credential's url carries in its label and so its repr shows
    digest = 'fedcba9876543210'
    carried = credential(ProxyEndpoints.from_task_file(_section()), _account(carry=digest))
    assert carried.carry == digest
    # The repr shows the url's label (HEX), and never the digest
    assert HEX in repr(carried) and digest not in repr(carried)
    assert credential(ProxyEndpoints.from_task_file(_section()), _account()).carry == ''
    assert credential(ProxyEndpoints.from_task_file(_section()), _account(carry=7)).carry == ''


def test_a_url_secret_gets_the_label_filled_in():
    cred = credential(
        ProxyEndpoints.from_task_file(_section()), _account(url='http://127.0.0.1:7480/h/slack/hook/{label}')
    )
    assert cred.url == f'http://127.0.0.1:7480/h/slack/hook/{HEX}~work~'


@pytest.mark.parametrize('missing', ['control', 'node', 'url'])
def test_a_resolved_value_without_a_field_is_refused(missing):
    value = _account()
    del value[missing]
    with pytest.raises(EgressConfigError):
        credential(ProxyEndpoints.from_task_file(_section()), value)


def test_every_client_shares_one_tls_context():
    endpoints = ProxyEndpoints.from_task_file(_section())
    a = credential(endpoints, _account())
    b = credential(endpoints, _account(account='other'))
    assert a.verify is b.verify is shared_ssl_context()


def _context_settings(context):
    """Every setting a context exposes as a readable, non-callable attribute, by name."""
    import inspect
    import ssl

    # Python-level properties (verify_mode) and C-level getsets (check_hostname) alike
    names = [
        name
        for name in dir(ssl.SSLContext)
        if not name.startswith('_') and inspect.isdatadescriptor(inspect.getattr_static(ssl.SSLContext, name))
    ]
    settings = {}
    for name in names:
        try:
            settings[name] = getattr(context, name)
        except (AttributeError, ValueError, NotImplementedError):
            continue
    return settings


def test_the_shared_context_verifies_as_the_default_context_does():
    # pinning ALPN changes nothing else: every setting the factory gives a
    # client context, on whichever Python runs this (3.13+ adds verify flags)
    import ssl

    shared, default = shared_ssl_context(), ssl.create_default_context()
    settings = _context_settings(default)
    assert {'verify_mode', 'check_hostname', 'verify_flags', 'options', 'minimum_version'} <= set(settings)
    assert _context_settings(shared) == settings
    assert shared.check_hostname is True and shared.verify_mode == ssl.CERT_REQUIRED
    # ... and the same CA certificates, loaded as the factory loads them
    assert shared.cert_store_stats() == default.cert_store_stats()
    assert shared.get_ca_certs() == default.get_ca_certs()


def test_a_factorys_stricter_verify_flags_are_kept(monkeypatch):
    # a Python whose factory verifies more strictly (3.13: partial chains
    # and strict X.509) gives the shared context the same flags
    import ssl

    from ai.egress import client as egress_client

    real = ssl.create_default_context

    def stricter(*args, **kwargs):
        context = real(*args, **kwargs)
        context.verify_flags |= ssl.VERIFY_X509_STRICT | getattr(ssl, 'VERIFY_X509_PARTIAL_CHAIN', 0)
        return context

    monkeypatch.setattr(ssl, 'create_default_context', stricter)
    context = egress_client._new_shared_context()
    assert context.verify_flags == stricter().verify_flags
    assert context.verify_flags & ssl.VERIFY_X509_STRICT


@pytest.mark.parametrize('flags', [{'http2': True}, {'http1': False, 'http2': True}, {'http1': False}])
def test_a_client_on_the_shared_context_refuses_http2_rather_than_falling_back_silently(flags):
    from ai.egress import client as egress_client

    endpoints = ProxyEndpoints.from_task_file(_section())
    cred = Credential('http://127.0.0.1:1/h/x', 'label', shared_ssl_context(), TOKEN)
    for build, args in (
        (egress_client.open_egress_client, (endpoints,)),
        (egress_client.async_open_egress_client, (endpoints,)),
        (egress_client.http_client, (cred,)),
        (egress_client.async_http_client, (cred,)),
    ):
        with pytest.raises(EgressConfigError, match='pinned to HTTP/1.1'):
            build(*args, **flags)
    # HTTP/1.1, said or not, is built as before
    egress_client.open_egress_client(endpoints, http1=True, http2=False).close()


def _tls_server_offering_h2(tmp_path):
    """A TLS server on loopback that offers h2 and http/1.1 and reports what each handshake selected."""
    import datetime
    import ipaddress
    import socket
    import ssl
    import threading

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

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
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # TLS 1.2, where the server's handshake ends before the client's: under
    # 1.3 a client that closes at once can reset the socket while the server
    # still writes its session tickets, failing a handshake that chose fine
    server_context.maximum_version = ssl.TLSVersion.TLSv1_2
    server_context.load_cert_chain(cert_file, key_file)
    server_context.set_alpn_protocols(['h2', 'http/1.1'])
    listener = socket.create_server(('127.0.0.1', 0))
    selected = []

    def serve():
        while True:
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            # the selection is recorded once the handshake is done; how the
            # client then closes (a reset, no close_notify) is not judged
            raw.settimeout(10)
            try:
                tls = server_context.wrap_socket(raw, server_side=True)
            except (OSError, ssl.SSLError):
                selected.append('failed')
                raw.close()
                continue
            selected.append(tls.selected_alpn_protocol())
            try:
                tls.close()
            except (OSError, ssl.SSLError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    return listener, str(cert_file), selected


def test_an_http2_clients_alpn_list_never_reaches_the_shared_contexts_handshakes(tmp_path):
    # R98 item 34: httpcore sets the ALPN list on the context at every TLS
    # connect; an HTTP/2 client's list on the shared context must not be what
    # another client's handshake offers, so every handshake selects http/1.1
    import socket
    import time

    listener, ca, selected = _tls_server_offering_h2(tmp_path)
    try:
        context = shared_ssl_context(ca)
        # what httpcore does for an HTTP/2 client, then a handshake on the context
        context.set_alpn_protocols(['http/1.1', 'h2'])
        port = listener.getsockname()[1]
        with socket.create_connection(('127.0.0.1', port), timeout=10) as raw:
            with context.wrap_socket(raw, server_hostname='127.0.0.1') as tls:
                assert tls.selected_alpn_protocol() == 'http/1.1'
        # and through httpcore itself: an HTTP/2 httpx client on the shared context
        with httpx.Client(verify=context, http2=True, trust_env=False, timeout=10) as client:
            with pytest.raises(httpx.HTTPError):
                # the stand-in answers no request; the handshake is what is judged
                client.get(f'https://127.0.0.1:{port}/')
        # the server records each handshake after the client's own: wait for both
        deadline = time.monotonic() + 10
        while len(selected) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        listener.close()
    assert selected[:2] == ['http/1.1', 'http/1.1']


def test_a_database_url_never_carries_a_password():
    url = db_url(ProxyEndpoints.from_task_file(_section()), _account(), 'sales db', ['read'])
    assert url == f'postgresql+psycopg2://{HEX}~work~read@127.0.0.1:7481/sales%20db'
    assert ':' not in url.split('://', 1)[1].split('@', 1)[0]
    assert TOKEN not in url


def test_a_login_types_url_logs_in_as_its_type_and_label():
    """E6: a login type's value names its protocol and the login user <type>/<label>, whose "/" is escaped."""
    login = _account(user=f'postgres/{HEX}~db~write', protocol='postgres', type='postgres', port=7483)
    url = db_url(ProxyEndpoints.from_task_file(_section()), login, 'sales', ['write'])
    assert url == f'postgresql+psycopg2://postgres%2F{HEX}~db~write@127.0.0.1:7483/sales'
    assert TOKEN not in url


def test_the_token_is_the_password_under_spawn_only():
    hook = sqlalchemy_login_hook(ProxyEndpoints.from_task_file(_section()))
    params = {'user': 'x'}
    hook(None, None, (), params)
    assert params['password'] == TOKEN
    # under docker and k8s the one listener still names the binding part, and sends no password and no token
    for runtime, ca in (('docker', None), ('k8s', '/etc/ca.pem')):
        hook = sqlalchemy_login_hook(ProxyEndpoints.from_task_file(_section(runtime=runtime, ca=ca)))
        params = {'user': 'x'}
        hook(None, None, (), params)
        assert params == {'user': f'x/{NO_BINDING}'}
        assert TOKEN not in repr(params)


def test_the_httpx_hook_adds_both_headers_to_every_request_for_the_proxy_only():
    seen = []

    def handler(request):
        seen.append(dict(request.headers))
        return httpx.Response(200)

    cred = credential(ProxyEndpoints.from_task_file(_section()), _account())
    with httpx.Client(transport=httpx.MockTransport(handler), auth=EgressAuth(cred)) as client:
        client.get('http://127.0.0.1:7480/h/openai/v1/models', headers={'authorization': f'Bearer {PLACEHOLDER_KEY}'})
        client.get('http://127.0.0.1:7480/h/openai/v1/models')
        client.get('http://127.0.0.1:7481/elsewhere')  # another port is another origin
    assert [h.get('x-rr-credential') for h in seen] == [cred.key, cred.key, None]
    assert [h.get('x-rr-engine') for h in seen] == [TOKEN, TOKEN, None]


def test_the_requests_hook_adds_both_headers_for_the_proxy_only():
    cred = credential(ProxyEndpoints.from_task_file(_section()), _account())
    auth = EgressRequestsAuth(cred)
    prepared = requests.Request('GET', 'http://127.0.0.1:7480/h/openai/v1/models', auth=auth).prepare()
    assert prepared.headers['x-rr-credential'] == cred.key
    assert prepared.headers['x-rr-engine'] == TOKEN
    elsewhere = requests.Request('GET', 'https://elsewhere.example/x', auth=auth).prepare()
    assert 'x-rr-credential' not in elsewhere.headers
    assert 'x-rr-engine' not in elsewhere.headers


# ==== The binding (R396): every request names the request it is made for ==============

BINDING = 'a' * 32


@pytest.fixture
def bound():
    """A binding source that answers what the test sets in ``current['binding']``, removed after the test."""
    current = {'binding': BINDING}
    set_binding_source(lambda: current['binding'])
    try:
        yield current
    finally:
        set_binding_source(None)


def test_the_httpx_hook_names_the_binding_current_as_each_request_is_sent(bound):
    # One client, built once (as in beginGlobal), serves requests of
    # different bindings: the hook reads the binding per request, never at build
    seen = []

    def handler(request):
        seen.append(dict(request.headers))
        return httpx.Response(200)

    cred = credential(ProxyEndpoints.from_task_file(_section()), _account())
    with httpx.Client(transport=httpx.MockTransport(handler), auth=EgressAuth(cred)) as client:
        client.get('http://127.0.0.1:7480/h/openai/v1/models')
        bound['binding'] = 'b' * 32
        client.get('http://127.0.0.1:7480/h/openai/v1/models')
        bound['binding'] = ''
        # a binding the node set itself is replaced by the explicit none where no request is current (R396):
        # a hooked request always names a binding part, so it is never taken for an unhooked one
        client.get('http://127.0.0.1:7480/h/openai/v1/models', headers={'x-rr-binding': 'forged'})
        client.get('http://127.0.0.1:7480/h/openai/v1/models')
        bound['binding'] = BINDING
        client.get('http://127.0.0.1:7481/elsewhere')  # another origin never gets it
    assert [h.get('x-rr-binding') for h in seen] == [BINDING, 'b' * 32, NO_BINDING, NO_BINDING, None]


def test_the_requests_hook_names_the_binding_for_the_proxy_only(bound):
    auth = EgressRequestsAuth(credential(ProxyEndpoints.from_task_file(_section()), _account()))
    prepared = requests.Request('GET', 'http://127.0.0.1:7480/h/openai/v1/models', auth=auth).prepare()
    assert prepared.headers['x-rr-binding'] == BINDING
    elsewhere = requests.Request('GET', 'https://elsewhere.example/x', auth=auth).prepare()
    assert 'x-rr-binding' not in elsewhere.headers


def test_no_binding_source_names_the_explicit_none():
    # Failing first: the hook used to send no binding part at all, which the proxy now reads as unhooked
    set_binding_source(None)
    assert current_binding() == ''
    assert sent_binding() == NO_BINDING
    auth = EgressRequestsAuth(credential(ProxyEndpoints.from_task_file(_section()), _account()))
    prepared = requests.Request('GET', 'http://127.0.0.1:7480/h/openai/v1/models', auth=auth).prepare()
    assert prepared.headers['x-rr-binding'] == NO_BINDING


def test_the_sent_binding_is_the_current_one_when_there_is_one(bound):
    # the pair of the test above
    assert sent_binding() == BINDING
    bound['binding'] = ''
    assert sent_binding() == NO_BINDING


def test_credential_headers_carry_no_binding_part():
    # Static headers (an SDK's default headers) cannot name each request's binding: unhooked by design
    assert 'x-rr-binding' not in credential(ProxyEndpoints.from_task_file(_section()), _account()).headers()


def test_a_binding_source_that_fails_names_no_binding():
    def broken():
        raise RuntimeError('no metrics yet')

    set_binding_source(broken)
    try:
        assert current_binding() == ''
        assert sent_binding() == NO_BINDING
    finally:
        set_binding_source(None)


def test_the_login_lane_user_names_the_binding_as_each_connection_opens(bound):
    # db_connect: the raw driver's user is <type>/<label>/<binding>
    login = _account(user=f'postgres/{HEX}~db~write', protocol='postgres', type='postgres', port=7483)
    endpoints = ProxyEndpoints.from_task_file(_section())
    opened = []
    db_connect(endpoints, login, lambda **kwargs: opened.append(kwargs), 'sales')
    bound['binding'] = ''
    db_connect(endpoints, login, lambda **kwargs: opened.append(kwargs), 'sales')
    # outside a request the user names the explicit none, never no part (R396): <type>/<label> is an unhooked login
    assert [kwargs['user'] for kwargs in opened] == [
        f'postgres/{HEX}~db~write/{BINDING}',
        f'postgres/{HEX}~db~write/{NO_BINDING}',
    ]

    # db_engine's do_connect listener does the same for each connection the engine opens
    hook = sqlalchemy_login_hook(endpoints)
    bound['binding'] = BINDING
    params = {'user': f'postgres/{HEX}~db~write'}
    hook(None, None, (), params)
    assert params['user'] == f'postgres/{HEX}~db~write/{BINDING}'
    bound['binding'] = ''
    params = {'user': f'postgres/{HEX}~db~write'}
    hook(None, None, (), params)
    assert params['user'] == f'postgres/{HEX}~db~write/{NO_BINDING}'


def test_login_with_binding_always_names_a_binding_part(bound):
    assert login_with_binding('postgres/x') == f'postgres/x/{BINDING}'
    bound['binding'] = ''
    assert login_with_binding('postgres/x') == f'postgres/x/{NO_BINDING}'


def test_a_bare_db_url_names_no_binding_part():
    # docs only, no behaviour change: an engine built from db_url() is unhooked, its login <type>/<label>
    login = _account(user=f'postgres/{HEX}~db~write', protocol='postgres', type='postgres', port=7483)
    url = db_url(ProxyEndpoints.from_task_file(_section()), login, 'sales')
    assert url.startswith(f'postgresql+psycopg2://postgres%2F{HEX}~db~write@')


@pytest.fixture(scope='module')
def origins():
    """
    Two local origins: a stand-in for the proxy that answers with redirects,
    and another server, on another port, that reports the headers it was sent.
    """
    core = ProxyCore(workers=2, name='egress-redirect-test')
    core.start()
    try:
        elsewhere_app = FastAPI()

        @elsewhere_app.get('/landing')
        async def landing(request: Request):
            return JSONResponse({'origin': 'elsewhere', 'headers': dict(request.headers)})

        elsewhere = core.add_http_app('elsewhere', elsewhere_app, '127.0.0.1')
        proxy_app = FastAPI()

        @proxy_app.get('/h/openai/v1/away')
        async def away():
            return Response(status_code=302, headers={'location': f'http://127.0.0.1:{elsewhere.port}/landing'})

        @proxy_app.get('/h/openai/v1/here')
        async def here():
            return Response(status_code=302, headers={'location': '/h/openai/v1/seen'})

        @proxy_app.get('/h/openai/v1/seen')
        async def seen(request: Request):
            return JSONResponse({'origin': 'proxy', 'headers': dict(request.headers)})

        proxy = core.add_http_app('http', proxy_app, '127.0.0.1')
        endpoints = ProxyEndpoints.from_task_file(_section(ports={'http': proxy.port}))
        yield credential(endpoints, _account(url=f'http://127.0.0.1:{proxy.port}/h/openai/v1'))
    finally:
        core.stop()


def _follow(cred, client_kind, path):
    """Follow a redirect from the stand-in proxy with one kind of client; what the last hop reported."""
    if client_kind == 'httpx':
        hops = []
        with http_client(cred, follow_redirects=True, event_hooks={'request': [hops.append]}) as client:
            landed = client.get(path).json()
        assert len(hops) == 2  # a caller's own hook still runs, on both hops
        return landed
    if client_kind == 'httpx-async':

        async def follow():
            async with async_http_client(cred, follow_redirects=True) as client:
                return (await client.get(path)).json()

        return asyncio.run(follow())
    with requests.Session() as session:
        session.trust_env = False
        session.auth = EgressRequestsAuth(cred)
        return session.get(f'{cred.url}{path}', timeout=10).json()


@pytest.mark.parametrize('client_kind', ['httpx', 'httpx-async', 'requests'])
def test_a_redirect_off_the_proxy_carries_neither_header(origins, client_kind, bound):
    landed = _follow(origins, client_kind, '/away')
    assert landed['origin'] == 'elsewhere'
    assert 'x-rr-credential' not in landed['headers']
    assert 'x-rr-engine' not in landed['headers']
    # nor the binding (R396)
    assert 'x-rr-binding' not in landed['headers']


@pytest.mark.parametrize('client_kind', ['httpx', 'httpx-async', 'requests'])
def test_a_redirect_on_the_proxy_keeps_both_headers(origins, client_kind, bound):
    landed = _follow(origins, client_kind, '/here')
    assert landed['origin'] == 'proxy'
    assert landed['headers']['x-rr-credential'] == origins.key
    assert landed['headers']['x-rr-engine'] == TOKEN
    assert landed['headers']['x-rr-binding'] == BINDING


def test_a_client_built_as_a_base_class_would_reaches_the_provider_with_the_real_key(monkeypatch):
    # The engine's HTTPS_PROXY names some proxy (the server's own, inherited, today;
    # the CONNECT listener after R77); a client aimed at the proxy itself must ignore it
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:9')
    monkeypatch.setenv('HTTP_PROXY', 'http://127.0.0.1:9')

    core = ProxyCore(workers=2, name='egress-client-test')
    core.start()
    try:
        upstream_app = FastAPI()

        @upstream_app.get('/v1/models')
        async def models(request: Request):
            return JSONResponse({'authorization': request.headers.get('authorization')})

        upstream = core.add_http_app('upstream', upstream_app, '127.0.0.1')

        class Identity:
            async def engine_for(self, token, peer):
                if token != TOKEN:
                    raise IdentityError(401, 'unknown_engine', 'no')
                return EngineRef('e1')

            async def grant(self, engine, label, provider):
                return Grant(
                    label.control_id,
                    label.account,
                    provider,
                    f'http://127.0.0.1:{upstream.port}',
                    {'apikey': 'sk-REAL'},
                )

        async def make_client():
            return create_upstream_client(http2=False)

        upstream_client = core.call(make_client(), 5)
        relay = create_http_app(
            identity=Identity(),
            types=types_of(openai=bearer()),
            client=upstream_client,
        )
        proxy = core.add_http_app('http', relay, '127.0.0.1')

        endpoints = ProxyEndpoints.from_task_file(_section(ports={'http': proxy.port}))
        cred = credential(endpoints, _account(url=f'http://127.0.0.1:{proxy.port}/h/openai/v1'))
        with http_client(cred) as client:
            response = client.get('/models', headers={'authorization': f'Bearer {PLACEHOLDER_KEY}'})
        assert response.json() == {'authorization': 'Bearer sk-REAL'}
        core.call(upstream_client.aclose(), 5)
    finally:
        core.stop()


# ==== The proxy's own refusals, read by a node (R344) ===============================


def test_proxy_refusal_reads_the_proxys_sentence_and_nothing_from_a_provider():
    refused = {'x-rr-proxy': 'refused'}
    assert (
        proxy_refusal(httpx.Response(403, headers=refused, json={'error': 'request_not_allowed', 'message': 'no.'}))
        == 'no.'
    )
    # the code when there is no sentence; the status when the body is no JSON
    assert proxy_refusal(httpx.Response(403, headers=refused, json={'error': 'request_not_allowed'})) == (
        'request_not_allowed'
    )
    assert proxy_refusal(httpx.Response(502, headers=refused, content=b'<html>')) == (
        'the egress proxy refused the request (HTTP 502)'
    )
    # a provider's own answer, even one shaped like the proxy's, is not the proxy's
    assert proxy_refusal(httpx.Response(403, json={'error': 'x', 'message': 'provider says no'})) is None
    assert proxy_refusal(None) is None


def test_a_destination_refusals_stable_code_is_read_from_the_body_or_the_header_and_nothing_else():
    # R493: a node branches on the code, never on the sentence's words
    refused = {'x-rr-proxy': 'refused'}
    body = {'error': 'destination_refused', 'message': 'echo: ...', 'reason': 'plain_http_public'}
    assert proxy_refusal_reason(httpx.Response(403, headers=refused, json=body)) == 'plain_http_public'
    # an answer with no body (a HEAD's): the header carries it
    head = httpx.Response(403, headers={**refused, 'x-rr-proxy-reason': 'loopback_address'})
    assert proxy_refusal_reason(head) == 'loopback_address'
    # a refusal that is not a destination's carries none; a provider's answer is never the proxy's
    assert proxy_refusal_reason(httpx.Response(403, headers=refused, json={'error': 'request_not_allowed'})) is None
    assert proxy_refusal_reason(httpx.Response(403, json=body)) is None
    assert proxy_refusal_reason(None) is None


def test_proxy_refusal_reads_the_header_of_an_answer_with_no_body():
    # A HEAD's answer has no body: the proxy carries "<code>: <sentence>" in x-rr-proxy-error too
    head = httpx.Response(
        403,
        headers={
            'x-rr-proxy': 'refused',
            'x-rr-proxy-error': 'request_not_allowed: The s3 credential does not allow this request',
        },
        request=httpx.Request('HEAD', 'http://127.0.0.1:7480/h/s3/bucket/a.txt'),
    )
    assert proxy_refusal(head) == 'The s3 credential does not allow this request'
    # a header with no sentence gives its code; the body's sentence wins over the header
    code_only = httpx.Response(403, headers={'x-rr-proxy': 'refused', 'x-rr-proxy-error': 'request_not_allowed'})
    assert proxy_refusal(code_only) == 'request_not_allowed'
    both = httpx.Response(
        403,
        headers={'x-rr-proxy': 'refused', 'x-rr-proxy-error': 'x: header'},
        json={'error': 'x', 'message': 'body'},
    )
    assert proxy_refusal(both) == 'body'
    # no body and no header: the status
    bare = httpx.Response(504, headers={'x-rr-proxy': 'refused'})
    assert proxy_refusal(bare) == 'the egress proxy refused the request (HTTP 504)'


def test_proxy_refusal_folds_and_bounds_the_sentence():
    long = 'word ' * 300
    text = proxy_refusal(httpx.Response(403, headers={'x-rr-proxy': 'refused'}, json={'message': 'a\nb  ' + long}))
    assert text.startswith('a b word') and len(text) == 500 and text.endswith('…') and '\n' not in text
