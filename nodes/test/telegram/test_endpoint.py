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
# What is posted back
# ---------------------------------------------------------------------------


def test_a_failed_model_call_is_not_posted_as_the_reply():
    """A failed model call or agent run is an error entry, not text: the bot posts nothing for it."""
    ep = _make_endpoint()
    entry = MagicMock(name='entry')
    entry.response.toDict.return_value = {
        'answers': [{'error': {'code': 'provider_error', 'message': 'the model provider call failed (NotFoundError)'}}]
    }

    with patch('telegram.IEndpoint.getObject', return_value=entry):
        assert ep._run_text_pipeline('hello', 42) == ''

    # A JSON answer that only has an `error` field is an answer, and is posted
    entry.response.toDict.return_value = {'answers': [{'error': 'none found'}]}
    with patch('telegram.IEndpoint.getObject', return_value=entry):
        assert ep._run_text_pipeline('hello', 42) == {'error': 'none found'}

    # So is one whose `error` has a known code but other keys beside it
    rows = {'error': {'code': 'provider_error', 'message': 'upstream said no', 'details': [1]}, 'rows': [1, 2]}
    entry.response.toDict.return_value = {'answers': [rows]}
    with patch('telegram.IEndpoint.getObject', return_value=entry):
        assert ep._run_text_pipeline('hello', 42) == rows
