# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
The Telegram source's two authentication modes: the Bot Token as always, and a telegram connection beside it.

The root setting ``authMode`` chooses. ``settings`` (the default, and every pipe
saved before the setting existed) is the bot token path, unchanged: an aiohttp
session sends each call to https://api.telegram.org/bot<token>/<method> and the
node is asked for no connection. ``connection`` makes the service's
``telegram`` credential apply (``"when": {"authMode": ["connection"]}``): the
server puts the connection's resolved value under ``credential`` in the
source's config, the endpoint reads it from its serviceConfig, and ``_startup``
builds one httpx client on it (``self.server.async_http``), whose base URL is
the connection's at the proxy (``/h/telegram``) and whose hook adds the label
and the engine's token. The proxy writes ``/bot<token>`` in front of each path.

The connection tests run the node's real client against a stand-in proxy on a
local port, or a stand-in upstream on an ``httpx.MockTransport``, and check:
each Bot API method at ``/h/telegram/<method>`` with no token in the path and
no Authorization of its own, the label and the engine's token, the reply to a
text message as before, a file message answered without any download (the
mode's limit), a node with no connection refused in words, and the proxy's
refusal named in its own words. The settings tests check the requests Telegram
would receive, exactly as on the tip, and that no connection is asked for.
"""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from rocketlib import NoConnectionError, gateway

from ai.egress.client import async_http_client
from ai.egress.label import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import CONTROL, ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))

NODE = NODES_SRC / 'telegram'

#: The proxy path the telegram type is served under: the connection's URL ends with it.
BASE = '/h/telegram'

#: The connection's resolved value, as the server writes it into the source's config. It holds no token.
ACCOUNT = {'control': CONTROL, 'node': 'telegram_1', 'url': f'http://127.0.0.1:7480{BASE}', 'scopes': []}

#: A bot token a pipe stores in its Bot Token field: the settings mode's, never read in the connection mode.
STORED = '123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11'

#: The proxy's refusal sentence: names the type and what was refused, never a value.
REFUSAL = 'The telegram credential does not allow this request'


class _Gateway:
    """The engine's installed gateway, as far as the endpoint reads it: a client on a connection's proxy URL."""

    def __init__(self, url: str, **client_kwargs) -> None:
        self.url = url
        self.client_kwargs = client_kwargs
        self.accounts = []

    def async_http(self, account, scopes=(), **kwargs):
        self.accounts.append(account)
        return async_http_client(egress_credential(self.url), **{**self.client_kwargs, **kwargs})


def _service_config(auth_mode='connection', mode='polling', webhook_url='', account=ACCOUNT, token=None):
    """A source's serviceConfig as its task file carries it: authMode at the root (absent for None), its parameters."""
    parameters = {'mode': mode, 'webhookUrl': webhook_url, **({'botToken': token} if token is not None else {})}
    return {
        **({'authMode': auth_mode} if auth_mode is not None else {}),
        'parameters': parameters,
        **({'credential': account} if account else {}),
    }


def _endpoint(mode='polling', webhook_url='', account=ACCOUNT, auth_mode='connection', token=None):
    """The telegram endpoint as the engine builds it for a self-driven source, its config read as ``_run`` reads it."""
    from telegram.IEndpoint import IEndpoint

    ep = IEndpoint.__new__(IEndpoint)
    ep.target = MagicMock(name='target-endpoint')
    ep.endpoint = MagicMock(name='endpoint')
    ep.endpoint.serviceConfig = _service_config(auth_mode, mode, webhook_url, account, token)
    _read_config(ep)
    ep._inflight = set()
    return ep


def _read_config(ep):
    """``_run``'s config step, without its shared server and its wait: what it stores on the endpoint."""
    from ai import node

    with (
        patch.object(node, 'require_shared_web_server', side_effect=RuntimeError('stop after the config')),
        pytest.raises(RuntimeError, match='stop after the config'),
    ):
        ep._run()


def _run(coro):
    """Run one coroutine of the endpoint's on a loop of its own."""
    return asyncio.run(coro)


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_telegram_credential_only_in_the_connection_mode():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'telegram', 'when': {'authMode': ['connection']}}
    # authMode is a root setting (when reads root settings only), the bot token path its default
    assert service['properties'][:2] == ['type', 'telegram.authMode']
    auth_mode = service['propertyDefinitions']['telegram.authMode']
    assert auth_mode['default'] == 'settings'
    assert [value for value, _ in auth_mode['enum']] == ['settings', 'connection']
    # The Bot Token field stays, with its variable, in its group; it is no longer required (a
    # connection-mode pipe holds none), and the settings mode refuses an empty one at its start
    token = service['propertyDefinitions']['telegram.botToken']
    assert token['secret'] is True and token['env'] == 'ROCKETRIDE_TELEGRAM_BOT_TOKEN'
    assert 'required' not in token
    assert service['properties'][2]['properties'] == ['telegram.botToken', 'telegram.mode', 'telegram.webhookUrl']
    # Nothing is dropped: a pipe saved before the setting existed loads and runs as it did
    assert service['legacy']['dropped'] == [] and 'warn' not in service['legacy']
    assert service['lanes'] == {'_source': ['text', 'image', 'audio', 'video', 'tags']}


# =============================================================================
# The mode, read from the serviceConfig
# =============================================================================


def test_a_pipe_with_no_auth_mode_runs_the_bot_token_path_and_reads_no_connection():
    ep = _endpoint(auth_mode=None, account=None, token=STORED)

    assert (ep._auth_mode, ep._bot_token, ep._account) == ('settings', STORED, None)


def test_the_connection_mode_reads_the_connection_and_never_the_stored_token():
    ep = _endpoint(token=STORED)

    assert ep._auth_mode == 'connection' and ep._account == ACCOUNT
    # A Bot Token the pipe still stores is not read into the node
    assert ep._bot_token == '' and STORED not in json.dumps(ep._account)


def test_a_node_with_no_connection_is_refused_in_words_and_builds_no_client():
    gateway._test_gateway(_Gateway('http://127.0.0.1:7480' + BASE))
    ep = _endpoint(account=None)

    assert ep._account is None
    with patch('telegram.IEndpoint.monitorStatus') as status:
        with pytest.raises(NoConnectionError, match='no connection'):
            _run(ep._startup())
    status.assert_called_once_with('Telegram Bot: no connection')
    assert ep._client is None and gateway._installed().accounts == []


def test_webhook_registration_reaches_the_proxy_with_the_label_and_no_token():
    """A real socket: _startup and _shutdown in webhook mode, every Bot API call at the stand-in proxy.

    The pipe still stores a Bot Token: in the connection mode it reaches no request, no log line and no monitor.
    """
    webhook = 'https://bots.example.com/telegram/webhook'
    with StandInProxy({'ok': True, 'result': True}) as proxy:
        gateway._test_gateway(_Gateway(proxy.url(BASE)))
        ep = _endpoint(mode='webhook', webhook_url=webhook, token=STORED)

        async def lifecycle():
            await ep._startup()
            await ep._shutdown()

        with (
            patch('telegram.IEndpoint.monitorUser') as user,
            patch('telegram.IEndpoint.monitorStatus') as status,
            patch('telegram.IEndpoint.debug') as debug,
        ):
            _run(lifecycle())

    said = json.dumps([str(call) for mock in (user, status, debug) for call in mock.call_args_list])
    assert STORED not in json.dumps(proxy.requests) and STORED not in said

    assert gateway._installed().accounts == [ACCOUNT]
    # deleteWebhook then setWebhook at start, deleteWebhook again at shutdown
    assert [(r['method'], r['path']) for r in proxy.requests] == [
        ('POST', f'{BASE}/deleteWebhook'),
        ('POST', f'{BASE}/setWebhook'),
        ('POST', f'{BASE}/deleteWebhook'),
    ]
    for request in proxy.requests:
        headers = request['headers']
        assert headers[CREDENTIAL_HEADER] == LABEL
        assert headers[ENGINE_HEADER] == ENGINE_TOKEN
        # No token of the node's in any slot: the proxy writes the connection's into the path
        assert 'authorization' not in headers
        assert '/bot' not in request['path']
    # The secret_token Telegram echoes on each update is this run's own random value, not a token
    body = proxy.requests[1]['body']
    assert body == {'url': webhook, 'secret_token': ep._webhook_secret}
    assert len(ep._webhook_secret) == 64
    # The monitor names the connection, and shows nothing of a token
    (info,) = user.call_args_list[0].args[0]
    assert info['auth-key'] == 'held by the Telegram connection'
    assert ep._client is None


def test_a_text_message_is_answered_through_the_proxy_as_before():
    with StandInProxy({'ok': True, 'result': {'message_id': 2}}) as proxy:
        gateway._test_gateway(_Gateway(proxy.url(BASE)))
        ep = _endpoint()
        ep._run_text_pipeline = MagicMock(return_value='the answer')

        async def handle():
            ep._client = ep.server.async_http(ep._account)
            try:
                await ep._handle_update({'update_id': 7, 'message': {'chat': {'id': 42}, 'text': 'hello'}})
            finally:
                await ep._client.aclose()

        _run(handle())

    ep._run_text_pipeline.assert_called_once_with('hello', 42)
    (request,) = proxy.requests
    assert (request['method'], request['path']) == ('POST', f'{BASE}/sendMessage')
    assert request['body'] == {'chat_id': 42, 'text': 'the answer'}
    assert request['headers'][CREDENTIAL_HEADER] == LABEL and 'authorization' not in request['headers']


@pytest.mark.parametrize(
    'message',
    [
        {'photo': [{'file_id': 'p-small'}, {'file_id': 'p-large'}]},
        {'document': {'file_id': 'd-1', 'mime_type': 'application/pdf'}},
        {'audio': {'file_id': 'a-1'}},
        {'voice': {'file_id': 'v-1'}},
        {'video': {'file_id': 'm-1'}},
    ],
    ids=['photo', 'document', 'audio', 'voice', 'video'],
)
def test_a_file_message_is_answered_without_any_download(message):
    """Files are not offered on a connection: no getFile, no file URL, nothing on a media lane."""
    from telegram.IEndpoint import _FILES_NOT_READ

    with StandInProxy({'ok': True, 'result': {'message_id': 3}}) as proxy:
        gateway._test_gateway(_Gateway(proxy.url(BASE)))
        ep = _endpoint()
        ep._run_text_pipeline = MagicMock(return_value='never')

        async def handle():
            ep._client = ep.server.async_http(ep._account)
            try:
                await ep._handle_update({'update_id': 8, 'message': {'chat': {'id': 42}, **message}})
            finally:
                await ep._client.aclose()

        _run(handle())

    ep._run_text_pipeline.assert_not_called()
    ep.target.getPipe.assert_not_called()
    (request,) = proxy.requests
    assert (request['method'], request['path']) == ('POST', f'{BASE}/sendMessage')
    assert request['body'] == {'chat_id': 42, 'text': _FILES_NOT_READ}


def test_polling_sends_get_updates_with_its_three_query_names_on_the_connection():
    """The real poll loop, one round: getUpdates through the proxy, its update handed on, then stopped."""
    seen = []
    update = {'update_id': 9, 'message': {'chat': {'id': 42}, 'text': 'hi'}}

    def upstream(request):
        seen.append(request)
        return httpx.Response(200, json={'ok': True, 'result': [update]})

    gateway._test_gateway(_Gateway('http://127.0.0.1:7480' + BASE, transport=httpx.MockTransport(upstream)))
    ep = _endpoint()
    # Handing on the first update stops the loop, as _shutdown's cancel does
    ep._handle_update = AsyncMock(side_effect=asyncio.CancelledError)

    async def poll_once():
        ep._client = ep.server.async_http(ep._account)
        try:
            await ep._poll_loop()
        finally:
            await ep._client.aclose()

    _run(poll_once())
    ep._handle_update.assert_awaited_once_with(update)
    (request,) = seen
    assert request.method == 'GET' and request.url.path == f'{BASE}/getUpdates'
    assert dict(request.url.params) == {'offset': '0', 'timeout': '30', 'limit': '100'}
    assert request.headers[CREDENTIAL_HEADER] == LABEL and 'authorization' not in request.headers


def test_a_refusal_by_the_egress_proxy_is_named_in_the_proxys_words():
    def upstream(_request):
        return httpx.Response(
            403,
            headers={'x-rr-proxy': 'refused'},
            json={'error': 'request_not_allowed', 'message': REFUSAL},
        )

    gateway._test_gateway(_Gateway('http://127.0.0.1:7480' + BASE, transport=httpx.MockTransport(upstream)))
    ep = _endpoint()

    async def reply():
        ep._client = ep.server.async_http(ep._account)
        try:
            await ep._send_message(42, 'hello')
        finally:
            await ep._client.aclose()

    with patch('telegram.IEndpoint.debug') as debug:
        _run(reply())

    (logged,) = [call.args[0] for call in debug.call_args_list if 'sendMessage failed' in call.args[0]]
    assert f'refused by the egress proxy: {REFUSAL}' in logged
    assert 'HTTP 403' not in logged


def test_telegrams_own_failure_keeps_its_description():
    """A wrong or revoked token is Telegram's answer, passed on by the proxy: ok false, its description."""

    def upstream(_request):
        return httpx.Response(401, json={'ok': False, 'error_code': 401, 'description': 'Unauthorized'})

    gateway._test_gateway(_Gateway('http://127.0.0.1:7480' + BASE, transport=httpx.MockTransport(upstream)))
    ep = _endpoint()

    async def call():
        ep._client = ep.server.async_http(ep._account)
        try:
            return await ep._proxy_api('POST', 'sendMessage', json={'chat_id': 1, 'text': 'x'})
        finally:
            await ep._client.aclose()

    assert _run(call()) == {'ok': False, 'error_code': 401, 'description': 'Unauthorized'}


# =============================================================================
# The settings mode (the Bot Token): the requests Telegram receives, as on the tip
# =============================================================================


class _FakeAiohttp:
    """``aiohttp`` as the settings mode uses it: a session that records each request and answers from ``routes``.

    ``routes`` maps a URL to the JSON its answer holds (``json()``) or the bytes it holds (``read()``).
    """

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        self.closed = False
        fake = self

        class ClientTimeout:
            def __init__(self, total=None):
                self.total = total

        class _Answer:
            def __init__(self, body):
                self.body = body
                self.headers = {}

            async def json(self):
                return self.body

            async def read(self):
                return self.body

        class _Request:
            def __init__(self, body):
                self.answer = _Answer(body)

            async def __aenter__(self):
                return self.answer

            async def __aexit__(self, *exc):
                return False

        class ClientSession:
            def post(self, url, **kwargs):
                fake.requests.append(('POST', url, kwargs))
                return _Request(fake.routes[url])

            def get(self, url, **kwargs):
                fake.requests.append(('GET', url, kwargs))
                return _Request(fake.routes[url])

            async def close(self):
                fake.closed = True

        self.ClientTimeout = ClientTimeout
        self.ClientSession = ClientSession


#: The Bot API as the settings mode reaches it: the token in the path, straight to Telegram.
_BOT = f'https://api.telegram.org/bot{STORED}'


def test_the_settings_mode_registers_its_webhook_straight_with_telegram_and_asks_for_no_connection(monkeypatch):
    webhook = 'https://bots.example.com/telegram/webhook'
    fake = _FakeAiohttp({f'{_BOT}/deleteWebhook': {'ok': True}, f'{_BOT}/setWebhook': {'ok': True}})
    monkeypatch.setitem(sys.modules, 'aiohttp', fake)
    gateway._test_gateway(_Gateway('http://127.0.0.1:7480' + BASE))
    # No authMode: a pipe saved before the setting existed. The server gave it no connection
    ep = _endpoint(mode='webhook', webhook_url=webhook, auth_mode=None, account=None, token=STORED)

    async def lifecycle():
        await ep._startup()
        await ep._shutdown()

    with patch('telegram.IEndpoint.monitorUser') as user, patch('telegram.IEndpoint.monitorStatus'):
        _run(lifecycle())

    # Exactly the tip's requests: deleteWebhook (no body), setWebhook (url and secret), deleteWebhook
    assert fake.requests == [
        ('POST', f'{_BOT}/deleteWebhook', {}),
        ('POST', f'{_BOT}/setWebhook', {'json': {'url': webhook, 'secret_token': ep._webhook_secret}}),
        ('POST', f'{_BOT}/deleteWebhook', {}),
    ]
    assert fake.closed and ep._client is None
    # No connection was asked for, and the monitor shows the token's last six characters, as before
    assert gateway._installed().accounts == []
    (info,) = user.call_args_list[0].args[0]
    assert (info['auth-text'], info['auth-key']) == ('Bot Token (last 6 chars)', f'...{STORED[-6:]}')


def test_the_settings_mode_polls_straight_with_telegram_with_its_35_second_limit(monkeypatch):
    update = {'update_id': 9, 'message': {'chat': {'id': 42}, 'text': 'hi'}}
    fake = _FakeAiohttp({f'{_BOT}/getUpdates': {'ok': True, 'result': [update]}})
    monkeypatch.setitem(sys.modules, 'aiohttp', fake)
    ep = _endpoint(auth_mode='settings', account=None, token=STORED)
    ep._http_session = fake.ClientSession()
    ep._handle_update = AsyncMock(side_effect=asyncio.CancelledError)

    _run(ep._poll_loop())

    ((method, url, kwargs),) = fake.requests
    assert (method, url, kwargs['params']) == ('GET', f'{_BOT}/getUpdates', {'offset': 0, 'timeout': 30, 'limit': 100})
    assert kwargs['timeout'].total == 35
    ep._handle_update.assert_awaited_once_with(update)


def test_the_settings_mode_downloads_a_file_and_replies_straight_with_telegram(monkeypatch):
    """The media lanes still carry data in the settings mode: getFile, the file URL, the pipeline, the reply."""
    fake = _FakeAiohttp(
        {
            f'{_BOT}/getFile': {'ok': True, 'result': {'file_path': 'photos/file_1.jpg', 'file_size': 3}},
            f'https://api.telegram.org/file/bot{STORED}/photos/file_1.jpg': b'abc',
            f'{_BOT}/sendMessage': {'ok': True},
        }
    )
    ep = _endpoint(auth_mode=None, account=None, token=STORED)
    ep._http_session = fake.ClientSession()
    ep._run_binary_pipeline = MagicMock(return_value='a photo')

    _run(ep._handle_update({'update_id': 8, 'message': {'chat': {'id': 42}, 'photo': [{'file_id': 'p-1'}]}}))

    assert fake.requests == [
        ('GET', f'{_BOT}/getFile', {'params': {'file_id': 'p-1'}}),
        ('GET', f'https://api.telegram.org/file/bot{STORED}/photos/file_1.jpg', {}),
        ('POST', f'{_BOT}/sendMessage', {'json': {'chat_id': 42, 'text': 'a photo'}}),
    ]
    ep._run_binary_pipeline.assert_called_once_with(b'abc', 'image/jpeg', 'p-1', 42)
