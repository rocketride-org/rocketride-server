# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The operator's own outbound credentials, masked in every control's text.

Every engine holds the password of ``RR_OUTBOUND_PROXY`` and hands it to its nodes' clients inside the proxy URL, and
the server's ambient proxy variables often hold the same one. Each case below is a way that password reaches text a
caller or a log sees: aiohttp's proxy error (its text and its repr, built from aiohttp's own classes), a node logging
what an outbound helper gave it, and the password's spellings (decoded, percent-encoded, as aiohttp's URL library
re-quotes it, and the base64 of the Basic pair).
"""

import base64
import urllib.parse
import uuid

import pytest

from ai.common.utils import outbound
from ai.common.utils.outbound import Outbound
from ai.modules.task import credential_scrub

#: A password with a character yarl keeps decoded (!) and one it keeps encoded (/), so its three spellings differ
PASSWORD = 'Prx!pw/2026-x'
PROXY_AUTH = 'ops:Prx%21pw%2F2026-x'
PROXY = 'http://proxy.corp.example:3128'


@pytest.fixture
def operator():
    """The operator's group registered from the outbound setting; dropped, and the setting put back, afterwards."""
    before = outbound.current()
    setting = Outbound(proxy=PROXY, proxy_auth=PROXY_AUTH)
    outbound.set_current(setting)
    credential_scrub.register_operator(PROXY_AUTH, {})
    try:
        yield setting
    finally:
        outbound.set_current(before)
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


def _control():
    return 'control-' + uuid.uuid4().hex


def _shows_password(text: str) -> bool:
    """Whether any spelling of PASSWORD, or the Basic pair's base64, is still in the text."""
    pair = base64.b64encode(f'ops:{PASSWORD}'.encode()).decode()
    return any(part in text for part in ('Prx!pw/2026', 'Prx%21pw%2F2026', 'Prx!pw%2F2026', pair))


def test_the_three_spellings_differ_and_each_is_masked(operator):
    # Decoded, as the outbound helpers write it, and as aiohttp's URL library prints it
    spellings = [PASSWORD, 'Prx%21pw%2F2026-x', 'Prx!pw%2F2026-x']
    assert credential_scrub._yarl_requoted(PASSWORD) == 'Prx!pw%2F2026-x'
    for spelling in spellings:
        assert credential_scrub.mask(f'proxy said no to {spelling}', [_control()]) == 'proxy said no to ***'


def test_aiohttps_proxy_error_text_and_repr_are_masked(operator):
    # A CONNECT the proxy refuses (a 407 for a bad password, a 403 for a blocked domain): aiohttp's own exception,
    # built for the proxy URL the outbound helper hands the client, with the Basic header aiohttp derives from it
    aiohttp = pytest.importorskip('aiohttp')
    from multidict import CIMultiDict, CIMultiDictProxy
    from yarl import URL

    proxy_url = URL(outbound.aiohttp_kwargs()['proxy'])
    header = aiohttp.BasicAuth(proxy_url.user or '', proxy_url.password or '').encode()
    info = aiohttp.RequestInfo(
        proxy_url, 'CONNECT', CIMultiDictProxy(CIMultiDict({'Proxy-Authorization': header})), proxy_url
    )
    error = aiohttp.ClientHttpProxyError(info, (), status=403, message='Forbidden')
    text, shown = str(error), repr(error)
    # Unmasked, both quote the password: the text in yarl's spelling, the repr in the header's base64 too
    assert 'Prx!pw%2F2026' in text and _shows_password(shown)

    for raw in (text, shown):
        assert not _shows_password(credential_scrub.mask(raw, [_control()]))


@pytest.mark.parametrize('helper', ['requests_kwargs', 'aiohttp_kwargs', 'httpx_kwargs'])
def test_a_node_logging_an_outbound_helpers_answer_shows_no_password(operator, helper):
    # The helper's answer holds the proxy URL with its password, percent-encoded as outbound writes it
    answer = repr(getattr(outbound, helper)())
    assert _shows_password(answer)
    assert not _shows_password(credential_scrub.mask(answer, [_control()]))


def test_the_operators_group_masks_every_controls_text_and_an_event(operator):
    # Whatever control a text belongs to, and with no control named at all
    for keys in ([_control()], [], ()):
        assert credential_scrub.mask(f'{PROXY}?auth=ops:{PASSWORD}', keys).endswith('auth=***')
    body = {'message': f'proxy refused ops:{PASSWORD}'}
    credential_scrub.mask_event('apaevt_status_error', body, [_control()])
    assert body == {'message': 'proxy refused ***'}


def test_the_ambient_proxy_variables_passwords_join_the_group():
    # Either case of the names, each URL's own password; a variable with no password adds nothing
    environ = {
        'https_proxy': 'http://corp:Amb!ent%2Fpw99@proxy.corp.example:8080',
        'HTTP_PROXY': 'http://other:S3cond-pass@proxy.corp.example:8080',
        'ALL_PROXY': 'http://proxy.corp.example:8080',
        'NO_PROXY': 'http://x:NotAProxyPw1@ignored.example',
    }
    try:
        credential_scrub.register_operator('', environ)
        masked = credential_scrub.mask('one Amb!ent/pw99 two S3cond-pass three NotAProxyPw1', [_control()])
        assert masked == 'one *** two *** three NotAProxyPw1'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


def test_a_restart_replaces_the_group_and_a_short_password_is_not_held():
    # A later start's setting replaces the last; a password under the floor is not held (as for every value)
    try:
        credential_scrub.register_operator('ops:First-pass-1', {})
        credential_scrub.register_operator('ops:Second-pass-2', {})
        assert credential_scrub.mask('First-pass-1 Second-pass-2', []) == 'First-pass-1 ***'
        # The password alone is under the floor and shows; its user:password pair is long enough and is masked
        credential_scrub.register_operator('ops:short1', {})
        assert credential_scrub.mask('password short1, login ops:short1', []) == 'password short1, login ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


def test_a_basic_header_aiohttp_builds_over_latin1_bytes_is_masked():
    # aiohttp's BasicAuth (and requests) encode user:password as Latin-1, so a password outside ASCII has a header
    # that is not the base64 of its UTF-8 bytes; that header is held too, beside the UTF-8 one
    latin1_header = 'b3BzOlByeCFw5HNzLzIwMjY='
    utf8_header = base64.b64encode('ops:Prx!päss/2026'.encode()).decode()
    assert base64.b64encode('ops:Prx!päss/2026'.encode('latin-1')).decode() == latin1_header != utf8_header
    try:
        credential_scrub.register_operator('ops:Prx%21p%C3%A4ss%2F2026', {})
        for header in (latin1_header, utf8_header):
            text = f"headers={{'Proxy-Authorization': 'Basic {header}'}}"
            assert credential_scrub.mask(text, [_control()]) == "headers={'Proxy-Authorization': 'Basic ***'}"
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


def test_aiohttps_own_basic_header_for_a_latin1_password_is_masked():
    aiohttp = pytest.importorskip('aiohttp')
    header = aiohttp.BasicAuth('ops', 'Prx!päss/2026').encode()
    try:
        credential_scrub.register_operator('ops:Prx%21p%C3%A4ss%2F2026', {})
        assert credential_scrub.mask(f'Proxy-Authorization: {header}', [_control()]) == 'Proxy-Authorization: Basic ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


@pytest.mark.parametrize(
    'proxy_auth, environ',
    [
        (':Prx%21pw%2F2026', {}),
        ('', {'HTTPS_PROXY': 'http://:Prx%21pw%2F2026@proxy.example:3128'}),
    ],
    ids=['outbound-setting', 'ambient-variable'],
)
def test_a_proxy_login_with_no_user_has_its_basic_pair_masked(proxy_auth, environ):
    # aiohttp sends a Basic header for http://:password@host too, over ':password'
    header = base64.b64encode(b':Prx!pw/2026').decode()
    assert header == 'OlByeCFwdy8yMDI2'
    try:
        credential_scrub.register_operator(proxy_auth, environ)
        assert credential_scrub.mask(f'Proxy-Authorization: Basic {header}', []) == 'Proxy-Authorization: Basic ***'
        assert credential_scrub.mask('refused Prx!pw/2026', []) == 'refused ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


@pytest.mark.parametrize(
    'environ_or_setting',
    ['outbound-setting', 'ambient-variable'],
)
def test_a_proxy_login_with_a_user_longer_than_the_pairing_bound_has_its_basic_pair_masked(environ_or_setting):
    # A proxy URL takes a user of any length; the Basic header the client sends is held whatever that length is
    user = 'svc-' + 'u' * credential_scrub.MAX_BASIC_USER
    assert len(user) > credential_scrub.MAX_BASIC_USER
    header = base64.b64encode(f'{user}:Prx!pw/2026'.encode()).decode()
    proxy_auth, environ = (
        (f'{user}:Prx%21pw%2F2026', {})
        if environ_or_setting == 'outbound-setting'
        else ('', {'HTTPS_PROXY': f'http://{user}:Prx%21pw%2F2026@proxy.example:3128'})
    )
    try:
        credential_scrub.register_operator(proxy_auth, environ)
        assert credential_scrub.mask(f'Proxy-Authorization: Basic {header}', []) == 'Proxy-Authorization: Basic ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)


@pytest.mark.parametrize('environ_or_setting', ['outbound-setting', 'ambient-variable'])
@pytest.mark.parametrize('encoded_user', ['a%0Ab', 'ops%0D%0Aproxy', 'ops%09team'])
def test_a_proxy_login_whose_user_holds_a_control_character_has_its_basic_pair_masked(environ_or_setting, encoded_user):
    # A percent-encoded line break or tab in the user passes the setting's check; every client base64-encodes the
    # decoded pair into its Basic header (no break reaches the header), and that header is held as any other
    url = f'http://{encoded_user}:Prx%21pw%2F2026@proxy.example:8080'
    user = urllib.parse.unquote(encoded_user)
    header = base64.b64encode(f'{user}:Prx!pw/2026'.encode()).decode()
    if environ_or_setting == 'outbound-setting':
        proxy_auth, environ = outbound.read_settings({outbound.PROXY_VARIABLE: url}).proxy_auth, {}
    else:
        proxy_auth, environ = '', {'HTTPS_PROXY': url}
    try:
        credential_scrub.register_operator(proxy_auth, environ)
        assert credential_scrub.mask(f'Proxy-Authorization: Basic {header}', []) == 'Proxy-Authorization: Basic ***'
    finally:
        credential_scrub._held.pop(credential_scrub.OPERATOR_KEY, None)
