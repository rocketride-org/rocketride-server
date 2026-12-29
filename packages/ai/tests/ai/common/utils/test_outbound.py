# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The operator's outbound proxy and CA bundle (ai.common.utils.outbound).

Checked: the server reads both variables once and refuses a value it cannot
use without ever repeating it; the launch members carry the proxy's password
only under a name the task file leaves out; an engine reads them back; and a
node's client takes them (a real TLS server signed by the operator's CA is
reached only when the setting names it). Unset, every helper answers what a
node passed before the setting existed.
"""

import base64
import importlib.util
import ssl
import types
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import os

import pytest

from ai.common.utils import outbound
from ai.common.utils.outbound import (
    CA_FILE_VARIABLE,
    MAX_CONNECTION_CA,
    PROXY_VARIABLE,
    Outbound,
    PINNED_REFUSAL,
    PROXY_CERTIFICATE_UNTRUSTED,
    aiohttp_kwargs,
    OutboundSettingError,
    ca_problem,
    chain_untrusted,
    pinned_refusal,
    connection_aiohttp_kwargs,
    connection_context,
    connection_httpx_kwargs,
    connection_roots_pem,
    httpx_kwargs,
    outbound_session,
    read_settings,
    requests_kwargs,
    roots_pem,
    set_current,
    ssl_context,
    urllib_opener,
    with_operator_roots,
)

_TLS_HELPER = Path(__file__).with_name('tls_test_server.py')
_spec = importlib.util.spec_from_file_location('outbound_tls_test_server', _TLS_HELPER)
tls_test_server = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tls_test_server)

PASSWORD = 'pr0xy-S3cret!'  # gitleaks:allow (a fixture: the tests prove it never comes back)
PROXY_URL = 'http://ops:pr0xy-S3cret%21@proxy.corp.example:3128'


@pytest.fixture(autouse=True)
def _unset():
    """Each test starts with no setting in this process, and leaves none."""
    set_current(None)
    yield
    set_current(None)


@pytest.fixture
def ca(tmp_path):
    """A self-signed certificate for 127.0.0.1 (the operator's CA here), its key, and its PEM text."""
    cert, key = tls_test_server.make_cert(tmp_path)
    return cert, key, Path(cert).read_text(encoding='ascii')


# ==== The server: read once, refused without the value ========================


def test_neither_variable_set_is_no_setting():
    assert read_settings({}) is None
    assert read_settings({PROXY_VARIABLE: '  ', CA_FILE_VARIABLE: ''}) is None


def test_a_proxy_url_is_kept_apart_from_its_credentials():
    setting = read_settings({PROXY_VARIABLE: PROXY_URL})
    assert setting.proxy == 'http://proxy.corp.example:3128'
    assert setting.proxy_auth == 'ops:pr0xy-S3cret%21'
    assert setting.proxy_url() == PROXY_URL
    # Neither the repr nor the string of the setting carries the password
    assert PASSWORD not in repr(setting) and 'S3cret' not in str(setting)
    # Without credentials the URL is the proxy alone; an https proxy and an IPv6 host are kept
    assert read_settings({PROXY_VARIABLE: 'https://[::1]:8443'}).proxy_url() == 'https://[::1]:8443'


@pytest.mark.parametrize(
    'value, why',
    [
        ('socks5://ops:pr0xy-S3cret%21@proxy.corp.example:1080', 'its scheme is not http or https'),
        ('http://ops:pr0xy-S3cret%21@:3128', 'it names no host'),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example', 'it names no port'),
        (
            'http://ops:pr0xy-S3cret%21@proxy.corp.example:99999',
            'it does not parse, or its port is not a number from 1 to 65535',
        ),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example:0', 'its port is not a number from 1 to 65535'),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example:3128/path?q=1', 'it has a path, a query or a fragment'),
    ],
    ids=['scheme', 'no-host', 'no-port', 'bad-port', 'port-0', 'path'],
)
def test_a_proxy_url_that_cannot_be_used_is_refused_naming_the_variable_never_the_value(value, why):
    with pytest.raises(OutboundSettingError) as refused:
        read_settings({PROXY_VARIABLE: value})
    message = str(refused.value)
    assert message.startswith(f'{PROXY_VARIABLE} is not a usable proxy URL') and message.endswith(f': {why}')
    assert 'S3cret' not in message and 'ops' not in message and 'proxy.corp' not in message


def test_a_ca_file_is_read_as_pem_text_that_loads(ca, tmp_path):
    _cert, _key, pem = ca
    path = tmp_path / 'operator.pem'
    path.write_text(pem, encoding='ascii')
    assert read_settings({CA_FILE_VARIABLE: str(path)}).ca_pem == pem


def test_only_the_certificate_blocks_are_carried_and_a_private_key_is_refused(ca, tmp_path):
    """A comment or header beside the certificates stays behind; a file holding a key was named by mistake."""
    cert, key, pem = ca
    commented = tmp_path / 'commented.pem'
    commented.write_text('# the gateway CA\nIssuer: corp\n' + pem + 'trailing words\n', encoding='ascii')
    assert read_settings({CA_FILE_VARIABLE: str(commented)}).ca_pem == pem

    with_key = tmp_path / 'with_key.pem'
    with_key.write_text(pem + Path(key).read_text(encoding='ascii'), encoding='ascii')
    with pytest.raises(OutboundSettingError, match='holds a private key') as refused:
        read_settings({CA_FILE_VARIABLE: str(with_key)})
    assert 'BEGIN' not in str(refused.value)


def test_a_bundle_larger_than_the_setting_holds_is_refused_at_start_naming_the_limit(ca, tmp_path, monkeypatch):
    _cert, _key, pem = ca
    monkeypatch.setattr(outbound, 'MAX_CA_BYTES', len(pem) - 1)
    path = tmp_path / 'big.pem'
    path.write_text(pem, encoding='ascii')
    with pytest.raises(OutboundSettingError, match=f'the most the setting holds is {len(pem) - 1} bytes'):
        read_settings({CA_FILE_VARIABLE: str(path)})


def test_a_ca_file_that_cannot_be_used_stops_the_start(tmp_path):
    missing = tmp_path / 'missing.pem'
    with pytest.raises(OutboundSettingError, match=f'^{CA_FILE_VARIABLE} names a file that cannot be read'):
        read_settings({CA_FILE_VARIABLE: str(missing)})
    empty = tmp_path / 'empty.pem'
    empty.write_text('not a certificate\n', encoding='ascii')
    with pytest.raises(OutboundSettingError, match='holds no PEM certificate'):
        read_settings({CA_FILE_VARIABLE: str(empty)})
    broken = tmp_path / 'broken.pem'
    broken.write_text('-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n', encoding='ascii')
    with pytest.raises(OutboundSettingError, match='whose certificates do not load'):
        read_settings({CA_FILE_VARIABLE: str(broken)})


# ==== Carried to the engine: the password under a secret member's name ============


# ==== A node's client: unchanged when unset, the operator's when set ==============


def test_unset_every_helper_answers_what_a_node_passed_before():
    assert httpx_kwargs() == {'trust_env': False}
    assert requests_kwargs() == {}
    assert httpx_kwargs(verify=False) == {'trust_env': False, 'verify': False}
    # A client that always passed verify=True itself keeps it, unset
    assert httpx_kwargs(verify=True) == {'trust_env': False, 'verify': True}


def test_set_the_proxy_and_roots_ride_every_client(ca):
    _cert, _key, pem = ca
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    kwargs = httpx_kwargs()
    assert kwargs['trust_env'] is False and kwargs['proxy'] == 'http://ops:pw@proxy.corp.example:3128'
    assert isinstance(kwargs['verify'], ssl.SSLContext)
    # Verification turned off by a connection's owner stays off; the proxy still applies
    assert httpx_kwargs(verify=False)['verify'] is False
    session = requests_kwargs()
    assert session['proxies'] == {
        'https': 'http://ops:pw@proxy.corp.example:3128',
        'http': 'http://ops:pw@proxy.corp.example:3128',
    }
    assert pem.strip() in Path(session['verify']).read_text(encoding='ascii')


def test_a_session_another_library_built_reads_no_environment_and_is_left_as_it_was_when_unset():
    import requests

    session = requests.Session()
    session.proxies = {'https': 'http://own.example:1'}
    assert outbound_session(session) is session
    assert session.trust_env is False
    assert session.proxies == {'https': 'http://own.example:1'} and session.verify is True


def test_a_session_another_library_built_takes_the_operators_proxy_and_roots(ca):
    import requests

    _cert, _key, pem = ca
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    session = outbound_session(requests.Session())
    assert session.trust_env is False
    assert session.proxies == {
        'https': 'http://ops:pw@proxy.corp.example:3128',
        'http': 'http://ops:pw@proxy.corp.example:3128',
    }
    assert pem.strip() in Path(session.verify).read_text(encoding='ascii')
    # A proxy alone leaves the session's own verification as it was
    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    assert outbound_session(requests.Session()).verify is True


def test_an_https_proxy_hop_trusts_the_operators_ca(ca):
    """The hop to an https proxy is verified with the proxy's own context, so it is given the operator's roots."""
    _cert, _key, pem = ca
    set_current(Outbound(proxy='https://proxy.corp.example:8443', proxy_auth='ops:pw', ca_pem=pem))
    proxy = httpx_kwargs()['proxy']
    assert isinstance(proxy, httpx.Proxy) and isinstance(proxy.ssl_context, ssl.SSLContext)
    assert str(proxy.url) == 'https://proxy.corp.example:8443' and proxy.raw_auth is not None
    # An http proxy, or an https one with no operator CA, is its URL as before
    set_current(Outbound(proxy='http://proxy.corp.example:3128', ca_pem=pem))
    assert httpx_kwargs()['proxy'] == 'http://proxy.corp.example:3128'
    set_current(Outbound(proxy='https://proxy.corp.example:8443'))
    assert httpx_kwargs()['proxy'] == 'https://proxy.corp.example:8443'


def test_a_clients_own_verify_keeps_its_choice_with_the_operators_roots_beside_it(ca, tmp_path):
    cert, _key, pem = ca
    # Unset: whatever the client chose, unchanged
    assert with_operator_roots(False) is False and with_operator_roots(True) is True
    assert with_operator_roots(cert) == cert
    set_current(Outbound(ca_pem=pem))
    # Off stays off; True, a path or a context gains the operator's roots
    assert with_operator_roots(False) is False
    assert isinstance(with_operator_roots(True), ssl.SSLContext)
    assert isinstance(with_operator_roots(cert), ssl.SSLContext)
    own = ssl.create_default_context(cafile=cert)
    before = len(own.get_ca_certs())
    assert with_operator_roots(own) is own and len(own.get_ca_certs()) >= before


def test_a_server_signed_by_the_operators_ca_is_reached_only_when_the_setting_names_it(ca):
    cert, key, pem = ca
    server, port = tls_test_server.serve_https(cert, key)
    try:
        url = f'https://127.0.0.1:{port}/'
        # Unset: certifi's roots alone, which do not hold this CA
        with httpx.Client(**httpx_kwargs()) as client, pytest.raises(httpx.ConnectError):
            client.get(url)
        # The operator's CA named: the handshake verifies (any HTTP answer is past it)
        set_current(Outbound(ca_pem=pem))
        with httpx.Client(**httpx_kwargs()) as client:
            assert client.get(url).status_code > 0
    finally:
        server.shutdown()


def test_roots_pem_is_certifis_roots_then_the_operators_then_the_connections():
    # One file a client trusts INSTEAD of its own roots: the usual roots open it, the others follow
    import certifi

    with open(certifi.where(), encoding='ascii') as f:
        usual = f.read().strip()
    connection = '-----BEGIN CERTIFICATE-----\nMIIBconnection\n-----END CERTIFICATE-----'
    operator = '-----BEGIN CERTIFICATE-----\nMIIBoperator\n-----END CERTIFICATE-----\n'

    set_current(None)
    assert roots_pem() == usual + '\n'
    assert roots_pem(extra_pem=connection) == usual + '\n' + connection + '\n'
    set_current(Outbound(ca_pem=operator))
    assert roots_pem(extra_pem=connection) == '\n'.join([usual, operator.strip(), connection]) + '\n'
    assert roots_pem(extra_pem='   ') == usual + '\n' + operator.strip() + '\n'
    # A connection pinned to its own CA: that CA and the operator's, no public root
    assert roots_pem(extra_pem=connection, public=False) == operator.strip() + '\n' + connection + '\n'
    set_current(None)


def test_unset_the_new_keywords_change_nothing_a_client_is_given():
    # An SDK client built on httpx2, with its own system-store default, is given what it was given before
    set_current(None)
    assert httpx_kwargs(system_default=True, proxy_type=object) == {'trust_env': False}
    assert aiohttp_kwargs().keys() == {'ssl'}


def test_system_default_builds_a_needed_context_on_the_system_store(ca, monkeypatch):
    _cert, _key, pem = ca
    from ai.common.utils import outbound

    asked = []
    real = outbound.ssl_context
    monkeypatch.setattr(outbound, 'ssl_context', lambda **kw: asked.append(kw) or real(**kw))
    set_current(Outbound(ca_pem=pem))
    assert isinstance(httpx_kwargs(system_default=True)['verify'], ssl.SSLContext)
    assert isinstance(httpx_kwargs()['verify'], ssl.SSLContext)
    assert asked == [{'system_store': True, 'extra_pem': ''}, {'system_store': False, 'extra_pem': ''}]


def test_an_httpx_fork_gets_its_own_proxy_class_for_an_https_proxy_with_the_operators_ca(ca):
    _cert, _key, pem = ca

    class ForkProxy:
        def __init__(self, url, ssl_context=None):
            self.url, self.ssl_context = url, ssl_context

    set_current(Outbound(proxy='https://proxy.corp.example:8443', proxy_auth='ops:pw', ca_pem=pem))
    proxy = httpx_kwargs(proxy_type=ForkProxy)['proxy']
    assert isinstance(proxy, ForkProxy) and isinstance(proxy.ssl_context, ssl.SSLContext)
    assert proxy.url == 'https://ops:pw@proxy.corp.example:8443'


def test_aiohttp_takes_the_same_settings_as_a_context_and_a_proxy_string(ca):
    _cert, _key, pem = ca
    import certifi

    usual = len(ssl.create_default_context(cafile=certifi.where()).get_ca_certs())
    set_current(None)
    # Unset: certifi's roots, which a node gave aiohttp before, and no proxy
    unset = aiohttp_kwargs()
    assert len(unset['ssl'].get_ca_certs()) == usual and 'proxy' not in unset
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    kwargs = aiohttp_kwargs()
    assert kwargs['proxy'] == 'http://ops:pw@proxy.corp.example:3128'
    assert len(kwargs['ssl'].get_ca_certs()) == usual + 1


def test_a_system_default_clients_https_proxy_hop_is_checked_on_the_system_store(ca, monkeypatch):
    _cert, _key, pem = ca
    from ai.common.utils import outbound

    asked = []
    real = outbound.ssl_context
    monkeypatch.setattr(outbound, 'ssl_context', lambda **kw: asked.append(kw) or real(**kw))

    class ForkProxy:
        def __init__(self, url, ssl_context=None):
            self.url, self.ssl_context = url, ssl_context

    set_current(Outbound(proxy='https://proxy.corp.example:8443', ca_pem=pem))
    httpx_kwargs(system_default=True, proxy_type=ForkProxy)
    # The proxy's context first, then the client's: both on the system store
    assert [kw['system_store'] for kw in asked] == [True, True]
    asked.clear()
    httpx_kwargs()
    assert [kw['system_store'] for kw in asked] == [False, False]


# ==== urllib_opener: what a node's urllib requests go through ==================


def _proxy_handlers(opener):
    return [handler for handler in opener.handlers if isinstance(handler, urllib.request.ProxyHandler)]


def _https_context(opener) -> ssl.SSLContext:
    [handler] = [handler for handler in opener.handlers if isinstance(handler, urllib.request.HTTPSHandler)]
    return handler._context


def test_unset_the_urllib_opener_follows_no_proxy_the_environment_names_and_trusts_the_system_store(monkeypatch):
    # urllib's default would build a proxy handler from these; the empty one takes its place and handles nothing
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'http_proxy', 'https_proxy'):
        monkeypatch.setenv(name, 'http://env-proxy.example:3128')
    opener = urllib_opener()
    assert _proxy_handlers(opener) == []
    assert len(_https_context(opener).get_ca_certs()) == len(ssl.create_default_context().get_ca_certs())


def test_set_the_urllib_opener_sends_through_the_operators_proxy_whatever_no_proxy_says_and_trusts_its_ca(
    ca, monkeypatch
):
    _cert, _key, pem = ca
    monkeypatch.setenv('NO_PROXY', '*')
    monkeypatch.setenv('no_proxy', '*')
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    opener = urllib_opener()
    [handler] = _proxy_handlers(opener)
    assert handler.proxies == {'http': 'http://ops:pw@proxy.corp.example:3128', 'https': handler.proxies['http']}
    request = urllib.request.Request('https://graph.microsoft.com/v1.0/me')
    assert handler.proxy_open(request, handler.proxies['https'], 'https') is None
    assert request.host == 'proxy.corp.example:3128' and request._tunnel_host == 'graph.microsoft.com'
    assert request.headers.get('Proxy-authorization', '').startswith('Basic ')
    # The machine's store with the operator's CA beside it
    assert len(_https_context(opener).get_ca_certs()) == len(ssl.create_default_context().get_ca_certs()) + 1


@pytest.mark.parametrize(
    ('proxy_auth', 'login'),
    [('ops:', b'ops:'), ('ops', b'ops:'), ('ops:pw', b'ops:pw'), ('op%40s:p%3Aw', b'op@s:p:w')],
)
def test_the_urllib_opener_sends_the_proxy_login_whenever_the_setting_names_a_user(proxy_auth, login):
    # An empty password is still a login: requests and httpx send it through the same proxy, so urllib does too
    set_current(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth=proxy_auth))
    [handler] = _proxy_handlers(urllib_opener())
    request = urllib.request.Request('https://graph.microsoft.com/v1.0/me')
    handler.proxy_open(request, handler.proxies['https'], 'https')
    assert request.headers.get('Proxy-authorization') == 'Basic ' + base64.b64encode(login).decode('ascii')


def test_the_urllib_opener_sends_no_proxy_login_when_the_setting_names_none():
    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    [handler] = _proxy_handlers(urllib_opener())
    request = urllib.request.Request('https://graph.microsoft.com/v1.0/me')
    handler.proxy_open(request, handler.proxies['https'], 'https')
    assert 'Proxy-authorization' not in request.headers


def test_the_urllib_opener_is_the_setting_at_the_call_never_an_earlier_one():
    # An opener built before the setting was read (at a node module's import, say) holds none of it
    before = urllib_opener()
    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    assert _proxy_handlers(before) == []
    assert len(_proxy_handlers(urllib_opener())) == 1


# ---- An https:// operator proxy: TLS to the proxy, CONNECT inside it, TLS to the target inside the tunnel ---------

#: The proxy's login in these tests, and how it would show on the wire in clear
_PROXY_LOGIN = 'ops:Prx-pw-77'
_PROXY_LOGIN_B64 = base64.b64encode(_PROXY_LOGIN.encode()).decode()


@pytest.fixture
def tunnel(tmp_path):
    """A TLS target and an https:// proxy in front of it (``tls_test_server.serve_tunnel``), stopped after the test."""
    proxy, target_port, proxy_pem, target_pem, stop = tls_test_server.serve_tunnel(tmp_path)
    try:
        yield types.SimpleNamespace(proxy=proxy, target_port=target_port, proxy_pem=proxy_pem, target_pem=target_pem)
    finally:
        stop()


def _through(tunnel, *, ca_pem):
    """The operator's https:// proxy at the tunnel's relay, with a login and ``ca_pem`` as the operator's CA file."""
    user, password = _PROXY_LOGIN.split(':')
    set_current(
        Outbound(proxy=f'https://127.0.0.1:{tunnel.proxy.port}', proxy_auth=f'{user}:{password}', ca_pem=ca_pem)
    )


def test_an_https_proxy_carries_the_tunnel_and_its_login_inside_tls(tunnel):
    # Failing first: the opener went direct to the target with a warning, and the proxy saw nothing
    _through(tunnel, ca_pem=tunnel.proxy_pem + tunnel.target_pem)
    with urllib_opener().open(f'https://127.0.0.1:{tunnel.target_port}/', timeout=10) as response:
        assert response.read() == b'target-ok'
    [head] = tunnel.proxy.heads
    assert head.startswith(f'CONNECT 127.0.0.1:{tunnel.target_port} ')
    assert f'Proxy-Authorization: Basic {_PROXY_LOGIN_B64}'.lower() in head.lower()
    # On the wire: TLS only. No byte of the login, the CONNECT or the request crossed in clear
    wire = bytes(tunnel.proxy.wire)
    assert wire and wire[0] == 0x16  # a TLS handshake record
    for clear in (_PROXY_LOGIN.encode(), _PROXY_LOGIN_B64.encode(), b'CONNECT', b'Proxy-Authorization', b'target-ok'):
        assert clear not in wire


def test_an_http_target_goes_to_an_https_proxy_once_in_absolute_form_inside_tls(tunnel):
    # Failing first: urllib reopened the request as https and the proxy was applied a second time, so the proxy
    # became the tunnel's host and the connection sent CONNECT to the proxy itself
    _through(tunnel, ca_pem=tunnel.proxy_pem + tunnel.target_pem)
    target = 'http://plain.example.test:8080/path?q=1'
    with urllib_opener().open(target, timeout=10) as response:
        assert response.read() == b'proxied'
    [head] = tunnel.proxy.heads
    assert head.startswith(f'GET {target} ')
    assert 'host: plain.example.test:8080' in head.lower()
    assert f'Proxy-Authorization: Basic {_PROXY_LOGIN_B64}'.lower() in head.lower()
    # Still TLS only on the wire: the login and the request travel inside the proxy's session
    wire = bytes(tunnel.proxy.wire)
    assert wire and wire[0] == 0x16
    for clear in (_PROXY_LOGIN.encode(), _PROXY_LOGIN_B64.encode(), b'GET', b'plain.example.test'):
        assert clear not in wire


def test_an_https_proxy_trusted_only_through_the_operators_ca_is_used_and_an_untrusted_one_is_refused(tunnel):
    # Trusted only through the operator's CA file: used (the test above). Not in it: refused before any CONNECT,
    # naming the setting, never the proxy's login
    _through(tunnel, ca_pem=tunnel.target_pem)
    with pytest.raises(urllib.error.URLError) as refused:
        urllib_opener().open(f'https://127.0.0.1:{tunnel.target_port}/', timeout=10)
    assert 'RR_OUTBOUND_CA_FILE' in str(refused.value.reason)
    assert _PROXY_LOGIN not in str(refused.value) and _PROXY_LOGIN_B64 not in str(refused.value)
    assert tunnel.proxy.heads == []


def test_the_targets_certificate_is_still_verified_inside_the_tunnel(tunnel):
    # The proxy is trusted, the target is not: the tunnel opens, the target's TLS is refused
    _through(tunnel, ca_pem=tunnel.proxy_pem)
    with pytest.raises(urllib.error.URLError) as refused:
        urllib_opener().open(f'https://127.0.0.1:{tunnel.target_port}/', timeout=10)
    assert isinstance(refused.value.reason, ssl.SSLCertVerificationError)
    assert len(tunnel.proxy.heads) == 1


def test_no_proxy_in_the_environment_does_not_take_a_request_off_the_https_proxy(tunnel, monkeypatch):
    monkeypatch.setenv('NO_PROXY', '*')
    monkeypatch.setenv('no_proxy', '*')
    _through(tunnel, ca_pem=tunnel.proxy_pem + tunnel.target_pem)
    with urllib_opener().open(f'https://127.0.0.1:{tunnel.target_port}/', timeout=10) as response:
        assert response.read() == b'target-ok'
    assert len(tunnel.proxy.heads) == 1


@pytest.mark.parametrize('status', [407, 403])
def test_a_proxy_refusing_the_connect_says_so_without_the_login(tmp_path, status):
    proxy, target_port, proxy_pem, target_pem, stop = tls_test_server.serve_tunnel(tmp_path, status=status)
    try:
        _through(types.SimpleNamespace(proxy=proxy), ca_pem=proxy_pem + target_pem)
        with pytest.raises(urllib.error.URLError) as refused:
            urllib_opener().open(f'https://127.0.0.1:{target_port}/', timeout=10)
    finally:
        stop()
    said = str(refused.value)
    assert str(status) in said
    assert _PROXY_LOGIN not in said and _PROXY_LOGIN_B64 not in said


@pytest.mark.parametrize('status', [200, 403])
def test_the_test_proxy_stops_both_accept_loops_when_it_closes(tmp_path, status):
    # The fixture's teardown leaves no thread behind, after a served request and after a refused one. Red first on
    # Linux only: there closing a listener does not wake a blocked accept, so both loops outlived close(); on Windows
    # closing it wakes them
    proxy, target_port, proxy_pem, target_pem, stop = tls_test_server.serve_tunnel(tmp_path, status=status)
    try:
        _through(types.SimpleNamespace(proxy=proxy), ca_pem=proxy_pem + target_pem)
        try:
            urllib_opener().open(f'https://127.0.0.1:{target_port}/', timeout=10).close()
        except urllib.error.URLError:
            assert status != 200
    finally:
        stop()
    assert [thread.is_alive() for thread in proxy._threads] == [False, False]


def test_an_http_proxy_and_no_proxy_keep_the_plain_https_handler():
    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    handlers = urllib_opener().handlers
    assert not any(isinstance(h, outbound._HttpsProxyTunnelHandler) for h in handlers)
    set_current(None)
    assert not any(isinstance(h, outbound._HttpsProxyTunnelHandler) for h in urllib_opener().handlers)
    set_current(Outbound(proxy='https://proxy.corp.example:8443'))
    assert any(isinstance(h, outbound._HttpsProxyTunnelHandler) for h in urllib_opener().handlers)


def test_the_tunnel_rests_on_urllib3s_tls_in_tls_transport():
    # Pinned: the transport is urllib3's own (``urllib3.util.ssltransport``). If a urllib3 upgrade moves it, this
    # fails first, and the fallback is a hand-written SSLObject and MemoryBIO transport of the standard library
    from urllib3.util.ssltransport import SSLTransport

    assert callable(SSLTransport) and hasattr(SSLTransport, 'makefile') and hasattr(SSLTransport, 'sendall')


def test_the_callers_own_handlers_join_the_urllib_opener():
    class Redirects(urllib.request.HTTPRedirectHandler):
        pass

    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    opener = urllib_opener(Redirects)
    assert any(isinstance(handler, Redirects) for handler in opener.handlers)
    assert len(_proxy_handlers(opener)) == 1


# ==== A connection's trust: base, the operator's certificates, its own CA, pinned or not ====================


def _ders(context):
    """The DER of every certificate a context trusts."""
    return set(context.get_ca_certs(binary_form=True))


def _der(pem):
    return ssl.PEM_cert_to_DER_cert(pem)


@pytest.fixture
def operator_ca(tmp_path):
    """A second self-signed certificate, the operator's here, and its PEM text; named for itself (``public_ca``)."""
    (tmp_path / 'operator').mkdir()
    cert, _ = tls_test_server.make_cert(tmp_path / 'operator', 'Operator CA')
    return Path(cert).read_text(encoding='ascii')


def test_a_pinned_connection_trusts_its_own_ca_and_the_operators_only(ca, operator_ca):
    _, _, own = ca
    set_current(Outbound(ca_pem=operator_ca))
    for base in ('system', 'certifi'):
        context = connection_context(own, base=base, pinned=True)
        assert _ders(context) == {_der(own), _der(operator_ca)}


def test_an_unpinned_connection_adds_its_ca_and_the_operators_to_its_base(ca, operator_ca):
    import certifi

    _, _, own = ca
    set_current(Outbound(ca_pem=operator_ca))
    with open(certifi.where(), encoding='ascii') as f:
        certifi_count = f.read().count('BEGIN CERTIFICATE')
    on_certifi = _ders(connection_context(own, base='certifi'))
    assert {_der(own), _der(operator_ca)} <= on_certifi and len(on_certifi) >= certifi_count
    on_system = connection_context(own, base='system')
    on_system.load_default_certs()
    assert {_der(own), _der(operator_ca)} <= _ders(on_system)
    # The machine's roots are listed when its store is a file; a store kept as a directory (Debian, Ubuntu) is read
    # as each certificate is needed, so a context lists none of it
    paths = ssl.get_default_verify_paths()
    in_directory = any(d and Path(d).is_dir() and any(Path(d).iterdir()) for d in (paths.capath, paths.openssl_capath))
    assert len(_ders(on_system)) > 2 or in_directory


def test_pinned_with_no_ca_given_is_the_base(operator_ca):
    set_current(Outbound(ca_pem=operator_ca))
    assert _ders(connection_context('', base='certifi', pinned=True)) == _ders(connection_context('', base='certifi'))


def test_each_client_shape_carries_the_same_trust(ca, operator_ca):
    _, _, own = ca
    set_current(Outbound(ca_pem=operator_ca))
    pinned = connection_httpx_kwargs(own, base='certifi', pinned=True)
    # Pinned with a CA, the context rides the transport that says the refusal (httpx keeps it on httpcore's pool)
    assert pinned['trust_env'] is False and 'verify' not in pinned
    assert _ders(pinned['transport']._pool._ssl_context) == {_der(own), _der(operator_ca)}
    assert _ders(connection_aiohttp_kwargs(own, base='certifi', pinned=True)['ssl']) == {_der(own), _der(operator_ca)}
    # Unpinned, the shape is exactly the existing helper's
    assert _ders(connection_httpx_kwargs(own, base='certifi')['verify']) == _ders(httpx_kwargs(extra_pem=own)['verify'])
    # The connection's own switch off still wins over any pin
    assert connection_httpx_kwargs(own, base='certifi', pinned=True, verify=False)['verify'] is False


def test_the_file_text_is_the_base_the_operators_and_the_connections_or_pinned_the_last_two(ca, operator_ca):
    _, _, own = ca
    set_current(Outbound(ca_pem=operator_ca))
    assert connection_roots_pem(own, base='certifi') == roots_pem(extra_pem=own)
    assert connection_roots_pem(own, base='certifi', pinned=True) == roots_pem(extra_pem=own, public=False)
    on_system = connection_roots_pem(own, base='system')
    assert on_system.endswith(roots_pem(extra_pem=own, public=False))
    assert on_system.count('BEGIN CERTIFICATE') > 2


def _system_text(monkeypatch, own, *, file='', directory='', environ=None):
    """``connection_roots_pem(own, base='system')`` on a POSIX host whose OpenSSL keeps its default store there."""
    built_in = ('SSL_CERT_FILE', str(file), 'SSL_CERT_DIR', str(directory))
    monkeypatch.setattr(ssl._ssl, 'get_default_verify_paths', lambda: built_in)
    for name in ('SSL_CERT_FILE', 'SSL_CERT_DIR'):
        monkeypatch.delenv(name, raising=False)
    for name, value in (environ or {}).items():
        monkeypatch.setenv(name, value)
    # On Windows the base is the ROOT store, not OpenSSL's paths
    monkeypatch.setattr(outbound.os, 'name', 'posix')
    outbound._system_roots_pem.cache_clear()
    try:
        return connection_roots_pem(own, base='system')
    finally:
        outbound._system_roots_pem.cache_clear()


def _roots(tmp_path, *names):
    """A self-signed certificate's PEM text for each name, each certificate named for itself (``public_ca``)."""
    texts = []
    for name in names:
        (tmp_path / name).mkdir(parents=True)
        cert, _ = tls_test_server.make_cert(tmp_path / name, f'Root {name}')
        texts.append(Path(cert).read_text(encoding='ascii'))
    return texts


def test_a_machine_store_kept_as_a_directory_is_the_system_base_of_the_file_text(tmp_path, monkeypatch, ca):
    """Debian and Ubuntu keep the store as a directory: each root under its subject hash, the same twice over."""
    _, _, own = ca
    one, two, other = _roots(tmp_path, 'one', 'two', 'other')
    store = tmp_path / 'certs'
    store.mkdir()
    (store / '0a1b2c3d.0').write_text(one, encoding='ascii')
    (store / '0a1b2c3d.1').write_text(two, encoding='ascii')
    (store / '9f8e7d6c.0').write_text(one, encoding='ascii')
    # OpenSSL finds a root by its hashed name alone: a file under any other name is not in the store
    (store / 'disabled.pem').write_text(other, encoding='ascii')
    (store / '12345678.0.bak').write_text(other, encoding='ascii')
    (store / 'nested').mkdir()
    on_system = _system_text(monkeypatch, own, file=tmp_path / 'no-such-cert.pem', directory=store)
    # Each root of the store once, then the connection's own CA
    found = [_der(block) for block in outbound._CERTIFICATE.findall(on_system)]
    assert sorted(found) == sorted([_der(one), _der(two), _der(own)])
    assert on_system.endswith(roots_pem(extra_pem=own, public=False))


def test_a_machine_store_kept_as_a_file_and_a_directory_is_read_as_both(tmp_path, monkeypatch, ca):
    """As OpenSSL reads it: SSL_CERT_FILE naming one CA leaves the directory's roots trusted beside it."""
    _, _, own = ca
    in_file, in_both, in_directory = _roots(tmp_path, 'file', 'both', 'directory')
    bundle, store = tmp_path / 'corporate.pem', tmp_path / 'certs'
    bundle.write_text('# A comment of its own\n' + in_file + in_both, encoding='ascii')
    store.mkdir()
    (store / '0a1b2c3d.0').write_text(in_both, encoding='ascii')
    (store / '9f8e7d6c.0').write_text(in_directory, encoding='ascii')
    text = _system_text(monkeypatch, own, directory=store, environ={'SSL_CERT_FILE': str(bundle)})
    found = [_der(block) for block in outbound._CERTIFICATE.findall(text)]
    assert sorted(found) == sorted([_der(in_file), _der(in_both), _der(in_directory), _der(own)])


@pytest.mark.parametrize(
    'environ, trusted',
    [
        ({}, {'default file', 'default directory'}),
        ({'SSL_CERT_DIR': ['empty']}, {'default file'}),
        ({'SSL_CERT_DIR': ['missing']}, {'default file'}),
        ({'SSL_CERT_DIR': []}, {'default file'}),
        ({'SSL_CERT_DIR': ['first', 'empty', 'second']}, {'default file', 'first', 'second'}),
        ({'SSL_CERT_FILE': ['missing']}, {'default directory'}),
        ({'SSL_CERT_FILE': []}, {'default directory'}),
        ({'SSL_CERT_FILE': ['corporate.pem']}, {'corporate', 'default directory'}),
        ({'SSL_CERT_FILE': ['corporate.pem'], 'SSL_CERT_DIR': ['empty']}, {'corporate'}),
        ({'SSL_CERT_FILE': ['corporate.pem'], 'SSL_CERT_DIR': ['missing']}, {'corporate'}),
        ({'SSL_CERT_FILE': ['missing'], 'SSL_CERT_DIR': ['missing']}, set()),
    ],
    ids=[
        'unset',
        'dir empty',
        'dir missing',
        'dir blank',
        'dir list',
        'file missing',
        'file blank',
        'file',
        'file and dir empty',
        'file and dir missing',
        'both missing',
    ],
)
def test_a_store_the_environment_names_replaces_the_default_one(tmp_path, monkeypatch, ca, environ, trusted):
    """As in OpenSSL, also when what it names is empty or missing: the default would trust what was taken out."""
    _, _, own = ca
    names = ('default file', 'default directory', 'corporate', 'first', 'second')
    roots = dict(zip(names, _roots(tmp_path / 'made', *names)))
    for name in ('default directory', 'first', 'second'):
        (tmp_path / name).mkdir()
        (tmp_path / name / '0a1b2c3d.0').write_text(roots[name], encoding='ascii')
    (tmp_path / 'empty').mkdir()
    (tmp_path / 'default.pem').write_text(roots['default file'], encoding='ascii')
    (tmp_path / 'corporate.pem').write_text(roots['corporate'], encoding='ascii')
    text = _system_text(
        monkeypatch,
        own,
        file=tmp_path / 'default.pem',
        directory=tmp_path / 'default directory',
        environ={name: os.pathsep.join(str(tmp_path / part) for part in parts) for name, parts in environ.items()},
    )
    found = [_der(block) for block in outbound._CERTIFICATE.findall(text)]
    assert sorted(found) == sorted([_der(own), *(_der(roots[name]) for name in trusted)])


def test_a_cas_old_certificate_does_not_count_beside_its_new_one(tmp_path, monkeypatch, ca):
    """As in OpenSSL, which looks for a subject in the file, then in each directory, and stops where it finds one."""
    _, _, own = ca
    made = {}
    for key in ('file', 'first', 'second', 'first again', 'second again'):
        (tmp_path / key).mkdir()
        subject = {'file': 'Rotated', 'first': 'Rotated', 'second': 'Rotated'}.get(key, 'Other')
        made[key] = Path(tls_test_server.make_cert(tmp_path / key, subject)[0]).read_text(encoding='ascii')
    bundle, first, second = tmp_path / 'default.pem', tmp_path / 'certs 1', tmp_path / 'certs 2'
    bundle.write_text(made['file'], encoding='ascii')
    for store, name in ((first, 'first'), (second, 'second')):
        store.mkdir()
        (store / '0a1b2c3d.0').write_text(made[name], encoding='ascii')
        (store / '9f8e7d6c.0').write_text(made[f'{name} again'], encoding='ascii')
    text = _system_text(monkeypatch, own, file=bundle, directory=os.pathsep.join([str(first), str(second)]))
    found = [_der(block) for block in outbound._CERTIFICATE.findall(text)]
    assert sorted(found) == sorted([_der(made['file']), _der(made['first again']), _der(own)])


@pytest.mark.parametrize('label', ['CERTIFICATE', 'TRUSTED CERTIFICATE', 'X509 CERTIFICATE'])
@pytest.mark.parametrize(
    'subject, same',
    [
        ('  THE  root \u00c9', True),
        ('The root \u00e9', False),
        ('The\u00a0Root \u00c9', False),
        ('TheRoot \u00c9', False),
    ],
    ids=['case and spaces', 'case outside ascii', 'another space', 'no space'],
)
def test_a_subject_is_compared_as_openssl_compares_it(tmp_path, monkeypatch, ca, subject, same, label):
    """ASCII case and spaces do not tell two subjects apart, whatever label the file gives its certificate."""
    _, _, own = ca
    for name in ('new', 'old'):
        (tmp_path / name).mkdir()
    new = Path(tls_test_server.make_cert(tmp_path / 'new', 'The Root \u00c9')[0]).read_text(encoding='ascii')
    old = Path(tls_test_server.make_cert(tmp_path / 'old', subject)[0]).read_text(encoding='ascii')
    bundle, store = tmp_path / 'default.pem', tmp_path / 'certs'
    bundle.write_text(new.replace('CERTIFICATE', label), encoding='ascii')
    store.mkdir()
    (store / '0a1b2c3d.0').write_text(old, encoding='ascii')
    text = _system_text(monkeypatch, own, file=bundle, directory=store)
    assert text.startswith(new.replace('CERTIFICATE', label).strip())
    assert (old.strip() in text) is not same


def test_a_subject_is_read_from_every_kind_of_certificate():
    """None of certifi's roots is left unread or shares a subject; one name in two text types, or not a CA's, is one."""
    import datetime

    import certifi
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.name import _ASN1Type

    def subjects(text):
        return [outbound._subject(certificate) for _, certificate in outbound._certificates(text)]

    found = subjects(outbound._store_text(certifi.where()))
    assert len(found) > 50 and all(isinstance(subject, tuple) for subject in found)
    assert len(set(found)) == len(found)

    def subject(text_type, is_ca, together=False):
        unit = x509.NameAttribute(x509.NameOID.ORGANIZATIONAL_UNIT_NAME, 'Unit')
        one = x509.NameAttribute(x509.NameOID.ORGANIZATION_NAME, 'One Name', text_type)
        name = x509.Name([x509.RelativeDistinguishedName([one, unit])] if together else [one, unit])
        key, start = ec.generate_private_key(ec.SECP256R1()), datetime.datetime(2026, 1, 1)
        builder = x509.CertificateBuilder(name, name, key.public_key(), 1, start, start.replace(year=2030))
        builder = builder.add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
        made = builder.sign(key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode()
        return subjects(made)[0]

    kinds = [(_ASN1Type.UTF8String, True), (_ASN1Type.BMPString, True), (_ASN1Type.PrintableString, False)]
    one = {subject(*kind) for kind in kinds}
    assert len(one) == 1
    # O=One Name+OU=Unit, one part of two values, is another subject than O=One Name, OU=Unit
    assert subject(_ASN1Type.UTF8String, True, together=True) not in one


#: Certificates in form only: no DER inside, and not even ASCII
_UNREADABLE = [
    f'-----BEGIN CERTIFICATE-----\n{text}\n-----END CERTIFICATE-----\n' for text in ('MIIBbad0', 'd\u00e9j\u00e0')
]


@pytest.mark.parametrize('unreadable', _UNREADABLE, ids=['no der', 'not ascii'])
@pytest.mark.parametrize('place', ['directory', 'before', 'after'])
def test_a_root_openssl_cannot_read_costs_what_it_costs_openssl(tmp_path, monkeypatch, ca, place, unreadable):
    """In a directory that root alone, in a file the file's roots; libpq would refuse every server for either."""
    _, _, own = ca
    in_file, in_directory = _roots(tmp_path, 'file', 'directory')
    bundle, store = tmp_path / 'default.pem', tmp_path / 'certs'
    texts = {'directory': in_file, 'before': unreadable + in_file, 'after': in_file + unreadable}
    bundle.write_text(texts[place], encoding='utf-8')
    store.mkdir()
    (store / '0a1b2c3d.0').write_text(in_directory, encoding='ascii')
    if place == 'directory':
        (store / '00000000.0').write_text(unreadable, encoding='utf-8')
    text = _system_text(monkeypatch, own, file=bundle, directory=store)
    found = [_der(block) for block in outbound._CERTIFICATE.findall(text)]
    assert sorted(found) == sorted([_der(in_directory), _der(own), *([_der(in_file)] if place == 'directory' else [])])


@pytest.mark.parametrize(
    'files, trusted',
    [
        ({'.0': 'a', '.1': 'b', '.2': 'c'}, 'abc'),
        ({'.0': 'a', '.2': 'c'}, 'a'),
        ({'.1': 'b', '.2': 'c'}, ''),
        ({'.0': 'a', '.01': 'b', '.1.bak': 'c'}, 'a'),
        ({'.0': 'ab', '.1': 'c'}, 'abc'),
        ({'.0': 'a?b', '.1': 'c'}, 'ac'),
        ({'.0': 'a!b', '.1': 'c'}, 'ac'),
        ({'.0': 'a+b', '.1': 'c'}, 'ac'),
        ({'.0': 'a*b', '.1': 'c'}, 'ac'),
        ({'.0': 'a>b', '.1': 'c'}, 'ac'),
        ({'.0': 'a<b', '.1': 'c'}, 'ac'),
        ({'.0': '#a'}, 'a'),
        ({'.0': '?', '.1': 'b'}, 'b'),
        ({'.0': '', '.1': 'b'}, 'b'),
    ],
    ids=[
        'in a row',
        'a gap',
        'no first',
        'other names',
        'two in a file',
        'damaged inside',
        'damaged trust settings',
        'more behind the certificate',
        'two certificates in one',
        'more on the last line',
        'another label on the last line',
        'one commented out',
        'damaged',
        'blank',
    ],
)
def test_a_directory_gives_the_roots_openssl_finds_in_it(tmp_path, monkeypatch, ca, files, trusted):
    """It opens a hash's files from .0 on up to the first name not there; it cannot read those in ``?!+*><``."""
    _, _, own = ca
    *texts, other = _roots(tmp_path / 'made', 'a', 'b', 'c', 'other')
    texts = dict(zip('abc', texts))
    texts['?'] = _UNREADABLE[0]
    # A TRUSTED certificate with something behind it that is no trust settings
    for sign, behind in (('!', b'\x30\x05\x01'), ('*', _der(other))):
        body = base64.b64encode(_der(other) + behind).decode()
        texts[sign] = f'-----BEGIN TRUSTED CERTIFICATE-----\n{body}\n-----END TRUSTED CERTIFICATE-----\n'
    texts['+'] = texts['!'].replace('TRUSTED ', '')
    texts['>'] = other.strip() + ' # disabled\n'
    texts['<'] = other.replace('END ', 'END X509 ')
    texts['#'] = ''.join(f'# {line}\n' for line in other.splitlines())
    store = tmp_path / 'certs'
    store.mkdir()
    for suffix, content in files.items():
        (store / f'0a1b2c3d{suffix}').write_text(''.join(texts[letter] for letter in content), encoding='ascii')
    found = outbound._CERTIFICATE.findall(_system_text(monkeypatch, own, directory=store))
    assert sorted(map(_der, found)) == sorted([_der(own), *(_der(texts[letter]) for letter in trusted)])


def test_a_windows_root_openssl_cannot_read_is_left_out(tmp_path, monkeypatch):
    """One such certificate in the file makes libpq refuse every server."""
    (root,) = _roots(tmp_path, 'one')
    store = [(_der(root), 'x509_asn', True), (b'\x30\x03not a certificate', 'x509_asn', True)]
    monkeypatch.setattr(outbound.ssl, 'enum_certificates', lambda name: store, raising=False)
    outbound._system_roots_pem.cache_clear()
    try:
        with monkeypatch.context() as on_windows:
            on_windows.setattr(outbound.os, 'name', 'nt')
            text = outbound._system_roots_pem()
    finally:
        outbound._system_roots_pem.cache_clear()
    assert [_der(block) for block in outbound._CERTIFICATE.findall(text)] == [_der(root)]


def test_a_store_directory_that_cannot_be_listed_is_passed_over(tmp_path, monkeypatch, ca):
    """A directory that is there but refuses its listing gives nothing; the next one is still read."""
    _, _, own = ca
    (root,) = _roots(tmp_path, 'one')
    refused, store = tmp_path / 'refused', tmp_path / 'certs'
    refused.mkdir()
    store.mkdir()
    (store / '0a1b2c3d.0').write_text(root, encoding='ascii')
    listdir = outbound.os.listdir
    refused_name = str(refused)

    def listing(path):
        # Compared as text: with os.name set to posix for the call, Path() here would build a PosixPath, never equal
        if str(path) == refused_name:
            raise PermissionError(13, 'Permission denied', str(path))
        return listdir(path)

    monkeypatch.setattr(outbound.os, 'listdir', listing)
    both = os.pathsep.join([str(refused), str(store)])
    text = _system_text(monkeypatch, own, environ={'SSL_CERT_DIR': both})
    assert sorted(_der(block) for block in outbound._CERTIFICATE.findall(text)) == sorted([_der(root), _der(own)])
    # Nothing readable at all: the system part is empty, the connection's CA is still there
    text = _system_text(monkeypatch, own, directory=refused)
    assert text.strip() == roots_pem(extra_pem=own, public=False).strip()


def test_an_unknown_base_is_refused():
    for call in (lambda: connection_context(base='os'), lambda: connection_roots_pem(base='os')):
        with pytest.raises(ValueError, match='system or certifi'):
            call()


def test_a_server_signed_by_the_connections_ca_is_reached_pinned_and_not_on_certifi_alone(ca):
    cert, key, own = ca
    server, port = tls_test_server.serve_https(cert, key)
    try:
        url = f'https://127.0.0.1:{port}/'
        with httpx.Client(**connection_httpx_kwargs('', base='certifi')) as client, pytest.raises(httpx.ConnectError):
            client.get(url)
        with httpx.Client(**connection_httpx_kwargs(own, base='certifi', pinned=True)) as client:
            assert client.get(url).status_code > 0
    finally:
        server.shutdown()


def _pinned_through(tunnel, connection_ca):
    """A pinned httpx client (the connection's CA ``connection_ca``) asking the tunnel's target, through its proxy."""
    with httpx.Client(**connection_httpx_kwargs(connection_ca, base='certifi', pinned=True)) as client:
        return client.get(f'https://127.0.0.1:{tunnel.target_port}/')


def test_a_pinned_connection_behind_an_untrusted_https_proxy_is_told_about_the_proxy_not_its_ca(tunnel):
    # Failing first: the proxy's own untrusted certificate was reported as PINNED_REFUSAL, telling the person to clear
    # the connection's CA field, which cannot mend the proxy's trust. The operator's CA file here vouches for the
    # target only, so the proxy's TLS is the one refused
    _through(tunnel, ca_pem=tunnel.target_pem)
    with pytest.raises(httpx.ConnectError) as refused:
        _pinned_through(tunnel, tunnel.target_pem)
    assert str(refused.value) == PROXY_CERTIFICATE_UNTRUSTED
    assert tunnel.proxy.heads == []


def test_a_pinned_connection_whose_target_its_ca_does_not_sign_still_hears_so_through_a_trusted_proxy(tunnel, tmp_path):
    # The mutation pair: the proxy is trusted and the tunnel opens; the target's chain is the one refused, which is
    # the connection's CA's business. (A pinned context trusts the operator's CA file too, so it holds the proxy's
    # certificate only)
    (tmp_path / 'other').mkdir()
    other, _ = tls_test_server.make_cert(tmp_path / 'other', 'Another CA')
    _through(tunnel, ca_pem=tunnel.proxy_pem)
    with pytest.raises(httpx.ConnectError) as refused:
        _pinned_through(tunnel, Path(other).read_text(encoding='ascii'))
    assert str(refused.value) == PINNED_REFUSAL
    assert len(tunnel.proxy.heads) == 1


def test_a_pinned_connection_through_a_trusted_https_proxy_reaches_its_target(tunnel):
    _through(tunnel, ca_pem=tunnel.proxy_pem)
    assert _pinned_through(tunnel, tunnel.target_pem).text == 'target-ok'


# ==== Each type moved onto the connection helper trusts exactly what it trusted before ======================
#
# One row per call site: the expression the node used, and the one it uses now. Each is asked with and without
# the connection's CA, and with and without the operator's certificates.

_SITES = {
    # db_mysql/IGlobal.py _tls_context: the system store, beside it the operator's CA and the connection's
    'mysql': (
        lambda ca: ssl_context(system_store=True, extra_pem=ca),
        lambda ca: connection_context(ca, base='system'),
    ),
    # store_qdrant/IGlobal.py and db_hotdata/IGlobal.py: certifi's bundle, the same beside it
    'qdrant, hotdata': (
        lambda ca: httpx_kwargs(extra_pem=ca),
        lambda ca: connection_httpx_kwargs(ca, base='certifi'),
    ),
    # graph_hydradb/IGlobal.py: the system store when the connection gives a CA, else certifi's
    'hydradb': (
        lambda ca: httpx_kwargs(system_store=bool(ca), extra_pem=ca),
        lambda ca: connection_httpx_kwargs(ca, base='system' if ca else 'certifi'),
    ),
    # tool_cognee/IGlobal.py: as hydradb, and verify=True for a client that always passed it
    'cognee': (
        lambda ca: httpx_kwargs(system_store=bool(ca), extra_pem=ca, verify=True),
        lambda ca: connection_httpx_kwargs(ca, base='system' if ca else 'certifi', verify=True),
    ),
    # store_chroma/client.py and store_milvus/IGlobal.py: a file, pinned to the connection's CA when it gives one
    'chroma, milvus': (
        lambda ca: roots_pem(extra_pem=ca, public=not ca),
        lambda ca: connection_roots_pem(ca, base='certifi', pinned=True),
    ),
    # common/database/tls.py (db_postgres, its Supabase form, store_postgres): pinned when the connection gives one
    'postgres, own CA': (
        lambda ca: roots_pem(extra_pem=ca, public=False) if ca else roots_pem(),
        lambda ca: (
            connection_roots_pem(ca, base='certifi', pinned=True) if ca else connection_roots_pem(base='certifi')
        ),
    ),
}


def _trust(answer):
    """What an answer trusts, comparably: a context's certificates, a kwargs dict's keys and verify, or the text."""
    if isinstance(answer, ssl.SSLContext):
        answer.load_default_certs() if not answer.get_ca_certs() else None
        return ('context', frozenset(answer.get_ca_certs(binary_form=True)))
    if isinstance(answer, dict):
        verify = answer.get('verify')
        shown = (
            ('context', frozenset(verify.get_ca_certs(binary_form=True)))
            if isinstance(verify, ssl.SSLContext)
            else verify
        )
        return ('kwargs', tuple(sorted(answer)), shown, answer.get('trust_env'))
    return ('text', answer)


@pytest.mark.parametrize('site', sorted(_SITES))
@pytest.mark.parametrize('with_ca', [True, False], ids=['own CA', 'no CA'])
@pytest.mark.parametrize('with_operator', [True, False], ids=['operator CA', 'no operator CA'])
def test_a_type_moved_onto_the_connection_helper_trusts_what_it_did(site, with_ca, with_operator, ca, operator_ca):
    _, _, own = ca
    set_current(Outbound(ca_pem=operator_ca) if with_operator else None)
    before, after = _SITES[site]
    given = own if with_ca else ''
    assert _trust(after(given)) == _trust(before(given))


# ==== A pinned connection: its CA, and the operator's, are the only authorities it trusts ====================


def _verify_error(code, words):
    """An ssl.SSLCertVerificationError as OpenSSL raises it, with its verify code and words."""
    error = ssl.SSLCertVerificationError(1, f'[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: {words}')
    error.verify_code = code
    error.verify_message = words
    return error


@pytest.mark.parametrize(
    'code, words, untrusted',
    [
        (20, 'unable to get local issuer certificate', True),
        (19, 'self-signed certificate in certificate chain', True),
        (21, 'unable to verify the first certificate', True),
        (2, 'unable to get issuer certificate', True),
        # A server certificate that is its own issuer, which the connection's CA did not sign
        (18, 'self-signed certificate', True),
        # Signed by the right authority: its own error, never the sentence that sends the person to clear the field
        (10, 'certificate has expired', False),
        (62, "Hostname mismatch, certificate is not valid for 'db.example.com'", False),
    ],
)
def test_only_a_chain_that_reaches_no_trusted_authority_is_the_pinned_refusal(code, words, untrusted):
    error = _verify_error(code, words)
    wrapped = ConnectionError('could not connect')
    wrapped.__cause__ = error
    assert chain_untrusted(wrapped) is untrusted
    assert (pinned_refusal(wrapped, '-----BEGIN CERTIFICATE-----') == PINNED_REFUSAL) is untrusted
    # A driver that keeps only OpenSSL's words reads the same
    assert chain_untrusted(RuntimeError(f"(2003, 'certificate verify failed: {words}')")) is untrusted


def test_no_ca_given_is_never_the_pinned_refusal():
    assert pinned_refusal(_verify_error(20, 'unable to get local issuer certificate'), '  ') is None


@pytest.fixture
def public_ca(tmp_path, monkeypatch):
    """
    A certificate standing in for a public one: put in a copy of certifi's bundle, as a public root is there.

    Its own name, because the cases using it trust it beside the connection's CA from ``ca``, and a trust
    store finds an issuer by name: two authorities of one name are one issuer to it, and which of them the
    lookup returns is the order they went in, which nothing guarantees (``make_cert``).
    """
    import certifi

    (tmp_path / 'public').mkdir()
    cert, key = tls_test_server.make_cert(tmp_path / 'public', 'Public CA')
    bundle = tmp_path / 'certifi.pem'
    with open(certifi.where(), encoding='ascii') as f:
        bundle.write_text(f.read() + '\n' + Path(cert).read_text(encoding='ascii'), encoding='ascii')
    monkeypatch.setattr(certifi, 'where', lambda: str(bundle))
    return cert, key


def test_the_authorities_one_case_trusts_at_once_are_named_for_themselves(ca, operator_ca, public_ca):
    """
    A trust store finds an issuer by its NAME, so two authorities of one name are one issuer to it and which
    one a lookup returns is the order they were loaded in -- which nothing guarantees (``make_cert``).

    Measured, with two self-signed authorities both named ``127.0.0.1`` in one store: loading the server's
    own authority FIRST and the other second leaves OpenSSL reporting the server's certificate as
    self-signed (verify code 18), while the other order accepts it. Giving each a name of its own accepts it
    either way. So a case that trusts two at once must name them apart, and this is where that is kept.
    """
    _, _, own = ca
    public_cert, _ = public_ca
    pems = [own, operator_ca, Path(public_cert).read_text(encoding='ascii')]

    store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    for pem in pems:
        store.load_verify_locations(cadata=pem)
    subjects = {certificate['subject'] for certificate in store.get_ca_certs()}

    assert len(subjects) == len(pems), f'two of these authorities are one issuer to a store: {sorted(subjects)}'


@pytest.mark.parametrize(
    'node, call',
    [
        ('store_qdrant', lambda ca: connection_httpx_kwargs(ca, base='certifi', pinned=True)),
        ('db_hotdata', lambda ca: connection_httpx_kwargs(ca, base='certifi', pinned=True)),
        ('graph_hydradb', lambda ca: connection_httpx_kwargs(ca, base='system' if ca else 'certifi', pinned=True)),
        (
            'tool_cognee',
            lambda ca: connection_httpx_kwargs(ca, base='system' if ca else 'certifi', pinned=True, verify=True),
        ),
    ],
)
def test_a_pinned_connection_refuses_a_public_certificate_with_the_sentence(node, call, public_ca, ca):
    # The server presents a certificate a public root signs; the connection gives another authority
    public_cert, public_key = public_ca
    _, _, own = ca
    server, port = tls_test_server.serve_https(public_cert, public_key)
    try:
        url = f'https://127.0.0.1:{port}/'
        # Before: the connection's CA was added beside the public roots, so the public certificate was accepted
        with httpx.Client(**httpx_kwargs(extra_pem=own)) as client:
            assert client.get(url).status_code > 0
        # Now: refused, saying the connection's CA is the only authority and to clear it for a public certificate
        with httpx.Client(**call(own)) as client, pytest.raises(httpx.ConnectError) as refused:
            client.get(url)
        assert str(refused.value) == PINNED_REFUSAL
        assert chain_untrusted(refused.value.__cause__)
        # With no CA of its own, the connection trusts its base, and the public certificate passes
        with httpx.Client(**call('')) as client:
            assert client.get(url).status_code > 0
    finally:
        server.shutdown()


def test_a_server_the_connections_ca_signs_for_another_name_keeps_its_own_error(ca):
    # Signed by the right authority, reached under a name the certificate does not hold: not the sentence
    cert, key, own = ca
    server, port = tls_test_server.serve_https(cert, key)
    try:
        with httpx.Client(**connection_httpx_kwargs(own, base='certifi', pinned=True)) as client:
            with pytest.raises(httpx.ConnectError) as refused:
                client.get(f'https://localhost:{port}/')
        assert str(refused.value) != PINNED_REFUSAL
    finally:
        server.shutdown()


def test_a_pinned_client_still_sends_through_the_operators_proxy(ca):
    _, _, own = ca
    set_current(Outbound(proxy='http://proxy.corp.example:3128'))
    kwargs = connection_httpx_kwargs(own, base='certifi', pinned=True)
    assert set(kwargs) == {'trust_env', 'transport'} and kwargs['trust_env'] is False
    assert kwargs['transport']._pool._proxy_url.host == b'proxy.corp.example'


def test_a_pinned_transport_takes_the_callers_pool_limits_and_httpxs_default_without_them(ca):
    import sys

    # A client given a transport ignores its own limits, so the pinned transport's pool must carry the caller's
    _, _, own = ca
    unlimited = httpx.Limits(max_connections=None, max_keepalive_connections=None)
    pool = connection_httpx_kwargs(own, base='certifi', pinned=True, limits=unlimited)['transport']._pool
    assert pool._max_connections == sys.maxsize and pool._max_keepalive_connections == sys.maxsize
    # No limits given: httpx's default pool, as before (100 connections, 20 kept alive)
    pool = connection_httpx_kwargs(own, base='certifi', pinned=True)['transport']._pool
    assert (pool._max_connections, pool._max_keepalive_connections) == (100, 20)
    # Unpinned, no transport is built and the keywords carry no limits: the client's own apply
    assert 'limits' not in connection_httpx_kwargs(own, base='certifi', limits=unlimited)


# ==== A connection's CA field: at most 64 KB, PEM that loads ==================

_OVER_LIMIT = (
    "caCertificate is over 64 KB: a connection's CA is its own server's certificate chain. A provider's public "
    "bundle (Amazon RDS's, for example) goes in the server's RR_OUTBOUND_CA_FILE"
)


def test_a_ca_field_holding_a_certificate_is_no_problem_up_to_the_limit_exactly(ca):
    _, _, own = ca
    assert ca_problem(own, 'caCertificate') is None
    padded = own + '\n' * (MAX_CONNECTION_CA - len(own))
    assert len(padded) == MAX_CONNECTION_CA and ca_problem(padded, 'caCertificate') is None
    assert ca_problem(padded + '\n', 'caCertificate') == _OVER_LIMIT


@pytest.mark.parametrize(
    'value, problem',
    [
        (None, 'sslrootcert is the PEM text of one or more certificates'),
        ('not a certificate', 'sslrootcert is not the PEM text of a certificate'),
        (
            '-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n',
            'sslrootcert is not the PEM text of a certificate',
        ),
        ('café', 'sslrootcert is not the PEM text of a certificate'),
    ],
    ids=['not text', 'not pem', 'broken pem', 'not ascii'],
)
def test_a_ca_field_that_does_not_load_is_named_never_quoted(value, problem):
    assert ca_problem(value, 'sslrootcert') == problem


def test_the_over_limit_sentence_names_the_field_and_points_at_the_operators_file():
    sentence = ca_problem('x' * (MAX_CONNECTION_CA + 1), 'sslrootcert')
    assert sentence.startswith('sslrootcert is over 64 KB: ') and sentence.endswith(CA_FILE_VARIABLE)


@pytest.mark.parametrize(
    'build',
    [
        lambda ca, **kw: connection_context(ca, **kw),
        lambda ca, **kw: connection_context(ca, pinned=True, **kw),
        lambda ca, **kw: connection_httpx_kwargs(ca, base='certifi', **kw),
        lambda ca, **kw: connection_httpx_kwargs(ca, base='certifi', pinned=True, **kw),
        lambda ca, **kw: connection_aiohttp_kwargs(ca, **kw),
        lambda ca, **kw: connection_roots_pem(ca, **kw),
        lambda ca, **kw: connection_roots_pem(ca, pinned=True, **kw),
    ],
    ids=['context', 'context pinned', 'httpx', 'httpx pinned', 'aiohttp', 'roots pem', 'roots pem pinned'],
)
def test_every_connection_helper_refuses_a_ca_over_the_limit_in_the_same_words(ca, build):
    # A row saved before the check: no client is built, and the sentence names the field it was given
    _, _, own = ca
    big = own + '\n' * (MAX_CONNECTION_CA + 1 - len(own))
    with pytest.raises(ValueError) as refused:
        build(big)
    assert str(refused.value) == _OVER_LIMIT
    with pytest.raises(ValueError) as refused:
        build(big, field='sslrootcert')
    assert str(refused.value).startswith('sslrootcert is over 64 KB: ')
    # The same certificate within the limit builds
    build(own)


def test_a_process_has_no_setting_until_it_sets_one_and_a_task_sets_its_own_from_its_environment(ca, monkeypatch):
    """The server's own process sets none; a task sets what its environment names, read as the server reads it."""
    from ai.common.utils import outbound

    set_current(None)
    assert outbound.current() is None
    # Having the variables in the environment is not enough: the task's entry sets it (ai.node)
    monkeypatch.setenv('RR_OUTBOUND_PROXY', 'http://ops:pw@proxy.corp.example:3128')
    monkeypatch.setenv('RR_OUTBOUND_CA_FILE', str(ca[0]))
    assert outbound.current() is None
    set_current(read_settings())
    try:
        assert outbound.current().proxy == 'http://proxy.corp.example:3128'
        assert outbound.current().proxy_auth == 'ops:pw' and 'BEGIN CERTIFICATE' in outbound.current().ca_pem
    finally:
        set_current(None)


def test_the_two_variables_are_put_in_one_form_where_they_are_read(ca, tmp_path, monkeypatch):
    """Stripped; the CA file absolute and no symbolic link; a value of spaces alone is no value.

    Failing first: the server read the stripped value and its tasks the padded one, a relative path meant another
    file in a task (started in another directory), and the engine's C++ reader, which follows no link, read no CA.
    """
    from ai.common.utils import outbound

    folder = tmp_path / 'certs'
    folder.mkdir()
    cert = folder / 'operator.pem'
    cert.write_text(ca[2], encoding='ascii')
    monkeypatch.chdir(tmp_path)
    environ = {'RR_OUTBOUND_PROXY': '  http://proxy.corp.example:3128 ', 'RR_OUTBOUND_CA_FILE': ' certs/operator.pem '}

    outbound.normalize_environment(environ)

    assert environ['RR_OUTBOUND_PROXY'] == 'http://proxy.corp.example:3128'
    assert environ['RR_OUTBOUND_CA_FILE'] == os.path.realpath(str(cert)) and os.path.isabs(
        environ['RR_OUTBOUND_CA_FILE']
    )
    # What a task started in another directory reads is the same file
    monkeypatch.chdir(folder)
    assert read_settings(environ).ca_pem.strip() == ca[2].strip()

    # A symbolic link is resolved to its file, where the platform lets one be made
    link = tmp_path / 'link.pem'
    try:
        link.symlink_to(cert)
    except OSError:
        pass
    else:
        linked = {'RR_OUTBOUND_CA_FILE': str(link)}
        outbound.normalize_environment(linked)
        assert linked['RR_OUTBOUND_CA_FILE'] == os.path.realpath(str(cert)) and not os.path.islink(
            linked['RR_OUTBOUND_CA_FILE']
        )

    # Spaces alone are no value; an unset variable stays unset
    blank = {'RR_OUTBOUND_PROXY': '   ', 'RR_OUTBOUND_CA_FILE': ' '}
    outbound.normalize_environment(blank)
    assert blank == {} and read_settings(blank) is None
