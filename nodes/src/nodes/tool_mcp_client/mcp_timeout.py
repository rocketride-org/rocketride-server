# =============================================================================
# RocketRide Engine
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
What every MCP client transport does with a request the server did not answer in time.

The MCP spec (basic/lifecycle, Timeouts; basic/utilities/cancellation) says a
sender that stops waiting for a request SHOULD tell the receiver with a
``notifications/cancelled`` naming the request, so the server stops work no one
will read, and that ``initialize`` is never cancelled. Each transport hands its
own ``process`` and ``_notify`` here; the rule and the error the caller sees live once.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any, Callable

from ai.common.egress_chat import sanitize_provider_message
from rocketlib import warning

if TYPE_CHECKING:
    from rocketlib.process import ProcessApi


def timed_out(
    process: ProcessApi, notify: Callable[[str, Any], None], *, method: str, req_id: Any, limit_s: float
) -> TimeoutError:
    """The error for request ``req_id``, which had no answer within ``limit_s``; the server is asked to cancel it.

    The cancellation is sent on a thread of its own, as the MCP SDKs send it
    without waiting: a server too busy to answer the request may be too busy
    to accept the cancellation, and the caller gets the timeout at its limit
    either way.
    """
    # Step 1: the server is told to stop the request (never initialize), without the caller waiting for that
    if method != 'initialize':
        send = functools.partial(_cancel, notify, req_id, limit_s)
        process.thread(send, name='McpCancel', daemon=True)

    # Step 2: the caller's error says how long it waited, and for a tool call where that limit is set
    where = " (a tool call waits as long as the node's Tool time limit)" if method == 'tools/call' else ''
    return TimeoutError(f'The MCP server gave no answer to {method} within {limit_s:g} s{where}')


def _cancel(notify: Callable[[str, Any], None], req_id: Any, limit_s: float) -> None:
    """Send the cancellation of ``req_id``; one that cannot be sent is logged, the call having failed already."""
    try:
        notify('notifications/cancelled', {'requestId': req_id, 'reason': f'no answer within {limit_s:g} s'})
    except Exception as e:
        warning(
            f'mcp_client: could not ask the MCP server to stop request {req_id}: {sanitize_provider_message(str(e))}'
        )
