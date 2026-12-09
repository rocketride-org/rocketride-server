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
from unittest.mock import patch

import pytest

from rocketride.mixins.connection import ConnectionMixin


class _Transport:
    """A transport that is open, or draining, or gone -- as much as this path asks of one."""

    def __init__(self, uri: Any = None, connected: bool = True, draining: bool = False) -> None:  # noqa: D107
        # `uri` first, because this also stands in for TransportWebSocket, which takes one
        self._uri = uri
        self._connected = connected
        self._draining = draining

    def bind(self, **callbacks: Any) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def is_connected(self) -> bool:
        return self._connected

    def is_draining(self) -> bool:
        return self._draining


class _Subject(ConnectionMixin):
    """The least a reconnect needs: it records what it was asked rather than doing it."""

    def __init__(self, attach_error: Any = None, lose_socket: bool = False) -> None:  # noqa: D107
        # ConnectionMixin.__init__ builds a transport and a protocol; the reconnect path touches
        # none of that, and constructing them would make this a connection test instead.
        self._current_reconnect_delay = 0.0
        self._reconnect_timer = None
        self._desired_state = 'attached'
        self._attach_error = attach_error
        self._lose_socket = lose_socket
        self._uri = 'ws://127.0.0.1:9/task/service'
        # No transport until an attach opens one, which is what a client that has just dropped
        # looks like. A successful attach leaves a connected one, so `is_attached()` -- which the
        # reconnect now consults before calling the attempt a success -- can be asked honestly.
        self._transport = None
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
        # The socket this attempt opened. `lose_socket` is the drop that happens WHILE the attempt
        # is still running, which is what the recheck is for.
        self._transport = None if self._lose_socket else _Transport()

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


@pytest.mark.asyncio
async def test_a_reconnect_that_loses_its_socket_again_is_not_a_success():
    """The attach and the login both await, so the socket can go during the attempt.

    Reported as a success, that would reset the backoff and clear the timer for a connection that
    is already gone -- and nothing would be retrying, which is the exact failure this path exists
    to prevent. So the attempt asks whether it is still attached before saying it worked, and a
    lost socket is a transient failure like any other: another attempt is scheduled.
    """
    subject = _Subject(lose_socket=True)

    subject._schedule_reconnect()
    first = subject._reconnect_timer
    await asyncio.wait_for(first, timeout=5)

    assert subject.attaches == 1, 'the attempt should have run'
    assert 'Reconnect successful' not in subject.messages, 'a lost socket was reported as success'
    assert subject.errors and isinstance(subject.errors[0], ConnectionError)
    assert subject._reconnect_timer is not None and subject._reconnect_timer is not first, (
        'a lost socket should have scheduled another attempt'
    )

    subject._reconnect_timer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await subject._reconnect_timer


@pytest.mark.asyncio
async def test_an_attach_during_a_drain_waits_for_it_and_starts_clean():
    """A draining transport is never connected on again.

    It looks available -- it stays connected while it drains so handlers in flight can reply --
    but the drain discards what arrives, and its teardown clears the client's transport when it
    finishes, which would clear a connection made in the meantime. So the drain is waited out and
    a new transport is made. Without the wait, `_internal_attach` would connect on the draining
    one, because `is_attached()` answering False is what brings a caller here in the first place.
    """
    drained = asyncio.Event()

    class _Draining(_Transport):
        def __init__(self) -> None:
            super().__init__(uri=None, connected=True, draining=True)
            self._drain_task = asyncio.get_running_loop().create_task(self._drain())

        async def _drain(self) -> None:
            await asyncio.sleep(0)
            self._connected = False
            drained.set()

    subject = _Subject()
    subject._transport = _Draining()
    first = subject._transport

    connected = []

    async def _connect(client, timeout=None):
        connected.append(client._transport)

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _Transport):
            await ConnectionMixin._internal_attach(subject)

    assert drained.is_set(), 'the attach did not wait for the drain to finish'
    assert connected and connected[0] is not first, 'it connected on the draining transport'
    assert subject._transport is not first


# ---------------------------------------------------------------------------
# ONE CONNECTION ATTEMPT PER TRANSPORT
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_attach_cancels_a_retry_that_is_still_sleeping():
    """Two attempts, one transport: the sleeping retry used to wake up and connect over this one.

    `attach()` set the desired state back to 'attached' and left the timer alone, so the scheduled
    attempt was still coming and no longer had a reason to stop. `TransportWebSocket.connect()`
    replaces `_websocket` and `_receive_task` without closing the first, and when the orphaned
    receive task ends its teardown clears the client's transport -- taking down the connection that
    was working.
    """

    class _Client(ConnectionMixin):
        def __init__(self) -> None:
            self._transport = None
            self._desired_state = 'detached'
            self._uri = 'ws://127.0.0.1:9/task/service'
            self._reconnect_timer = None
            self._current_reconnect_delay = 0.25
            self.attached = 0

        def is_attached(self) -> bool:
            return self.attached > 0

        async def _internal_attach(self, timeout=None) -> None:
            self.attached += 1

    client = _Client()

    async def sleeping() -> None:
        await asyncio.sleep(30)

    client._reconnect_timer = asyncio.ensure_future(sleeping())
    timer = client._reconnect_timer

    await client.attach()

    # The field is cleared synchronously; the task itself is only "cancelling" until the loop
    # delivers it, so asserting `cancelled()` straight after the call asks before the answer
    # exists -- which is how this case failed the first time it ran.
    assert client._reconnect_timer is None, 'the timer was left in place'
    assert client.attached == 1, 'the attach itself must still have happened'

    await asyncio.gather(timer, return_exceptions=True)
    assert timer.cancelled() is True, 'the sleeping retry survived an explicit attach'


@pytest.mark.asyncio
async def test_an_attach_on_a_transport_already_connected_connects_nothing_again():
    """What makes every caller of the internal attach idempotent, the woken retry included.

    The retry's own path reaches `_internal_attach`, which skips making a transport when the one it
    has is neither absent nor draining -- and then connected over it. Asking whether we are already
    attached is the guard; `DAPClient.connect` and the websocket transport have none of their own.
    """
    from rocketride.mixins import connection as connection_module

    class _Client(ConnectionMixin):
        def __init__(self) -> None:
            self._transport = _AlreadyConnected()
            self._desired_state = 'attached'
            self._uri = 'ws://127.0.0.1:9/task/service'
            self._reconnect_timer = None

        def is_attached(self) -> bool:
            return True

    class _AlreadyConnected:
        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return False

    connects: list = []
    monkey = getattr(connection_module, 'DAPClient')
    original = monkey.connect

    async def counted(self, timeout=None) -> None:
        connects.append(timeout)

    monkey.connect = counted
    try:
        await _Client()._internal_attach()
    finally:
        monkey.connect = original

    assert connects == [], 'a second connect was opened on a transport that was already connected'


@pytest.mark.asyncio
async def test_a_recovery_handler_that_attaches_does_not_cancel_the_retry_it_runs_in():
    """`_do_reconnect` owns the timer while it awaits `on_connect_error` inline.

    So a handler that calls `attach()` used to cancel the task running it: the cancellation landed at
    the next suspension inside the new attempt, and the `_schedule_reconnect()` at the end of that
    except branch never ran, leaving nothing retrying at all. The running task manages the field
    itself and its own `_desired_state` checks honour a detach, so it is left alone.
    """

    class _Client(ConnectionMixin):
        def __init__(self) -> None:
            self._reconnect_timer = None

    client = _Client()
    cleared = asyncio.Event()

    async def pretending_to_be_the_retry() -> None:
        # What _do_reconnect's own task sees: the timer field is this very task
        client._reconnect_timer = asyncio.current_task()
        client._clear_reconnect_timer()
        cleared.set()
        await asyncio.sleep(0)

    task = asyncio.ensure_future(pretending_to_be_the_retry())
    await asyncio.wait_for(task, timeout=1)

    assert cleared.is_set()
    assert task.cancelled() is False, 'the retry cancelled itself from its own recovery callback'
    assert client._reconnect_timer is task, 'the running task should keep owning the field'


@pytest.mark.asyncio
async def test_replacing_a_draining_transport_drops_the_old_authentication():
    """A new socket carries no auth, and `login()` returns its cached result when it thinks it does.

    `on_disconnected` normally clears these, but a message handler of the draining transport reaches
    the replacement first -- it does not wait, by design -- so without this `login()` would hand back
    the old `_connect_result` and never send `auth` on the new connection.
    """

    class _Client(ConnectionMixin):
        def __init__(self, transport) -> None:
            self._transport = transport
            self._uri = 'ws://127.0.0.1:9/task/service'
            self._authenticated = True
            self._connect_result = {'stale': True}

        def is_attached(self) -> bool:
            return False

    class _Drained:
        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return True

        def bind(self, **handlers) -> None:
            """`_bind_transport` hands every handler to the transport; this double keeps none."""

    client = _Client(_Drained())

    async def _connect(subject, timeout=None) -> None:
        pass

    # No wait_for_drain patch: connection.py imported the name directly, so patching the source
    # module would not reach it -- and a double with no `_drain_task` is nothing to wait for anyway.
    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', lambda uri=None: _Drained()):
            await ConnectionMixin._internal_attach(client)

    assert client._authenticated is False, 'the new socket kept the old authentication'
    assert client._connect_result is None, 'login would have returned the old result'


@pytest.mark.asyncio
async def test_a_drain_that_finishes_after_a_replacement_does_not_clear_it():
    """The old teardown used to null a transport that was open, and its authentication with it.

    `on_disconnected` is a bound method and cannot be told which transport fired it, so it asks the
    state instead: a transport that is connected and not draining cannot be the one that just
    disconnected, so the event belongs to an older socket. With `persist=False` the client used to
    lose the reference to a socket that was still open.
    """

    class _Live:
        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return False

    class _Client(ConnectionMixin):
        def __init__(self) -> None:
            self._transport = _Live()
            self._connect_result = {'fresh': True}
            self._authenticated = True
            self._desired_state = 'authenticated'
            self._persist = False
            self._reconnect_timer = None
            self.debugged: list = []

        def debug_message(self, text: str) -> None:
            self.debugged.append(text)

    client = _Client()
    held = client._transport

    await ConnectionMixin.on_disconnected(client, 'the old socket closed')

    assert client._transport is held, 'the old drain cleared the replacement transport'
    assert client._authenticated is True, 'it cleared the replacement authentication too'
    assert client._connect_result == {'fresh': True}
    assert any('already replaced' in line for line in client.debugged), 'it passed silently'
