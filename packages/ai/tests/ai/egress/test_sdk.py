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

import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import httpx
import pytest

from ai.common.egress_chat import EgressChat
from ai.egress.client import PLACEHOLDER_KEY, Credential
from ai.egress.sdk import (
    OffProxyRequest,
    ProxyRefused,
    chat_openai_kwargs,
    sdk_http2_clients,
    sdk_http_client,
    sdk_http_clients,
    sdk_requests_session,
)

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


# ==== The requests session (google-cloud-storage) ================================


class _Proxy:
    """A local server standing in for the proxy: 200 for /ok, the proxy's refusal for /refused; it records each request."""

    def __init__(self) -> None:
        self.seen = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return None

            def do_GET(self):  # noqa: N802 - the http.server hook's name
                owner.seen.append((self.path, {k.lower(): v for k, v in self.headers.items()}))
                if self.path.endswith('/refused'):
                    body = json.dumps(
                        {'error': 'scope_refused', 'message': 'The google_storage connection does not list "x"'}
                    )
                    self.send_response(403)
                    self.send_header('x-rr-proxy', 'refused')
                else:
                    body = json.dumps({'ok': True})
                    self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body.encode())

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/h/google_storage'

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_the_requests_session_sends_to_the_proxy_only_with_its_hooks_and_raises_a_refusal_in_its_words():
    proxy = _Proxy()
    credential = Credential(url=proxy.url, key=LABEL, verify=ssl.create_default_context(), token=TOKEN)
    session = sdk_requests_session(credential)
    try:
        # A request for the proxy carries the label and the engine's token; the environment's proxies are not trusted
        assert session.get(f'{proxy.url}/ok').json() == {'ok': True}
        path, headers = proxy.seen[0]
        assert path == '/h/google_storage/ok' and credential.headers().items() <= headers.items()
        assert session.trust_env is False

        # The proxy's refusal is raised in its own words, before an SDK reads a body it was not written for
        with pytest.raises(ProxyRefused, match='does not list "x"'):
            session.get(f'{proxy.url}/refused')

        # Another origin is never sent to, and the error names the origin only (not the path or query)
        with pytest.raises(OffProxyRequest, match=r'https://storage\.googleapis\.com:443') as off:
            session.get('https://storage.googleapis.com/download/storage/v1/b/b/o/secret-name?alt=media')
        assert 'secret-name' not in str(off.value)
        assert len(proxy.seen) == 2
        # A PermissionError, never a ConnectionError an SDK would retry
        assert not isinstance(off.value, ConnectionError)
    finally:
        session.close()
        proxy.close()


def test_the_requests_session_uses_the_hops_context_and_never_loads_a_ca_file_into_it():
    context = ssl.create_default_context()
    credential = Credential(url='https://proxy.example:7480/h/google_storage', key=LABEL, verify=context, token=TOKEN)
    session = sdk_requests_session(credential)
    try:
        adapter = session.get_adapter('https://proxy.example:7480/')
        assert adapter.poolmanager.connection_pool_kw['ssl_context'] is context
        # requests' own bundle (certifi) is never set on a connection: urllib3 would load it INTO the shared context
        conn = SimpleNamespace(cert_reqs=None, ca_certs='certifi.pem', ca_cert_dir='certs')
        adapter.cert_verify(conn, 'https://proxy.example:7480/x', True, None)
        assert (conn.cert_reqs, conn.ca_certs, conn.ca_cert_dir) == ('CERT_REQUIRED', None, None)
        # Even asked not to verify, it verifies: the context decides, never the caller
        adapter.cert_verify(conn, 'https://proxy.example:7480/x', False, None)
        assert conn.cert_reqs == 'CERT_REQUIRED'
    finally:
        session.close()
