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

import importlib.util
import ssl
from pathlib import Path

import httpx
import pytest

from ai.common.utils import outbound
from ai.common.utils.outbound import (
    CA_FILE_VARIABLE,
    PROXY_VARIABLE,
    Outbound,
    OutboundSettingError,
    from_section,
    httpx_kwargs,
    launch_members,
    read_settings,
    requests_kwargs,
    set_current,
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
        ('socks5://ops:pr0xy-S3cret%21@proxy.corp.example:1080', 'scheme'),
        ('http://ops:pr0xy-S3cret%21@:3128', 'host'),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example', 'port'),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example:99999', 'port'),
        ('http://ops:pr0xy-S3cret%21@proxy.corp.example:3128/path?q=1', 'path'),
    ],
    ids=['scheme', 'no-host', 'no-port', 'bad-port', 'path'],
)
def test_a_proxy_url_that_cannot_be_used_is_refused_naming_the_variable_never_the_value(value, why):
    with pytest.raises(OutboundSettingError) as refused:
        read_settings({PROXY_VARIABLE: value})
    message = str(refused.value)
    assert message.startswith(f'{PROXY_VARIABLE} is not a usable proxy URL') and why in message
    assert 'S3cret' not in message and 'ops' not in message and 'proxy.corp' not in message


def test_a_ca_file_is_read_as_pem_text_that_loads(ca, tmp_path):
    _cert, _key, pem = ca
    path = tmp_path / 'operator.pem'
    path.write_text(pem, encoding='ascii')
    assert read_settings({CA_FILE_VARIABLE: str(path)}).ca_pem == pem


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
