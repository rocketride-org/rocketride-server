# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The reconnect path, which nothing exercised.

``persist=True`` is a promise that a dropped connection comes back, and the two methods that keep
it had no test at all -- so a call to a method that does not exist sat on the only line that
schedules the retry, and the connection stayed dead for good. These cases drive the path directly:
no server, no transport, just the two methods and a subject that records what they ask for.
"""

import asyncio
from typing import Any, List

import pytest

from rocketride.mixins.connection import ConnectionMixin


class _Subject(ConnectionMixin):
    """The least a reconnect needs: it records what it was asked rather than doing it."""

    def __init__(self, attach_error: Any = None) -> None:  # noqa: D107 - the docstring above covers it
        # ConnectionMixin.__init__ builds a transport and a protocol; the reconnect path touches
        # none of that, and constructing them would make this a connection test instead.
        self._current_reconnect_delay = 0.0
        self._reconnect_timer = None
        self._desired_state = 'attached'
        self._attach_error = attach_error
        self.attaches = 0
        self.logins = 0
        self.errors: List[BaseException] = []
        self.messages: List[str] = []

    def debug_message(self, msg: str) -> None:
        self.messages.append(msg)

    async def _internal_attach(self) -> None:
        self.attaches += 1
        if self._attach_error is not None:
            raise self._attach_error

    async def _internal_login(self) -> None:
        self.logins += 1

    async def on_connect_error(self, error: BaseException) -> None:
        self.errors.append(error)


@pytest.mark.asyncio
async def test_a_scheduled_reconnect_reattaches_and_resets_the_backoff():
    """The whole point of persist: a dropped connection comes back.

    The call that schedules the retry used to name a method the class does not have, so this raised
    AttributeError before the task was ever created -- nothing retried, and nothing said why.
    """
    subject = _Subject()

    subject._schedule_reconnect()

    assert subject._reconnect_timer is not None, 'no retry was scheduled'
    await subject._reconnect_timer

    assert subject.attaches == 1
    assert subject._reconnect_timer is None, 'the timer should be cleared once it has run'
    assert subject._current_reconnect_delay == 0.25, 'a success resets the backoff'
    assert 'Reconnect successful' in subject.messages


@pytest.mark.asyncio
async def test_a_reconnect_that_is_authenticated_logs_in_again():
    """``_desired_state`` decides how far the retry goes."""
    subject = _Subject()
    subject._desired_state = 'authenticated'

    subject._schedule_reconnect()
    await subject._reconnect_timer

    assert subject.attaches == 1
    assert subject.logins == 1


@pytest.mark.asyncio
async def test_a_failed_reconnect_backs_off_and_schedules_another():
    """A transient failure retries with a longer delay, and says so once per attempt.

    The second schedule runs through the same line as the first, so a failure path that could not
    schedule would hang here rather than report -- the assertion is bounded for that reason.
    """
    subject = _Subject(attach_error=OSError('the engine is not up yet'))

    subject._schedule_reconnect()
    first = subject._reconnect_timer
    await asyncio.wait_for(first, timeout=5)

    assert subject.attaches == 1
    assert subject.errors and isinstance(subject.errors[0], OSError)
    assert subject._current_reconnect_delay == 0.25, 'the delay grows by a quarter second'
    assert subject._reconnect_timer is not None and subject._reconnect_timer is not first, (
        'a failed attempt should have scheduled another'
    )

    subject._reconnect_timer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await subject._reconnect_timer


@pytest.mark.asyncio
async def test_a_reconnect_stops_when_the_caller_has_detached():
    """Nothing retries after a deliberate disconnect, however it was scheduled."""
    subject = _Subject()
    subject._desired_state = 'detached'

    subject._schedule_reconnect()
    await subject._reconnect_timer

    assert subject.attaches == 1, 'the attempt in flight still completes'
    assert subject._reconnect_timer is None
    assert 'Reconnect successful' not in subject.messages
