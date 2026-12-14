# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
``close_async_client``: an async HTTP client closed from synchronous code.

A node's close() and endGlobal are synchronous, and an async client closes
only with ``await aclose()``. With no loop running in the thread, the client
is closed before the call returns, on a loop of the helper's own that never
becomes the thread's loop. With a loop running, the close is a task on it. A
close that fails is logged, so the node's other clients still close.
"""

from __future__ import annotations

import asyncio
import threading

import httpx
import pytest

import ai.common.utils.async_close as async_close
from ai.common.utils import close_async_client


def test_an_unused_client_is_closed_before_the_call_returns():
    client = httpx.AsyncClient(trust_env=False)

    close_async_client(client)

    assert client.is_closed


def test_a_client_that_sent_is_closed_with_its_connection(monkeypatch):
    """A client that has sent on a loop since closed is still closed (the mock transport holds no socket)."""
    client = httpx.AsyncClient(trust_env=False, transport=httpx.MockTransport(lambda request: httpx.Response(204)))

    async def send():
        return (await client.get('http://127.0.0.1/ping')).status_code

    assert asyncio.run(send()) == 204
    close_async_client(client)

    assert client.is_closed


def test_the_threads_own_loop_setting_is_left_as_it_was():
    """``asyncio.run`` would leave the thread with no current loop; the helper's loop is never made current."""
    seen = {}

    def worker():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            close_async_client(httpx.AsyncClient(trust_env=False))
            seen['loop'] = asyncio.get_event_loop()
        finally:
            asyncio.set_event_loop(None)
            loop.close()
        seen['expected'] = loop

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen['loop'] is seen['expected']


def test_with_a_loop_running_the_close_is_a_task_on_it():
    client = httpx.AsyncClient(trust_env=False)

    async def close_from_sync_code_on_the_loop():
        close_async_client(client)
        assert not client.is_closed, 'scheduled, not awaited: the running loop cannot be waited on'
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        return client.is_closed

    assert asyncio.run(close_from_sync_code_on_the_loop())
    assert not async_close._PENDING, 'the task is let go once it ends'


def test_a_failed_close_is_logged_not_raised(monkeypatch):
    logged = []
    monkeypatch.setattr(async_close, 'warning', logged.append)

    class _Failing:
        async def aclose(self):
            raise RuntimeError('Event loop is closed')

    close_async_client(_Failing())

    assert logged == ['Closing an async HTTP client failed: RuntimeError']


def test_a_failed_close_logs_the_errors_type_and_none_of_its_text(monkeypatch):
    """The error's text can be a provider's: the log names its type, and no host, URL, key or token of it."""
    logged = []
    monkeypatch.setattr(async_close, 'warning', logged.append)

    class _Failing:
        async def aclose(self):
            raise ConnectionError(
                'closing https://api.example.com/v1?token=tok3nVALUE9 failed for key sk-abc***xyz'  # gitleaks:allow
            )

    close_async_client(_Failing())

    assert logged == ['Closing an async HTTP client failed: ConnectionError']
    assert not [part for part in ('api.example.com', 'tok3nVALUE9', 'abc***xyz') if part in logged[0]], logged[0]


def test_with_a_loop_running_a_failed_close_is_logged_by_type_and_never_reported_raw(monkeypatch):
    """The task's error is retrieved when it ends: the log names its type, and asyncio reports nothing of its text."""
    logged = []
    monkeypatch.setattr(async_close, 'warning', logged.append)
    reported = []

    class _Failing:
        async def aclose(self):
            raise ConnectionError('closing https://api.example.com/v1?token=tok3nVALUE9 failed')  # gitleaks:allow

    async def close_from_sync_code_on_the_loop():
        # asyncio reports an exception nobody retrieved through the loop's handler when the task is collected
        asyncio.get_running_loop().set_exception_handler(lambda loop, context: reported.append(context))
        close_async_client(_Failing())
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    asyncio.run(close_from_sync_code_on_the_loop())
    import gc

    gc.collect()

    assert logged == ['Closing an async HTTP client failed: ConnectionError']
    assert reported == [], 'asyncio reported the close error, with its text, because nobody retrieved it'
    assert not async_close._PENDING


def test_none_is_nothing_to_close():
    close_async_client(None)


@pytest.mark.parametrize('error', [KeyboardInterrupt, SystemExit])
def test_an_interrupt_is_never_swallowed(error):
    class _Interrupted:
        async def aclose(self):
            raise error()

    with pytest.raises(error):
        close_async_client(_Interrupted())
