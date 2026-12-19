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
Debug Adapter Protocol (DAP) Client Implementation.

This module provides the DAP client implementation that handles communication
with RocketRide servers using the Debug Adapter Protocol. It manages connection
lifecycle, request/response correlation, and message handling.

This is an internal implementation detail that supports the higher-level
RocketRide client functionality. Most users won't need to interact with this
directly - it's used internally by RocketRideClient for server communication.

Key Features:
- WebSocket-based communication with servers
- Request/response correlation using sequence numbers
- Connection lifecycle management
- Message serialization and deserialization
- Error handling and recovery
"""

import asyncio
from typing import Any, Dict, Optional, Set, Tuple, TYPE_CHECKING
from .dap_base import DAPBase
from .redaction import traced
from .transport import transport_is_draining, wait_for_drain

if TYPE_CHECKING:
    from ..types.client import ConnectResult


#: The transport a pending request was sent on, recorded on the request's own future.
#: Read through ``getattr`` with a default, so a future put into ``_pending_requests`` by hand
#: -- which the tests do -- is simply not attributed to any transport.
SENT_ON = '_rocketride_sent_on'
#: Fallback token recorded on an open request's future so a cancelled-vs-receive race still releases its pipe.
OPEN_TOKEN = '_rocketride_open_token'


class DAPClient(DAPBase):
    """
    DAP (Debug Adapter Protocol) client for communicating with RocketRide servers.

    This class implements the client side of the DAP communication protocol,
    handling connection management, message correlation, and protocol compliance.
    It provides the underlying communication infrastructure used by the
    higher-level RocketRide client functionality.

    Key Responsibilities:
    - Establishing and maintaining connections to DAP servers
    - Correlating requests with their responses using sequence numbers
    - Handling connection events and state changes
    - Managing the message sending and receiving lifecycle
    - Providing error handling and recovery mechanisms

    This is used internally by RocketRideClient and its mixins to communicate
    with RocketRide servers reliably and efficiently.
    """

    def __init__(self, **kwargs) -> None:
        """
        Initialize the DAP client infrastructure.

        Sets up the client communication system, initializes request/response
        correlation, and prepares connection state management.

        Args:
            **kwargs: Configuration parameters including transport setup
        """
        # Initialize parent class for DAP functionality
        super().__init__(**kwargs)

        # Request/response correlation system for async operations
        self._pending_requests: Dict[int, asyncio.Future] = {}
        # Timed-out or cancelled rrext_process open requests: seq -> (fallback token, transport)
        self._abandoned_opens: Dict[int, Tuple[str, Any]] = {}
        self._cleanup_tasks: Set[asyncio.Task] = set()
        # Default request timeout in ms (None = no timeout); converted to seconds for asyncio
        self._request_timeout: Optional[float] = kwargs.get('request_timeout', None)
        # Auth response body from the last successful connect. Set before on_connected fires.
        self._connect_result: Optional['ConnectResult'] = None

    async def _send(self, message: Dict[str, Any]) -> None:
        """
        Send a message to the DAP server through the transport layer.

        Args:
            message: The DAP message to send
        """
        return await self._transport.send(message)

    @staticmethod
    def _timed_out(timeout: float) -> asyncio.TimeoutError:
        """
        The error of a request that ran out of time, worded as TypeScript words it.

        Args:
            timeout: The timeout that ran out, in ms.

        Returns:
            ``asyncio.TimeoutError('Request timed out after <n>ms')``.
        """
        # A whole number of ms prints without a fraction: 1.0 reads 1ms
        ms = int(timeout) if float(timeout).is_integer() else timeout
        return asyncio.TimeoutError(f'Request timed out after {ms}ms')

    async def _send_within(self, message: Dict[str, Any], timeout: Optional[float] = None) -> None:
        """
        Send a message, bounded by a timeout: a peer that stops reading makes a send wait for buffer space for good.

        TypeScript's socket never blocks a send, so there a timeout that is running covers the transmit by
        itself; here the transmit is what can wait, and it is held to the same bound. A send cut short leaves its
        frame whole in the socket's buffer (the websockets library writes a frame before it waits), so the
        connection stays usable.

        Args:
            message: The DAP message to send.
            timeout: The bound in ms; None is the client's ``request_timeout``, and with neither the send waits
                as long as the transport does.

        Raises:
            asyncio.TimeoutError: ``Request timed out after <n>ms`` when the bound runs out first.
        """
        # The call's own bound, else the client's; neither means waiting, as documented
        bound = timeout if timeout is not None else self._request_timeout
        if bound is None:
            await self._send(message)
            return
        # Not asyncio.wait_for: before Python 3.12 it returns the send's result when the caller is cancelled in the
        # same pass of the loop in which the send finishes, and the cancellation is lost. The caller then carried
        # on as if never cancelled: a request into its wait for the answer, a streamed write into its next frame.
        # asyncio.wait leaves the send alone and raises the caller's cancellation as it is, on every version
        send = asyncio.ensure_future(self._send(message))
        send.add_done_callback(self._send_ended)
        try:
            await asyncio.wait({send}, timeout=bound / 1000.0)
        except asyncio.CancelledError:
            # The caller was cancelled: so is the send, when it is still running, and the cancellation goes on up
            send.cancel()
            raise
        if not send.done():
            # Out of time. The send is cancelled and waited for, as wait_for does it, so it has let go of the
            # socket before the caller hears
            send.cancel()
            await asyncio.wait({send})
            if send.cancelled():
                # Worded as a request that ran out of time: the setting that ran out is the request timeout
                raise self._timed_out(bound) from None
        # The send's own failure, when it has one
        send.result()

    @staticmethod
    def _send_ended(send: 'asyncio.Future') -> None:
        """
        Take the outcome of a bounded send that nobody may be waiting for any more.

        A caller cancelled during the send leaves without reading how the send ended; a failure nobody reads is
        reported by asyncio as an exception that was never retrieved. Reading it here is what retrieves it.

        Args:
            send: The send, done.
        """
        if not send.cancelled():
            send.exception()

    async def on_connected(self, connection_info: Optional[str] = None) -> None:
        """
        Handle connection established event.

        Called when the transport layer successfully connects to the server.
        Updates connection state and notifies parent classes.

        Args:
            connection_info: Optional connection details from transport
        """
        await super().on_connected(connection_info)

    def is_connected(self) -> bool:
        """
        Check whether the transport is connected.
        Backward compatible — returns True when the WebSocket is open.
        """
        if self._transport is None:
            return False
        return self._transport.is_connected()

    async def on_disconnected(self, reason: Optional[str] = None, has_error: bool = False) -> None:
        """
        Handle disconnection event and clean up pending requests.

        Called when the transport layer disconnects from the server.
        Fails all pending requests and cleans up connection state.

        Args:
            reason: Optional reason for disconnection
            has_error: Whether disconnection was due to error
        """
        # Fail all pending requests since connection is lost
        connection_error = ConnectionError(reason)

        for seq, future in self._pending_requests.items():
            if not future.done():
                future.set_exception(connection_error)

        # Clear pending requests and any abandoned-open tracking (server closes pipes on disconnect)
        self._pending_requests.clear()
        abandoned = getattr(self, '_abandoned_opens', None)
        if abandoned is not None:
            abandoned.clear()

        # Notify parent classes
        await super().on_disconnected(reason, has_error)

    def _fail_requests_not_on(self, transport: Any, reason: Optional[str] = None) -> int:
        """
        Fail every request waiting on a transport this client no longer holds.

        A request belongs to the socket it was sent on. A socket the client has replaced can
        never answer one -- it discards what it receives while it drains, and its teardown
        follows -- so its callers are owed an error rather than a wait that does not end:
        with ``request_timeout`` unset, which is the default, there is nothing else to end
        it.

        Asked this way round, by what the client HOLDS, because the disconnect handler is a
        bound method and cannot be told which transport fired it -- the same reason
        ``ConnectionMixin.on_disconnected`` asks the state instead. Every request on any
        other transport is stranded by definition, and the held transport's requests are
        left alone, which is the point: failing them all would break a connection that is
        working.

        A future with no transport recorded on it is LEFT ALONE rather than failed. The
        request path always records one; a future without it was poked into the map by
        hand, and failing a request this cannot attribute would be a guess.

        Args:
            transport: The transport whose requests are kept.
            reason: What to tell those callers; a sentence of its own when not given.

        Returns:
            How many requests were failed.
        """
        error = ConnectionError(reason or 'the connection this request was sent on has closed')
        stranded = [
            seq
            for seq, future in self._pending_requests.items()
            if getattr(future, SENT_ON, None) is not None and getattr(future, SENT_ON) is not transport
        ]
        failed = 0
        for seq in stranded:
            future = self._pending_requests.pop(seq)
            if not future.done():
                future.set_exception(error)
                failed += 1
        return failed

    async def on_connect_error(self, error: Exception) -> None:
        """
        Handle connection attempt failure.

        Forwards to parent classes in the mixin chain.
        """
        await super().on_connect_error(error)

    async def on_receive(self, message: Dict[str, Any]) -> None:
        """
        Handle received messages from the transport layer.

        Processes incoming DAP messages, correlating responses with their
        originating requests and forwarding events to handlers.

        Args:
            message: Complete DAP message received from server
        """
        message_type = message.get('type', '')

        if message_type == 'response':
            # Handle response correlation
            request_seq = message.get('request_seq')

            if request_seq is not None and request_seq in self._pending_requests:
                future = self._pending_requests.pop(request_seq)

                if not future.done():
                    future.set_result(message)
                elif future.cancelled() and hasattr(future, OPEN_TOKEN):
                    if getattr(future, SENT_ON, None) is self._transport:
                        self._schedule_abandoned_pipe_release(message, getattr(future, OPEN_TOKEN), self._transport)
                else:
                    self.debug_message(traced('Response received for already completed request', message))
            elif request_seq is not None and request_seq in getattr(self, '_abandoned_opens', ()):
                fallback_token, sent_on = self._abandoned_opens.pop(request_seq)
                if sent_on is self._transport:
                    self._schedule_abandoned_pipe_release(message, fallback_token, sent_on)

        elif message_type == 'event':
            # Forward events to event handler
            await self.on_event(message)

        else:
            # Unknown message type
            self.debug_message(traced('Unhandled message type', message))

    async def request(self, message: Dict[str, Any], timeout: Optional[float] = None) -> Dict[str, Any]:
        """
        Send a request and wait for the corresponding response.

        Provides synchronous-style request/response communication over async
        transport by correlating requests and responses using sequence numbers.

        Args:
            message: Request message with required DAP fields
            timeout: Optional per-request timeout in ms. Overrides the default request_timeout. It bounds the
                whole request, the transmit included; with neither, the request waits for its answer.

        Returns:
            dict: Response message from the server

        Raises:
            RuntimeError: If request is missing required fields or fails
            ConnectionError: If connection fails during request
            asyncio.TimeoutError: If the request is not sent and answered within the timeout
        """
        # Validate required fields
        if 'command' not in message:
            self.raise_exception(RuntimeError("Request message must include a 'command' field"))

        if 'type' not in message:
            self.raise_exception(RuntimeError("Request message must include a 'type' field"))

        if 'seq' not in message:
            self.raise_exception(RuntimeError("Request message must include a 'seq' field"))

        # Verify connection
        if not self.is_connected():
            self.raise_exception(RuntimeError('Server is not connected'))

        # A transport that has begun closing discards what it receives, so a request sent into it
        # would wait for a reply that cannot arrive. Refused by name instead. Asked through the
        # shared helper, which takes silence for no -- see transport_is_draining.
        if transport_is_draining(self._transport):
            self.raise_exception(ConnectionError('Connection is closing; reconnect before sending'))

        # Get sequence number for correlation
        seq = message['seq']

        # Create future for response correlation, with the transport this request goes out
        # on recorded ON the future: the client may hold a different one by the time it
        # answers or fails, and a fact about this request belongs to this request. Kept
        # here rather than in a second map because `_pending_requests` is read by name
        # outside this file, and because an attribute on the future cannot drift from it
        # or outlive it.
        future = asyncio.Future()
        sent_on = self._transport
        setattr(future, SENT_ON, sent_on)
        arguments = message.get('arguments')
        if (
            message.get('command') == 'rrext_process'
            and isinstance(arguments, dict)
            and arguments.get('subcommand') == 'open'
        ):
            setattr(future, OPEN_TOKEN, str(message.get('token') or arguments.get('token') or ''))
        self._pending_requests[seq] = future

        # One deadline for the whole request, started before the transmit as TypeScript's timer is: a server that
        # stops reading holds the send, and the timeout is the caller's bound on all of it (ms -> seconds)
        effective_timeout = timeout if timeout is not None else self._request_timeout
        loop = asyncio.get_running_loop()
        deadline = None if effective_timeout is None else loop.time() + effective_timeout / 1000.0

        try:
            # Send request through transport, within the request's timeout
            await self._send_within(message, effective_timeout)
        except asyncio.TimeoutError as timed_out:
            # The transmit used the whole timeout: the request has run out of time, not failed to send. With no
            # timeout set, a timeout can only be the transport's own, which is a send that failed
            if effective_timeout is None:
                self._pending_requests.pop(seq, None)
                self.raise_exception(ConnectionError('Could not send request'))
            self._track_abandoned_open(seq, future, sent_on)
            self._pending_requests.pop(seq, None)
            self.raise_exception(timed_out)
        except asyncio.CancelledError:
            self._track_abandoned_open(seq, future, sent_on)
            self._pending_requests.pop(seq, None)
            raise
        except ValueError as refused:
            # The transport refused the message itself (over the server's size limit, or not
            # JSON) before sending anything: the caller gets that reason, the connection is fine
            self._pending_requests.pop(seq, None)
            self.raise_exception(refused)
        except ConnectionError as err:
            # Preserve transport-specific connection errors (e.g. send timeout, lost connection)
            self._pending_requests.pop(seq, None)
            self.raise_exception(err)
        except Exception:
            self._pending_requests.pop(seq, None)
            self.raise_exception(ConnectionError('Could not send request'))

        try:
            # Wait for correlated response, with what is left of the timeout
            if deadline is not None:
                response = await asyncio.wait_for(future, timeout=max(0.0, deadline - loop.time()))
            else:
                response = await future
            return response

        except (ConnectionError, ConnectionResetError) as e:
            # Schedule transport teardown without awaiting it. Awaiting self.disconnect()
            # here forms a cycle when request() runs inside a task that is itself a
            # member of TransportWebSocket._message_tasks: the drain gather closes back
            # on the calling task, and asyncio's cancel propagation recurses on
            # _GatheringFuture.cancel until the recursion limit fires.
            # The transport THIS request was sent on, never whatever the client holds now: a
            # request that fails after its socket was replaced must not take the replacement
            # down with it.
            if sent_on is not None:
                sent_on.disconnect()
            self.raise_exception(ConnectionError(f'{e}'))

        except asyncio.TimeoutError:
            self._track_abandoned_open(seq, future, sent_on)
            # Handle timeouts specifically
            # As TypeScript words it; wait_for only raises this when effective_timeout is set
            self.raise_exception(self._timed_out(effective_timeout))

        except asyncio.CancelledError:
            self._track_abandoned_open(seq, future, sent_on)
            raise

        except Exception as e:
            # Handle other errors
            self.raise_exception(RuntimeError(f'Request failed: {e}'))

        finally:
            # Always clean up the pending request
            self._pending_requests.pop(seq, None)

    def _track_abandoned_open(self, seq: int, future: asyncio.Future, sent_on: Any) -> None:
        """Record a timed-out or cancelled pipe open so its late response is released instead of leaking a slot."""
        if not hasattr(future, OPEN_TOKEN):
            return
        token = getattr(future, OPEN_TOKEN)
        was_pending = self._pending_requests.pop(seq, None) is future
        if future.done() and not future.cancelled() and future.exception() is None:
            if sent_on is self._transport:
                self._schedule_abandoned_pipe_release(future.result(), token, sent_on)
            return
        if not was_pending:
            return
        abandoned = getattr(self, '_abandoned_opens', None)
        if abandoned is None:
            abandoned = {}
            self._abandoned_opens = abandoned
        if len(abandoned) >= 1024:
            abandoned.pop(next(iter(abandoned)), None)
        abandoned[seq] = (token, sent_on)

    def _schedule_abandoned_pipe_release(self, message: Dict[str, Any], fallback_token: str, sent_on: Any) -> None:
        """Schedule cancel+close for a pipe whose open response arrived after the caller gave up."""
        if not isinstance(message, dict) or not message.get('success'):
            return
        body = message.get('body')
        if not isinstance(body, dict) or body.get('pipeId') is None:
            return
        control_token = str(body.get('controlId') or fallback_token)
        if not control_token:
            return
        try:
            task = asyncio.create_task(
                self._release_abandoned_pipe(control_token, body['pipeId'], body.get('traceId'), sent_on)
            )
        except RuntimeError:
            return
        cleanup_tasks = getattr(self, '_cleanup_tasks', None)
        if cleanup_tasks is None:
            cleanup_tasks = set()
            self._cleanup_tasks = cleanup_tasks
        cleanup_tasks.add(task)
        task.add_done_callback(cleanup_tasks.discard)

    async def _release_abandoned_pipe(self, token: str, pipe_id: Any, trace_id: Any, sent_on: Any) -> None:
        """Best-effort cancel then close of an orphaned pipe so its engine slot frees at once."""
        binding: Dict[str, Any] = {'pipeId': pipe_id}
        if trace_id is not None:
            binding['traceId'] = trace_id
        for subcommand in ('cancel', 'close'):
            if (
                self._transport is not sent_on
                or sent_on is None
                or not sent_on.is_connected()
                or transport_is_draining(sent_on)
            ):
                return
            try:
                req = self.build_request('rrext_process', arguments={'subcommand': subcommand, **binding}, token=token)
                await self.request(req, timeout=5000)
            except Exception as exc:
                self.debug_message(f'Abandoned pipe {pipe_id} {subcommand} failed: {exc}')

    async def dap_request(
        self,
        command: str,
        arguments: Optional[Dict[str, Any]] = None,
        token: Optional[str] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Send an arbitrary DAP command with command name, arguments, and optional token.

        Convenience method that builds the request and sends it in one call.
        Equivalent to ``build_request(command, ...)`` + ``request(...)``.

        Args:
            command: The DAP command name (e.g. 'rrext_services', 'rrext_monitor', 'initialize').
            arguments: Optional arguments for the command.
            token: Optional task/session token.
            timeout: Optional per-request timeout in ms. Overrides the default request_timeout.

        Returns:
            The response message (DAP dict) from the server.

        Example:
            response = await client.dap_request('rrext_services', {}, timeout=5000)
            if client.did_fail(response):
                raise RuntimeError(response.get('message', 'Request failed'))
        """
        request = self.build_request(
            command,
            token=token,
            arguments=arguments or {},
        )
        return await self.request(request, timeout=timeout)

    async def connect(self, timeout: Optional[float] = None) -> None:
        """
        Open the transport (WebSocket) without sending any authentication.
        Authentication is handled at the RocketRideClient level via login().

        Args:
            timeout: Optional timeout in milliseconds for the WebSocket handshake.

        Raises:
            ConnectionError: If connection fails.
            TimeoutError: If connection times out.
        """
        await self._transport.connect(timeout)

    async def disconnect(self) -> None:
        """
        Close connection to the DAP server and clean up resources.

        Gracefully closes the transport connection and cleans up any
        remaining connection state or pending operations.

        Waited through ``wait_for_drain``, not by awaiting the teardown task directly:
        awaiting a task makes the waiter its canceller, so a caller cancelled while the
        drain ran took the shared teardown down with it -- the socket was never closed,
        every other caller waiting on that drain failed too, and the transport stayed
        connected and draining for good. The shield keeps this caller cancellable while
        the close runs on. The failure of a close this caller asked for is still its own.
        """
        transport = self._transport
        if transport is None:
            return
        pending = transport.disconnect()
        await wait_for_drain(transport, pending, raise_failure=True)
