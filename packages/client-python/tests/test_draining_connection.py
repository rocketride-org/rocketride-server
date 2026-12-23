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

"""A connection that has begun closing is not one to start new work on.

`disconnect()` sets the draining flag at once and schedules the close, so the transport stays
CONNECTED for a while on purpose: in-flight handlers have to finish sending their replies before
the socket goes. What must not happen is new work being started in that window -- the receive loop
discards what arrives while draining, so a request sent then waits for a reply that cannot come.

That is what a login straight after a refused call used to do.
"""

import asyncio
from typing import Any, Dict

import pytest

from rocketride.mixins.connection import ConnectionMixin


class _Scheduled:
    """Stands in for the task `disconnect()` returns: awaitable, and does nothing."""

    def __await__(self):
        return iter(())


class _Transport:
    """A transport that is connected, and draining once asked to disconnect."""

    def __init__(self) -> None:
        self._connected = True
        self._draining = False
        self.sent: list = []

    def is_connected(self) -> bool:
        return self._connected

    def is_draining(self) -> bool:
        return self._draining

    def disconnect(self) -> Any:
        # As the real one does: the flag is set now, the close is scheduled. The returned object
        # only has to be awaitable, and building it without a running loop is what the real
        # transport never does -- so it is a plain sentinel here rather than a future.
        self._draining = True
        return _Scheduled()

    async def send(self, message: Dict[str, Any]) -> None:
        self.sent.append(message)


class _Subject(ConnectionMixin):
    """Just enough of a client to ask about its attachment."""

    def __init__(self, transport: _Transport) -> None:  # noqa: D107 - class docstring covers it
        self._transport = transport
        self._desired_state = 'authenticated'
        self._authenticated = True


def test_a_transport_that_has_begun_closing_is_not_attached():
    """The reading that mattered: attach() returns early when this says True.

    Before the fix it said True for a draining transport, so the login that followed a dropped
    call was sent into a socket that discards what it receives.
    """
    transport = _Transport()
    subject = _Subject(transport)

    assert subject.is_attached() is True

    transport.disconnect()

    assert transport.is_connected() is True, 'a draining transport stays connected, by design'
    assert subject.is_attached() is False, 'but it is not something to attach to'


def test_a_transport_still_reports_connected_while_draining():
    """The distinction is the whole point, so it is asserted rather than assumed.

    If `is_connected()` turned False here, the drain phase would break: it exists so in-flight
    handlers can finish SENDING, and the server transport shares this class.
    """
    transport = _Transport()
    transport.disconnect()

    assert transport.is_draining() is True
    assert transport.is_connected() is True


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_request_during_the_drain_is_refused_by_name():
    """Refused at once, rather than waiting for a reply the receive loop has already discarded."""
    from rocketride.core.dap_client import DAPClient

    class _Client(DAPClient):
        def __init__(self, transport: _Transport) -> None:
            self._transport = transport
            self._pending_requests: Dict[int, Any] = {}

        def raise_exception(self, exception: Exception) -> None:
            raise exception

    transport = _Transport()
    client = _Client(transport)
    transport.disconnect()

    with pytest.raises(ConnectionError, match='Connection is closing'):
        await asyncio.wait_for(
            client.request({'type': 'request', 'seq': 1, 'command': 'login'}, timeout=1),
            timeout=5,
        )

    assert transport.sent == [], 'nothing should have been written into a closing socket'


def test_a_client_with_no_transport_is_not_attached():
    """The other end of the same question, so the guard cannot be read as transport-only."""
    subject = _Subject.__new__(_Subject)
    subject._transport = None

    assert subject.is_attached() is False


def test_the_default_answer_is_not_draining():
    """A transport that never set the flag answers False, so the guard cannot read as True."""
    transport = _Transport()

    assert transport.is_draining() is False
    assert _Subject(transport).is_attached() is True


def test_every_transport_this_package_ships_can_say_whether_it_is_draining():
    """The guard asks with getattr, so this is what keeps it a real check.

    A transport is any object with the transport protocol -- the tests here drive the client with
    hand-written ones, and an embedder may pass its own -- so the client asks the question instead
    of demanding the method, and a transport that cannot answer is treated as not draining. That
    tolerance is only safe while the transports people actually connect with DO answer: if
    TransportBase lost the method, the guard would read as "never draining" everywhere and the bug
    it closes would be back with every test still green.
    """
    from rocketride.core.transport import TransportBase
    from rocketride.core.transport_websocket import TransportWebSocket

    for cls in (TransportBase, TransportWebSocket):
        assert callable(getattr(cls, 'is_draining', None)), (
            f'{cls.__name__} cannot say whether it is draining, so the client would send into a '
            f'closing connection and wait for a reply that cannot arrive'
        )


def test_a_transport_without_the_method_breaks_neither_question():
    """Both questions go through one helper, so a transport that cannot answer breaks neither.

    The guard in the client's request path asked with getattr while `is_attached` called the method
    outright, which is the same break in one place and not the other: a transport implementing only
    what it uses -- every hand-written one in these tests, and an embedder's own -- answered the
    request path and raised AttributeError on the attached check. One helper now, asked from both.
    """

    class _Spare:
        """A transport with the protocol and nothing else: no is_draining."""

        def is_connected(self):
            return True

    subject = _Subject.__new__(_Subject)
    subject._transport = _Spare()

    assert not hasattr(subject._transport, 'is_draining'), 'the case needs a transport without it'
    assert subject.is_attached() is True, 'a transport that cannot say it is draining is not draining'


def test_the_base_transport_keeps_its_own_connect_accept_disconnect_and_send():
    """A module-level ``def`` written inside a class body silently ends the class.

    The helper that answers "is this draining" was first written at column 0 in the MIDDLE of
    TransportBase, which ends the class there: ``connect``, ``accept``, ``disconnect`` and ``send``
    stopped being the class's methods and became functions nested inside the helper, after its
    return, where nothing could ever reach them. Every test still passed, because the only
    transport this package ships overrides all four, and because their bodies in the base are
    ``pass`` -- so a missing override is silence, not an error. That is why this is checked
    structurally, on the class's own namespace rather than through an instance.
    """
    from rocketride.core.transport import TransportBase, transport_is_draining

    for name in ('bind', 'is_connected', 'is_draining', 'connect', 'accept', 'disconnect', 'send'):
        assert name in vars(TransportBase), f'TransportBase no longer defines {name} itself'

    # And the helper belongs to the module, not to the class
    assert 'transport_is_draining' not in vars(TransportBase)
    assert callable(transport_is_draining)


@pytest.mark.asyncio
async def test_a_second_disconnect_returns_the_drain_already_running():
    """The docstring promised that disconnect is safe to call twice; this is what makes it true.

    `disconnect()` used to create a task every call, so two callers tore the same socket down
    twice -- and neither could wait for the other's drain, because the task was returned to one
    caller and kept nowhere. Now the in-flight drain is kept, so a second call returns THAT task.
    That is also what an attach waits on when it finds a transport draining.
    """
    from rocketride.core.transport_websocket import TransportWebSocket

    transport = TransportWebSocket(uri='ws://127.0.0.1:9/task/service')

    first = transport.disconnect()
    second = transport.disconnect()

    assert first is second, 'a second disconnect started a second drain'
    assert transport.is_draining() is True
    await asyncio.gather(first, return_exceptions=True)

    # Once it has finished, a later disconnect is free to start a new one rather than hand back a
    # task that is already done
    third = transport.disconnect()
    assert third is not first
    await asyncio.gather(third, return_exceptions=True)


# ---------------------------------------------------------------------------
# WAITING FOR THE DRAIN MUST NOT BREAK IT
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.full
async def test_cancelling_the_waiter_does_not_cancel_the_shared_drain():
    """The drain closes the socket for everyone, so the caller that happens to wait is not its owner.

    `await task` makes the waiter the canceller: asyncio cancels the future a cancelled coroutine is
    parked on. So an application cancelling its own `attach()` used to cancel the drain in the
    middle of its teardown, and the transport stayed connected and draining with nothing left to
    finish it. The waiter must still be cancellable; the drain must survive it.
    """
    from rocketride.core.transport import wait_for_drain

    finished = asyncio.Event()

    async def drain() -> None:
        try:
            await asyncio.sleep(0.05)
        finally:
            finished.set()

    class _Draining:
        def __init__(self, task: asyncio.Task) -> None:
            self._drain_task = task

    task = asyncio.ensure_future(drain())
    waiter = asyncio.ensure_future(wait_for_drain(_Draining(task)))
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    # The drain ran to its end on its own
    await asyncio.wait_for(finished.wait(), timeout=1)
    assert task.cancelled() is False, 'the waiter cancelled the drain it was only waiting for'


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_handler_the_drain_is_waiting_for_does_not_wait_for_the_drain():
    """Otherwise the handler waits for the drain, the drain waits for the handler, and both stop.

    `_drain_message_tasks` picks the tasks it will gather ONCE, before it gathers them, so a
    message handler that calls `login()` after that moment is in the gather and not excluded from
    it. Waiting there would deadlock the pair with the login behind them. Such a caller returns at
    once; an independent caller still waits, which the case above relies on.
    """
    from rocketride.core.transport import wait_for_drain

    class _Draining:
        def __init__(self) -> None:
            self._drain_task = None
            self._message_tasks: list = []

    transport = _Draining()
    reached = asyncio.Event()

    async def handler() -> None:
        # The drain is "waiting" for this task, and this task asks to wait for the drain
        await wait_for_drain(transport)
        reached.set()

    async def never() -> None:
        await asyncio.sleep(30)

    transport._drain_task = asyncio.ensure_future(never())
    task = asyncio.ensure_future(handler())
    transport._message_tasks.append(task)

    await asyncio.wait_for(reached.wait(), timeout=1)

    transport._drain_task.cancel()
    await asyncio.gather(transport._drain_task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.full
async def test_a_task_a_handler_delegated_to_does_not_wait_for_the_drain_either():
    """The handler's own task is not the only one that must not wait: its children must not either.

    `await asyncio.create_task(client.attach())` inside an event handler runs in a CHILD task, which
    is not in `_message_tasks` -- so a check on task identity alone sees an independent caller and
    waits, for a drain that is waiting for the parent. The context variable is set in the message
    task and a child inherits it, which is the whole reason it is a ContextVar and not a lookup.
    """
    from rocketride.core.transport import MESSAGE_HANDLER_TRANSPORT, wait_for_drain

    class _Draining:
        def __init__(self) -> None:
            self._drain_task = None
            self._message_tasks: list = []

    transport = _Draining()
    reached = asyncio.Event()

    async def child() -> None:
        # Not in _message_tasks, and never will be: it inherits the handler's context instead
        await wait_for_drain(transport)
        reached.set()

    async def handler() -> None:
        MESSAGE_HANDLER_TRANSPORT.set(transport)
        await asyncio.create_task(child())

    async def never() -> None:
        await asyncio.sleep(30)

    transport._drain_task = asyncio.ensure_future(never())
    handler_task = asyncio.ensure_future(handler())
    transport._message_tasks.append(handler_task)

    await asyncio.wait_for(reached.wait(), timeout=1)
    await asyncio.wait_for(handler_task, timeout=1)

    transport._drain_task.cancel()
    await asyncio.gather(transport._drain_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_an_independent_caller_still_waits_even_with_the_variable_set_for_another_transport():
    """The variable names ONE transport, so a handler of transport A still waits for transport B.

    Without that the fix would be a blanket "never wait inside a handler", which would skip the wait
    in the case it exists for.
    """
    from rocketride.core.transport import MESSAGE_HANDLER_TRANSPORT, wait_for_drain

    class _Draining:
        def __init__(self) -> None:
            self._drain_task = None
            self._message_tasks: list = []

    other = _Draining()
    subject = _Draining()
    finished = asyncio.Event()

    async def drain() -> None:
        await asyncio.sleep(0.02)
        finished.set()

    subject._drain_task = asyncio.ensure_future(drain())
    MESSAGE_HANDLER_TRANSPORT.set(other)

    await wait_for_drain(subject)

    assert finished.is_set(), 'a handler of another transport skipped a drain it should have waited for'


@pytest.mark.asyncio
async def test_a_handler_that_detaches_during_a_drain_does_not_wait_for_that_drain():
    """The same cycle as the attach, reached by the other door, and `detach()` is allowed in.

    A transport stays connected while it drains, on purpose, so handlers in flight can finish
    replying -- and that is exactly the test `detach()` asks before it closes anything. So a
    gathered handler that detaches reaches `_internal_disconnect`, and `disconnect()` is safe to
    call twice by handing back the drain that is already running: the one that is gathering this
    handler. Awaiting it there was the handler waiting for itself, with the detach behind both.
    """
    from rocketride.core.transport import wait_for_drain  # noqa: F401 - the path under test

    class _Draining:
        """As much of a draining transport as detach() and the drain wait ask of one."""

        def __init__(self) -> None:
            self._drain_task: Any = None
            self._message_tasks: list = []
            self.disconnects = 0

        def disconnect(self) -> Any:
            # What TransportWebSocket does on a second call: hand back the drain already running
            self.disconnects += 1
            return self._drain_task

        def is_connected(self) -> bool:
            return True  # connected while it drains, which is why detach() gets this far

        def is_draining(self) -> bool:
            return True

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = {'stale': True}
            self._reconnect_timer = None

    transport = _Draining()
    client = _Client(transport)
    detached = asyncio.Event()

    async def never() -> None:
        await asyncio.sleep(30)

    async def handler() -> None:
        # Awaited directly, and NOT through `asyncio.wait_for`: before 3.12 that runs its
        # argument in a child task, which is not the task registered in `_message_tasks`,
        # so this case would have been asking about the identity path with the identity
        # gone -- on a version the client supports (pyproject: requires-python >= 3.10).
        # A double that sets no context variable has only its identity to be known by; the
        # product sets one, and the case below is that path. The timeout lives on the task.
        await ConnectionMixin.detach(client)
        detached.set()

    transport._drain_task = asyncio.ensure_future(never())
    handler_task = asyncio.ensure_future(handler())
    transport._message_tasks.append(handler_task)

    await asyncio.wait_for(handler_task, timeout=5)

    assert detached.is_set(), 'the detach waited for the drain that was waiting for it'
    assert transport.disconnects == 1, 'the detach did not ask the transport to close'
    assert not transport._drain_task.done(), 'the detach took the shared drain down with it'
    assert client._desired_state == 'detached'
    assert client._authenticated is False

    transport._drain_task.cancel()
    await asyncio.gather(transport._drain_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_handler_that_delegates_its_detach_is_exempt_on_every_supported_python():
    """The product's own shape, and the one `asyncio.wait_for` forces before 3.12.

    There, `wait_for` runs its argument in a child task, so a handler that detaches through it is
    not the task the drain registered, and an exemption that went by task identity alone would
    miss it -- the handler would wait for the drain that is waiting for the handler. The context
    variable is what crosses that boundary: a real message task sets it
    (`transport_websocket._receive_data`), and every task it starts inherits it. The client's
    floor is 3.10, so this is the path that has to hold rather than an implementation detail of
    one version.
    """
    from rocketride.core.transport import MESSAGE_HANDLER_TRANSPORT

    class _Draining:
        def __init__(self) -> None:
            self._drain_task: Any = None
            self._message_tasks: list = []
            self.disconnects = 0

        def disconnect(self) -> Any:
            self.disconnects += 1
            return self._drain_task

        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return True

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = None
            self._reconnect_timer = None

    transport = _Draining()
    client = _Client(transport)
    detached = asyncio.Event()

    async def never() -> None:
        await asyncio.sleep(30)

    async def handler() -> None:
        # What the message task does before any handler of it runs
        MESSAGE_HANDLER_TRANSPORT.set(transport)
        # Delegated, as `wait_for` delegates it on 3.10 and 3.11: a child task, not this one
        await asyncio.wait_for(ConnectionMixin.detach(client), timeout=5)
        detached.set()

    transport._drain_task = asyncio.ensure_future(never())
    handler_task = asyncio.ensure_future(handler())
    transport._message_tasks.append(handler_task)

    await asyncio.wait_for(handler_task, timeout=5)

    assert detached.is_set(), 'a delegated detach waited for the drain that was waiting for it'
    assert transport.disconnects == 1
    assert not transport._drain_task.done(), 'the detach took the shared drain down with it'

    transport._drain_task.cancel()
    await asyncio.gather(transport._drain_task, return_exceptions=True)


# ---------------------------------------------------------------------------
# A TEARDOWN HANDED BACK IS NOT A TEARDOWN DROPPED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_detach_waits_for_a_teardown_the_transport_keeps_no_reference_to():
    """`TransportBase.disconnect` declares the task return; keeping it in `_drain_task` is a
    choice `TransportWebSocket` makes.

    A transport that hands its teardown back without storing it leaves the caller holding the
    only reference there is, so a drain wait that looks only at `_drain_task` finds nothing and
    the detach returns before the close it has just asked for.
    """
    closed = asyncio.Event()

    class _HandsItBack:
        """Hands back its teardown and keeps nothing: there is no `_drain_task` to find."""

        def __init__(self) -> None:
            self._connected = True

        def is_connected(self) -> bool:
            return self._connected

        def is_draining(self) -> bool:
            return False

        def disconnect(self) -> Any:
            async def teardown() -> None:
                await asyncio.sleep(0.02)
                self._connected = False
                closed.set()

            return asyncio.ensure_future(teardown())

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = None
            self._reconnect_timer = None

    client = _Client(_HandsItBack())

    await asyncio.wait_for(ConnectionMixin.detach(client), timeout=5)

    assert closed.is_set(), 'the detach returned before the close it had just asked for'


@pytest.mark.asyncio
async def test_a_teardown_handed_back_as_a_coroutine_still_runs():
    """A transport whose `disconnect` is a plain `async def` hands back a coroutine, not a task.

    Dropped, it never starts at all: the socket stays open and Python reports only an un-awaited
    coroutine. That shape is in this repository -- `TransportStdio` subclasses this very base
    (`ai/common/dap/__init__.py` re-exports `rocketride.core.TransportBase`) and declares
    `async def disconnect(self) -> None` -- so it is what the base admits, not a hypothesis.
    """
    closed = asyncio.Event()

    class _Coroutine:
        def __init__(self) -> None:
            self._connected = True

        def is_connected(self) -> bool:
            return self._connected

        def is_draining(self) -> bool:
            return False

        async def disconnect(self) -> None:
            await asyncio.sleep(0)
            self._connected = False
            closed.set()

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = None
            self._reconnect_timer = None

    client = _Client(_Coroutine())

    await asyncio.wait_for(ConnectionMixin.detach(client), timeout=5)

    assert closed.is_set(), 'a teardown handed back as a coroutine was dropped and never ran'
    assert client._transport is None or client._transport.is_connected() is False


# ---------------------------------------------------------------------------
# A REQUEST BELONGS TO THE SOCKET IT WAS SENT ON
# ---------------------------------------------------------------------------


class _Socket:
    """A transport that accepts a request and never answers it, and records its own closes."""

    def __init__(self, name: str) -> None:
        """Live, not draining, with nothing sent yet."""
        self.name = name
        self.sent: list = []
        self._draining = False
        self._drain_task: Any = None
        self.disconnects = 0

    def bind(self, **handlers: Any) -> None:
        """Accept the client's callbacks; nothing here calls them."""

    def is_connected(self) -> bool:
        return True

    def is_draining(self) -> bool:
        return self._draining

    async def send(self, message: Dict[str, Any]) -> None:
        """Take the frame and leave the caller waiting, as a socket with no server does."""
        self.sent.append(message)

    def disconnect(self) -> Any:
        """Begin the close and hand back the drain, as TransportWebSocket does."""
        self.disconnects += 1
        self._draining = True
        return self._drain_task


class _Waiting(ConnectionMixin):
    """The least of a client the request path touches, with no request timeout -- the default."""

    def __init__(self, transport: Any) -> None:
        """Authenticated and holding ``transport``, with an empty pending-request map."""
        self._transport = transport
        self._pending_requests: Dict[int, Any] = {}
        # None is the default, and the reason an unanswered request matters: nothing else ends it
        self._request_timeout = None
        self._desired_state = 'authenticated'
        self._authenticated = True
        self._connect_result = {'live': True}
        self._reconnect_timer = None
        self._persist = False
        self.messages: list = []

    def debug_message(self, text: str) -> None:
        """Keep the line instead of logging it."""
        self.messages.append(text)


async def _outstanding(client: Any, seq: int) -> Any:
    """Start a request that will not be answered, and return the task waiting for it."""
    from rocketride.core.dap_client import DAPClient

    request = {'type': 'request', 'command': 'noop', 'seq': seq, 'arguments': {}}
    pending = asyncio.ensure_future(DAPClient.request(client, request))
    await asyncio.sleep(0)  # let it register and reach the transport
    return pending


@pytest.mark.asyncio
async def test_a_request_outstanding_on_a_replaced_transport_fails_rather_than_waiting_for_ever():
    """The one thing the "already replaced" return forgot: the old socket's requests.

    A handler of a draining transport attaches a replacement -- it does not wait for the drain, by
    design -- and when the drain finishes, `on_disconnected` sees a live transport the client holds
    and returns, which is right for the EVENT. It also skipped `DAPClient.on_disconnected` and its
    pending-request cleanup, and a request sent on a socket that is closing can never be answered,
    because that socket discards what it receives. With `request_timeout` unset, which is the
    default, the caller waited for ever.

    Failing every pending request instead would break the replacement's, which are fine, so each
    request is tracked with the transport it went out on and only the stranded ones are failed.
    """
    a = _Socket('A')
    client = _Waiting(a)

    on_a = await _outstanding(client, 1)
    assert a.sent, 'the request never reached the transport'

    # The close begins on A, and a handler of A attaches B over it
    a._draining = True
    b = _Socket('B')
    client._transport = b
    on_b = await _outstanding(client, 2)
    assert b.sent, 'the second request did not go out on the replacement'

    # A's drain finishes and reports a disconnect the client has already moved past
    await ConnectionMixin._transport_closed(client, a, 'the old socket closed')

    with pytest.raises(ConnectionError, match='sent on a connection that has been replaced'):
        await asyncio.wait_for(on_a, timeout=5)

    assert not on_b.done(), "the replacement's own request was failed with the old socket's"
    assert client._transport is b, 'the replacement was cleared'
    assert client._authenticated is True
    assert a.disconnects == 1, 'the failed request did not close the socket it was sent on'
    assert b.disconnects == 0, 'the failed request closed the replacement instead'
    assert any('failed 1 request' in line for line in client.messages), 'it passed silently'

    on_b.cancel()
    await asyncio.gather(on_b, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_disconnect_with_no_replacement_still_fails_every_pending_request():
    """The control: the narrowing above must not have narrowed the ordinary path.

    When the client is losing the transport it holds, every request on it is owed an error, which is
    what `DAPClient.on_disconnected` has always done.
    """
    a = _Socket('A')
    client = _Waiting(a)

    on_a = await _outstanding(client, 1)
    a._draining = True  # the transport the client still holds is the one that closed

    await ConnectionMixin._transport_closed(client, a, 'the only socket closed')

    with pytest.raises(ConnectionError, match='the only socket closed'):
        await asyncio.wait_for(on_a, timeout=5)

    assert client._transport is None
    assert client._authenticated is False


# ---------------------------------------------------------------------------
# THE CLOSE A CALLER ASKED FOR IS THAT CALLER'S OWN
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_cancelled_direct_disconnect_leaves_the_shared_teardown_running():
    """`DAPClient.disconnect()` awaited the teardown task, so its caller was the task's canceller.

    Awaiting a task makes the waiter its canceller -- asyncio cancels the future a cancelled
    coroutine is parked on -- so a caller cancelled while the drain ran took the close down with it:
    the socket was never closed, every other caller parked on that drain failed too, and the
    transport stayed connected and draining for good. The shield keeps this caller cancellable while
    the close runs on.
    """
    from rocketride.core.dap_client import DAPClient

    closed = asyncio.Event()

    class _Slow:
        def __init__(self) -> None:
            self._drain_task: Any = None
            self.disconnects = 0

        def bind(self, **handlers: Any) -> None:
            """DAPClient's own constructor binds its transport; nothing here calls back."""

        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return self._drain_task is not None

        def disconnect(self) -> Any:
            self.disconnects += 1
            if self._drain_task is None:
                self._drain_task = asyncio.ensure_future(self._teardown())
            return self._drain_task

        async def _teardown(self) -> None:
            await asyncio.sleep(0.05)
            closed.set()

    transport = _Slow()
    client = DAPClient(transport=transport)

    closing = asyncio.ensure_future(DAPClient.disconnect(client))
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing

    await asyncio.wait_for(transport._drain_task, timeout=5)
    assert closed.is_set(), 'the cancelled caller cancelled the close it had asked for'


@pytest.mark.asyncio
async def test_a_detach_waits_for_the_new_teardown_when_the_kept_one_has_finished():
    """A transport may keep its LAST drain task and hand back a new one.

    The wait preferred whatever was stored, so a finished one ended the wait at once and the detach
    was over while the close it asked for was still running.
    """
    closed = asyncio.Event()

    class _KeepsTheOldOne:
        def __init__(self) -> None:
            self._connected = True
            # A teardown from an earlier close, long finished
            self._drain_task = asyncio.ensure_future(asyncio.sleep(0))

        def is_connected(self) -> bool:
            return self._connected

        def is_draining(self) -> bool:
            return False

        def disconnect(self) -> Any:
            async def teardown() -> None:
                await asyncio.sleep(0.02)
                self._connected = False
                closed.set()

            return asyncio.ensure_future(teardown())

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = None
            self._reconnect_timer = None
            self._pending_requests: Dict[int, Any] = {}

    transport = _KeepsTheOldOne()
    # Finished before the detach begins, which is the whole premise: one `sleep(0)` only
    # yields once, and the task needs its own turn to run and end
    await transport._drain_task
    assert transport._drain_task.done()

    await asyncio.wait_for(ConnectionMixin.detach(_Client(transport)), timeout=5)

    assert closed.is_set(), 'the detach returned on a drain task that had already finished'


@pytest.mark.asyncio
async def test_a_teardown_that_fails_is_the_closer_s_failure_and_not_a_waiter_s():
    """Who is owed a teardown's failure: the caller who asked for the close, and only them.

    The drain wait swallows the error, which is right for a caller that is only waiting out someone
    else's close -- that drain reports itself through `on_disconnected`, and raising at a waiter
    would turn another caller's problem into a failed attach. It is wrong for the caller who ASKED:
    the previous direct await handed them the failure, and without it a detach returns reporting
    success with the socket still connected and draining.
    """
    from rocketride.core.transport import wait_for_drain

    class _Failing:
        def __init__(self) -> None:
            self._drain_task: Any = None

        def is_connected(self) -> bool:
            return True

        def is_draining(self) -> bool:
            return self._drain_task is not None

        def disconnect(self) -> Any:
            if self._drain_task is None:
                self._drain_task = asyncio.ensure_future(self._teardown())
            return self._drain_task

        async def _teardown(self) -> None:
            await asyncio.sleep(0)
            raise RuntimeError('the debug callback raised before the socket was closed')

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = None
            self._reconnect_timer = None
            self._pending_requests: Dict[int, Any] = {}

    transport = _Failing()

    with pytest.raises(RuntimeError, match='before the socket was closed'):
        await asyncio.wait_for(ConnectionMixin.detach(_Client(transport)), timeout=5)

    # The same failure, reached as a WAITER rather than as the closer: swallowed
    await asyncio.wait_for(wait_for_drain(transport), timeout=5)


@pytest.mark.asyncio
async def test_an_old_drain_does_not_clear_a_replacement_that_is_still_handshaking():
    """The window the state could not answer, and the reason a close now names its own transport.

    A handler of A starts an attach in the background and returns; B is created and its handshake is
    still running, so B is NOT connected yet. A's drain finishes there and fires its disconnect. The
    old guard asked the state -- "is the held transport connected and not draining?" -- and B
    answered False, so the event looked like B's own close: `_transport` was cleared, and `attach()`
    went on to finish opening a socket the client no longer held.
    """

    class _Socket:
        def __init__(self, connected: bool) -> None:
            self._connected = connected
            self._draining = False
            self.handlers: Dict[str, Any] = {}

        def bind(self, **handlers: Any) -> None:
            self.handlers.update(handlers)

        def is_connected(self) -> bool:
            return self._connected

        def is_draining(self) -> bool:
            return self._draining

        def disconnect(self) -> Any:
            self._draining = True
            return None

    class _Client(ConnectionMixin):
        def __init__(self) -> None:
            self._transport = None
            self._desired_state = 'attached'
            self._authenticated = False
            self._connect_result = None
            self._reconnect_timer = None
            self._persist = False
            self._pending_requests: Dict[int, Any] = {}
            self.messages: list = []

        def debug_message(self, text: str) -> None:
            self.messages.append(text)

    client = _Client()
    a = _Socket(connected=True)
    ConnectionMixin._bind_transport(client, a)
    client._transport = a

    # A closes, and the replacement is made and bound while its handshake is still in flight
    b = _Socket(connected=False)
    ConnectionMixin._bind_transport(client, b)
    client._transport = b

    # A reports its own close, through the callback A was bound to
    await a.handlers['on_disconnected']('the old socket closed', False)

    assert client._transport is b, 'the old socket cleared a replacement that was still handshaking'
    assert any('already replaced' in line for line in client.messages)

    # And B's own close is still B's: it clears, because B is what the client holds
    b._connected = True
    await b.handlers['on_disconnected']('the held socket closed', False)
    assert client._transport is None


@pytest.mark.asyncio
@pytest.mark.parametrize('stalled_logout', [False, True])
async def test_disconnect_initiates_transport_teardown_when_cancelled_during_stalled_logout(stalled_logout):
    """Cancelling disconnect() during a stalled logout still starts transport teardown immediately."""

    class _Socket:
        def __init__(self) -> None:
            self.connected = True
            self.disconnects = 0
            self.drained = asyncio.Event()
            self._drain_task = None

        def is_connected(self) -> bool:
            return self.connected

        def disconnect(self) -> Any:
            self.disconnects += 1

            async def _drain() -> None:
                await asyncio.sleep(0)
                self.connected = False
                self.drained.set()

            if self._drain_task is None or self._drain_task.done():
                self._drain_task = asyncio.create_task(_drain())
            return self._drain_task

    class _Client(ConnectionMixin):
        def __init__(self, transport: Any) -> None:
            self._transport = transport
            self._desired_state = 'authenticated'
            self._authenticated = True
            self._connect_result = {'ok': True}
            self._reconnect_timer = None
            self._detach_requests = 0

        def _next_seq(self) -> int:
            return 1

        async def request(self, req: Any, timeout: Any = None) -> Any:
            if stalled_logout:
                await asyncio.Event().wait()
            return {'success': True}

    transport = _Socket()
    client = _Client(transport)

    if stalled_logout:
        task = asyncio.create_task(client.disconnect())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await client.disconnect()

    assert transport.disconnects == 1
    assert client._desired_state == 'detached'
    assert client._authenticated is False
    await asyncio.wait_for(transport.drained.wait(), timeout=1.0)
    assert transport.connected is False
