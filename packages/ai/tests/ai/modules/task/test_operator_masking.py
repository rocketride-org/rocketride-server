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
