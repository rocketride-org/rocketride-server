# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for telegram IEndpoint._run() — dual-mode shared-server contract.

Pins the contract for the source node's two delivery modes:

- Webhook mode: register `/telegram/webhook` POST route on the shared
  server; set state.target; drive _startup; block on shutdown event.
- Polling mode: don't register an HTTP route; set state.target; drive
  _startup (which spawns the polling background task); block on
  shutdown event.

Both modes: NOT constructing a new WebServer, NOT calling .use('data')
(the shared server's `data` module is eager-loaded by node.py).
"""

import asyncio
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_endpoint(mode: str = 'polling', webhook_url: str = ''):
    """Build a telegram IEndpoint bypassing __init__.

    Patches ``_get_telegram_config`` so we control mode / URL without
    touching the engine's serviceConfig machinery; the bot token is the one
    beginEndpoint would have taken from the connection.
    """
    from telegram.IEndpoint import IEndpoint  # noqa: E402

    ep = IEndpoint.__new__(IEndpoint)
    ep.target = MagicMock(name='target-endpoint')
    ep.endpoint = MagicMock(name='endpoint')
    ep._bot_token = 'test-token-abcdef'
    ep._get_telegram_config = MagicMock(
        return_value={
            'mode': mode,
            'webhookUrl': webhook_url,
        }
    )
    # Webhook handler stub so add_route() captures it without error.
    ep._webhook_handler = MagicMock(name='_webhook_handler')
    return ep


def _shared_server_mock():
    """A shared WebServer mock with the attribute surface telegram touches."""
    shared = MagicMock(name='shared-WebServer')
    shared.app.state = MagicMock(name='app.state')
    return shared


def _scheduled(coro, loop):
    """Stand-in for ``asyncio.run_coroutine_threadsafe``: the lifespan hook is recorded, not run.

    The endpoint hands over a coroutine object (``_startup()``, ``_shutdown()``).
    A stub that only returned a future left it to be collected unawaited, which
    Python reports as "coroutine ... was never awaited". Closing it says the
    hook was deliberately not run.
    """
    coro.close()
    return MagicMock(result=MagicMock(return_value=None))


def _make_awaitable(value):
    """Wrap a plain value in an already-resolved awaitable.

    Used to stub `async def` methods (e.g. `_setup_webhook`) on a MagicMock
    so `await ep._setup_webhook()` resolves to the chosen value without
    spinning up a real coroutine.
    """

    async def _coro():
        return value

    return _coro()


# ---------------------------------------------------------------------------
# Shared-server path: WEBHOOK mode
# ---------------------------------------------------------------------------


def test_webhook_mode_registers_add_route_on_shared_server():
    """Webhook mode adds the /telegram/webhook POST route to the shared server."""
    ep = _make_endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ),
    ):
        ep._run()

    # add_route called exactly once with the path from the configured URL.
    shared.add_route.assert_called_once()
    call_args = shared.add_route.call_args
    assert call_args.args[0] == '/telegram/webhook'
    # public=True for Telegram's POSTs (no auth header)
    assert call_args.kwargs.get('public') is True or (len(call_args.args) >= 4 and call_args.args[3] is True)


def test_webhook_mode_defaults_path_when_webhook_url_is_empty():
    """An empty webhookUrl falls back to the default /telegram/webhook path."""
    ep = _make_endpoint(mode='webhook', webhook_url='')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ),
    ):
        ep._run()

    assert shared.add_route.call_args.args[0] == '/telegram/webhook'


def test_webhook_mode_sets_target_on_shared_server():
    """Webhook mode writes state.target = self.target."""
    ep = _make_endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ),
    ):
        ep._run()

    assert shared.app.state.target is ep.target


# ---------------------------------------------------------------------------
# Shared-server path: POLLING mode
# ---------------------------------------------------------------------------


def test_polling_mode_does_not_call_add_route():
    """Polling mode is outbound only — no HTTP route registration."""
    ep = _make_endpoint(mode='polling')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ),
    ):
        ep._run()

    shared.add_route.assert_not_called()


def test_polling_mode_sets_target_on_shared_server():
    """Polling mode still sets state.target so data flows route correctly."""
    ep = _make_endpoint(mode='polling')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ),
    ):
        ep._run()

    assert shared.app.state.target is ep.target


# ---------------------------------------------------------------------------
# Shared-server path: blocking + lifespan
# ---------------------------------------------------------------------------


@pytest.mark.full
def test_run_blocks_until_shutdown_event_in_polling_mode():
    """_run() must not return until self._shutdown_event is set (polling mode)."""
    ep = _make_endpoint(mode='polling')
    shared = _shared_server_mock()
    real_event = threading.Event()
    returned = []

    def call_run():
        with (
            patch('ai.node.shared_web_server', shared),
            patch('telegram.IEndpoint.threading.Event', return_value=real_event),
            patch(
                'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
                side_effect=_scheduled,
            ),
        ):
            ep._run()
        returned.append('done')

    t = threading.Thread(target=call_run, daemon=True)
    t.start()
    t.join(timeout=0.2)
    assert returned == [], '_run() returned before _shutdown_event was set'

    real_event.set()
    t.join(timeout=2.0)
    assert returned == ['done']


def test_run_drives_startup_and_shutdown_callbacks_in_shared_path():
    """Lifespan hooks scheduled on server_loop (the shared daemon-thread loop)."""
    ep = _make_endpoint(mode='polling')
    shared = _shared_server_mock()
    pre_set_event = threading.Event()
    pre_set_event.set()

    with (
        patch('ai.node.shared_web_server', shared),
        patch('telegram.IEndpoint.threading.Event', return_value=pre_set_event),
        patch(
            'telegram.IEndpoint.asyncio.run_coroutine_threadsafe',
            side_effect=_scheduled,
        ) as schedule_mock,
    ):
        ep._run()

    # Scheduled twice — once for _startup, once for _shutdown — both on server_loop.
    assert schedule_mock.call_count == 2, (
        f'expected run_coroutine_threadsafe to schedule both lifespan hooks; got {schedule_mock.call_count} call(s)'
    )


# ---------------------------------------------------------------------------
# `_startup` soft-fail paths must raise (CodeRabbit review #4313515126)
#
# `_startup()` previously returned normally for fatal startup conditions like
# a missing bot token or a failed webhook registration. That left the source
# thread blocking on `_shutdown_event.wait()` with no active Telegram session
# and no failure surfaced to the engine. These tests pin the new contract:
# fatal startup states raise so `_run`'s existing try/except re-raises out
# of the source-node thread.
# ---------------------------------------------------------------------------


def test_startup_raises_when_bot_token_missing():
    """_startup must raise for the missing-token soft-fail path."""
    ep = _make_endpoint(mode='polling')
    ep._bot_token = ''
    ep._mode = 'polling'
    ep._webhook_url = ''

    with pytest.raises(RuntimeError, match='bot token'):
        asyncio.run(ep._startup())


def test_startup_raises_when_webhook_setup_fails(monkeypatch):
    """_startup must raise when _setup_webhook returns False (webhook mode).

    `_startup` does `import aiohttp` then `aiohttp.ClientSession()` BEFORE
    reaching the webhook check we want to exercise. In production the import
    resolves because `IEndpoint.py` ran `depends(requirements.txt)` as it
    loaded and installed `aiohttp`. The tests in this directory make
    `depends()` a no-op (conftest.py), so nothing is installed for them.
    The test doesn't actually need real aiohttp:
    `_setup_webhook` is stubbed to return False, so the session is never used.
    Stubbing `sys.modules['aiohttp']` for the test's duration lets the
    function reach the webhook-failure branch under test. Same pattern
    `test_contracts.py:579-580` uses for other engine dependencies.
    """
    monkeypatch.setitem(sys.modules, 'aiohttp', MagicMock(name='aiohttp-stub'))

    ep = _make_endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')
    ep._bot_token = 'test-token'
    ep._mode = 'webhook'
    ep._webhook_url = 'https://example.com/telegram/webhook'
    ep._check_token = MagicMock(side_effect=lambda: _make_awaitable(''))
    ep._setup_webhook = MagicMock(return_value=_make_awaitable(False))

    with pytest.raises(RuntimeError, match='webhook'):
        asyncio.run(ep._startup())


# ---------------------------------------------------------------------------
# No shared server: the guard
# ---------------------------------------------------------------------------


def test_run_raises_named_error_when_no_shared_server():
    """No shared server → an error naming the cause, never a bare AttributeError.

    The shared server exists only when node.py was the process entry point with
    `--data_port`. Telegram registers `state.target` on it, so without it `_run()`
    would die on "'NoneType' object has no attribute 'app'" out of scanObjects.
    """
    ep = _make_endpoint(mode='polling')

    with patch('ai.node.shared_web_server', None):
        with pytest.raises(RuntimeError, match='data_port'):
            ep._run()


def test_run_guard_fires_in_webhook_mode_too():
    """Webhook mode needs the server even more (it registers a POST route)."""
    ep = _make_endpoint(mode='webhook', webhook_url='https://example.com/telegram/webhook')

    with patch('ai.node.shared_web_server', None):
        with pytest.raises(RuntimeError, match='telegram'):
            ep._run()


def test_run_does_not_start_waiting_when_guard_fails():
    """The guard must fire before the shutdown-event wait, or the task hangs forever."""
    ep = _make_endpoint(mode='polling')
    never_set = threading.Event()

    with (
        patch('ai.node.shared_web_server', None),
        patch('telegram.IEndpoint.threading.Event', return_value=never_set) as event_ctor,
    ):
        with pytest.raises(RuntimeError):
            ep._run()

    event_ctor.assert_not_called()


# ---------------------------------------------------------------------------
# The media lanes: what a BEGIN says about the stream
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'mime_type,writer',
    [('image/png', 'writeImage'), ('audio/ogg', 'writeAudio'), ('video/mp4', 'writeVideo')],
)
def test_a_binary_file_describes_its_stream_on_begin(mime_type, writer):
    """
    Each lane's BEGIN carries the stream's own metadata, built by this node.

    A Telegram attachment is one whole object as one stream, so its number is 0 and its
    name is the object's - which a receiver reads off its current object, not from here.
    What only this node can say is the stream's byte length: the engine fills that in from
    the object today, and when that injection goes, a stream with no declared size is one
    whose delivery nothing can check. Before this the BEGIN carried mime and nothing else.
    """
    import json

    ep = _make_endpoint()
    pipe = ep.target.getPipe.return_value
    data = b'0123456789'

    with patch('telegram.IEndpoint.getObject', MagicMock(name='getObject')):
        ep._run_binary_pipeline(data, mime_type, 'file-1', 42)

    action, mime, payload = getattr(pipe, writer).call_args_list[0].args
    assert mime == mime_type
    assert int(action) == 0  # AVI_ACTION.BEGIN
    # The payload is the whole descriptor - {type, metadata} - which this node builds;
    # the lane's own type marker is what makes a receiver read it as one
    sent = json.loads(bytes(payload).decode('utf-8'))
    assert sent == {
        'origin': 'ingested',
        'size': len(data),
        # the stream's own mime, which the engine used to fill in from the BEGIN mime
        'source_mime': mime_type,
        'stream_index': 0,
    }

    # The bytes still go out on their own write, untouched by the metadata
    assert getattr(pipe, writer).call_args_list[1].args[2] == data


# ---------------------------------------------------------------------------
# Start checks the bot token (getMe)
# ---------------------------------------------------------------------------


class _ClientError(Exception):
    """Stand-in for ``aiohttp.ClientError``."""


class _BrokenBody:
    """A reply labelled JSON whose body does not parse: aiohttp's ``resp.json()`` raises ``json.JSONDecodeError``."""


class _Session:
    """aiohttp session stand-in: a GET answers ``reply`` with ``status``, or raises ``reply`` when it is an exception."""

    def __init__(self, reply, status=200):
        self.reply = reply
        self.status = status
        self.urls = []
        self.timeouts = []
        self.closed = False

    async def close(self):
        self.closed = True

    def get(self, url, **kwargs):
        self.urls.append(url)
        self.timeouts.append(kwargs.get('timeout'))
        session = self

        class _Response:
            status = session.status

            async def __aenter__(self):
                if isinstance(session.reply, BaseException):
                    raise session.reply
                return self

            async def __aexit__(self, *exc):
                return False

            async def json(self):
                if isinstance(session.reply, _BrokenBody):
                    import json

                    raise json.JSONDecodeError('Expecting value', '{not json', 1)
                return session.reply

        return _Response()

    def post(self, url, **kwargs):
        # deleteWebhook and setWebhook: recorded like a GET, and always accepted
        self.urls.append(url)
        self.timeouts.append(kwargs.get('timeout'))

        class _Accepted:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def json(self):
                return {'ok': True, 'result': True}

        return _Accepted()


def _start_polling(monkeypatch, reply, status=200):
    """An endpoint whose ``_startup`` runs in polling mode against a getMe that answers ``reply``."""
    session = _Session(reply, status)
    aiohttp = MagicMock(name='aiohttp-stub', ClientError=_ClientError)
    aiohttp.ClientSession.return_value = session
    aiohttp.ClientTimeout.side_effect = lambda total: ('timeout', total)
    monkeypatch.setitem(sys.modules, 'aiohttp', aiohttp)
    ep = _make_endpoint(mode='polling')
    ep._bot_token = 'test-token-abcdef'
    ep._mode = 'polling'
    ep._webhook_url = ''
    ep._clear_webhook = MagicMock(side_effect=lambda: _make_awaitable(None))
    ep._poll_loop = MagicMock(side_effect=lambda: _make_awaitable(None))
    return ep, session


@pytest.mark.parametrize('code', [401, 404])
def test_startup_fails_when_telegram_rejects_the_token(monkeypatch, code):
    ep, session = _start_polling(
        monkeypatch, {'ok': False, 'error_code': code, 'description': 'Unauthorized'}, status=code
    )
    with patch('telegram.IEndpoint.monitorStatus') as status:
        with pytest.raises(RuntimeError, match=rf'bot token rejected \(HTTP {code}, error {code}\)$'):
            asyncio.run(ep._startup())
    assert session.urls == ['https://api.telegram.org/bottest-token-abcdef/getMe']
    assert status.call_args.args[0] == f'Telegram Bot: bot token rejected (HTTP {code}, error {code})'
    ep._poll_loop.assert_not_called()
    assert session.closed and ep._http_session is None


@pytest.mark.parametrize('mode', ['polling', 'webhook'])
def test_every_bot_api_call_of_the_start_is_bounded_and_together_fit_the_start_wait(monkeypatch, mode):
    from telegram.IEndpoint import API_TIMEOUT, START_TIMEOUT

    ep, session = _start_polling(monkeypatch, {'ok': True, 'result': {'id': 1}})
    del ep._clear_webhook  # the real deleteWebhook request goes out
    ep._mode = mode
    ep._webhook_url = 'https://example.com/telegram/webhook' if mode == 'webhook' else ''
    with patch('telegram.IEndpoint.monitorStatus'), patch('telegram.IEndpoint.monitorUser'):
        asyncio.run(ep._startup())
    calls = ['getMe', 'deleteWebhook'] + (['setWebhook'] if mode == 'webhook' else [])
    assert [url.rsplit('/', 1)[1] for url in session.urls] == calls
    assert session.timeouts == [('timeout', API_TIMEOUT)] * len(calls)
    assert len(calls) * API_TIMEOUT < START_TIMEOUT


@pytest.mark.parametrize('sent, status', [('s3cret', 200), ('s3creX', 403), ('', 403)])
def test_the_webhook_secret_is_compared_in_constant_time(sent, status):
    import secrets

    from telegram.IEndpoint import IEndpoint

    ep = _make_endpoint(mode='webhook')
    ep._mode = 'webhook'
    ep._webhook_secret = 's3cret'
    ep._inflight = set()
    ep._handle_update = MagicMock(side_effect=lambda update: _make_awaitable(None))
    request = MagicMock(headers={'X-Telegram-Bot-Api-Secret-Token': sent})
    request.json = MagicMock(side_effect=lambda: _make_awaitable({'update_id': 1}))

    async def call():
        return await IEndpoint._webhook_handler(ep, request)

    with patch('telegram.IEndpoint.secrets.compare_digest', wraps=secrets.compare_digest) as compare:
        response = asyncio.run(call())
    assert response.status_code == status
    compare.assert_called_once_with(sent.encode(), b's3cret')


@pytest.mark.parametrize(
    'reply, status, said',
    [
        ({'ok': False, 'error_code': 429, 'description': 'Too Many Requests'}, 429, 'HTTP 429, error 429'),
        ({'ok': False, 'error_code': 502}, 502, 'HTTP 502, error 502'),
        ({}, 200, 'HTTP 200, error None'),
        ({'error_code': 401}, 401, 'HTTP 401, error 401'),
        (None, 200, 'HTTP 200, not a Bot API reply'),
        (['ok'], 200, 'HTTP 200, not a Bot API reply'),
        (_BrokenBody(), 200, 'HTTP 200, not a Bot API reply'),
        (_ClientError('connection refused'), 200, '_ClientError'),
        (asyncio.TimeoutError(), 200, 'TimeoutError'),
    ],
)
def test_a_getme_answer_that_says_nothing_about_the_token_warns_and_polls(monkeypatch, reply, status, said):
    ep, _ = _start_polling(monkeypatch, reply, status)
    with patch('telegram.IEndpoint.warning') as warn, patch('telegram.IEndpoint.monitorStatus') as shown:
        asyncio.run(ep._startup())
    assert warn.call_args.args[0] == f'Telegram: could not check the bot token (getMe): {said}'
    assert shown.call_args.args[0] == 'Telegram Bot ready - waiting for messages'
    ep._poll_loop.assert_called_once()


def test_startup_reports_ready_when_telegram_accepts_the_token(monkeypatch):
    ep, _ = _start_polling(monkeypatch, {'ok': True, 'result': {'id': 1, 'is_bot': True}})
    with patch('telegram.IEndpoint.warning') as warn, patch('telegram.IEndpoint.monitorStatus') as status:
        asyncio.run(ep._startup())
    warn.assert_not_called()
    assert status.call_args.args[0] == 'Telegram Bot ready - waiting for messages'


# ---------------------------------------------------------------------------
# Poll loop: a failure while running is shown, once, until a poll succeeds
# ---------------------------------------------------------------------------


def _poll(monkeypatch, replies, session=None):
    """Run ``_poll_loop`` over getUpdates ``replies`` (then cancel); returns the warning and status mocks."""
    session = session or _Session(None)
    pending = list(replies)

    def get(url, **kwargs):
        session.reply = pending.pop(0) if pending else asyncio.CancelledError()
        return _Session.get(session, url, **kwargs)

    session.get = get
    monkeypatch.setitem(sys.modules, 'aiohttp', MagicMock(name='aiohttp-stub'))
    ep = _make_endpoint(mode='polling')
    ep._bot_token = 'test-token-abcdef'
    ep._http_session = session

    async def no_sleep(_seconds):
        return None

    with (
        patch('telegram.IEndpoint.asyncio.sleep', no_sleep),
        patch('telegram.IEndpoint.warning') as warn,
        patch('telegram.IEndpoint.monitorStatus') as status,
    ):
        asyncio.run(ep._poll_loop())
    return warn, status


def test_poll_shows_a_token_revoked_while_running_once_and_its_recovery(monkeypatch):
    refused = {'ok': False, 'error_code': 401, 'description': 'Unauthorized'}
    warn, status = _poll(monkeypatch, [{'ok': True, 'result': []}, refused, refused, {'ok': True, 'result': []}])
    assert [c.args[0] for c in warn.call_args_list] == ['Telegram: getUpdates refused (error 401)']
    assert [c.args[0] for c in status.call_args_list] == [
        'Telegram Bot: getUpdates refused (error 401)',
        'Telegram Bot ready - waiting for messages',
    ]


def test_poll_names_a_network_error_by_its_kind_not_its_text(monkeypatch):
    warn, status = _poll(monkeypatch, [RuntimeError("url='https://api.telegram.org/bottest-token-abcdef/getUpdates'")])
    assert warn.call_args.args[0] == 'Telegram: polling error (RuntimeError)'
    assert status.call_args.args[0] == 'Telegram Bot: polling error (RuntimeError)'


def test_a_409_poll_retries_deletewebhook_and_polling_recovers(monkeypatch):
    session = _Session(None)
    conflict = {'ok': False, 'error_code': 409, 'description': 'Conflict: webhook is active'}
    _, status = _poll(monkeypatch, [conflict, {'ok': True, 'result': []}], session)
    assert [u.rsplit('/', 1)[-1] for u in session.urls] == ['getUpdates', 'deleteWebhook', 'getUpdates', 'getUpdates']
    assert status.call_args.args[0] == 'Telegram Bot ready - waiting for messages'


def test_a_409_after_a_good_poll_leaves_the_webhook_alone(monkeypatch):
    session = _Session(None)
    conflict = {'ok': False, 'error_code': 409, 'description': 'Conflict: terminated by setWebhook request'}
    _, status = _poll(monkeypatch, [{'ok': True, 'result': []}, conflict], session)
    assert not [url for url in session.urls if url.endswith('/deleteWebhook')]
    assert status.call_args.args[0] == 'Telegram Bot: getUpdates refused (error 409)'
