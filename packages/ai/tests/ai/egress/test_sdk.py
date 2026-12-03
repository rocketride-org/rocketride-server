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
The SDK clients aimed at the egress proxy (ai.egress.sdk) and the chat mixin
built on them (ai.common.egress_chat): what every converted node shares (E3a).
"""

import ssl

import httpx
import pytest

from ai.common.egress_chat import EgressChat
from ai.egress.client import PLACEHOLDER_KEY, Credential
from ai.egress.sdk import chat_openai_kwargs, sdk_http2_clients, sdk_http_client, sdk_http_clients

PROXY = 'http://127.0.0.1:5571/h/deepseek/v1'
LABEL = 'ctl~acct~scope'
TOKEN = 'engine-token'


@pytest.fixture
def credential() -> Credential:
    """A node's connection at a local proxy."""
    return Credential(url=PROXY, key=LABEL, verify=ssl.create_default_context(), token=TOKEN)


def _sent(client: httpx.Client, url: str) -> httpx.Request:
    """Send one GET through ``client`` to a transport that answers 200, and return the request as sent."""
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={})

    client._transport = httpx.MockTransport(handler)
    client.get(url)
    return seen[0]


def test_the_sdk_clients_carry_the_hooks_to_the_proxy_and_nowhere_else(credential):
    sync_client, async_client = sdk_http_clients(credential)
    try:
        # A request for the proxy carries the label and the engine's token
        to_proxy = _sent(sync_client, f'{PROXY}/chat/completions')
        assert credential.headers().items() <= to_proxy.headers.items()

        # A request elsewhere (a redirect off the proxy's origin) carries neither
        elsewhere = _sent(sync_client, 'https://elsewhere.example/x')
        for name in credential.headers():
            assert name not in elsewhere.headers

        # The hop's TLS and no tunnelling through the engine's HTTPS_PROXY, on both clients
        assert sync_client._trust_env is False and async_client._trust_env is False
    finally:
        sync_client.close()


def _redirect_chain(lib, client, *, asynchronous: bool) -> list:
    """
    Send one GET to the proxy that answers with a redirect to a foreign origin, following it.

    The proxy's own origin is the stand-in proxy (127.0.0.1:5571); the redirect goes to
    https://elsewhere.example. Returns every request the transport saw, in order.
    """
    seen = []

    def handler(request):
        seen.append(request)
        if request.url.host == '127.0.0.1':
            return lib.Response(302, headers={'location': 'https://elsewhere.example/landing'})
        return lib.Response(200, json={})

    client._transport = lib.MockTransport(handler)
    if asynchronous:
        import asyncio

        asyncio.run(client.get(f'{PROXY}/chat/completions', follow_redirects=True))
    else:
        client.get(f'{PROXY}/chat/completions', follow_redirects=True)
    return seen


@pytest.mark.parametrize('flavour', ['httpx', 'httpx2'])
@pytest.mark.parametrize('asynchronous', [False, True], ids=['sync', 'async'])
def test_a_redirect_off_the_proxy_carries_neither_header(credential, flavour, asynchronous):
    # The first hop goes to the proxy with both; the hop the proxy redirects to, on another
    # origin, gets neither: the request hook strips them (the auth flow copies the first
    # request's headers onto every hop it follows)
    lib = pytest.importorskip(flavour)
    sync_client, async_client = (sdk_http2_clients if flavour == 'httpx2' else sdk_http_clients)(credential)
    try:
        seen = _redirect_chain(lib, async_client if asynchronous else sync_client, asynchronous=asynchronous)
        assert [request.url.host for request in seen] == ['127.0.0.1', 'elsewhere.example']
        assert credential.headers().items() <= seen[0].headers.items()
        for name in credential.headers():
            assert name not in seen[1].headers, name
    finally:
        sync_client.close()


def test_the_sync_client_alone_carries_the_same_hooks_and_timeout(credential):
    # For a node that calls its SDK synchronously only: no async client is built to be left unclosed
    client = sdk_http_client(credential)
    try:
        assert type(client) is httpx.Client
        to_proxy = _sent(client, f'{PROXY}/chat/completions')
        assert credential.headers().items() <= to_proxy.headers.items()
        elsewhere = _sent(client, 'https://elsewhere.example/x')
        for name in credential.headers():
            assert name not in elsewhere.headers
        assert client._trust_env is False
        assert client.timeout == httpx.Timeout(5.0)  # httpx's own default, untouched
    finally:
        client.close()

    timed = sdk_http_client(credential, timeout=300.0)
    try:
        assert timed.timeout == httpx.Timeout(300.0)
    finally:
        timed.close()


def test_the_sdk_clients_set_no_base_url_or_timeout_of_their_own(credential):
    # The SDK addresses each request and sends its own timeout, as before the proxy
    sync_client, _ = sdk_http_clients(credential)
    try:
        assert str(sync_client.base_url) == ''
        assert sync_client.timeout == httpx.Timeout(5.0)  # httpx's own default, untouched
    finally:
        sync_client.close()


def test_a_timeout_given_is_the_clients_default(credential):
    # For an SDK that does not send its own with each request: the node passes the one it had before
    sync_client, async_client = sdk_http_clients(credential, timeout=httpx.Timeout(600.0, connect=10.0))
    try:
        assert sync_client.timeout == httpx.Timeout(600.0, connect=10.0)
        assert async_client.timeout == httpx.Timeout(600.0, connect=10.0)
    finally:
        sync_client.close()
    # None is "no limit", distinct from not giving one
    unlimited, _ = sdk_http_clients(credential, timeout=None)
    try:
        assert unlimited.timeout == httpx.Timeout(None)
    finally:
        unlimited.close()


def test_the_chat_mixin_hands_its_timeout_to_the_clients(credential):
    chat = _Chat(_NotOpenAI())
    chat._egress_begin(credential, timeout=120.0)
    try:
        assert chat._http_client.timeout == httpx.Timeout(120.0)
    finally:
        chat.close()


def test_the_httpx2_clients_run_the_same_hook(credential):
    httpx2 = pytest.importorskip('httpx2')
    sync_client, _ = sdk_http2_clients(credential)
    try:
        assert isinstance(sync_client, httpx2.Client)
        assert isinstance(sync_client._auth, httpx2.Auth)
        assert sync_client._trust_env is False
    finally:
        sync_client.close()


def test_chat_openai_kwargs_aim_at_the_connection_with_a_placeholder_key(credential):
    sync_client, async_client = sdk_http_clients(credential)
    try:
        kwargs = chat_openai_kwargs(credential, sync_client, async_client)
        assert kwargs == {
            'base_url': PROXY,
            'api_key': PLACEHOLDER_KEY,
            'http_client': sync_client,
            'http_async_client': async_client,
            'stream_usage': True,
            'openai_proxy': None,
        }
    finally:
        sync_client.close()


def test_a_chat_openai_builds_on_the_kwargs_with_openai_proxy_set(credential, monkeypatch):
    # LangChain reads OPENAI_PROXY when no proxy is given, and refuses a model with both a
    # proxy and the clients: the explicit None keeps one in the engine's env from breaking it
    langchain_openai = pytest.importorskip('langchain_openai')
    monkeypatch.setenv('OPENAI_PROXY', 'http://proxy.example:3128')
    sync_client, async_client = sdk_http_clients(credential)
    try:
        llm = langchain_openai.ChatOpenAI(model='m', **chat_openai_kwargs(credential, sync_client, async_client))
        assert llm.openai_proxy is None
        with pytest.raises(ValueError, match='openai_proxy'):
            langchain_openai.ChatOpenAI(
                model='m',
                base_url=PROXY,
                api_key=PLACEHOLDER_KEY,
                http_client=sync_client,
                http_async_client=async_client,
            )
    finally:
        sync_client.close()


class _FakeBase:
    """The two ChatBase members the mixin uses: the call's LangChain object and the keyed cache."""

    def __init__(self, llm):
        self._llm = llm
        self._keyed = {}

    def _llm_for(self):
        return self._llm

    def _keyed_handle(self, key, build):
        if key not in self._keyed:
            self._keyed[key] = build()
        return self._keyed[key]


class _Chat(EgressChat, _FakeBase):
    pass


class _OpenAICompatible:
    openai_api_base = PROXY


class _NotOpenAI:
    """An Anthropic or Gemini LangChain object: no OpenAI base URL."""


def test_the_raw_openai_client_sends_through_the_hooks_for_an_openai_compatible_chat(credential):
    pytest.importorskip('openai')
    chat = _Chat(_OpenAICompatible())
    chat._egress_begin(credential)
    try:
        raw = chat.raw_openai_client()
        assert raw is not None
        assert str(raw.base_url).rstrip('/') == PROXY
        assert raw.api_key == PLACEHOLDER_KEY
        # Through the chat's own client, so the proxy's hooks ride every request
        assert raw._client is chat._http_client
        # Built once
        assert chat.raw_openai_client() is raw
    finally:
        chat.close()


def test_a_chat_that_is_not_openai_compatible_gets_no_raw_openai_client(credential):
    chat = _Chat(_NotOpenAI())
    chat._egress_begin(credential)
    try:
        assert chat.raw_openai_client() is None
    finally:
        chat.close()


def test_close_closes_the_client_every_sdk_client_sends_through(credential):
    chat = _Chat(_NotOpenAI())
    chat._egress_begin(credential)
    chat.close()
    assert chat._http_client.is_closed
