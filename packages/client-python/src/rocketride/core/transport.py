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

"""
Transport Base Classes for DAP Protocol Communication.

This module provides abstract base classes for implementing different transport
mechanisms in Debug Adapter Protocol (DAP) implementations. Transport classes
handle the actual network communication between clients and servers.

The transport layer is responsible for:
- Establishing and maintaining network connections
- Serializing and deserializing messages
- Handling connection events and errors
- Providing consistent interfaces across different protocols

This is an internal implementation detail used by the RocketRide client to
communicate with servers. Most users won't interact with these classes
directly - they're part of the underlying communication infrastructure.

Key Features:
- Abstract base class defining standard transport interface
- Connection lifecycle management with callbacks
- Message handling with debugging support
- Support for both client and server connection patterns
- Extensible design for different transport types (WebSocket, TCP, etc.)
"""

import asyncio
import inspect
import weakref
from abc import ABC, abstractmethod
from contextvars import ContextVar
from typing import Dict, Any, Callable, Awaitable, Optional

from .redaction import traced


def _always() -> bool:
    """The protocol trace level of a binder that names none: always on."""
    return True


class TransportBase(ABC):
    """
    Abstract base class for DAP transport implementations.

    This class defines the standard interface that all transport implementations
    must follow for DAP communication. It provides common functionality for
    callback management and connection state tracking while requiring concrete
    implementations to handle transport-specific details.

    Transport implementations handle the actual network communication including:
    - Connection establishment and management
    - Message serialization and transmission
    - Error handling and recovery
    - Connection lifecycle events

    This ensures a consistent API across different transport types while allowing
    each implementation to optimize for its specific protocol requirements.
    """

    def __init__(self) -> None:
        """
        Initialize the transport base without callback functions.

        Callback functions must be set using bind() before using the transport.
        """
        self._on_caller_debug_message = None
        self._on_caller_debug_protocol = None
        #: Whether a protocol trace line would be written now: the binder's logging level. Default on, so a binder
        #: that names none traces every frame its callback is given, as before
        self._on_caller_debug_protocol_enabled: Callable[[], bool] = _always
        self._on_caller_receive = None
        self._on_caller_connected = None
        self._on_caller_disconnected = None
        self._on_caller_closing = None

        #: The in-flight disconnect, while there is one. Kept so that a second disconnect returns
        #: the same drain instead of starting another, and so anything that has to wait for the
        #: socket to finish closing has something to await (see ``wait_for_drain``).
        self._drain_task: Optional['asyncio.Task'] = None

        self._connected = False

    def _debug_message(self, message: str) -> None:
        """
        Send debug message to callback if available.

        Args:
            message: Debug message to send
        """
        if self._on_caller_debug_message:
            self._on_caller_debug_message(message)

    def _debug_protocol(self, message: str) -> None:
        """
        Send protocol debug message to callback if available.

        A failing diagnostic trace callback never drops or aborts the frame
        being sent or received.

        Args:
            message: Protocol debug message to send
        """
        if self._on_caller_debug_protocol:
            try:
                self._on_caller_debug_protocol(message)
            except Exception as e:
                try:
                    self._debug_message(f'Error in protocol message callback: {e}')
                except Exception:
                    pass

    def _debug_protocol_on(self) -> bool:
        """
        Whether a protocol trace line would be written now: a callback is bound and its level is on.

        A frame's trace line is a redacted copy of the frame, formatted whole (a data frame's bytes included), so it
        is built only when this is true, not merely when a callback is bound: the callback of a DAP connection is
        always bound and drops the line unless protocol logging is on.
        """
        return bool(self._on_caller_debug_protocol) and self._on_caller_debug_protocol_enabled()

    async def _transport_receive(self, message: Dict[str, Any]) -> None:
        """
        Forward received message to callback if available.

        Args:
            message: Message received from transport
        """
        # The frame is copied for the trace only while the trace is on
        if self._debug_protocol_on():
            self._debug_protocol(traced('RECV', message))
        if self._on_caller_receive:
            await self._on_caller_receive(message)

    async def _transport_connected(self, connection_info: Optional[str] = None) -> None:
        """
        Notify about connection establishment.

        Args:
            connection_info: Optional connection details
        """
        self._debug_message(f'Connected, info={connection_info}')

        if callback := self._on_caller_connected:
            await callback(connection_info)

    async def _transport_disconnected(self, reason: Optional[str] = None, has_error: bool = False) -> None:
        """
        Notify about connection closure.

        Args:
            reason: Optional reason for disconnection
            has_error: Whether disconnection was due to error
        """
        self._debug_message(f'Disconnected, reason={reason}, error={has_error}')

        if callback := self._on_caller_disconnected:
            await callback(reason, has_error)

    async def _transport_closing(self) -> None:
        """Notify that the socket stopped receiving, before in-flight handlers are drained."""
        if callback := self._on_caller_closing:
            await callback()

    def bind(
        self,
        *,
        on_debug_message: Optional[Callable[[str], None]] = None,
        on_debug_protocol: Optional[Callable[[str], None]] = None,
        on_debug_protocol_enabled: Optional[Callable[[], bool]] = None,
        on_receive: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        on_connected: Optional[Callable[[Optional[str]], Awaitable[None]]] = None,
        on_disconnected: Optional[Callable[[Optional[str], bool], Awaitable[None]]] = None,
        on_closing: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        """
        Bind callback functions to the transport.

        This must be called before using the transport for communication.
        The callbacks handle debugging, connection events, and message processing.

        Args:
            on_debug_message: Callback for general debug messages and status
            on_debug_protocol: Callback for detailed protocol message tracing
            on_debug_protocol_enabled: Whether ``on_debug_protocol`` would write a line now (its logging level);
                asked per frame, before the frame's trace line is built. Default: always
            on_receive: Async callback for received and parsed messages
            on_connected: Async callback for connection established events
            on_disconnected: Async callback for connection closed events
            on_closing: Async callback as soon as the socket stops receiving, before
                in-flight handlers are drained and ``on_disconnected`` runs

        Example:
            transport = WebSocketTransport("http://localhost:8080")

            async def handle_message(message):
                print(f"Received: {message}")

            async def handle_connected(info):
                print(f"Connected to {info}")

            transport.bind(
                on_debug_message=print,
                on_receive=handle_message,
                on_connected=handle_connected
            )

            await transport.connect()
        """
        if on_debug_message is not None:
            self._on_caller_debug_message = on_debug_message
        if on_debug_protocol is not None:
            self._on_caller_debug_protocol = on_debug_protocol
        if on_debug_protocol_enabled is not None:
            self._on_caller_debug_protocol_enabled = on_debug_protocol_enabled
        if on_receive is not None:
            self._on_caller_receive = on_receive
        if on_connected is not None:
            self._on_caller_connected = on_connected
        if on_disconnected is not None:
            self._on_caller_disconnected = on_disconnected
        if on_closing is not None:
            self._on_caller_closing = on_closing

    def get_connection_info(self) -> Optional[str]:
        """Return connection info for the "connected" callback (e.g. URI). Default none."""
        return None

    def set_uri(self, uri: str) -> None:
        """Update connection URI. Takes effect on the next connect()."""
        pass

    def is_connected(self) -> bool:
        """
        Check if the transport is currently connected.

        Returns:
            bool: True if connected and ready for communication
        """
        return self._connected

    def is_draining(self) -> bool:
        """
        Whether a disconnect has begun, so no NEW work should be started on this transport.

        Distinct from ``is_connected()`` on purpose: a draining transport is still connected, and
        has to be, so that in-flight handlers can finish sending their replies before the socket
        closes. What it must not accept is a new request -- the receive loop discards what arrives
        while draining, so a reply to one would never come back.

        Returns:
            bool: True once a disconnect has been initiated.
        """
        return getattr(self, '_draining', False)

    async def connect(self, timeout: Optional[float] = None) -> None:
        """
        Establish connection to remote endpoint (client-side).

        This method must be implemented by concrete transport classes to handle
        connection establishment. For client connections, this typically starts
        background message receiving and returns immediately.

        Args:
            timeout: Optional connection timeout in milliseconds. Falls back to
                transport-specific default when not provided.

        Raises:
            ConnectionError: If connection fails
            ValueError: If configuration is invalid
            NotImplementedError: If not supported by this transport

        Example Implementation:
            async def connect(self, timeout=None) -> None:
                # Parse connection parameters
                # Establish connection
                # Set self._connected = True
                # Start background receiving
                # Call self._transport_connected()
        """
        pass

    async def accept(self, connection_info: Any) -> None:
        """
        Accept incoming connection (server-side).

        This method must be implemented by concrete transport classes to handle
        accepting incoming connections. Unlike connect(), this should block until
        the connection closes, making it suitable for server frameworks.

        Args:
            connection_info: Transport-specific connection information

        Raises:
            ConnectionError: If accepting fails
            ValueError: If connection_info is invalid
            NotImplementedError: If not supported by this transport

        Example Implementation:
            async def accept(self, websocket) -> None:
                # Complete connection handshake
                # Set self._connected = True
                # Call self._transport_connected()
                # Block in receive loop until connection closes
        """
        pass

    @abstractmethod
    def disconnect(self) -> 'asyncio.Task':
        """
        Initiate graceful connection closure and return the Task.

        Sets _draining synchronously then schedules the actual drain-and-close.
        Returns an asyncio.Task so callers choose how to handle it:

            transport.disconnect()          # fire-and-forget
            await transport.disconnect()    # wait for completion

        Should be safe to call multiple times.
        """
        pass

    @abstractmethod
    async def send(self, message: Dict[str, Any]) -> None:
        """
        Send a message over the transport.

        This method must be implemented by concrete transport classes to handle
        message transmission. Should support both standard JSON messages and
        binary messages with data payloads.

        Args:
            message: The message to send (must be JSON-serializable)

        Raises:
            ConnectionError: If not connected or sending fails
            ValueError: If message format is invalid

        Example Implementation:
            async def send(self, message: Dict[str, Any]) -> None:
                if not self.is_connected():
                    raise ConnectionError('Not connected')

                # A trace line never carries a credential: traced() withholds them
                self._debug_protocol(traced('SEND', message))

                # Handle binary data if present
                # Serialize message
                # Send over transport
                # Handle errors appropriately
        """
        pass


def transport_is_draining(transport: Any) -> bool:
    """
    Ask a transport whether it has begun closing, taking silence for no.

    A transport here is any object with the transport protocol, not only the class above: this
    repository drives the client with hand-written ones in its tests, and an embedder may pass its
    own. Requiring a new method of all of them to ask a question with a safe answer would break
    them, so it is asked and an object that cannot answer is treated as not draining. Every
    transport this package ships does answer; a test holds TransportBase and TransportWebSocket
    to that, so this cannot quietly become a check of nothing where it matters.

    Args:
        transport: The transport to ask, or None.

    Returns:
        bool: True only if the transport says it has begun closing.
    """
    draining = getattr(transport, 'is_draining', None)
    return bool(draining()) if callable(draining) else False


#: The transport whose message this task, or a task descended from it, is handling. Set once at the
#: top of a message handler; a context variable rather than a task lookup because a handler is free
#: to delegate -- ``await asyncio.create_task(client.attach())`` runs in a CHILD task, which inherits
#: the handler's context and would otherwise look like an independent caller. The drain's own
#: dependency check has the matching blind spot by a different route: it chooses the tasks it will
#: gather once, so nothing created after that moment is in its list.
MESSAGE_HANDLER_TRANSPORT: ContextVar[Any] = ContextVar('rocketride_message_handler_transport', default=None)


def handling_a_message_of(transport: Any) -> bool:
    """
    Whether this task is a message handler of ``transport``, or was started by one.

    Two questions, because neither covers the other: the context variable follows delegation to
    child tasks, and the task-identity check covers a handler that reached here without the
    variable being set (an older transport, or a double that keeps ``_message_tasks`` of its own).

    Args:
        transport: The transport being asked about.

    Returns:
        True when waiting for this transport's drain would be waiting for ourselves.
    """
    if transport is None:
        return False
    handler_transport = MESSAGE_HANDLER_TRANSPORT.get()
    if isinstance(handler_transport, weakref.ReferenceType):
        handler_transport = handler_transport()
    if handler_transport is transport:
        return True
    current = asyncio.current_task()
    return current is not None and any(
        current is pending for pending in getattr(transport, '_message_tasks', None) or ()
    )


async def wait_for_drain(transport: Any, pending: Any = None, raise_failure: bool = False) -> None:
    """
    Wait for a transport's in-flight disconnect to finish, when there is one to wait for.

    A drain is not instant: ``disconnect()`` returns at once and the socket closes later, and the
    teardown clears the client's transport reference when it finishes. So anything that wants to
    connect again has to let the drain finish first, or the teardown lands on the connection that
    followed it.

    Asked rather than required, like ``transport_is_draining``: a transport that keeps no drain
    task, or none right now, is nothing to wait for and returns at once. A drain that fails is not
    this caller's error -- it is reported through the disconnect handler -- so the exception is
    swallowed here rather than raised at whoever was only waiting.

    Two things this must NOT do, both of them ways of waiting that break the drain it waits for:

    * **It must not take the drain down with the waiter.** The drain is shared: whoever waits here
      is one caller among several, and the task closes the socket for all of them. Awaiting a task
      directly makes the waiter its canceller -- asyncio cancels the future a cancelled coroutine
      is parked on -- so an application cancelling its own ``attach()`` or ``login()`` would cancel
      the drain mid-teardown, leaving the transport connected and draining for good. ``shield``
      keeps the waiter cancellable while the drain runs on.
    * **It must not wait when the drain is waiting for us.** A message handler is gathered by the
      drain, and the gathered list is built once, before the gather starts
      (``TransportWebSocket._drain_message_tasks``), so a handler that calls ``login()`` AFTER that
      moment is not excluded from it. Waiting here would then be the handler waiting for a drain
      that is waiting for the handler, with the login behind both. Such a caller returns at once
      and connects on a new transport, which is what the drain's own teardown leaves it anyway.

    Args:
        transport: The transport to wait on, or None.
        raise_failure: True for the caller that ASKED for the close. A teardown that fails
            before the socket is closed leaves the transport connected and draining, and
            the caller who asked for it is owed that failure -- the previous direct await
            gave it to them. A caller that is only waiting out someone ELSE's drain is
            not: that drain reports itself through ``on_disconnected``, and raising at a
            waiter would turn another caller's problem into a failed attach.
        pending: What ``disconnect()`` has just handed back, when the caller has it.
            ``TransportBase.disconnect`` declares a task return, and a transport may give
            back its teardown without keeping it in ``_drain_task``, which makes the
            caller's reference the only one there is: without it this would find nothing to
            wait for and a detach would return before the close it asked for. Whatever it
            is, it is made to RUN here, waited on or not -- a plain coroutine that is only
            dropped never starts, and the socket it was going to close stays open. The
            transport's own ``_drain_task`` still decides what to WAIT on, because that is
            the shared teardown every other caller is parked on.
    """
    task = getattr(transport, '_drain_task', None)
    if task is not None and task.done():
        # A FINISHED drain is not the teardown this caller asked for. A transport that
        # keeps its last one and hands back a new one would otherwise have this return at
        # once, and a detach would be over while its close was still running.
        task = None
    if inspect.isawaitable(pending) and pending is not task:
        started = asyncio.ensure_future(pending)
        task = task if task is not None else started
    if task is None or task.done():
        return
    if handling_a_message_of(transport):
        return
    try:
        await asyncio.shield(task)
    except Exception:  # noqa: BLE001 - see raise_failure: a waiter is not owed this
        if raise_failure:
            raise
