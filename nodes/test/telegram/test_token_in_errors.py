# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The bot token never reaches a log line or an error the telegram node raises.

Every Bot API URL carries the token in its path, and aiohttp writes the request
URL into the text of its errors. These tests drive the node's own code with a
real aiohttp session whose network alone is replaced: a connector that fails the
way the network does. They then read every debug line, monitor status line,
stdlib log record and raised error (with its traceback) for the token, and check
that the kind of failure (and its HTTP status) is said instead.
"""

import asyncio
import concurrent.futures
import logging
import sys
import threading
import time
import traceback
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

NODES_SRC = Path(__file__).parent.parent.parent / 'src' / 'nodes'
if str(NODES_SRC) not in sys.path:
    sys.path.insert(0, str(NODES_SRC))

# The node imports aiohttp only once IGlobal has installed it; these tests need the real one,
# since what they check is the text aiohttp itself puts into its errors.
aiohttp = pytest.importorskip('aiohttp')

TOKEN = 'test-bot-token-7f3a9c'

# (connector failure, how the node must name it)
FAILURES = [
    ('timeout', 'ConnectionTimeoutError'),
    ('http', 'HTTP 502 (ClientResponseError)'),
    ('nonjson', 'HTTP 502 (ContentTypeError)'),
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _FailingConnector(aiohttp.BaseConnector):
    """An aiohttp connector that never reaches the network: every connection fails.

    ``kind`` picks the failure:

    - ``'timeout'``: the connect times out, and aiohttp itself turns that into
      ``ConnectionTimeoutError("Connection timeout to host <url>")``.
    - ``'http'``: the server answered 502. Raised as aiohttp's
      ``ClientResponseError`` for the request aiohttp built, so its text ends
      with ``url=<url>``.
    - ``'nonjson'``: the server answered 502 with an HTML page. Raised as the
      ``ContentTypeError`` that ``resp.json()`` raises for such a reply, built
      the same way aiohttp builds it.
    - ``'hang'``: the connect waits until ``release()`` is called, then times out.
    """

    def __init__(self, kind: str):
        """Create the connector on the running loop, as aiohttp requires."""
        super().__init__()
        self._kind = kind
        self._released = asyncio.Event()
        self.entered = threading.Event()

    def release(self):
        """Let a hanging connect go on (call it on the connector's loop)."""
        self._released.set()

    async def _create_connection(self, req, traces, timeout):
        """Fail the connection the way ``kind`` names."""
        if self._kind == 'hang':
            self.entered.set()
            await self._released.wait()
            raise asyncio.TimeoutError()
        if self._kind == 'timeout':
            raise asyncio.TimeoutError()
        if self._kind == 'http':
            raise aiohttp.ClientResponseError(req.request_info, (), status=502, message='Bad Gateway')
        raise aiohttp.ContentTypeError(
            req.request_info,
            (),
            status=502,
            message='Attempt to decode JSON with unexpected mimetype: text/html',
        )


class _Said:
    """Everything the node said through debug(), warning(), monitorStatus() and monitorUser()."""

    def __init__(self):
        """Start with nothing said."""
        self.lines = []

    def add(self, *args, **kwargs):
        """Record one call as text."""
        self.lines.append(' '.join(str(a) for a in args) + (f' {kwargs}' if kwargs else ''))


def _make_endpoint(mode: str):
    """Build a telegram IEndpoint bypassing __init__, configured through serviceConfig."""
    from telegram.IEndpoint import IEndpoint

    ep = IEndpoint.__new__(IEndpoint)
    ep.target = MagicMock(name='target-endpoint')
    ep.endpoint = MagicMock(name='endpoint')
    ep.endpoint.serviceConfig = {
        'parameters': {
            'mode': mode,
            'webhookUrl': 'https://example.com/telegram/webhook',
        }
    }
    ep._bot_token = TOKEN
    ep._mode = mode
    return ep


def _shared_server():
    """A shared WebServer mock with the attribute surface telegram touches."""
    shared = MagicMock(name='shared-WebServer')
    shared.app.state = MagicMock(name='app.state')
    return shared


def _fail_network(monkeypatch, kind: str, opened: list):
    """Make every aiohttp.ClientSession the node opens fail as ``kind``; record each in ``opened``."""
    real_client_session = aiohttp.ClientSession

    def client_session(*args, **kwargs):
        connector = _FailingConnector(kind)
        session = real_client_session(*args, connector=connector, **kwargs)
        opened.append((session, connector))
        return session

    monkeypatch.setattr(aiohttp, 'ClientSession', client_session)


def _wait_until(predicate, timeout: float = 5.0) -> bool:
    """Poll ``predicate`` until it holds or ``timeout`` seconds pass; return whether it held."""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def _error_text(error: BaseException) -> str:
    """The error as a task failure would show it: its traceback, chained causes included."""
    return ''.join(traceback.format_exception(type(error), error, error.__traceback__))


def _assert_token_absent(texts):
    """Fail on the first text that carries the bot token."""
    for text in texts:
        assert TOKEN not in text, f'the bot token leaked into: {text!r}'


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def said():
    """Record what the node says; its debug and monitor calls go nowhere else."""
    record = _Said()
    with (
        patch('telegram.IEndpoint.debug', side_effect=record.add),
        patch('telegram.IEndpoint.monitorStatus', side_effect=record.add),
        patch('telegram.IEndpoint.monitorUser', side_effect=record.add),
        patch('telegram.IEndpoint.warning', side_effect=record.add),
    ):
        yield record


@pytest.fixture
def opened():
    """The (session, connector) pairs the node opened during the test."""
    return []


@pytest.fixture
def server_loop(opened):
    """A loop on its own thread standing in for ai.node.server_loop.

    Teardown cancels what is still running on it and closes any session the
    node left open, so a failing test does not leak into the next.
    """
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop

    async def settle():
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for session, _connector in opened:
            if not session.closed:
                await session.close()

    asyncio.run_coroutine_threadsafe(settle(), loop).result(timeout=5)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=5)
    loop.close()


# ---------------------------------------------------------------------------
# The fakes are faithful: aiohttp's own error text carries the token
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('kind, said_kind', FAILURES)
def test_aiohttp_errors_carry_the_token_and_failure_names_only_the_kind(kind, said_kind):
    """The text aiohttp gives each failure carries the token; _failure names the kind without it.

    Guards the tests below: were the fakes not to put the URL into the error
    text, their token checks would pass on any code.
    """
    from telegram.IEndpoint import _failure

    async def scenario():
        async with aiohttp.ClientSession(connector=_FailingConnector(kind)) as session:
            with pytest.raises(aiohttp.ClientError) as raised:
                async with session.post(f'https://api.telegram.org/bot{TOKEN}/sendMessage'):
                    pass
        return raised.value

    error = asyncio.run(scenario())

    assert TOKEN in str(error)
    assert _failure(error) == said_kind


# ---------------------------------------------------------------------------
# setWebhook: a failed start, through _run
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('kind, said_kind', FAILURES)
def test_failed_webhook_start_names_the_failure_not_the_token(
    kind, said_kind, monkeypatch, caplog, said, opened, server_loop
):
    """A setWebhook that fails says its kind in the task error and the logs, never the token.

    The start must also close the session it opened and never begin polling.
    """
    caplog.set_level(logging.DEBUG)
    _fail_network(monkeypatch, kind, opened)
    ep = _make_endpoint('webhook')

    with (
        patch('ai.node.shared_web_server', _shared_server()),
        patch('ai.node.server_loop', server_loop),
    ):
        with pytest.raises(Exception) as raised:
            ep._run()

    _assert_token_absent([*said.lines, _error_text(raised.value), caplog.text])
    assert said_kind in str(raised.value)
    assert any(said_kind in line for line in said.lines)

    assert len(opened) == 1
    assert opened[0][0].closed
    assert ep._http_session is None
    assert ep._poll_task is None


# ---------------------------------------------------------------------------
# A start that times out: cancelled, session closed, no polling afterwards
# ---------------------------------------------------------------------------


@pytest.mark.full
def test_start_that_times_out_closes_its_session_and_never_polls(monkeypatch, said, opened, server_loop):
    """When _run stops waiting for _startup, the start must not go on to poll.

    The connect hangs, so _run's wait times out. The hang is then released, as
    a slow network would release it: a start left running would clear the
    webhook and create the polling task with its session still open.
    """
    _fail_network(monkeypatch, 'hang', opened)
    ep = _make_endpoint('polling')
    real_schedule = asyncio.run_coroutine_threadsafe

    def schedule_with_short_wait(coro, loop):
        # _run waits 30 seconds for its start; this wait gives up as soon as the connect hangs.
        future = real_schedule(coro, loop)
        wait = future.result

        def wait_until_hung(timeout=None):
            _wait_until(lambda: opened and opened[0][1].entered.is_set())
            return wait(timeout=0.05)

        future.result = wait_until_hung
        return future

    with (
        patch('ai.node.shared_web_server', _shared_server()),
        patch('ai.node.server_loop', server_loop),
        patch('telegram.IEndpoint.asyncio.run_coroutine_threadsafe', side_effect=schedule_with_short_wait),
    ):
        with pytest.raises(concurrent.futures.TimeoutError):
            ep._run()

    session, connector = opened[0]
    server_loop.call_soon_threadsafe(connector.release)
    _wait_until(lambda: session.closed or ep._poll_task is not None)
    asyncio.run_coroutine_threadsafe(asyncio.sleep(0.05), server_loop).result(timeout=5)

    assert session.closed
    assert ep._http_session is None
    assert ep._poll_task is None
    _assert_token_absent(said.lines)


def test_a_webhook_registration_telegram_refuses_names_its_status_not_the_token(monkeypatch, said):
    """A setWebhook answered 401 with ``ok: false`` (aiohttp raises nothing for a status): the start names the status."""

    class _Refused:
        status = 401

        async def json(self):
            return {'ok': False, 'error_code': 401, 'description': f'Unauthorized: bot{TOKEN}'}

    class _Post:
        async def __aenter__(self):
            return _Refused()

        async def __aexit__(self, *exc):
            return False

    class _Accepted:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def json(self):
            return {'ok': True, 'result': {'id': 1}}

    class _Session:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def post(self, url, **kwargs):
            return _Post()

        def get(self, url, **kwargs):
            # getMe accepts the token; the refusal under test is the webhook's
            return _Accepted()

        async def close(self):
            self.closed = True

    monkeypatch.setattr(aiohttp, 'ClientSession', _Session)
    ep = _make_endpoint('webhook')
    ep._webhook_url = 'https://example.com/telegram/webhook'

    async def no_delete():
        return None

    ep._delete_webhook = no_delete

    with pytest.raises(RuntimeError) as raised:
        asyncio.run(ep._startup())

    assert str(raised.value) == 'Telegram Bot startup aborted: webhook registration failed (HTTP 401, error 401)'
    assert ep._http_session is None, 'the refused start left its session open'
    _assert_token_absent([*said.lines, _error_text(raised.value)])


@pytest.mark.full
def test_a_start_that_completes_in_the_same_pass_as_the_cancel_leaves_nothing_running(said, server_loop):
    """The wait gives up and cancels while the start's last step is under way; the step completes anyway.

    The start's last await (clearing the webhook) holds the loop thread until
    after the wait has timed out and called cancel(). cancel() then reports
    success, but the start finishes in that same step, creating the polling
    task with its session open, before the loop runs the cancel. Whatever
    cancel() returned, nothing may be left running.
    """
    ep = _make_endpoint('polling')
    gate = threading.Event()

    async def clear_webhook_holding_the_loop():
        # Holds the loop thread itself (no await), so the cancel queues behind the start's last step
        gate.wait(timeout=5)

    async def poll_forever():
        await asyncio.sleep(3600)

    async def accepted():
        return ''

    ep._check_token = accepted
    ep._clear_webhook = clear_webhook_holding_the_loop
    ep._poll_loop = poll_forever

    def release_after_the_wait_gave_up():
        # The wait below gives up after 0.05 s; the start's last step then completes
        time.sleep(0.3)
        gate.set()

    threading.Thread(target=release_after_the_wait_gave_up, daemon=True).start()
    with pytest.raises(concurrent.futures.TimeoutError):
        ep._start_on_loop(server_loop, timeout=0.05)

    assert ep._poll_task is None, 'the start left the bot polling'
    assert ep._http_session is None, 'the start left its session open'
    _assert_token_absent(said.lines)


# ---------------------------------------------------------------------------
# getUpdates: the polling loop
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('kind, said_kind', FAILURES)
def test_failed_getupdates_is_logged_by_kind_not_token(kind, said_kind, caplog, said):
    """A getUpdates failure in the polling loop logs its kind, never the token."""
    caplog.set_level(logging.DEBUG)
    ep = _make_endpoint('polling')

    async def scenario():
        ep._http_session = aiohttp.ClientSession(connector=_FailingConnector(kind))
        try:
            poll = asyncio.create_task(ep._poll_loop())
            while not said.lines:
                await asyncio.sleep(0.01)
            # The loop is now in its 5-second back-off; cancel it there.
            poll.cancel()
            await asyncio.gather(poll, return_exceptions=True)
        finally:
            await ep._http_session.close()

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))

    _assert_token_absent([*said.lines, caplog.text])
    assert any(said_kind in line for line in said.lines)


# ---------------------------------------------------------------------------
# sendMessage, getFile, deleteWebhook: the calls that log and go on
# ---------------------------------------------------------------------------


CALLS = {
    'sendMessage': lambda ep: ep._send_message(42, 'hello'),
    'getFile': lambda ep: ep._download_telegram_file('file-1'),
    'deleteWebhook': lambda ep: ep._delete_webhook(),
}


@pytest.mark.parametrize('call', sorted(CALLS))
@pytest.mark.parametrize('kind, said_kind', FAILURES)
def test_failed_api_call_is_logged_by_kind_not_token(call, kind, said_kind, caplog, said):
    """A Bot API call that fails logs its kind, never the token, and does not raise."""
    caplog.set_level(logging.DEBUG)
    ep = _make_endpoint('polling')

    async def scenario():
        ep._http_session = aiohttp.ClientSession(connector=_FailingConnector(kind))
        try:
            await CALLS[call](ep)
        finally:
            await ep._http_session.close()

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))

    _assert_token_absent([*said.lines, caplog.text])
    assert any(said_kind in line for line in said.lines)


# ---------------------------------------------------------------------------
# The ready note: nothing of the token, not even its end
# ---------------------------------------------------------------------------


def _slices_of(secret: str, length: int = 4):
    """Every run of ``length`` characters of a secret: what "a part of it" means below."""
    return {secret[i : i + length] for i in range(len(secret) - length + 1)}


def test_the_ready_note_shows_no_part_of_the_bot_token(monkeypatch):
    """
    A start that succeeds publishes a note saying a token is set, and nothing of the token itself.

    The note showed the token's last six characters ("Bot Token (last 6 chars)"). A note goes into the run's
    status and its run log as written: the monitor masks whole secret values only, so a slice of one is shown.
    """
    ep = _make_endpoint('polling')

    async def nothing(*args, **kwargs):
        return None

    async def accepted():
        return ''

    monkeypatch.setattr(ep, '_check_token', accepted)
    monkeypatch.setattr(ep, '_clear_webhook', nothing)
    monkeypatch.setattr(ep, '_poll_loop', nothing)
    notes = []

    async def start():
        try:
            await ep._startup()
        finally:
            await ep._close_session()

    with (
        patch('telegram.IEndpoint.debug'),
        patch('telegram.IEndpoint.monitorStatus'),
        patch('telegram.IEndpoint.monitorUser', side_effect=lambda value=None: notes.append(value)),
    ):
        asyncio.run(start())

    assert len(notes) == 1 and len(notes[0]) == 1, notes
    [info] = notes[0]
    assert info['auth-key'] == '(set)'
    # The label ("Bot Token") is left out of the search: the stand-in token's own words would match it
    assert info['auth-text'] == 'Bot Token'
    shown = repr({name: value for name, value in info.items() if name != 'auth-text'})
    leaked = sorted(part for part in _slices_of(TOKEN) if part in shown)
    assert leaked == [], f'the ready note shows parts of the bot token: {leaked} in {shown}'
