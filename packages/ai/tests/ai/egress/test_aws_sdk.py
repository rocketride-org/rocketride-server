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
Tests for ai.egress.aws_sdk: botocore names its binding part to the proxy, and to nothing else (R401).

A real botocore client is built and called; a handler registered last on its
``before-send`` event (after every other, the hook's included) records the
request as it would leave and stops it there, so nothing is sent anywhere.
botocore is a test dependency (``tests/requirements.txt``).
"""

from __future__ import annotations

import sys

import botocore.session
import pytest
from botocore.config import Config

from ai.egress import aws_sdk
from ai.egress.aws_sdk import HANDLER_ID, install_botocore_binding_hook, put_binding
from ai.egress.client import set_binding_source
from ai.egress.label import NO_BINDING

#: The proxy's listener, as the gateway names it.
PROXY = 'http://127.0.0.1:7480'
ORIGINS = {('http', '127.0.0.1', 7480), ('http', '127.0.0.1', 7489)}
BINDING = 'a' * 32


class _Sent(Exception):
    """Raised by the recording handler: the request went no further."""


@pytest.fixture(autouse=True)
def _unhooked_after(monkeypatch):
    """Each test leaves botocore, the hook's origins and the binding source as it found them."""
    monkeypatch.setattr(botocore.session.Session, '__init__', botocore.session.Session.__init__)
    monkeypatch.setattr(aws_sdk, '_proxy_origins', aws_sdk._proxy_origins)
    yield
    set_binding_source(None)


@pytest.fixture
def current():
    """A binding source answering what the test sets in ``current['binding']``."""
    state = {'binding': BINDING}
    set_binding_source(lambda: state['binding'])
    return state


def _client(session, endpoint=f'{PROXY}/h/s3'):
    """An S3 client of ``session`` aimed at ``endpoint``, as a node builds one on its credential."""
    return session.create_client(
        's3',
        region_name='us-east-1',
        endpoint_url=endpoint,
        aws_access_key_id='AKIDEXAMPLE',
        aws_secret_access_key='not-a-secret',
        aws_session_token='engine-token',
        config=Config(s3={'addressing_style': 'path'}, retries={'max_attempts': 0}),
    )


def _sent(client):
    """The headers one call's request carried as it would leave (lower-cased names), after every before-send handler."""
    seen = {}

    def record(request, **kwargs):
        seen.update({name.lower(): value for name, value in request.headers.items()})
        raise _Sent()

    client.meta.events.register_last('before-send', record)
    with pytest.raises(_Sent):
        client.head_bucket(Bucket='bucket')
    return seen


def test_a_session_built_after_installation_names_the_current_binding_to_the_proxy(current):
    # Failing first: botocore has no hook of its own, so without this its request names no binding part
    assert install_botocore_binding_hook(ORIGINS) is True
    assert _sent(_client(botocore.session.Session()))['x-rr-binding'] == BINDING


def test_with_no_request_current_it_names_the_explicit_none(current):
    install_botocore_binding_hook(ORIGINS)
    current['binding'] = ''
    assert _sent(_client(botocore.session.Session()))['x-rr-binding'] == NO_BINDING


def test_it_reads_the_binding_as_each_request_is_sent_not_when_the_client_is_built(current):
    install_botocore_binding_hook(ORIGINS)
    client = _client(botocore.session.Session())
    current['binding'] = 'b' * 32
    assert _sent(client)['x-rr-binding'] == 'b' * 32


@pytest.mark.parametrize(
    'endpoint', ['http://127.0.0.1:9999/h/s3', 'https://127.0.0.1:7480/h/s3', 'https://s3.us-east-1.amazonaws.com']
)
def test_a_request_to_anything_but_the_proxy_is_left_untouched(current, endpoint):
    # another port, another scheme, AWS itself: the binding is the proxy's alone
    install_botocore_binding_hook(ORIGINS)
    assert 'x-rr-binding' not in _sent(_client(botocore.session.Session(), endpoint))


@pytest.mark.parametrize('host', ['localhost', 'LOCALHOST', '127.0.0.1', '127.1.2.3', '[::1]'])
def test_a_loopback_host_is_the_proxys_whichever_name_it_goes_by(current, host):
    # Failing first: the endpoints say 127.0.0.1 and a credential URL may say localhost, and an exact match left
    # that request unhooked. Any loopback name on the proxy's port and scheme is the proxy's
    install_botocore_binding_hook(ORIGINS)
    assert _sent(_client(botocore.session.Session(), f'http://{host}:7480/h/s3'))['x-rr-binding'] == BINDING


@pytest.mark.parametrize(
    'endpoint', ['http://localhost:9999/h/s3', 'https://localhost:7480/h/s3', 'http://10.0.0.1:7480']
)
def test_loopback_is_matched_on_its_port_and_scheme_too_and_another_host_is_not(current, endpoint):
    # the pair: a loopback name on another port or scheme, and a non-loopback host on the proxy's port, stay untouched
    install_botocore_binding_hook(ORIGINS)
    assert 'x-rr-binding' not in _sent(_client(botocore.session.Session(), endpoint))


@pytest.mark.parametrize('host', ['127.collector.example', '127.0.0.1.example', 'loopback'])
def test_a_dns_name_that_only_looks_loopback_is_not_the_proxys(current, host):
    # Failing first (CodeRabbit on #3746): a "127." prefix matched a DNS name, and the name "loopback" matched the
    # sentinel every loopback host was read as, so the binding went to that endpoint. An address is parsed now
    install_botocore_binding_hook(ORIGINS)
    assert 'x-rr-binding' not in _sent(_client(botocore.session.Session(), f'http://{host}:7480/h/s3'))


def test_a_binding_set_by_the_caller_is_replaced_not_doubled(current):
    install_botocore_binding_hook(ORIGINS)
    client = _client(botocore.session.Session())

    def forge(request, **kwargs):
        request.headers['x-rr-binding'] = 'forged'

    client.meta.events.register_first('before-send', forge)
    assert _sent(client)['x-rr-binding'] == BINDING


def test_a_session_built_before_installation_is_not_affected(current):
    # its handlers were copied before the wrapper existed: its requests stay unhooked (no binding part), which
    # the proxy serves on the hold and counts; that is why the signing lane stays in UNBOUND_CARRIERS
    before = botocore.session.Session()
    install_botocore_binding_hook(ORIGINS)
    assert 'x-rr-binding' not in _sent(_client(before))
    # the pair: one built after is hooked
    assert _sent(_client(botocore.session.Session()))['x-rr-binding'] == BINDING


def test_installing_twice_wraps_once_and_the_handler_runs_once_per_request(current, monkeypatch):
    calls = []
    real = aws_sdk.put_binding
    monkeypatch.setattr(aws_sdk, 'put_binding', lambda request, **kwargs: calls.append(1) or real(request, **kwargs))
    install_botocore_binding_hook(ORIGINS)
    wrapped = botocore.session.Session.__init__
    install_botocore_binding_hook(ORIGINS)
    assert botocore.session.Session.__init__ is wrapped
    session = botocore.session.Session()
    # registered by its id: registering it again on the same session adds nothing
    session.register('before-send', aws_sdk.put_binding, unique_id=HANDLER_ID)
    assert _sent(_client(session))['x-rr-binding'] == BINDING
    assert calls == [1]


def test_a_second_installation_takes_the_gateways_origins(current):
    install_botocore_binding_hook({('http', '127.0.0.1', 9999)})
    install_botocore_binding_hook(ORIGINS)
    assert _sent(_client(botocore.session.Session()))['x-rr-binding'] == BINDING


def test_without_botocore_nothing_is_installed(monkeypatch):
    # botocore missing is harmless: no wrapper, no error
    monkeypatch.setitem(sys.modules, 'botocore.session', None)
    original = botocore.session.Session.__init__
    assert install_botocore_binding_hook(ORIGINS) is False
    assert botocore.session.Session.__init__ is original


def test_the_handler_never_answers_for_the_request(monkeypatch):
    # a before-send handler's answer is taken as the response: it must always be None, a bad request included
    class Odd:
        url = PROXY + '/h/s3/b'
        headers = None  # setting a header fails: the request goes unhooked, never fails over it

    monkeypatch.setattr(aws_sdk, '_proxy_origins', frozenset(ORIGINS))
    assert put_binding(Odd()) is None
    assert put_binding(object()) is None
