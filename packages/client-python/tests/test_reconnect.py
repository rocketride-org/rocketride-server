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

    def __init__(self, uri: Any = None, headers: Any = None, connected: bool = True, draining: bool = False) -> None:  # noqa: D107
        # `uri` first, because this also stands in for TransportWebSocket, which takes one
        self._uri = uri
        self._connected = connected
        self._draining = draining
        self.disconnects = 0

    def bind(self, **callbacks: Any) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def disconnect(self) -> Any:
        """Begin the close, and hand back what the real one hands back: its drain task.

        Synchronous, as TransportWebSocket.disconnect is -- it sets draining before any
        suspension so the receive loop stops making message tasks at once.
        """
        self.disconnects += 1
        self._draining = True
        return getattr(self, '_drain_task', None)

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
        # What DAPClient.__init__ provides and this double skips: the disconnect handler
        # fails every pending request through it, so a case that reaches on_disconnected
        # needs it. Given here rather than per case, so the next path to read it is covered.
        self._pending_requests: dict = {}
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
    """Nothing retries after a deliberate disconnect, and nothing is opened either.

    This case used to assert that the attempt already scheduled still ran: one attach, after
    the detach. That attach is a socket -- the attempt opened it, met the detach on the far
    side of the handshake, and returned leaving it open, with the detach already finished and
    the client no longer holding anything that would close it. A detach is now answered where
    the retry is scheduled, which is before a task exists at all.
    """
    subject = _Subject()
    subject._desired_state = 'detached'

    subject._schedule_reconnect()

    assert subject._reconnect_timer is None, 'a retry was scheduled for a detached client'
    assert subject.attaches == 0, 'it opened a socket after the detach'
    assert subject._transport is None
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
            self._authenticated = False
            self._apikey = None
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
@pytest.mark.full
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
            # Read by the attach now, to tell a detach that arrived while it waited from a
            # client that was never attached in the first place
            self._desired_state = 'attached'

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
        with patch('rocketride.mixins.connection.TransportWebSocket', lambda uri=None, headers=None: _Drained()):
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
            # The real client has this from DAPClient.__init__; the ignore path now asks it
            # which requests were stranded on the socket that closed
            self._pending_requests: dict = {}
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

    # Through the callback the transport is bound to, which is how a real close arrives:
    # the OLD socket reports its own, and the client is holding another by then
    await ConnectionMixin._transport_closed(client, _Live(), 'the old socket closed')

    assert client._transport is held, 'the old drain cleared the replacement transport'
    assert client._authenticated is True, 'it cleared the replacement authentication too'
    assert client._connect_result == {'fresh': True}
    assert any('already replaced' in line for line in client.debugged), 'it passed silently'


# ---------------------------------------------------------------------------
# A DETACH IS ANSWERED BEFORE A SOCKET IS OPENED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_retry_that_wakes_after_a_detach_opens_no_socket():
    """A retry that wakes to find the client detached opens nothing.

    The desired state is set here the way a caller that does not hold the timer sets it, because an
    ordinary `detach()` cancels a sleeping retry outright and there would be nothing left to ask.
    What is under test is the retry honouring the state it reads when it wakes: `_schedule_reconnect`
    is the guard that stops this being reached, and this is the second line of defence behind it, so
    a later caller of the retry cannot bring the open socket back.

    The check on the far side of the attach cannot stand in for this one: by then the socket is
    open, and the detach has already run and found nothing to close.
    """
    subject = _Subject()
    subject._current_reconnect_delay = 0.02

    subject._schedule_reconnect()
    timer = subject._reconnect_timer
    subject._desired_state = 'detached'

    await asyncio.wait_for(timer, timeout=5)

    assert subject.attaches == 0, 'the retry opened a socket after the detach'
    assert subject._transport is None, 'it left a transport the client was told to drop'
    assert subject._reconnect_timer is None


@pytest.mark.asyncio
async def test_a_detach_during_the_handshake_closes_the_socket_the_attempt_opened():
    """The one window the check before the attach cannot cover: the detach lands mid-handshake.

    ``detach()`` closes what the client holds, and during a handshake that is a transport which
    is not connected yet -- so it closes nothing. The attempt that opened the socket is the only
    one left who can, and it returns rather than reporting a success, so it has to.
    """

    class _DetachedMidway(_Subject):
        async def _internal_attach(self) -> None:
            self.attaches += 1
            self._transport = _Transport()  # the socket this attempt opened
            self._desired_state = 'detached'  # and the caller's detach, landing inside it

    subject = _DetachedMidway()

    subject._schedule_reconnect()
    timer = subject._reconnect_timer
    await asyncio.wait_for(timer, timeout=5)

    assert subject.attaches == 1
    assert subject._transport.disconnects == 1, 'the attempt left its own socket open'
    assert 'Reconnect successful' not in subject.messages
    assert subject._reconnect_timer is None


@pytest.mark.asyncio
async def test_a_recovery_handler_that_detaches_is_not_followed_by_another_retry():
    """The other half of leaving the running task alone: its own line after the callback.

    A recovery callback that detaches no longer cancels the task running it -- that cancellation
    was the defect fixed beside this one -- so the line after the callback is now reached, and it
    schedules the next attempt. Scheduling it is how the detach got undone: the retry wakes up
    and opens a socket nobody asked for.
    """

    class _Detaching(_Subject):
        async def on_connect_error(self, error: BaseException) -> None:
            self.errors.append(error)
            self._desired_state = 'detached'  # what detach() sets, from inside the callback

    subject = _Detaching(attach_error=ConnectionError('the server refused the socket'))

    subject._schedule_reconnect()
    timer = subject._reconnect_timer
    await asyncio.wait_for(timer, timeout=5)

    assert subject.errors, 'the recovery callback did not run'
    assert subject._reconnect_timer is None, 'a retry was scheduled after the callback detached'
    assert subject.attaches == 1, 'only the attempt that failed should have attached'


# ---------------------------------------------------------------------------
# ONE ATTACH AT A TIME
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_attaches_across_one_drain_open_one_socket():
    """Two callers, one drain, one socket -- and the second asks again on the far side.

    Both callers get past the attachment check, because a draining transport is not attached,
    and both wake from the shared drain in the same pass of the loop. The first then makes the
    transport and suspends in the handshake, and the second found a transport that was neither
    None nor draining, left it alone, and connected over it: `TransportWebSocket.connect`
    replaces `_websocket` and `_receive_task` without closing the first, so the first socket and
    its receive task were left running with nothing holding them. Asking `is_attached()` again
    is not enough by itself -- a handshake still in flight answers False -- which is why the
    second caller waits for the first instead.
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

    made: List[Any] = []
    handshakes: List[Any] = []

    def _make(uri: Any = None, headers: Any = None) -> Any:
        # NOT connected yet, as `TransportWebSocket.__init__` leaves one: `connect()` sets
        # `_connected` only once the socket is open. Starting it connected would let the
        # second caller return on its own second `is_attached()` and prove nothing about the
        # gate -- the very thing this case is here for, since a handshake in flight answers
        # False and that is why asking again is not enough by itself.
        transport = _Transport(uri=uri, connected=False)
        made.append(transport)
        return transport

    async def _connect(client: Any, timeout: Any = None) -> None:
        # A handshake suspends, which is where the second caller used to arrive
        held = client._transport
        await asyncio.sleep(0.01)
        held._connected = True
        handshakes.append(held)

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _make):
            await asyncio.gather(
                ConnectionMixin._internal_attach(subject),
                ConnectionMixin._internal_attach(subject),
            )

    assert drained.is_set(), 'neither attach waited for the drain'
    assert len(made) == 1, f'{len(made)} transports were made for one client'
    assert len(handshakes) == 1, 'the second attach connected again over the socket the first one opened'
    assert subject._transport is made[0]


@pytest.mark.asyncio
async def test_an_attach_from_inside_an_attach_is_let_through_rather_than_held():
    """The attach awaits the caller's own handlers, and a handler may attach.

    A handshake that fails dispatches the disconnect handler from inside
    `TransportWebSocket.connect`, on this very task and with the client's transport already
    cleared, so an application that reconnects from `on_disconnected` calls `attach()` while the
    first attach is still on the stack. Holding one attach at a time must let that through:
    waiting would be waiting for itself.

    Through a CHILD task here, which is the harder half and the reason the gate is a context
    variable rather than a task identity: `await asyncio.create_task(client.attach())` inside a
    handler is a task of its own, and it inherits the handler's context.
    """
    subject = _Subject()
    handshakes: List[Any] = []
    reattached = asyncio.Event()

    async def _reconnecting_handler() -> None:
        # What on_disconnected does before the application sees it: the transport is cleared
        subject._transport = None
        await asyncio.create_task(ConnectionMixin._internal_attach(subject))
        reattached.set()

    async def _connect(client: Any, timeout: Any = None) -> None:
        handshakes.append(client._transport)
        if len(handshakes) == 1:
            await _reconnecting_handler()
            raise ConnectionError('the handshake was refused')

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _Transport):
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(ConnectionMixin._internal_attach(subject), timeout=5)

    assert reattached.is_set(), 'the attach inside the handler never finished'
    assert len(handshakes) == 2, 'the second attach opened no socket of its own'
    assert subject._transport is handshakes[1]


@pytest.mark.asyncio
async def test_a_task_born_inside_an_attach_does_not_inherit_the_gate_bypass():
    """The receive task is created inside the first attach, and every message task comes from it.

    `TransportWebSocket.connect` creates `_receive_task` while the attach is on the stack, and
    that task creates every message task, each inheriting its context. So a bypass that said no
    more than "this client is attaching" was copied into the whole connection and left every
    handler holding it for good -- and two handlers attaching during a LATER drain both walked
    past the gate, which is the case the gate exists for. Resetting the variable cannot reach
    those copies, so the permission is a mark, one per attach, and the client holds the one that
    is still inside its gate.
    """
    subject = _Subject()
    made: List[Any] = []
    handshakes: List[Any] = []
    born: List[Any] = []
    drained = asyncio.Event()
    go = asyncio.Event()

    class _Draining(_Transport):
        def __init__(self) -> None:
            super().__init__(uri=None, connected=True, draining=True)
            self._drain_task = asyncio.get_running_loop().create_task(self._drain())

        async def _drain(self) -> None:
            await asyncio.sleep(0)
            self._connected = False
            drained.set()

    def _make(uri: Any = None, headers: Any = None) -> Any:
        transport = _Transport(uri=uri, connected=False)
        made.append(transport)
        return transport

    async def two_handlers_attach() -> None:
        # Two message tasks of the first connection, attaching during a later drain
        await go.wait()
        await asyncio.gather(
            ConnectionMixin._internal_attach(subject),
            ConnectionMixin._internal_attach(subject),
        )

    async def _connect(client: Any, timeout: Any = None) -> None:
        held = client._transport
        if not born:
            # Where TransportWebSocket.connect starts the receive task: inside the attach
            born.append(asyncio.ensure_future(two_handlers_attach()))
        await asyncio.sleep(0.01)
        held._connected = True
        handshakes.append(held)

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _make):
            await ConnectionMixin._internal_attach(subject)
            assert len(handshakes) == 1, 'the first attach did not connect'

            subject._transport = _Draining()  # the connection begins closing
            go.set()
            await asyncio.wait_for(born[0], timeout=5)

    assert drained.is_set(), 'neither attach waited for the drain'
    assert len(handshakes) == 2, f'{len(handshakes)} handshakes: a task born inside the first attach carried its bypass'
    assert len(made) == 2
    assert subject._transport is made[1]


# ---------------------------------------------------------------------------
# A DETACH THAT ARRIVES WHILE AN ATTACH WAITS, AND A CALLBACK THAT DELEGATES
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_attach_that_waited_out_a_drain_honours_a_detach_that_arrived_meanwhile():
    """Two callers on one drain: one attaching, one detaching, the detach second.

    The attach resumes after the drain and opened a socket the caller had just asked to be rid of --
    `is_attached()` then answered True after `detach()` had returned, and nothing closed it until the
    next detach or a server-side drop. `_do_reconnect` already checked the state after its attach;
    the explicit path had no equivalent, and this is the window before a socket exists at all.
    """
    drained = asyncio.Event()

    class _Draining(_Transport):
        def __init__(self) -> None:
            super().__init__(uri=None, connected=True, draining=True)
            self._drain_task = asyncio.get_running_loop().create_task(self._drain())

        async def _drain(self) -> None:
            await asyncio.sleep(0.01)
            self._connected = False
            drained.set()

    subject = _Subject()
    subject._transport = _Draining()
    made: List[Any] = []

    def _make(uri: Any = None, headers: Any = None) -> Any:
        transport = _Transport(uri=uri, connected=False)
        made.append(transport)
        return transport

    async def _connect(client: Any, timeout: Any = None) -> None:
        client._transport._connected = True

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _make):
            # `attach()` sets the state and then calls, so the state is set here too: the
            # double overrides `_internal_attach` with no timeout, so the real one is called
            # by name rather than through `attach()`
            subject._desired_state = 'attached'
            attaching = asyncio.ensure_future(ConnectionMixin._internal_attach(subject))
            await asyncio.sleep(0)
            # The caller changes its mind while the attach waits for the drain -- through
            # `detach()` itself, since that is the act being honoured, and its own wait for
            # the same drain is why it runs as a task of its own
            detaching = asyncio.ensure_future(ConnectionMixin.detach(subject))
            await asyncio.wait_for(attaching, timeout=5)
            await asyncio.wait_for(detaching, timeout=5)

    assert drained.is_set()
    assert made == [], 'the attach opened a socket after the caller had detached'
    assert subject.is_attached() is False

    # A LATER attach still connects: the state is what the newest caller asked for
    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _make):
            await asyncio.wait_for(ConnectionMixin._internal_attach(subject), timeout=5)

    assert len(made) == 1, 'an attach after the detach did not connect'
    assert subject.is_attached() is True


@pytest.mark.asyncio
async def test_a_recovery_callback_that_delegates_its_attach_does_not_cancel_the_retry():
    """The inline callback was covered; a callback that delegates was not.

    `await asyncio.create_task(client.attach())` inside `on_connect_error` runs in a child task,
    which is not `current_task()`, so it cancelled the retry it was running in -- and that
    cancellation reached the child the retry was awaiting, killing its own handshake, with nothing
    left to schedule another attempt. The scope is a context variable for the same reason the drain
    exemption and the attach gate are: identity by task is the wrong key for work a caller may hand
    on.
    """
    attached = asyncio.Event()

    class _Delegating(_Subject):
        async def on_connect_error(self, error: BaseException) -> None:
            self.errors.append(error)

            async def child() -> None:
                self._clear_reconnect_timer()
                attached.set()

            await asyncio.create_task(child())

    subject = _Delegating(attach_error=ConnectionError('the server refused the socket'))

    subject._schedule_reconnect()
    timer = subject._reconnect_timer
    await asyncio.wait_for(timer, timeout=5)

    assert attached.is_set(), 'the delegated attach never finished'
    assert timer.cancelled() is False, 'the retry was cancelled by a task its own callback started'
    assert subject.errors, 'the recovery callback did not run'
    # The retry reached its own line after the callback and scheduled the next attempt
    assert subject._reconnect_timer is not None and subject._reconnect_timer is not timer
    subject._reconnect_timer.cancel()
    await asyncio.gather(subject._reconnect_timer, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_drop_during_an_attach_s_wait_is_not_a_detach_on_a_non_persistent_client():
    """The state cannot tell a caller's detach from what a drop does to `persist=False`.

    `on_disconnected` sets `_desired_state` to `detached` for every client built without persist, so
    an ordinary drop while an attach waited out a drain read exactly like the caller cancelling:
    the attach gave up, returned holding nothing, and a `login()` behind it went on into `request()`
    with no transport. Only `detach()` is a detach, so only `detach()` is counted.
    """
    drained = asyncio.Event()

    class _Draining(_Transport):
        def __init__(self) -> None:
            super().__init__(uri=None, connected=True, draining=True)
            self._drain_task = asyncio.get_running_loop().create_task(self._drain())

        async def _drain(self) -> None:
            await asyncio.sleep(0.01)
            self._connected = False
            drained.set()

    subject = _Subject()
    subject._persist = False
    subject._transport = _Draining()
    made: List[Any] = []

    def _make(uri: Any = None, headers: Any = None) -> Any:
        transport = _Transport(uri=uri, connected=False)
        made.append(transport)
        return transport

    async def _connect(client: Any, timeout: Any = None) -> None:
        client._transport._connected = True

    with patch('rocketride.core.dap_client.DAPClient.connect', _connect):
        with patch('rocketride.mixins.connection.TransportWebSocket', _make):
            attaching = asyncio.ensure_future(ConnectionMixin._internal_attach(subject))
            await asyncio.sleep(0)
            # The drop lands while the attach waits: no detach was asked for, and the state goes to
            # `detached` all the same, because this client does not persist
            await ConnectionMixin.on_disconnected(subject, 'the socket dropped')
            assert subject._desired_state == 'detached', 'the premise: persist=False sets it'
            await asyncio.wait_for(attaching, timeout=5)

    assert drained.is_set()
    assert len(made) == 1, 'the attach gave up on a connection nobody had cancelled'
    assert subject.is_attached() is True


@pytest.mark.asyncio
async def test_a_failed_first_connect_on_a_persist_client_logs_in_when_it_reconnects():
    """A persist=True connect() that fails in attach() must still log in on reconnect."""

    class _ConnectSubject(_Subject):
        def __init__(self, public: bool = False) -> None:
            super().__init__()
            self._persist = True
            self._public = public
            self._desired_state = 'detached'
            self._authenticated = False
            self._apikey = None
            self.login_credentials: List[Any] = []

        async def _internal_attach(self, timeout: Any = None) -> None:
            self.attaches += 1
            if self.attaches == 1:
                await self.on_disconnected('refused', has_error=True)
                raise ConnectionError('server is not up yet')
            self._transport = _Transport()

        async def _internal_login(self, timeout: Any = None) -> dict:
            self.logins += 1
            self.login_credentials.append(self._apikey)
            self._authenticated = True
            return {}

    subject = _ConnectSubject()
    with pytest.raises(ConnectionError):
        await subject.connect('rr_key')

    assert subject._desired_state == 'authenticated'
    assert subject._reconnect_timer is not None
    await asyncio.wait_for(subject._reconnect_timer, timeout=5)

    assert subject.attaches == 2
    assert subject.logins == 1
    assert subject.login_credentials == ['rr_key']

    public_subject = _ConnectSubject(public=True)
    with pytest.raises(ConnectionError):
        await public_subject.connect()

    assert public_subject._desired_state == 'attached'
    assert public_subject._reconnect_timer is not None
    await asyncio.wait_for(public_subject._reconnect_timer, timeout=5)

    assert public_subject.attaches == 2
    assert public_subject.logins == 0


@pytest.mark.asyncio
async def test_connect_with_new_credential_while_authenticated_still_logs_out_first():
    """Storing the credential before attach() must not hide an auth change on a live session."""

    class _LiveSubject(_Subject):
        def __init__(self) -> None:
            super().__init__()
            self._transport = _Transport(connected=True)
            self._authenticated = True
            self._desired_state = 'authenticated'
            self._apikey = 'k1'
            self._login_credential = 'k1'
            self.events: List[Any] = []

        async def _internal_attach(self, timeout: Any = None) -> None:
            # login() opens a new socket for the new key
            self._transport = _Transport()

        async def _internal_logout(self) -> None:
            self.events.append(('logout', self._apikey))
            self._authenticated = False

        async def _internal_login(self, timeout: Any = None) -> dict:
            self.events.append(('login', self._apikey))
            self._authenticated = True
            return {}

    subject = _LiveSubject()
    await subject.connect('k2')

    assert subject.events == [('logout', 'k1'), ('login', 'k2')]


@pytest.mark.asyncio
async def test_a_failed_connect_on_a_non_persistent_client_leaves_auth_unchanged():
    """A persist=False connect() that fails in attach() must not mutate credential or intent."""

    class _NonPersistSubject(_Subject):
        def __init__(self, error: BaseException) -> None:
            super().__init__()
            self._persist = False
            self._desired_state = 'detached'
            self._authenticated = False
            self._apikey = 'k1'
            self._login_credential = 'k1'
            self._error = error

        async def _internal_attach(self, timeout: Any = None) -> None:
            if isinstance(self._error, Exception):
                await self.on_disconnected('refused', has_error=True)
            raise self._error

    failed = _NonPersistSubject(ConnectionError('refused'))
    with pytest.raises(ConnectionError):
        await failed.connect('k2')
    assert failed._apikey == 'k1'
    assert failed._login_credential == 'k1'
    assert failed._desired_state == 'detached'
    assert failed._reconnect_timer is None

    cancelled = _NonPersistSubject(asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await cancelled.connect('k2')
    assert cancelled._apikey == 'k1'
    assert cancelled._login_credential == 'k1'
    assert cancelled._desired_state == 'attached'
