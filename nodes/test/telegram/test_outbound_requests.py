# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Every request the Telegram endpoint makes takes the operator's outbound proxy and CA.

aiohttp takes its proxy and its TLS context per request, and its session reads nothing from the
environment, so a request that passes neither goes straight out, past the operator's proxy and
without the operator's CA. The endpoint reads ``aiohttp_kwargs()`` once, when its session opens,
and spreads it into each of its six requests: setWebhook, deleteWebhook, getUpdates, getFile, the
file's download and sendMessage.
"""

import asyncio
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from ai.common.utils import outbound
from ai.common.utils.outbound import Outbound

from .._operator_ca import common_names, private_ca

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))

PROXY = 'http://proxy.corp.example:3128'


@pytest.fixture
def operator_proxy():
    """The install names an outbound proxy with a login and a CA of its own; the setting is put back after the test."""
    before = outbound.current()
    outbound.set_current(
        Outbound(proxy=PROXY, proxy_auth='ops:pr0xy-pw', ca_pem=private_ca('Telegram test operator CA'))
    )
    try:
        yield 'http://ops:pr0xy-pw@proxy.corp.example:3128'
    finally:
        outbound.set_current(before)


def _endpoint(mode: str = 'polling', webhook_url: str = ''):
    """A telegram IEndpoint built without __init__, its config given directly."""
    from telegram.IEndpoint import IEndpoint

    ep = IEndpoint.__new__(IEndpoint)
    ep.target = MagicMock(name='target-endpoint')
    ep.endpoint = MagicMock(name='endpoint')
    ep._bot_token = 'test-token-abcdef'
    ep._mode = mode
    ep._webhook_url = webhook_url
    ep._webhook_secret = 'webhook-secret'
    return ep


class _Response:
    """What one request answers: a JSON body, or bytes for the file's download."""

    status = 200

    def __init__(self, payload):
        self.payload = payload
        self.headers = {}

    async def json(self):
        return self.payload

    async def read(self):
        return b'file'


class _Call:
    """The async context manager aiohttp's get and post return."""

    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *exc):
        return False


class _Session:
    """An aiohttp session stand-in that records each request's keywords and answers it."""

    def __init__(self, stop_polling_after: int = 1):
        self.calls = []
        self._polls_left = stop_polling_after

    def _answer(self, method, url, kwargs):
        self.calls.append((method, url.rsplit('/', 1)[-1], kwargs))
        if url.endswith('/getUpdates'):
            if self._polls_left == 0:
                raise asyncio.CancelledError()
            self._polls_left -= 1
            return _Call(_Response({'ok': True, 'result': []}))
        if url.endswith('/getFile'):
            return _Call(_Response({'ok': True, 'result': {'file_path': 'photo.jpg', 'file_size': 4}}))
        return _Call(_Response({'ok': True}))

    def get(self, url, **kwargs):
        return self._answer('GET', url, kwargs)

    def post(self, url, **kwargs):
        return self._answer('POST', url, kwargs)


def test_the_session_opening_reads_the_operators_setting_once(monkeypatch, operator_proxy):
    # _startup imports aiohttp before anything else; the session itself is not what this reads
    monkeypatch.setitem(sys.modules, 'aiohttp', MagicMock(name='aiohttp-stub'))
    ep = _endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')

    async def refused():
        return False

    ep._setup_webhook = refused
    with pytest.raises(RuntimeError):
        asyncio.run(ep._startup())

    assert ep._outbound['proxy'] == operator_proxy
    # The context every Bot API request carries trusts the operator's CA (beside the machine's roots)
    assert 'Telegram test operator CA' in common_names(ep._outbound['ssl'])


def test_every_request_carries_the_operators_proxy_and_tls_context(monkeypatch, operator_proxy):
    # The poll loop builds its timeout from aiohttp; nothing else of aiohttp is used here
    monkeypatch.setitem(sys.modules, 'aiohttp', MagicMock(name='aiohttp-stub'))
    ep = _endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')
    ep._outbound = outbound.aiohttp_kwargs(system_store=True)
    session = _Session()
    ep._http_session = session

    async def drive():
        assert await ep._setup_webhook() is True
        await ep._poll_loop()
        assert await ep._download_telegram_file('file-1') == b'file'
        await ep._send_message(42, 'hello')

    asyncio.run(drive())

    named = [name for _, name, _ in session.calls]
    assert named == ['deleteWebhook', 'setWebhook', 'getUpdates', 'getUpdates', 'getFile', 'photo.jpg', 'sendMessage']
    for method, name, kwargs in session.calls:
        assert kwargs.get('proxy') == operator_proxy, (method, name)
        assert kwargs.get('ssl') is ep._outbound['ssl'], (method, name)


def test_with_no_setting_each_request_takes_the_machines_store_and_no_proxy(monkeypatch):
    # Unset, the endpoint's kwargs are the machine's store (aiohttp's own default) and no proxy
    before = outbound.current()
    outbound.set_current(None)
    try:
        monkeypatch.setitem(sys.modules, 'aiohttp', MagicMock(name='aiohttp-stub'))
        ep = _endpoint()
        ep._outbound = outbound.aiohttp_kwargs(system_store=True)
        session = _Session()
        ep._http_session = session
        asyncio.run(ep._send_message(42, 'hello'))
    finally:
        outbound.set_current(before)

    ((_, name, kwargs),) = session.calls
    assert name == 'sendMessage' and 'proxy' not in kwargs and kwargs['ssl'] is not None
