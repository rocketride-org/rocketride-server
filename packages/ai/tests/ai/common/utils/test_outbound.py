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
import pytest

from ai.common.utils import outbound
from ai.common.utils.outbound import (
    CA_FILE_VARIABLE,
    PROXY_VARIABLE,
    Outbound,
    aiohttp_kwargs,
    OutboundSettingError,
    from_section,
    httpx_kwargs,
    launch_members,
    outbound_session,
    read_settings,
    requests_kwargs,
    roots_pem,
    set_current,
    urllib_opener,
    with_operator_roots,
)
from ai.modules.task.launcher.base import is_secret_egress_key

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


def test_a_bundle_larger_than_a_launch_carries_is_refused_at_start_naming_the_limit(ca, tmp_path, monkeypatch):
    _cert, _key, pem = ca
    monkeypatch.setattr(outbound, 'MAX_CA_BYTES', len(pem) - 1)
    path = tmp_path / 'big.pem'
    path.write_text(pem, encoding='ascii')
    with pytest.raises(OutboundSettingError, match=f'the most a launch carries is {len(pem) - 1} bytes'):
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


def test_the_launch_members_carry_the_password_only_under_a_name_the_task_file_leaves_out(ca):
    _cert, _key, pem = ca
    members = launch_members(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem))
    assert members == {
        'outboundProxy': 'http://proxy.corp.example:3128',
        'outboundProxyToken': 'ops:pw',
        'outboundCaPem': pem,
    }
    # The task file keeps what is not secret; the token rides the launch line alone (and egress.cpp masks it)
    assert [name for name in members if is_secret_egress_key(name)] == ['outboundProxyToken']
    assert launch_members(None) == {} and launch_members(Outbound(proxy='http://p:1')) == {
        'outboundProxy': 'http://p:1'
    }


def test_an_engine_reads_the_setting_back_from_its_launch_section(ca):
    _cert, _key, pem = ca
    section = {
        'runtime': 'spawn',
        'host': '127.0.0.1',
        'ports': {},
        'token': 't',
        **launch_members(Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem)),
    }
    assert from_section(section) == Outbound(proxy='http://proxy.corp.example:3128', proxy_auth='ops:pw', ca_pem=pem)
    # A section with none, no section, or a member of the wrong type: none
    assert from_section({'runtime': 'spawn'}) is None and from_section(None) is None
    assert from_section({'outboundProxy': 7}) is None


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


def test_the_engines_setting_is_read_once_from_its_launch_line(monkeypatch):
    """Inside an engine, the first call reads engLib.launchEgress(); later calls keep what it read."""
    import sys
    import types

    reads = []
    fake = types.SimpleNamespace(launchEgress=lambda: reads.append(1) or {'outboundProxy': 'http://p.example:8080'})
    monkeypatch.setitem(sys.modules, 'engLib', fake)
    monkeypatch.setattr(outbound, '_current', outbound._UNREAD)
    assert outbound.current() == Outbound(proxy='http://p.example:8080')
    assert outbound.current() == Outbound(proxy='http://p.example:8080') and reads == [1]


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
