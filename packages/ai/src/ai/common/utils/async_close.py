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
Close an async HTTP client from synchronous code.

A node builds the async HTTP client an SDK takes (``http_async_client``,
``async_client``) beside its sync one, so that client reads nothing from the
engine's environment either. The node is closed from synchronous code (a
chat's ``close()``, an ``endGlobal``), and an async client closes only with
``await client.aclose()``.

``close_async_client`` does that:

- With no event loop running in the calling thread (the engine's case), it
  runs ``aclose()`` to the end on an event loop of its own, which it then
  closes. The loop is never made the thread's current loop, so the thread's
  own loop setting is left as it was (``asyncio.run`` would clear it). The
  client is closed when the call returns.
- With a loop running in the calling thread, it cannot wait on that loop, so
  it schedules ``aclose()`` there as a task and keeps the task until it ends.

A client nothing has sent on holds no connection, and its close only marks it
closed. A failed close (a connection opened on an event loop that has since
closed) is logged and not raised: the node's other clients still close. The
log names the error's type only, never its text, which can carry a host or a
key.
"""

import asyncio
from typing import Any, Set

from rocketlib import warning

__all__ = ['close_async_client']

#: The close tasks scheduled on a running loop, kept until they end (a loop keeps only a weak reference)
_PENDING: Set['asyncio.Task[Any]'] = set()


def _settled(task: 'asyncio.Task[Any]') -> None:
    """
    Let a close task scheduled on a running loop go, and log its failure by the error's type alone.

    A task whose exception nobody retrieves is reported by asyncio, with the error's full text and traceback, when
    it is collected; retrieving it here keeps that text, which can name a host or a key, out of the log.

    Args:
        task: The finished close task.
    """
    _PENDING.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        warning(f'Closing an async HTTP client failed: {type(error).__name__}')


def close_async_client(client: Any) -> None:
    """
    Close ``client`` (anything with an ``aclose()`` coroutine) from synchronous code.

    Args:
        client: The async client: an ``httpx.AsyncClient``, or an SDK's async
            side that closes its own (``google.genai.Client.aio``). None is
            nothing to close.
    """
    if client is None:
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None

    if running is not None:
        task = running.create_task(client.aclose())
        _PENDING.add(task)
        task.add_done_callback(_settled)
        return

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(client.aclose())
    except Exception as e:
        # The type alone: the error's text can be a provider's, naming a host or a key
        warning(f'Closing an async HTTP client failed: {type(e).__name__}')
    finally:
        try:
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()
